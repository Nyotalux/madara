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
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from apps.common.barcodes import code128_svg
from apps.common.decorators import require_clinic, require_roles
from apps.common.pagination import paginate
from apps.consultations.models import Consultation
from apps.patients.models import Patient

from . import services
from .forms import (
    ExamCancelForm,
    ExamFilterForm,
    ImagingAttachmentForm,
    ImagingRequestForm,
    LabRequestForm,
    SampleRejectForm,
)
from .models import (
    ExamStatus,
    ImagingAttachment,
    ImagingRequest,
    LabRequest,
    LabSample,
)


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
            match = (
                Q(reference__icontains=needle)
                | Q(patient__first_name__icontains=needle)
                | Q(patient__last_name__icontains=needle)
                | Q(patient__reference__icontains=needle)
            )
            if spec.model is LabRequest:
                # Lecture du code-barres d'une étiquette ou d'un tube.
                match |= Q(
                    pk__in=LabSample.objects.filter(clinic=request.clinic)
                    .filter(
                        Q(reference__icontains=needle)
                        | Q(container_code__icontains=needle)
                    )
                    .values("request")
                )
            queryset = queryset.filter(match)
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
    can_handle = _has_role(request, services.EXAM_RESULT_ROLES)
    if spec.model is LabRequest:
        lines = lines.prefetch_related("results")
        to_resample = exam_request.line_ids_to_resample()
        extra = {
            "samples": exam_request.samples.select_related(
                "collected_by", "rejected_by"
            ).prefetch_related("lines"),
            "to_resample": to_resample,
            "can_resample": can_enter and bool(to_resample),
            "reject_form": SampleRejectForm(),
        }
    else:
        lines = lines.select_related("exam")
        extra = {
            "attachments": _attachments(request)
            .filter(line__request=exam_request)
            .select_related("created_by"),
            "attachment_form": (
                ImagingAttachmentForm(exam_request=exam_request)
                if can_handle and exam_request.status != ExamStatus.CANCELLED
                else None
            ),
        }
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
            **extra,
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
# Échantillons de laboratoire
# ---------------------------------------------------------------------------


@login_required
@require_clinic
@require_roles(*services.EXAM_RESULT_ROLES)
@require_POST
def samples_collect(request, pk):
    """Nouveau prélèvement après le rejet d'un échantillon."""
    exam_request = _get(request, SPECS["laboratoire"], pk)
    try:
        samples = services.collect_missing_samples(exam_request, user=request.user)
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
    else:
        messages.success(
            request,
            _("Prélèvement enregistré : %(references)s.")
            % {"references": ", ".join(sample.reference for sample in samples)},
        )
    return redirect("web:lab-request-detail", pk=exam_request.pk)


@login_required
@require_clinic
@require_roles(*services.EXAM_RESULT_ROLES)
def samples_labels(request, pk):
    """Étiquettes à coller sur les tubes (code-barres de l'échantillon)."""
    exam_request = _get(request, SPECS["laboratoire"], pk)
    samples = exam_request.samples.filter(
        status=LabSample.Status.COLLECTED
    ).prefetch_related("lines")
    return render(
        request,
        "diagnostics/sample_labels.html",
        {
            "exam_request": exam_request,
            "labels": [(sample, code128_svg(sample.reference)) for sample in samples],
        },
    )


@login_required
@require_clinic
@require_roles(*services.EXAM_RESULT_ROLES)
@require_POST
def sample_container(request, pk):
    sample = _get_sample(request, pk)
    try:
        services.set_sample_container(sample, request.POST.get("container_code", ""))
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
    else:
        messages.success(request, _("Code du tube enregistré."))
    return redirect("web:lab-request-detail", pk=sample.request_id)


@login_required
@require_clinic
@require_roles(*services.EXAM_RESULT_ROLES)
@require_POST
def sample_reject(request, pk):
    sample = _get_sample(request, pk)
    try:
        services.reject_sample(
            sample, reason=request.POST.get("reason", ""), user=request.user
        )
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
    else:
        messages.warning(
            request,
            _("Échantillon %(reference)s rejeté : refaites le prélèvement.")
            % {"reference": sample.reference},
        )
    return redirect("web:lab-request-detail", pk=sample.request_id)


# ---------------------------------------------------------------------------
# Pièces jointes d'imagerie
# ---------------------------------------------------------------------------


@login_required
@require_clinic
@require_roles(*services.EXAM_RESULT_ROLES)
@require_POST
def attachment_add(request, pk):
    exam_request = _get(request, SPECS["imagerie"], pk)
    form = ImagingAttachmentForm(request.POST, request.FILES, exam_request=exam_request)
    if form.is_valid():
        data = form.cleaned_data
        try:
            added = services.add_imaging_attachments(
                data["line"],
                files=data["files"],
                kind=data["kind"],
                title=data["title"],
                user=request.user,
            )
        except ValidationError as exc:
            messages.error(request, exc.messages[0])
        else:
            messages.success(
                request, _("Pièces ajoutées : %(count)s.") % {"count": len(added)}
            )
    else:
        messages.error(request, next(iter(form.errors.values()))[0])
    return redirect("web:imaging-request-detail", pk=exam_request.pk)


@login_required
@require_clinic
@require_roles(*services.EXAM_READ_ROLES)
def attachment_open(request, pk):
    """Sert le fichier après contrôle de la clinique et du rôle.

    Les clichés ne passent jamais par une URL publique de ``MEDIA_URL``.
    """
    attachment = get_object_or_404(_attachments(request), pk=pk)
    try:
        handle = attachment.file.open("rb")
    except FileNotFoundError as exc:
        raise Http404 from exc
    reference = attachment.line.request.reference
    response = FileResponse(
        handle,
        as_attachment=not attachment.opens_inline,
        filename=f"{reference}-{attachment.pk}.{attachment.extension}",
    )
    response["Cache-Control"] = "private, no-store"
    return response


@login_required
@require_clinic
@require_roles(*services.EXAM_RESULT_ROLES)
@require_POST
def attachment_remove(request, pk):
    attachment = get_object_or_404(_attachments(request), pk=pk)
    try:
        services.remove_imaging_attachment(attachment)
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
    else:
        messages.warning(request, _("Pièce retirée."))
    return redirect("web:imaging-request-detail", pk=attachment.line.request_id)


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


def _get_sample(request, pk):
    return get_object_or_404(
        LabSample.objects.filter(clinic=request.clinic).select_related("request"), pk=pk
    )


def _attachments(request):
    return ImagingAttachment.objects.filter(clinic=request.clinic).select_related(
        "line__request"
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
