"""Examens complémentaires : laboratoire et imagerie.

Une demande d'examens est prescrite pour un patient, depuis une consultation
ou directement (patient adressé avec une ordonnance externe). Elle suit un
cycle de vie et se facture une seule fois :

- laboratoire : demandée → prélevée → en cours → validée (ou annulée). Les
  résultats sont créés à la demande, un par paramètre d'analyse, avec la valeur
  normale applicable au sexe du patient ; chaque valeur saisie est signalée
  basse, normale, haute ou anormale (``flag_result``). Le prélèvement crée un
  échantillon étiqueté par type (sang, urines…) ; un échantillon rejeté doit
  être prélevé à nouveau avant la validation ;
- imagerie : demandée → en cours → validée (ou annulée). Chaque examen porte
  son compte rendu, pré-rempli à partir du modèle du catalogue, et ses pièces
  jointes (clichés, compte rendu signé).

Les règles (création, saisie, validation) vivent dans
``apps.diagnostics.services``.
"""

from __future__ import annotations

import re
import uuid
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.catalog.models import LabTest
from apps.common.models import BaseModel, CommentMixin
from apps.common.validators import validate_imaging_file


class ExamStatus(models.TextChoices):
    REQUESTED = "REQUESTED", _("Demandée")
    SAMPLED = "SAMPLED", _("Prélevée")
    IN_PROGRESS = "IN_PROGRESS", _("En cours")
    DONE = "DONE", _("Validée")
    CANCELLED = "CANCELLED", _("Annulée")


class ExamRequest(BaseModel, CommentMixin):
    """Socle commun aux demandes de laboratoire et d'imagerie."""

    Status = ExamStatus

    reference = models.CharField(
        _("référence"), max_length=32, blank=True, editable=False
    )
    patient = models.ForeignKey(
        "patients.Patient",
        verbose_name=_("patient"),
        on_delete=models.CASCADE,
        related_name="%(class)ss",
    )
    consultation = models.ForeignKey(
        "consultations.Consultation",
        verbose_name=_("consultation"),
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="%(class)ss",
    )
    prescriber = models.ForeignKey(
        "accounts.Membership",
        verbose_name=_("prescripteur"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="prescribed_%(class)ss",
    )
    external_prescriber = models.CharField(
        _("prescripteur externe"),
        max_length=120,
        blank=True,
        help_text=_("Médecin hors clinique, si le patient vient avec une ordonnance."),
    )
    status = models.CharField(
        _("statut"),
        max_length=12,
        choices=ExamStatus.choices,
        default=ExamStatus.REQUESTED,
    )
    is_urgent = models.BooleanField(_("urgent"), default=False)
    clinical_info = models.TextField(_("renseignements cliniques"), blank=True)
    requested_at = models.DateTimeField(_("demandée le"), default=timezone.now)
    completed_at = models.DateTimeField(_("validée le"), null=True, blank=True)
    validated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("validée par"),
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    cancellation_reason = models.CharField(
        _("motif d'annulation"), max_length=255, blank=True
    )
    invoice = models.ForeignKey(
        "billing.Invoice",
        verbose_name=_("facture"),
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    class Meta:
        abstract = True
        ordering = ["-requested_at"]

    def __str__(self):
        return f"{self.reference or '—'} — {self.patient}"

    @property
    def is_open(self) -> bool:
        return self.status not in {ExamStatus.DONE, ExamStatus.CANCELLED}

    @property
    def is_done(self) -> bool:
        return self.status == ExamStatus.DONE

    @property
    def status_css(self) -> str:
        return f"badge--{self.status.lower().replace('_', '-')}"

    @property
    def prescriber_name(self) -> str:
        if self.prescriber_id:
            return self.prescriber.user.full_name
        return self.external_prescriber or "—"

    @property
    def is_invoiced(self) -> bool:
        """Facturée sur une facture toujours valable (une annulation libère la demande)."""
        return bool(self.invoice_id) and self.invoice.status != "CANCELLED"

    @property
    def is_billable(self) -> bool:
        return self.status != ExamStatus.CANCELLED and not self.is_invoiced

    @property
    def total_price(self) -> Decimal:
        return sum((line.price for line in self.lines.all()), Decimal("0"))


# ---------------------------------------------------------------------------
# Laboratoire
# ---------------------------------------------------------------------------


class LabRequest(ExamRequest):
    """Demande d'analyses de laboratoire (``LAB-AAAA-00001``)."""

    sampled_at = models.DateTimeField(_("prélevée le"), null=True, blank=True)
    conclusion = models.TextField(_("commentaire du biologiste"), blank=True)

    #: Transitions manuelles autorisées (la saisie de résultats fait passer
    #: « en cours », la validation fait passer « validée »).
    ALLOWED_TRANSITIONS = {
        ExamStatus.REQUESTED: {
            ExamStatus.SAMPLED,
            ExamStatus.IN_PROGRESS,
            ExamStatus.CANCELLED,
        },
        ExamStatus.SAMPLED: {ExamStatus.IN_PROGRESS, ExamStatus.CANCELLED},
        ExamStatus.IN_PROGRESS: {ExamStatus.DONE, ExamStatus.CANCELLED},
        ExamStatus.DONE: set(),
        ExamStatus.CANCELLED: set(),
    }

    class Meta(ExamRequest.Meta):
        verbose_name = _("demande d'analyses")
        verbose_name_plural = _("demandes d'analyses")
        indexes = [
            models.Index(fields=["clinic", "status"]),
            models.Index(fields=["patient", "-requested_at"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["clinic", "reference"],
                name="uniq_lab_request_reference_per_clinic",
            )
        ]

    @property
    def abnormal_count(self) -> int:
        return sum(1 for result in self.results.all() if result.is_abnormal)

    def line_ids_to_resample(self) -> set[int]:
        """Analyses dont tous les échantillons ont été rejetés.

        Une demande sans aucun échantillon (antérieure à leur suivi) n'est pas
        concernée.
        """
        sampled, usable = set(), set()
        for sample in self.samples.prefetch_related("lines"):
            ids = {line.pk for line in sample.lines.all()}
            sampled |= ids
            if not sample.is_rejected:
                usable |= ids
        return sampled - usable


class LabRequestLine(models.Model):
    """Analyse demandée, avec son prix au moment de la demande."""

    request = models.ForeignKey(
        LabRequest,
        verbose_name=_("demande"),
        on_delete=models.CASCADE,
        related_name="lines",
    )
    test = models.ForeignKey(
        "catalog.LabTest",
        verbose_name=_("analyse"),
        on_delete=models.PROTECT,
        related_name="+",
    )
    label = models.CharField(_("analyse"), max_length=160)
    price = models.DecimalField(
        _("tarif"), max_digits=10, decimal_places=2, default=Decimal("0")
    )

    class Meta:
        verbose_name = _("analyse demandée")
        verbose_name_plural = _("analyses demandées")
        ordering = ["id"]

    def __str__(self):
        return self.label


class LabSample(BaseModel):
    """Échantillon prélevé (``ECH-AAAA-00001``), identifié par son étiquette."""

    class Status(models.TextChoices):
        COLLECTED = "COLLECTED", _("Prélevé")
        REJECTED = "REJECTED", _("Rejeté")

    request = models.ForeignKey(
        LabRequest,
        verbose_name=_("demande"),
        on_delete=models.CASCADE,
        related_name="samples",
    )
    lines = models.ManyToManyField(
        LabRequestLine, verbose_name=_("analyses"), related_name="samples"
    )
    reference = models.CharField(_("référence"), max_length=32, editable=False)
    sample_type = models.CharField(
        _("type de prélèvement"), max_length=8, choices=LabTest.SampleType.choices
    )
    container_code = models.CharField(
        _("code du tube"),
        max_length=40,
        blank=True,
        help_text=_("Code pré-imprimé sur le tube ou le flacon, s'il existe."),
    )
    status = models.CharField(
        _("statut"), max_length=12, choices=Status.choices, default=Status.COLLECTED
    )
    collected_at = models.DateTimeField(_("prélevé le"), default=timezone.now)
    collected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("prélevé par"),
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    rejected_at = models.DateTimeField(_("rejeté le"), null=True, blank=True)
    rejected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("rejeté par"),
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    rejection_reason = models.CharField(_("motif du rejet"), max_length=255, blank=True)

    class Meta:
        verbose_name = _("échantillon")
        verbose_name_plural = _("échantillons")
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["clinic", "reference"],
                name="uniq_lab_sample_reference_per_clinic",
            ),
            models.UniqueConstraint(
                fields=["clinic", "container_code"],
                condition=~models.Q(container_code=""),
                name="uniq_lab_sample_container_per_clinic",
            ),
        ]

    def __str__(self):
        return f"{self.reference} — {self.get_sample_type_display()}"

    @property
    def is_rejected(self) -> bool:
        return self.status == self.Status.REJECTED


class LabResult(models.Model):
    """Résultat d'un paramètre d'analyse."""

    class Flag(models.TextChoices):
        NONE = "", _("—")
        LOW = "LOW", _("Bas")
        NORMAL = "NORMAL", _("Normal")
        HIGH = "HIGH", _("Haut")
        ABNORMAL = "ABNORMAL", _("Anormal")

    request = models.ForeignKey(
        LabRequest,
        verbose_name=_("demande"),
        on_delete=models.CASCADE,
        related_name="results",
    )
    line = models.ForeignKey(
        LabRequestLine,
        verbose_name=_("analyse"),
        on_delete=models.CASCADE,
        related_name="results",
    )
    sequence = models.PositiveSmallIntegerField(_("ordre"), default=10)
    name = models.CharField(_("paramètre"), max_length=120)
    unit = models.CharField(_("unité"), max_length=30, blank=True)
    value_type = models.CharField(
        _("type de résultat"), max_length=12, default="QUANTITATIVE"
    )
    normal_range = models.CharField(_("valeurs normales"), max_length=60, blank=True)
    value = models.CharField(_("résultat"), max_length=120, blank=True)
    flag = models.CharField(
        _("interprétation"), max_length=8, choices=Flag.choices, blank=True
    )

    class Meta:
        verbose_name = _("résultat d'analyse")
        verbose_name_plural = _("résultats d'analyse")
        ordering = ["line_id", "sequence", "id"]

    def __str__(self):
        return f"{self.name} : {self.value or '—'}"

    def save(self, *args, **kwargs):
        self.flag = flag_result(self.value, self.normal_range, self.value_type)
        super().save(*args, **kwargs)

    @property
    def is_abnormal(self) -> bool:
        return self.flag in {self.Flag.LOW, self.Flag.HIGH, self.Flag.ABNORMAL}

    @property
    def flag_css(self) -> str:
        return f"flag--{self.flag.lower()}" if self.flag else ""


_NUMBER = r"[-+]?\d+(?:[.,]\d+)?"
_RANGE_RE = re.compile(rf"^\s*({_NUMBER})\s*[-–à]\s*({_NUMBER})\s*$")
_BOUND_RE = re.compile(rf"^\s*([<>]=?|≤|≥)\s*({_NUMBER})\s*$")


def _to_decimal(raw: str) -> Decimal | None:
    try:
        return Decimal(str(raw).strip().replace(",", "."))
    except (InvalidOperation, ValueError):
        return None


def flag_result(value: str, normal_range: str, value_type: str = "QUANTITATIVE") -> str:
    """Interprète un résultat par rapport à ses valeurs normales.

    - intervalle ``a-b`` : bas sous ``a``, haut au-dessus de ``b`` (bornes incluses) ;
    - seuil ``<b`` / ``≤b`` : haut au-delà ; ``>a`` / ``≥a`` : bas en deçà ;
    - qualitatif : anormal si la valeur diffère de la valeur attendue.

    Renvoie ``""`` quand l'interprétation est impossible (valeur ou norme absente,
    norme non reconnue).
    """
    value = (value or "").strip()
    normal_range = (normal_range or "").strip()
    if not value or not normal_range:
        return ""

    if value_type == "QUALITATIVE":
        return "NORMAL" if value.casefold() == normal_range.casefold() else "ABNORMAL"

    number = _to_decimal(value)
    if number is None:
        return ""

    match = _RANGE_RE.match(normal_range)
    if match:
        low, high = (_to_decimal(part) for part in match.groups())
        if number < low:
            return "LOW"
        if number > high:
            return "HIGH"
        return "NORMAL"

    match = _BOUND_RE.match(normal_range)
    if match:
        operator, bound = match.group(1), _to_decimal(match.group(2))
        if operator in {"<", "<=", "≤"}:
            too_high = number >= bound if operator == "<" else number > bound
            return "HIGH" if too_high else "NORMAL"
        too_low = number <= bound if operator == ">" else number < bound
        return "LOW" if too_low else "NORMAL"
    return ""


# ---------------------------------------------------------------------------
# Imagerie
# ---------------------------------------------------------------------------


class ImagingRequest(ExamRequest):
    """Demande d'examens d'imagerie (``IMG-AAAA-00001``)."""

    ALLOWED_TRANSITIONS = {
        ExamStatus.REQUESTED: {ExamStatus.IN_PROGRESS, ExamStatus.CANCELLED},
        ExamStatus.IN_PROGRESS: {ExamStatus.DONE, ExamStatus.CANCELLED},
        ExamStatus.DONE: set(),
        ExamStatus.CANCELLED: set(),
    }

    class Meta(ExamRequest.Meta):
        verbose_name = _("demande d'imagerie")
        verbose_name_plural = _("demandes d'imagerie")
        indexes = [
            models.Index(fields=["clinic", "status"]),
            models.Index(fields=["patient", "-requested_at"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["clinic", "reference"],
                name="uniq_imaging_request_reference_per_clinic",
            )
        ]


class ImagingRequestLine(models.Model):
    """Examen d'imagerie demandé et son compte rendu."""

    request = models.ForeignKey(
        ImagingRequest,
        verbose_name=_("demande"),
        on_delete=models.CASCADE,
        related_name="lines",
    )
    exam = models.ForeignKey(
        "catalog.ImagingExam",
        verbose_name=_("examen"),
        on_delete=models.PROTECT,
        related_name="+",
    )
    label = models.CharField(_("examen"), max_length=160)
    price = models.DecimalField(
        _("tarif"), max_digits=10, decimal_places=2, default=Decimal("0")
    )
    findings = models.TextField(_("compte rendu"), blank=True)
    conclusion = models.TextField(_("conclusion"), blank=True)

    class Meta:
        verbose_name = _("examen demandé")
        verbose_name_plural = _("examens demandés")
        ordering = ["id"]

    def __str__(self):
        return self.label

    @property
    def is_reported(self) -> bool:
        return bool(self.findings.strip() or self.conclusion.strip())


def imaging_upload_path(instance, filename):
    """Chemin de stockage non devinable : le nom d'origine n'y figure pas."""
    extension = filename.rsplit(".", 1)[-1].lower()
    return f"imaging/{instance.line.request_id}/{uuid.uuid4().hex}.{extension}"


class ImagingAttachment(BaseModel):
    """Pièce jointe d'un examen : cliché, compte rendu signé…"""

    class Kind(models.TextChoices):
        IMAGE = "IMAGE", _("Cliché")
        REPORT = "REPORT", _("Compte rendu signé")
        OTHER = "OTHER", _("Autre")

    #: Formats affichés par le navigateur ; les autres sont téléchargés.
    PICTURE_EXTENSIONS = frozenset({"jpg", "jpeg", "png", "webp"})
    INLINE_EXTENSIONS = PICTURE_EXTENSIONS | {"pdf"}

    line = models.ForeignKey(
        ImagingRequestLine,
        verbose_name=_("examen"),
        on_delete=models.CASCADE,
        related_name="attachments",
    )
    kind = models.CharField(
        _("nature"), max_length=8, choices=Kind.choices, default=Kind.IMAGE
    )
    title = models.CharField(_("intitulé"), max_length=160)
    file = models.FileField(
        _("fichier"),
        upload_to=imaging_upload_path,
        validators=[validate_imaging_file],
    )

    class Meta:
        verbose_name = _("pièce d'imagerie")
        verbose_name_plural = _("pièces d'imagerie")
        ordering = ["line_id", "id"]

    def __str__(self):
        return self.title

    @property
    def extension(self) -> str:
        return self.file.name.rsplit(".", 1)[-1].lower() if self.file else ""

    @property
    def is_picture(self) -> bool:
        return self.extension in self.PICTURE_EXTENSIONS

    @property
    def opens_inline(self) -> bool:
        return self.extension in self.INLINE_EXTENSIONS
