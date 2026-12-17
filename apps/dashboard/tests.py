"""Tests du tableau de bord et des rapports (jalon 7)."""

from __future__ import annotations

import pytest
from django.urls import reverse

from apps.dashboard.tasks import send_daily_report

pytestmark = pytest.mark.django_db


def test_dashboard_web_view(client, clinic, clinic_admin):
    session = client.session
    session["madara_clinic_id"] = clinic.pk
    session.save()
    client.force_login(clinic_admin)

    response = client.get(reverse("web:dashboard"))
    assert response.status_code == 200
    assert clinic.name in response.content.decode("utf-8")


def test_reporting_web_view(client, clinic, clinic_admin):
    session = client.session
    session["madara_clinic_id"] = clinic.pk
    session.save()
    client.force_login(clinic_admin)

    response = client.get(reverse("web:reporting"))
    assert response.status_code == 200
    assert "Rapports" in response.content.decode("utf-8")


def test_send_daily_report_task(clinic, clinic_admin):
    result = send_daily_report()
    assert result["clinics"] >= 1
    assert result["notices"] >= 1

    # Check that notification was created for clinic
    from apps.notifications.models import Notification

    assert Notification.objects.filter(clinic=clinic).exists()


def test_dashboard_semaine_et_prochain_patient(
    client, clinic, clinic_admin, doctor_membership
):
    """Les annulations sont hors graphique, les absents ne sont pas « prochains »."""
    from datetime import timedelta

    from apps.appointments.models import Appointment
    from apps.appointments.services import clinic_timezone, day_bounds, local_now
    from apps.patients.models import Patient

    today = local_now(clinic_timezone(clinic)).date()
    start, _ = day_bounds(today, clinic_timezone(clinic))
    patient = Patient.objects.create(
        clinic=clinic, first_name="Salma", last_name="Tazi", phone="+212600000001"
    )
    expected = None
    for hour, status in (
        (8, Appointment.Status.CANCELLED),
        (9, Appointment.Status.NO_SHOW),
        (10, Appointment.Status.CONFIRMED),
    ):
        begin = start + timedelta(hours=hour)
        expected = Appointment.objects.create(
            clinic=clinic,
            patient=patient,
            practitioner=doctor_membership,
            start_at=begin,
            end_at=begin + timedelta(minutes=20),
            status=status,
        )

    client.force_login(clinic_admin)
    session = client.session
    session["madara_clinic_id"] = clinic.pk
    session.save()
    response = client.get(reverse("web:dashboard"))

    assert response.status_code == 200
    assert len(response.context["week_activity"]) == 7
    assert response.context["week_total"] == 2
    assert response.context["next_appointment"] == expected
    assert list(response.context["agenda_preview"]) == [expected]
