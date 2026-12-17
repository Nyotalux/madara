"""Calendrier des consultations : mois, journée, notes et taux du dollar."""

from __future__ import annotations

from calendar import Calendar, monthrange
from collections import Counter
from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Count
from django.db.models.functions import TruncDate
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from apps.appointments.forms import parse_day
from apps.appointments.services import clinic_timezone, day_bounds, local_now
from apps.billing.forms import DailyRateForm
from apps.billing.services import (
    BILLING_WRITE_ROLES,
    reference_rate,
    set_reference_rate,
)
from apps.common.currencies import format_rate
from apps.common.decorators import require_clinic, require_roles

from .forms import DayNoteForm
from .models import Consultation, DayNote
from .views import READ_ROLES, _can_write, _visible_consultations

#: Années affichables ; au-delà, une date est une erreur de saisie.
FIRST_YEAR, LAST_YEAR = 1900, 2199


def _shift_month(day: date, months: int) -> date | None:
    """Même jour, ``months`` mois plus tard (le 31 devient le dernier du mois)."""
    index = day.year * 12 + day.month - 1 + months
    year, month = index // 12, index % 12 + 1
    if not FIRST_YEAR <= year <= LAST_YEAR:
        return None
    return date(year, month, min(day.day, monthrange(year, month)[1]))


def _calendar_url(day: date) -> str:
    return f"{reverse('web:consultation-calendar')}?date={day:%Y-%m-%d}#jour"


def _has_role(request, roles) -> bool:
    if request.user.is_platform_staff:
        return True
    membership = request.clinic_membership
    return membership is not None and membership.role in roles


def _can_delete_note(request, note) -> bool:
    return note.created_by_id == request.user.pk or _has_role(request, ("ADMIN",))


@login_required
@require_clinic
@require_roles(*READ_ROLES)
def consultation_calendar(request):
    """Un mois de consultations et le détail de la journée choisie."""
    clinic = request.clinic
    tz = clinic_timezone(clinic)
    today = local_now(tz).date()
    day = parse_day(request.GET.get("date"), today)
    if not FIRST_YEAR <= day.year <= LAST_YEAR:
        day = today

    weeks = Calendar().monthdatescalendar(day.year, day.month)
    first, last = weeks[0][0], weeks[-1][-1]
    start, _end = day_bounds(first, tz)
    _start, end = day_bounds(last, tz)
    consultations = _visible_consultations(request)
    counts = dict(
        consultations.filter(started_at__gte=start, started_at__lt=end)
        .exclude(status=Consultation.Status.CANCELLED)
        .order_by()
        .annotate(day=TruncDate("started_at", tzinfo=tz))
        .values("day")
        .annotate(count=Count("pk"))
        .values_list("day", "count")
    )
    notes = list(
        DayNote.objects.filter(clinic=clinic, date__range=(first, last)).select_related(
            "created_by"
        )
    )
    note_counts = Counter(note.date for note in notes)
    day_notes = [note for note in notes if note.date == day]
    for note in day_notes:
        note.can_delete = _can_delete_note(request, note)

    day_start, day_end = day_bounds(day, tz)
    rate = reference_rate(clinic, day)
    own_rate = rate is not None and rate.date == day
    return render(
        request,
        "consultations/consultation_calendar.html",
        {
            "day": day,
            "today": today,
            "weeks": [
                [
                    {
                        "date": cell,
                        "count": counts.get(cell, 0),
                        "notes": note_counts[cell],
                        "in_month": cell.month == day.month,
                    }
                    for cell in week
                ]
                for week in weeks
            ],
            "month_total": sum(
                count for cell, count in counts.items() if cell.month == day.month
            ),
            "prev_year": _shift_month(day, -12),
            "prev_month": _shift_month(day, -1),
            "next_month": _shift_month(day, 1),
            "next_year": _shift_month(day, 12),
            "consultations": consultations.filter(
                started_at__gte=day_start, started_at__lt=day_end
            )
            .select_related("patient", "practitioner__user")
            .order_by("started_at"),
            "notes": day_notes,
            "note_form": DayNoteForm(initial={"date": day}),
            "rate": rate,
            "own_rate": own_rate,
            "rate_form": DailyRateForm(
                initial={
                    "date": day,
                    "usd_rate": format_rate(rate.usd_rate) if own_rate else None,
                }
            ),
            "can_set_rate": _has_role(request, BILLING_WRITE_ROLES),
            "can_write": _can_write(request),
            "clinic_tz": tz,
        },
    )


def _back_to_day(request, form):
    """Retour à la journée ; un formulaire refusé y affiche son erreur."""
    for errors in form.errors.values():
        for error in errors:
            messages.error(request, error)
    day = form.cleaned_data.get("date") or local_now(clinic_timezone(request.clinic))
    return redirect(_calendar_url(day))


@login_required
@require_clinic
@require_roles(*READ_ROLES)
@require_POST
def day_note_add(request):
    """Ajoute une note à une journée, passée ou à venir."""
    form = DayNoteForm(request.POST)
    if form.is_valid():
        note = form.save(commit=False)
        note.clinic = request.clinic
        note.created_by = request.user
        note.save()
        messages.success(request, _("Note ajoutée."))
    return _back_to_day(request, form)


@login_required
@require_clinic
@require_roles(*READ_ROLES)
@require_POST
def day_note_delete(request, pk: int):
    """Retire une note : son auteur ou l'administration."""
    note = get_object_or_404(DayNote.objects.filter(clinic=request.clinic), pk=pk)
    if not _can_delete_note(request, note):
        raise PermissionDenied(_("Seul l'auteur d'une note peut la retirer."))
    note.delete()
    messages.success(request, _("Note retirée."))
    return redirect(_calendar_url(note.date))


@login_required
@require_clinic
@require_roles(*BILLING_WRITE_ROLES)
@require_POST
def day_rate_set(request):
    """Fixe le taux de référence du dollar pour une journée."""
    form = DailyRateForm(request.POST)
    if form.is_valid():
        set_reference_rate(
            request.clinic, form.cleaned_data["date"], form.cleaned_data["usd_rate"]
        )
        messages.success(request, _("Taux de référence enregistré."))
    return _back_to_day(request, form)
