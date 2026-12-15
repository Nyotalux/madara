"""Règles de gestion des examens complémentaires (laboratoire, imagerie).

Les vues passent toutes par ici :

- la création recopie libellés et tarifs du catalogue et, pour le laboratoire,
  prépare une ligne de résultat par paramètre avec la valeur normale propre au
  sexe du patient ;
- la saisie de résultats (ou de compte rendu) fait passer la demande « en cours » ;
- le prélèvement crée un échantillon par type ; rejeter un échantillon efface les
  résultats obtenus avec lui et impose un nouveau prélèvement ;
- la validation exige que chaque résultat (ou compte rendu) soit renseigné, puis
  prévient le prescripteur ; une demande validée ou annulée n'est plus modifiable
  (seules des pièces d'imagerie, comme le compte rendu signé, peuvent s'ajouter).
"""

from __future__ import annotations

import logging
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.common.numbers import next_sequence

from .models import (
    ExamStatus,
    ImagingAttachment,
    ImagingRequest,
    ImagingRequestLine,
    LabRequest,
    LabRequestLine,
    LabResult,
    LabSample,
)

logger = logging.getLogger(__name__)

#: Consultation des examens : équipe soignante et accueil.
EXAM_READ_ROLES = ("ADMIN", "RECEPTION", "DOCTOR", "NURSE")
#: Prescription / enregistrement d'une demande (l'accueil enregistre les
#: patients adressés avec une ordonnance externe).
EXAM_REQUEST_ROLES = ("ADMIN", "RECEPTION", "DOCTOR", "NURSE")
#: Prélèvement, saisie et validation des résultats.
EXAM_RESULT_ROLES = ("ADMIN", "DOCTOR", "NURSE")


def _user_or_none(user):
    return user if getattr(user, "is_authenticated", False) else None


def _check_context(*, clinic, patient, consultation, prescriber, external_prescriber):
    if patient.clinic_id != clinic.pk:
        raise ValidationError(_("Le patient n'appartient pas à cette clinique."))
    if consultation is not None:
        if consultation.clinic_id != clinic.pk:
            raise ValidationError(_("La consultation appartient à une autre clinique."))
        if consultation.patient_id != patient.pk:
            raise ValidationError(_("La consultation concerne un autre patient."))
        if consultation.status == "CANCELLED":
            raise ValidationError(
                _("Impossible de prescrire sur une consultation annulée.")
            )
    if prescriber is not None and prescriber.clinic_id != clinic.pk:
        raise ValidationError(_("Le prescripteur n'exerce pas dans cette clinique."))
    if (
        prescriber is None
        and not (external_prescriber or "").strip()
        and consultation is None
    ):
        raise ValidationError(
            {"prescriber": _("Indiquez un prescripteur de la clinique ou externe.")}
        )


def _check_catalog(items, clinic, message):
    items = list(items or [])
    if not items:
        raise ValidationError({"tests": message})
    for item in items:
        if item.clinic_id != clinic.pk or not item.is_active:
            raise ValidationError(
                _("« %(name)s » n'est pas disponible.") % {"name": item.name}
            )
    # Une même analyse demandée deux fois n'a pas de sens : on dédoublonne.
    return list({item.pk: item for item in items}.values())


# ---------------------------------------------------------------------------
# Laboratoire
# ---------------------------------------------------------------------------


@transaction.atomic
def create_lab_request(
    *,
    clinic,
    patient,
    tests,
    consultation=None,
    prescriber=None,
    external_prescriber: str = "",
    is_urgent: bool = False,
    clinical_info: str = "",
    notes: str = "",
    user=None,
) -> LabRequest:
    """Enregistre une demande d'analyses et prépare la grille de résultats."""
    if consultation is not None and prescriber is None:
        prescriber = consultation.practitioner
    _check_context(
        clinic=clinic,
        patient=patient,
        consultation=consultation,
        prescriber=prescriber,
        external_prescriber=external_prescriber,
    )
    tests = _check_catalog(tests, clinic, _("Choisissez au moins une analyse."))

    request = LabRequest(
        clinic=clinic,
        patient=patient,
        consultation=consultation,
        prescriber=prescriber,
        external_prescriber=(external_prescriber or "").strip(),
        is_urgent=is_urgent,
        clinical_info=clinical_info or "",
        notes=notes or "",
        created_by=_user_or_none(user),
    )
    request.reference = next_sequence(clinic, "lab_request", "LAB", digits=5)
    request.save()

    gender = patient.gender or ""
    for test in tests:
        line = LabRequestLine.objects.create(
            request=request, test=test, label=test.name, price=Decimal(str(test.price))
        )
        parameters = list(test.parameters.all())
        if not parameters:
            LabResult.objects.create(request=request, line=line, name=test.name)
            continue
        for parameter in parameters:
            LabResult.objects.create(
                request=request,
                line=line,
                sequence=parameter.sequence,
                name=parameter.name,
                unit=parameter.unit,
                value_type=parameter.value_type,
                normal_range=parameter.range_for(gender),
            )
    return request


@transaction.atomic
def transition_lab_request(
    request: LabRequest, status: str, *, reason: str = "", user=None
):
    """Prélèvement, mise en cours ou annulation (la validation a sa fonction)."""
    request = _lock(request)
    _transition(request, status, reason=reason)
    fields = ["status", "updated_at"]
    if status == ExamStatus.SAMPLED:
        request.sampled_at = timezone.now()
        fields.append("sampled_at")
        _create_samples(request, collected_by=_user_or_none(user))
    if status == ExamStatus.CANCELLED:
        request.cancellation_reason = (reason or "").strip()[:255]
        fields.append("cancellation_reason")
    request.save(update_fields=fields)
    return request


def _create_samples(request: LabRequest, *, collected_by) -> list[LabSample]:
    """Un échantillon par type, pour les analyses sans échantillon exploitable."""
    covered = set(
        request.samples.filter(status=LabSample.Status.COLLECTED).values_list(
            "lines", flat=True
        )
    )
    by_type: dict[str, list[LabRequestLine]] = {}
    for line in request.lines.select_related("test"):
        if line.pk not in covered:
            by_type.setdefault(line.test.sample_type, []).append(line)

    samples = []
    for sample_type, lines in by_type.items():
        sample = LabSample.objects.create(
            clinic=request.clinic,
            request=request,
            reference=next_sequence(request.clinic, "lab_sample", "ECH", digits=5),
            sample_type=sample_type,
            collected_by=collected_by,
        )
        sample.lines.set(lines)
        samples.append(sample)
    return samples


@transaction.atomic
def collect_missing_samples(request: LabRequest, *, user=None) -> list[LabSample]:
    """Nouveau prélèvement des analyses dont l'échantillon a été rejeté."""
    request = _lock(request)
    if request.status not in {ExamStatus.SAMPLED, ExamStatus.IN_PROGRESS}:
        raise ValidationError(_("Aucun nouveau prélèvement possible à cette étape."))
    samples = _create_samples(request, collected_by=_user_or_none(user))
    if not samples:
        raise ValidationError(_("Toutes les analyses ont déjà un échantillon."))
    return samples


def _lock_sample(sample: LabSample) -> tuple[LabRequest, LabSample]:
    """Verrouille la demande puis relit l'échantillon, encore modifiable."""
    request = _lock(sample.request)
    if not request.is_open:
        raise ValidationError(_("Cette demande n'est plus modifiable."))
    sample = request.samples.get(pk=sample.pk)
    if sample.is_rejected:
        raise ValidationError(_("Cet échantillon a déjà été rejeté."))
    return request, sample


@transaction.atomic
def set_sample_container(sample: LabSample, container_code: str) -> LabSample:
    """Associe le code pré-imprimé du tube à l'échantillon."""
    request, sample = _lock_sample(sample)
    code = (container_code or "").strip()[:40]
    if (
        code
        and LabSample.all_objects.filter(clinic=request.clinic, container_code=code)
        .exclude(pk=sample.pk)
        .exists()
    ):
        raise ValidationError(
            _("Le code « %(code)s » est déjà utilisé par un autre échantillon.")
            % {"code": code}
        )
    sample.container_code = code
    sample.save(update_fields=["container_code", "updated_at"])
    return sample


@transaction.atomic
def reject_sample(sample: LabSample, *, reason: str, user=None) -> LabSample:
    """Écarte un échantillon inexploitable (hémolysé, insuffisant, mal étiqueté…).

    Les résultats déjà saisis avec lui ne sont plus fiables : ils sont effacés.
    """
    reason = (reason or "").strip()[:255]
    if not reason:
        raise ValidationError(_("Indiquez le motif du rejet."))
    request, sample = _lock_sample(sample)
    sample.status = LabSample.Status.REJECTED
    sample.rejection_reason = reason
    sample.rejected_at = timezone.now()
    sample.rejected_by = _user_or_none(user)
    sample.save(
        update_fields=[
            "status",
            "rejection_reason",
            "rejected_at",
            "rejected_by",
            "updated_at",
        ]
    )
    for result in request.results.filter(line_id__in=request.line_ids_to_resample()):
        result.value = ""
        result.save()
    return sample


@transaction.atomic
def record_lab_results(request: LabRequest, values: dict, *, conclusion=None, user=None):
    """Enregistre les valeurs saisies ``{result_id: valeur}`` et le commentaire."""
    request = _lock(request)
    if not request.is_open:
        raise ValidationError(_("Cette demande n'est plus modifiable."))
    to_resample = request.line_ids_to_resample()
    for result in request.results.all():
        if result.pk in values:
            value = (values[result.pk] or "").strip()[:120]
            if value and result.line_id in to_resample:
                raise ValidationError(
                    _("« %(name)s » : échantillon rejeté, refaites le prélèvement.")
                    % {"name": result.name}
                )
            result.value = value
            result.save()
    fields = ["updated_at"]
    if conclusion is not None:
        request.conclusion = conclusion.strip()
        fields.append("conclusion")
    if request.status in {ExamStatus.REQUESTED, ExamStatus.SAMPLED}:
        if request.status == ExamStatus.REQUESTED:
            request.sampled_at = request.sampled_at or timezone.now()
            fields.append("sampled_at")
            # Prélèvement jamais signalé : on ne devine pas qui l'a réalisé.
            _create_samples(request, collected_by=None)
        request.status = ExamStatus.IN_PROGRESS
        fields.append("status")
    request.save(update_fields=fields)
    return request


@transaction.atomic
def validate_lab_request(request: LabRequest, *, user=None) -> LabRequest:
    """Valide les résultats : tous les paramètres doivent être renseignés."""
    request = _lock(request)
    if request.status == ExamStatus.DONE:
        return request
    if request.status != ExamStatus.IN_PROGRESS:
        raise ValidationError(_("Saisissez les résultats avant de valider."))
    if request.line_ids_to_resample():
        raise ValidationError(
            _("Un échantillon a été rejeté : refaites le prélèvement avant de valider.")
        )
    missing = [
        result.name for result in request.results.all() if not result.value.strip()
    ]
    if missing:
        raise ValidationError(
            _("Résultats manquants : %(names)s.") % {"names": ", ".join(missing[:5])}
        )
    _finish(request, user)
    return request


# ---------------------------------------------------------------------------
# Imagerie
# ---------------------------------------------------------------------------


@transaction.atomic
def create_imaging_request(
    *,
    clinic,
    patient,
    exams,
    consultation=None,
    prescriber=None,
    external_prescriber: str = "",
    is_urgent: bool = False,
    clinical_info: str = "",
    notes: str = "",
    user=None,
) -> ImagingRequest:
    """Enregistre une demande d'imagerie (un compte rendu par examen)."""
    if consultation is not None and prescriber is None:
        prescriber = consultation.practitioner
    _check_context(
        clinic=clinic,
        patient=patient,
        consultation=consultation,
        prescriber=prescriber,
        external_prescriber=external_prescriber,
    )
    exams = _check_catalog(exams, clinic, _("Choisissez au moins un examen."))

    request = ImagingRequest(
        clinic=clinic,
        patient=patient,
        consultation=consultation,
        prescriber=prescriber,
        external_prescriber=(external_prescriber or "").strip(),
        is_urgent=is_urgent,
        clinical_info=clinical_info or "",
        notes=notes or "",
        created_by=_user_or_none(user),
    )
    request.reference = next_sequence(clinic, "imaging_request", "IMG", digits=5)
    request.save()
    ImagingRequestLine.objects.bulk_create(
        [
            ImagingRequestLine(
                request=request,
                exam=exam,
                label=exam.name,
                price=Decimal(str(exam.price)),
            )
            for exam in exams
        ]
    )
    return request


@transaction.atomic
def transition_imaging_request(
    request: ImagingRequest, status: str, *, reason: str = "", user=None
):
    request = _lock(request)
    _transition(request, status, reason=reason)
    fields = ["status", "updated_at"]
    if status == ExamStatus.CANCELLED:
        request.cancellation_reason = (reason or "").strip()[:255]
        fields.append("cancellation_reason")
    request.save(update_fields=fields)
    return request


@transaction.atomic
def record_imaging_reports(request: ImagingRequest, reports: dict, *, user=None):
    """Enregistre les comptes rendus ``{line_id: (compte rendu, conclusion)}``."""
    request = _lock(request)
    if not request.is_open:
        raise ValidationError(_("Cette demande n'est plus modifiable."))
    for line in request.lines.all():
        if line.pk in reports:
            findings, conclusion = reports[line.pk]
            line.findings = (findings or "").strip()
            line.conclusion = (conclusion or "").strip()
            line.save(update_fields=["findings", "conclusion"])
    fields = ["updated_at"]
    if request.status == ExamStatus.REQUESTED:
        request.status = ExamStatus.IN_PROGRESS
        fields.append("status")
    request.save(update_fields=fields)
    return request


@transaction.atomic
def validate_imaging_request(request: ImagingRequest, *, user=None) -> ImagingRequest:
    request = _lock(request)
    if request.status == ExamStatus.DONE:
        return request
    if request.status != ExamStatus.IN_PROGRESS:
        raise ValidationError(_("Rédigez le compte rendu avant de valider."))
    missing = [line.label for line in request.lines.all() if not line.conclusion.strip()]
    if missing:
        raise ValidationError(
            _("Conclusion manquante : %(names)s.") % {"names": ", ".join(missing[:5])}
        )
    _finish(request, user)
    return request


@transaction.atomic
def add_imaging_attachments(
    line: ImagingRequestLine, *, files, kind: str, title: str = "", user=None
) -> list[ImagingAttachment]:
    """Joint un ou plusieurs fichiers à un examen.

    Reste possible après validation : le compte rendu est souvent signé et
    numérisé ensuite.
    """
    files = list(files or [])
    if not files:
        raise ValidationError(_("Choisissez au moins un fichier."))
    request = _lock(line.request)
    if request.status == ExamStatus.CANCELLED:
        raise ValidationError(_("Cette demande est annulée."))

    title = (title or "").strip()
    attachments = []
    for number, file in enumerate(files, start=1):
        label = title or file.name
        if title and len(files) > 1:
            label = f"{title[:150]} ({number})"
        attachment = ImagingAttachment(
            clinic=request.clinic,
            line=line,
            kind=kind,
            title=label[:160],
            file=file,
            created_by=_user_or_none(user),
        )
        attachment.full_clean()
        attachments.append(attachment)
    # Tous les fichiers sont contrôlés avant d'écrire le premier sur le disque.
    for attachment in attachments:
        attachment.save()

    if request.status == ExamStatus.REQUESTED:
        request.status = ExamStatus.IN_PROGRESS
        request.save(update_fields=["status", "updated_at"])
    return attachments


@transaction.atomic
def remove_imaging_attachment(attachment: ImagingAttachment) -> ImagingAttachment:
    """Retire une pièce (archivage) tant que la demande n'est pas validée."""
    request = _lock(attachment.line.request)
    if not request.is_open:
        raise ValidationError(_("Cette demande n'est plus modifiable."))
    return attachment.archive(str(_("Retirée de la demande d'imagerie.")))


# ---------------------------------------------------------------------------
# Aides
# ---------------------------------------------------------------------------


def _lock(request):
    """Relit la demande sous verrou : l'état affiché a pu changer entre-temps."""
    return (
        type(request)
        .all_objects.select_for_update(of=("self",))
        .select_related("invoice")
        .get(pk=request.pk)
    )


def _transition(request, status, *, reason=""):
    if status == ExamStatus.DONE:
        raise ValidationError(_("La validation passe par la saisie des résultats."))
    if status not in request.ALLOWED_TRANSITIONS.get(request.status, set()):
        labels = dict(ExamStatus.choices)
        raise ValidationError(
            _("Transition impossible : %(current)s → %(target)s.")
            % {
                "current": labels.get(request.status, request.status),
                "target": labels.get(status, status),
            }
        )
    if status == ExamStatus.CANCELLED and request.is_invoiced:
        raise ValidationError(_("Annulez d'abord la facture associée."))
    request.status = status


def _finish(request, user):
    request.status = ExamStatus.DONE
    request.completed_at = timezone.now()
    request.validated_by = _user_or_none(user)
    request.save(update_fields=["status", "completed_at", "validated_by", "updated_at"])
    _notify_prescriber(request, user)


def _notify_prescriber(request, user) -> None:
    """Prévient le prescripteur de la clinique (back-office et Web Push).

    Rien à envoyer à un prescripteur externe ni à celui qui valide lui-même.
    Un échec est journalisé : il ne doit jamais empêcher la validation.
    """
    from apps.notifications.models import Notification
    from apps.notifications.services import queue_notification

    prescriber = request.prescriber
    if prescriber is None or not prescriber.is_active or not prescriber.user.is_active:
        return
    if prescriber.user == user:
        return

    is_lab = isinstance(request, LabRequest)
    title = (
        _("Résultats disponibles : %(patient)s")
        if is_lab
        else _("Compte rendu disponible : %(patient)s")
    )
    title = title % {"patient": request.patient.display_name}
    if request.is_urgent:
        title = _("URGENT — %(title)s") % {"title": title}
    exams = ", ".join(line.label for line in request.lines.all())
    body = f"{request.reference} : {exams}."
    if is_lab and (count := request.abnormal_count):
        body += " " + str(_("Valeurs anormales : %(count)s.") % {"count": count})

    url_name = "web:lab-request-detail" if is_lab else "web:imaging-request-detail"
    try:
        with transaction.atomic():
            queue_notification(
                clinic=request.clinic,
                recipient=prescriber.user,
                channel=Notification.Channel.IN_APP,
                category=Notification.Category.EXAM_RESULT,
                title=str(title),
                body=body,
                link=reverse(url_name, args=[request.pk]),
            )
    except Exception:
        logger.exception("Notification de résultat impossible : %s", request.reference)
