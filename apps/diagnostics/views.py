"""Vues web du laboratoire et de l'imagerie.

Les deux circuits partagent la même mécanique (liste, demande, fiche, saisie,
validation, impression) ; ``SPECS`` décrit ce qui les distingue. Les règles
métier vivent dans ``apps.diagnostics.services``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.common.decorators import require_clinic, require_roles
from apps.common.pagination import paginate
from apps.consultations.models import Consultation
from apps.patients.models import Patient

from . import services
from .forms import ExamCancelForm, ExamFilterForm, ImagingRequestForm, LabRequestForm
from .models import ExamStatus, ImagingRequest, LabRequest


@dataclass(frozen=True)
class Spec:
    kind: str
    model: type
    form: type
    items_field: str
    create: Callable
    transition: Callable
    validate: Callable
    title: str
    new_label: str
    url: str  # préfixe des noms de route : lab-request / imaging-request


SPECS = {
    "laboratoire": Spec(
        kind="laboratoire",
        model=LabRequest,
        form=LabRequestForm,
        items_field="tests",
        create=services.create_lab_request,
        transition=services.transition_lab_request,
        validate=services.validate_lab_request,
        title=_("Laboratoire"),
        new_label=_("Demande d'analyses"),
        url="lab-request",
    ),
    "imagerie": Spec(
        kind="imagerie",
        model=ImagingRequest,
        form=ImagingRequestForm,
        items_field="exams",
        create=services.create_imaging_request,
        transition=services.transition_imaging_request,
        validate=services.validate_imaging_request,
        title=_("Imagerie"),
        new_label=_("Demande d'imagerie"),
        url="imaging-request",
    ),
}


# ---------------------------------------------------------------------------
# Liste
# ---------------------------------------------------------------------------


@login_required
@require_clinic
@require_roles(*services.EXAM_READ_ROLES)
def request_list(request, kind):
    spec = _spec(kind)
    queryset = spec.model.objects.filter(clinic=request.clinic).select_related(
        "patient", "prescriber__user"
    )
    form = ExamFilterForm(request.GET or None)
    if form.is_valid():
        data = form.cleaned_data
        status = data.get("status")
        if status == "OPEN":
            queryset = queryset.exclude(
                status__in=[ExamStatus.DONE, ExamStatus.CANCELLED]
            )
        elif status:
            queryset = queryset.filter(status=status)
        if data.get("urgent"):
            queryset = queryset.filter(is_urgent=True)
        needle = (data.get("q") or "").strip()
        if needle:
            queryset = queryset.filter(
                Q(reference__icontains=needle)
                | Q(patient__first_name__icontains=needle)
                | Q(patient__last_name__icontains=needle)
                | Q(patient__reference__icontains=needle)
            )
    queryset = queryset.prefetch_related("lines").order_by("-is_urgent", "-requested_at")

    base = spec.model.objects.filter(clinic=request.clinic)
    open_statuses = [ExamStatus.REQUESTED, ExamStatus.SAMPLED, ExamStatus.IN_PROGRESS]
    stats = {
        "requested": base.filter(status=ExamStatus.REQUESTED).count(),
        "in_progress": base.filter(
            status__in=[ExamStatus.SAMPLED, ExamStatus.IN_PROGRESS]
        ).count(),
        "urgent": base.filter(is_urgent=True, status__in=open_statuses).count(),
        "done_today": base.filter(
            status=ExamStatus.DONE, completed_at__date=timezone.localdate()
        ).count(),
    }
    page = paginate(request, queryset)
    return render(
        request,
        "diagnostics/request_list.html",
        {
            "spec": spec,
            "kind": kind,
            "form": form,
            "exam_requests": page["page_obj"].object_list,
            "result_count": queryset.count(),
            "stats": stats,
            "can_request": _has_role(request, services.EXAM_REQUEST_ROLES),
            **page,
        },
    )


# ---------------------------------------------------------------------------
# Demande
# ---------------------------------------------------------------------------


@login_required
@require_clinic
@require_roles(*services.EXAM_REQUEST_ROLES)
def request_create(request, kind):
    """Nouvelle demande, libre ou depuis une consultation (``?consultation=``)."""
    spec = _spec(kind)
    clinic = request.clinic
    consultation = None
    consultation_id = request.GET.get("consultation")
    if consultation_id:
        consultation = get_object_or_404(
            Consultation.objects.filter(clinic=clinic).select_related("patient"),
            pk=consultation_id,
        )
        membership = getattr(request, "clinic_membership", None)
        if (
            membership is not None
            and membership.role in {"DOCTOR", "NURSE"}
            and consultation.practitioner_id != membership.pk
            and not request.user.is_platform_staff
        ):
            raise PermissionDenied(
                _("Vous ne pouvez prescrire que sur vos consultations.")
            )

    initial = {}
    patient_id = request.GET.get("patient")
    if consultation is None and patient_id:
        patient = Patient.objects.filter(clinic=clinic, pk=patient_id).first()
        if patient is not None:
            initial["patient"] = patient.pk
    membership = getattr(request, "clinic_membership", None)
    lock = membership if membership and membership.role in {"DOCTOR", "NURSE"} else None

    form = spec.form(
        request.POST or None,
        clinic=clinic,
        consultation=consultation,
        lock_prescriber=lock,
        initial=initial,
    )
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            exam_request = spec.create(
                clinic=clinic,
                patient=consultation.patient if consultation else data["patient"],
                consultation=consultation,
                prescriber=None if consultation else data.get("prescriber"),
                external_prescriber=data.get("external_prescriber", ""),
                is_urgent=data.get("is_urgent", False),
                clinical_info=data.get("clinical_info", ""),
                notes=data.get("notes", ""),
                user=request.user,
                **{spec.items_field: data[spec.items_field]},
            )
        except ValidationError as exc:
            form.add_error(None, exc.messages[0] if exc.messages else str(exc))
        else:
            messages.success(
                request,
                _("Demande %(reference)s enregistrée.")
                % {"reference": exam_request.reference},
            )
            if consultation is not None:
                return redirect(
                    reverse("web:consultation-detail", args=[consultation.pk])
                )
            return redirect(reverse(f"web:{spec.url}-detail", args=[exam_request.pk]))

    cancel_url = (
        reverse("web:consultation-detail", args=[consultation.pk])
        if consultation
        else reverse(f"web:{spec.url}-list")
    )
    return render(
        request,
        "diagnostics/request_form.html",
        {
            "spec": spec,
            "kind": kind,
            "form": form,
            "items": form[spec.items_field],
            "consultation": consultation,
            "cancel_url": cancel_url,
        },
    )


# ---------------------------------------------------------------------------
# Fiche, saisie, validation
# ---------------------------------------------------------------------------


@login_required
@require_clinic
@require_roles(*services.EXAM_READ_ROLES)
def request_detail(request, kind, pk):
    spec = _spec(kind)
    exam_request = _get(request, spec, pk)
    can_enter = exam_request.is_open and _has_role(request, services.EXAM_RESULT_ROLES)

    if request.method == "POST":
        if not can_enter:
            raise PermissionDenied(_("Saisie impossible pour cette demande."))
        try:
            _save_entries(request, spec, exam_request)
            if request.POST.get("action") == "validate":
                spec.validate(exam_request, user=request.user)
                messages.success(request, _("Résultats validés."))
            else:
                messages.success(request, _("Saisie enregistrée."))
        except ValidationError as exc:
            messages.error(request, exc.messages[0] if exc.messages else str(exc))
        return redirect(reverse(f"web:{spec.url}-detail", args=[exam_request.pk]))

    lines = exam_request.lines.all()
    if spec.model is LabRequest:
        lines = lines.prefetch_related("results")
    else:
        lines = lines.select_related("exam")
    return render(
        request,
        f"diagnostics/{'lab' if spec.model is LabRequest else 'imaging'}_detail.html",
        {
            "spec": spec,
            "kind": kind,
            "exam_request": exam_request,
            "lines": lines,
            "can_enter": can_enter,
            "can_sample": (
                spec.model is LabRequest
                and exam_request.status == ExamStatus.REQUESTED
                and _has_role(request, services.EXAM_RESULT_ROLES)
            ),
            "can_cancel": (
                exam_request.is_open
                and not exam_request.is_invoiced
                and _has_role(request, services.EXAM_REQUEST_ROLES)
            ),
            "can_invoice": exam_request.is_billable
            and _has_role(request, ("ADMIN", "RECEPTION", "ACCOUNTANT")),
            "cancel_form": ExamCancelForm(),
        },
    )


@login_required
@require_clinic
@require_roles(*services.EXAM_REQUEST_ROLES)
def request_status(request, kind, pk, status):
    """Prélèvement (laboratoire) ou annulation, en POST."""
    spec = _spec(kind)
    exam_request = _get(request, spec, pk)
    if request.method != "POST":
        return redirect(reverse(f"web:{spec.url}-detail", args=[exam_request.pk]))
    if status not in {ExamStatus.SAMPLED, ExamStatus.CANCELLED}:
        raise Http404
    if status == ExamStatus.SAMPLED and not _has_role(
        request, services.EXAM_RESULT_ROLES
    ):
        raise PermissionDenied(_("Accès refusé pour votre rôle."))
    reason = ""
    if status == ExamStatus.CANCELLED:
        form = ExamCancelForm(request.POST)
        if not form.is_valid():
            messages.error(request, _("Indiquez le motif de l'annulation."))
            return redirect(reverse(f"web:{spec.url}-detail", args=[exam_request.pk]))
        reason = form.cleaned_data["reason"]
    try:
        exam_request = spec.transition(
            exam_request, status, reason=reason, user=request.user
        )
    except ValidationError as exc:
        messages.error(request, exc.messages[0] if exc.messages else str(exc))
    else:
        messages.success(
            request,
            _("Demande %(reference)s : %(status)s.")
            % {
                "reference": exam_request.reference,
                "status": exam_request.get_status_display().lower(),
            },
        )
    return redirect(reverse(f"web:{spec.url}-detail", args=[exam_request.pk]))


@login_required
@require_clinic
@require_roles(*services.EXAM_READ_ROLES)
def request_print(request, kind, pk):
    """Compte rendu imprimable (résultats d'analyses ou d'imagerie)."""
    spec = _spec(kind)
    exam_request = _get(request, spec, pk)
    lines = exam_request.lines.all()
    if spec.model is LabRequest:
        lines = lines.prefetch_related("results")
    return render(
        request,
        "diagnostics/request_print.html",
        {
            "spec": spec,
            "exam_request": exam_request,
            "lines": lines,
            "is_lab": spec.model is LabRequest,
            "clinic": request.clinic,
        },
    )


# ---------------------------------------------------------------------------
# Aides
# ---------------------------------------------------------------------------


def _spec(kind) -> Spec:
    spec = SPECS.get(kind)
    if spec is None:
        raise Http404
    return spec


def _get(request, spec, pk):
    return get_object_or_404(
        spec.model.objects.filter(clinic=request.clinic).select_related(
            "patient",
            "prescriber__user",
            "consultation",
            "validated_by",
            "invoice",
        ),
        pk=pk,
    )


def _save_entries(request, spec, exam_request):
    if spec.model is LabRequest:
        values = {}
        for result in exam_request.results.all():
            key = f"result-{result.pk}"
            if key in request.POST:
                values[result.pk] = request.POST[key]
        services.record_lab_results(
            exam_request,
            values,
            conclusion=request.POST.get("conclusion"),
            user=request.user,
        )
    else:
        reports = {}
        for line in exam_request.lines.all():
            if f"findings-{line.pk}" in request.POST:
                reports[line.pk] = (
                    request.POST.get(f"findings-{line.pk}", ""),
                    request.POST.get(f"conclusion-{line.pk}", ""),
                )
        services.record_imaging_reports(exam_request, reports, user=request.user)


def _has_role(request, roles) -> bool:
    if request.user.is_platform_staff:
        return True
    membership = getattr(request, "clinic_membership", None)
    return bool(membership and membership.role in roles)
