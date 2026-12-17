"""Horaires et absences des soignants, depuis l'application."""

from __future__ import annotations

from datetime import datetime, time, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import BlockedSlot, Membership, OpeningHour
from apps.appointments.models import Appointment
from apps.appointments.services import available_slots, clinic_timezone
from apps.patients.models import Patient

from .factories import MembershipFactory

pytestmark = pytest.mark.django_db


def week(duration=30, **days):
    """Lundi de 8 h à 12 h, sauf indication contraire."""
    data = {"duration": duration}
    for day, (start, end) in (days or {"day0": ("08:00", "12:00")}).items():
        data |= {f"{day}-works": "on", f"{day}-start_time": start, f"{day}-end_time": end}
    return data


def next_weekday(weekday):
    today = timezone.localdate()
    return today + timedelta(days=(weekday - today.weekday() - 1) % 7 + 1)


def url(membership, name="staff-schedule"):
    return reverse(f"web:{name}", args=[membership.pk])


def test_le_medecin_regle_ses_horaires(client, doctor, doctor_membership, clinic):
    client.force_login(doctor)
    assert url(doctor_membership) in client.get(reverse("web:profile")).content.decode()
    assert client.get(url(doctor_membership)).status_code == 200
    assert client.post(url(doctor_membership), week()).status_code == 302

    open_days = doctor_membership.opening_hours.filter(is_closed=False)
    assert [(h.weekday, h.start_time, h.end_time) for h in open_days] == [
        (0, time(8), time(12))
    ]
    zone = clinic_timezone(clinic)
    membership = Membership.all_objects.get(pk=doctor_membership.pk)
    slots = available_slots(membership, next_weekday(0), tz=zone)
    assert len(slots) == 8  # 4 heures par 30 minutes
    assert not available_slots(membership, next_weekday(1), tz=zone)


@pytest.mark.parametrize(
    "data",
    [
        week(day0=("12:00", "08:00")),
        week(day0=("", "")),
        week(duration=0),
    ],
)
def test_horaires_invalides(client, doctor, doctor_membership, data):
    before = list(OpeningHour.objects.values_list("weekday", "start_time", "is_closed"))
    client.force_login(doctor)
    response = client.post(url(doctor_membership), data)
    assert response.status_code == 200
    assert "field__error" in response.content.decode()
    after = list(OpeningHour.objects.values_list("weekday", "start_time", "is_closed"))
    assert before == after


def test_chacun_les_siens(
    client, clinic, doctor_membership, nurse, receptionist, clinic_admin, other_clinic
):
    stranger = MembershipFactory.create(clinic=other_clinic, role="ADMIN")
    expected = {nurse: 403, receptionist: 403, stranger.user: 404, clinic_admin: 200}
    slot = BlockedSlot.objects.create(
        membership=doctor_membership,
        start_at=timezone.now(),
        end_at=timezone.now() + timedelta(days=1),
    )
    delete = reverse("web:staff-absence-delete", args=[doctor_membership.pk, slot.pk])
    for user, status in expected.items():
        client.force_login(user)
        assert client.get(url(doctor_membership)).status_code == status
        if status != 200:
            assert client.post(delete).status_code == status
    client.post(delete)
    assert not BlockedSlot.objects.exists()


def test_un_agent_d_accueil_n_a_pas_d_horaires(client, clinic_admin, receptionist):
    client.force_login(clinic_admin)
    assert client.get(url(receptionist.memberships.get())).status_code == 404


def test_absence_de_plusieurs_jours(client, doctor, doctor_membership, clinic):
    zone = clinic_timezone(clinic)
    monday = next_weekday(0)
    client.force_login(doctor)
    start = timezone.make_aware(datetime.combine(monday, time(10)), zone)
    patient = Patient.objects.create(clinic=clinic, first_name="Yas", last_name="Idrissi")
    appointment = Appointment.objects.create(
        clinic=clinic,
        patient=patient,
        practitioner=doctor_membership,
        start_at=start,
        end_at=start + timedelta(minutes=20),
    )
    assert client.get(url(doctor_membership)).context["displaced"] == []

    add = url(doctor_membership, "staff-absence-add")
    tuesday = monday + timedelta(days=1)
    bad = client.post(add, {"start_date": tuesday, "end_date": monday})
    assert bad.context["absence_form"].non_field_errors()
    client.post(add, {"start_date": monday, "end_date": tuesday, "reason": "Congé"})
    assert not available_slots(doctor_membership, monday, tz=zone)
    assert not available_slots(doctor_membership, tuesday, tz=zone)
    assert available_slots(doctor_membership, tuesday + timedelta(days=1), tz=zone)

    page = client.get(url(doctor_membership))
    assert page.context["displaced"] == [appointment]
    assert page.context["absences"][0].label == f"{monday:%d/%m/%Y} → {tuesday:%d/%m/%Y}"
    detail = client.get(reverse("web:staff-detail", args=[doctor_membership.pk]))
    assert "Congé" in detail.content.decode()


def test_absence_de_quelques_heures(client, doctor, doctor_membership, clinic):
    monday = next_weekday(0)
    client.force_login(doctor)
    client.post(
        url(doctor_membership, "staff-absence-add"),
        {
            "start_date": monday,
            "start_time": "09:00",
            "end_date": monday,
            "end_time": "12:00",
        },
    )
    slots = available_slots(doctor_membership, monday, tz=clinic_timezone(clinic))
    assert slots[0][0].hour == 12


def test_l_admin_django_accepte_une_heure(doctor_membership):
    doctor_membership.opening_hours.first().full_clean()


def test_api_meme_regle(doctor, nurse, doctor_membership, other_clinic):
    api = APIClient()
    api.force_authenticate(nurse)
    hour = doctor_membership.opening_hours.first()
    detail = reverse("opening-hour-detail", args=[hour.pk])
    assert api.patch(detail, {"end_time": "10:00"}).status_code == 403
    assert api.delete(detail).status_code == 403
    foreign = MembershipFactory.create(clinic=other_clinic, role="DOCTOR")
    start = timezone.now()
    for target in (doctor_membership, foreign):
        data = {
            "membership": target.pk,
            "start_at": start.isoformat(),
            "end_at": (start + timedelta(hours=2)).isoformat(),
        }
        assert api.post(reverse("blocked-slot-list"), data).status_code in (400, 403)
    assert not BlockedSlot.objects.exists()

    api.force_authenticate(doctor)
    assert api.patch(detail, {"end_time": "10:00"}).status_code == 200
    data = {"weekday": 6, "start_time": "09:00", "end_time": "12:00"}
    doctor_membership.opening_hours.filter(weekday=6).delete()
    assert api.post(reverse("opening-hour-list"), data).status_code == 201
