"""Horaires et absences des soignants : droits, saisie, rendez-vous touchés."""

from __future__ import annotations

from datetime import datetime, time, timedelta

from django.db import transaction
from django.utils import timezone

from .models import BlockedSlot, Membership, OpeningHour, PractitionerProfile
from .services import PRACTITIONER_ROLES

DEFAULT_START, DEFAULT_END = time(9), time(17)


def can_edit_schedule(*, user, own_membership, membership) -> bool:
    """Chacun gère ses horaires ; l'administration, ceux de toute la clinique."""
    if user.is_platform_staff:
        return True
    if own_membership is None or own_membership.clinic_id != membership.clinic_id:
        return False
    return own_membership.role == Membership.Role.ADMIN or (
        own_membership.pk == membership.pk and membership.role in PRACTITIONER_ROLES
    )


@transaction.atomic
def save_week(membership, days: list[dict], *, duration: int) -> None:
    """Enregistre les sept jours ; un jour non travaillé garde ses heures."""
    current = {hour.weekday: hour for hour in membership.opening_hours.all()}
    for weekday, day in enumerate(days):
        hour = current.get(weekday)
        if hour is None:
            if not day["works"]:
                continue
            hour = OpeningHour(membership=membership, weekday=weekday)
        hour.is_closed = not day["works"]
        hour.start_time = day.get("start_time") or hour.start_time or DEFAULT_START
        hour.end_time = day.get("end_time") or hour.end_time or DEFAULT_END
        hour.save()
    PractitionerProfile.objects.update_or_create(
        membership=membership,
        defaults={"consultation_duration_minutes": duration},
        create_defaults={
            "consultation_duration_minutes": duration,
            "profession": membership.role,
        },
    )


def absence_bounds(data: dict, zone) -> tuple[datetime, datetime]:
    """Début et fin réels ; sans heure, les journées sont entières."""
    start = datetime.combine(data["start_date"], data.get("start_time") or time.min)
    if data.get("end_time"):
        end = datetime.combine(data["end_date"], data["end_time"])
    else:
        end = datetime.combine(data["end_date"] + timedelta(days=1), time.min)
    return timezone.make_aware(start, zone), timezone.make_aware(end, zone)


def absence_label(slot: BlockedSlot, zone) -> str:
    """« Du 12/01/2027 au 14/01/2027 », avec les heures si elles comptent."""
    start = timezone.localtime(slot.start_at, zone)
    end = timezone.localtime(slot.end_at, zone)
    if start.time() == end.time() == time.min:
        last = end.date() - timedelta(days=1)
        if last == start.date():
            return f"{start:%d/%m/%Y}"
        return f"{start:%d/%m/%Y} → {last:%d/%m/%Y}"
    if start.date() == end.date():
        return f"{start:%d/%m/%Y}, {start:%H:%M} → {end:%H:%M}"
    return f"{start:%d/%m/%Y %H:%M} → {end:%d/%m/%Y %H:%M}"


def upcoming_absences(membership, zone) -> list[BlockedSlot]:
    slots = list(membership.blocked_slots.filter(end_at__gte=timezone.now()))
    for slot in slots:
        slot.label = absence_label(slot, zone)
    return slots


def displaced_appointments(membership, zone) -> list:
    """Rendez-vous à venir tombant hors des horaires ou pendant une absence."""
    from apps.appointments.models import Appointment

    appointments = (
        Appointment.all_objects.filter(
            practitioner=membership,
            start_at__gte=timezone.now(),
            status__in=(Appointment.Status.PENDING, Appointment.Status.CONFIRMED),
            is_active=True,
        )
        .select_related("patient")
        .order_by("start_at")
    )
    hours = {
        hour.weekday: hour for hour in membership.opening_hours.filter(is_closed=False)
    }
    absences = list(membership.blocked_slots.filter(end_at__gte=timezone.now()))

    def fits(appointment) -> bool:
        start = timezone.localtime(appointment.start_at, zone)
        end = timezone.localtime(appointment.end_at, zone)
        hour = hours.get(start.weekday())
        return (
            hour is not None
            and start.date() == end.date()
            and hour.start_time <= start.time()
            and end.time() <= hour.end_time
            and not any(
                a.overlaps(appointment.start_at, appointment.end_at) for a in absences
            )
        )

    return [appointment for appointment in appointments if not fits(appointment)]
