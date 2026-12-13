"""Règles de gestion des examens complémentaires (laboratoire, imagerie).

Les vues passent toutes par ici :

- la création recopie libellés et tarifs du catalogue et, pour le laboratoire,
  prépare une ligne de résultat par paramètre avec la valeur normale propre au
  sexe du patient ;
- la saisie de résultats (ou de compte rendu) fait passer la demande « en cours » ;
- la validation exige que chaque résultat (ou compte rendu) soit renseigné ;
  une demande validée ou annulée n'est plus modifiable.
"""

from __future__ import annotations

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.common.numbers import next_sequence

from .models import (
    ExamStatus,
    ImagingRequest,
    ImagingRequestLine,
    LabRequest,
    LabRequestLine,
    LabResult,
)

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
    if status == ExamStatus.CANCELLED:
        request.cancellation_reason = (reason or "").strip()[:255]
        fields.append("cancellation_reason")
    request.save(update_fields=fields)
    return request


@transaction.atomic
def record_lab_results(request: LabRequest, values: dict, *, conclusion=None, user=None):
    """Enregistre les valeurs saisies ``{result_id: valeur}`` et le commentaire."""
    request = _lock(request)
    if not request.is_open:
        raise ValidationError(_("Cette demande n'est plus modifiable."))
    for result in request.results.all():
        if result.pk in values:
            result.value = (values[result.pk] or "").strip()[:120]
            result.save()
    fields = ["updated_at"]
    if conclusion is not None:
        request.conclusion = conclusion.strip()
        fields.append("conclusion")
    if request.status in {ExamStatus.REQUESTED, ExamStatus.SAMPLED}:
        if request.status == ExamStatus.REQUESTED:
            request.sampled_at = request.sampled_at or timezone.now()
            fields.append("sampled_at")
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
