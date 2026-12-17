"""Écran des horaires et absences d'un soignant."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from apps.appointments.services import clinic_timezone
from apps.common.decorators import require_clinic

from . import schedule
from .models import BlockedSlot, Membership, OpeningHour
from .schedule_forms import AbsenceForm, ConsultationDurationForm, DayHoursForm
from .services import PRACTITIONER_ROLES

WEEKDAYS = OpeningHour._meta.get_field("weekday").choices


def _editable_membership(request, pk: int) -> Membership:
    membership = get_object_or_404(
        Membership.all_objects.select_related("user", "practitioner_profile"),
        pk=pk,
        clinic=request.clinic,
        role__in=PRACTITIONER_ROLES,
    )
    if not schedule.can_edit_schedule(
        user=request.user,
        own_membership=request.clinic_membership,
        membership=membership,
    ):
        raise PermissionDenied(_("Vous ne pouvez modifier que vos propres horaires."))
    return membership


def _render(request, membership, *, data=None, absence_form=None):
    """Page des horaires ; ``data`` : semaine refusée, à réafficher."""
    hours = {hour.weekday: hour for hour in membership.opening_hours.all()}
    profile = getattr(membership, "practitioner_profile", None)
    day_forms, duration_form = data or (None, None)
    if day_forms is None:
        day_forms = [
            DayHoursForm(
                prefix=f"day{weekday}",
                initial={
                    "works": weekday in hours and not hours[weekday].is_closed,
                    "start_time": getattr(
                        hours.get(weekday), "start_time", schedule.DEFAULT_START
                    ),
                    "end_time": getattr(
                        hours.get(weekday), "end_time", schedule.DEFAULT_END
                    ),
                },
            )
            for weekday, _label in WEEKDAYS
        ]
        duration_form = ConsultationDurationForm(
            initial={
                "duration": getattr(profile, "consultation_duration_minutes", None)
                or request.clinic.appointment_slot_minutes
            }
        )
    zone = clinic_timezone(request.clinic)
    return render(
        request,
        "accounts/staff_schedule.html",
        {
            "membership": membership,
            "days": [
                (label, form)
                for (_day, label), form in zip(WEEKDAYS, day_forms, strict=True)
            ],
            "has_hours": any(not hour.is_closed for hour in hours.values()),
            "duration_form": duration_form,
            "absence_form": absence_form or AbsenceForm(),
            "absences": schedule.upcoming_absences(membership, zone),
            "displaced": schedule.displaced_appointments(membership, zone),
            "clinic_tz": zone,
        },
    )


@login_required
@require_clinic
def staff_schedule(request, pk: int):
    """Semaine type d'un soignant, et ses absences à venir."""
    membership = _editable_membership(request, pk)
    if request.method != "POST":
        return _render(request, membership)
    day_forms = [
        DayHoursForm(request.POST, prefix=f"day{weekday}") for weekday, _label in WEEKDAYS
    ]
    duration_form = ConsultationDurationForm(request.POST)
    if all(form.is_valid() for form in [*day_forms, duration_form]):
        schedule.save_week(
            membership,
            [form.cleaned_data for form in day_forms],
            duration=duration_form.cleaned_data["duration"],
        )
        messages.success(request, _("Horaires enregistrés."))
        return redirect("web:staff-schedule", pk=membership.pk)
    return _render(request, membership, data=(day_forms, duration_form))


@login_required
@require_clinic
@require_POST
def absence_add(request, pk: int):
    membership = _editable_membership(request, pk)
    form = AbsenceForm(request.POST)
    if not form.is_valid():
        return _render(request, membership, absence_form=form)
    start, end = schedule.absence_bounds(
        form.cleaned_data, clinic_timezone(request.clinic)
    )
    BlockedSlot.objects.create(
        membership=membership,
        start_at=start,
        end_at=end,
        reason=form.cleaned_data["reason"],
    )
    messages.success(request, _("Absence enregistrée."))
    return redirect("web:staff-schedule", pk=membership.pk)


@login_required
@require_clinic
@require_POST
def absence_delete(request, pk: int, slot_pk: int):
    membership = _editable_membership(request, pk)
    get_object_or_404(membership.blocked_slots, pk=slot_pk).delete()
    messages.success(request, _("Absence retirée."))
    return redirect("web:staff-schedule", pk=membership.pk)
