"""Calendrier des consultations : dates passées, notes et taux du dollar."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from django.urls import reverse

from apps.accounts.models import Membership
from apps.billing.models import DailyRate
from apps.billing.services import reference_rate, suggested_rates
from apps.common import currencies
from apps.consultations.models import Consultation, DayNote
from apps.patients.models import Patient

from .factories import MembershipFactory

pytestmark = pytest.mark.django_db

URL = "web:consultation-calendar"


@pytest.fixture
def old_consultation(clinic, doctor_membership):
    patient = Patient.objects.create(clinic=clinic, first_name="Yas", last_name="Idrissi")
    return Consultation.objects.create(
        clinic=clinic,
        patient=patient,
        practitioner=doctor_membership,
        started_at=datetime(2019, 3, 5, 10, 0, tzinfo=timezone.utc),
    )


def cells(response):
    return {c["date"]: c for week in response.context["weeks"] for c in week}


def test_remonter_a_une_date_ancienne(client, receptionist, old_consultation):
    client.force_login(receptionist)
    response = client.get(reverse(URL), {"date": "2019-03-05"})
    assert list(response.context["consultations"]) == [old_consultation]
    assert cells(response)[date(2019, 3, 5)]["count"] == 1
    assert response.context["month_total"] == 1
    assert response.context["prev_year"] == date(2018, 3, 5)
    assert "Idrissi Yas" in response.content.decode()


@pytest.mark.parametrize("value", ["", "n'importe", "0001-01-01", "9999-12-31"])
def test_date_invalide_revient_a_aujourd_hui(client, receptionist, value):
    client.force_login(receptionist)
    response = client.get(reverse(URL), {"date": value})
    assert response.status_code == 200
    assert response.context["day"] == response.context["today"]


@pytest.mark.parametrize(
    "day, key, expected",
    [
        ("2024-03-31", "prev_month", date(2024, 2, 29)),
        ("2023-12-31", "next_month", date(2024, 1, 31)),
        ("2024-02-29", "next_year", date(2025, 2, 28)),
        ("1900-01-15", "prev_month", None),
    ],
)
def test_navigation(client, receptionist, day, key, expected):
    client.force_login(receptionist)
    assert client.get(reverse(URL), {"date": day}).context[key] == expected


def test_chaque_praticien_ne_voit_que_ses_consultations(client, nurse, old_consultation):
    client.force_login(nurse)
    response = client.get(reverse(URL), {"date": "2019-03-05"})
    assert not response.context["consultations"]
    assert response.context["month_total"] == 0


def test_notes_partagees_et_retirees_par_leur_auteur(
    client, doctor, receptionist, clinic_admin, clinic, other_clinic
):
    DayNote.objects.create(clinic=other_clinic, date=date(2019, 3, 5), text="Ailleurs")
    client.force_login(doctor)
    add = reverse("web:consultation-day-note")
    response = client.post(add, {"date": "2019-03-05", "text": "<b>Réunion</b>"})
    assert "date=2019-03-05" in response.url
    client.post(add, {"date": "2019-03-05", "text": "  "})
    note = DayNote.objects.get(clinic=clinic)
    assert note.created_by == doctor

    client.force_login(receptionist)
    response = client.get(reverse(URL), {"date": "2019-03-05"})
    html = response.content.decode()
    assert "&lt;b&gt;Réunion" in html and "Ailleurs" not in html
    assert cells(response)[date(2019, 3, 5)]["notes"] == 1
    delete = reverse("web:consultation-day-note-delete", args=[note.pk])
    assert delete not in html
    assert client.post(delete).status_code == 403

    client.force_login(clinic_admin)
    client.post(delete)
    assert not DayNote.objects.filter(clinic=clinic).exists()


def test_note_d_une_autre_clinique_inaccessible(client, clinic_admin, other_clinic):
    note = DayNote.objects.create(clinic=other_clinic, date=date(2019, 3, 5), text="X")
    client.force_login(clinic_admin)
    url = reverse("web:consultation-day-note-delete", args=[note.pk])
    assert client.post(url).status_code == 404


def test_taux_de_reference(client, receptionist, clinic):
    client.force_login(receptionist)
    url = reverse("web:consultation-day-rate")
    client.post(url, {"date": "2024-01-10", "usd_rate": "2700"})
    client.post(url, {"date": "2024-02-10", "usd_rate": "2750"})
    client.post(url, {"date": "2024-02-10", "usd_rate": "2800,5"})
    assert DailyRate.objects.count() == 2
    assert reference_rate(clinic, date(2024, 1, 9)) is None
    assert reference_rate(clinic, date(2024, 2, 9)).usd_rate == 2700
    assert suggested_rates(clinic) == {"CDF": Decimal("2800.5")}
    page = client.get(reverse("web:invoice-create"))
    assert page.context["form"].currency_data["CDF"]["rate"] == "2800,5"

    html = client.get(reverse(URL), {"date": "2024-02-01"}).content.decode()
    assert "1 $ = 2700 FC" in html and "10/01/2024" in html

    client.post(url, {"date": "2024-02-10", "usd_rate": "0"})
    assert DailyRate.objects.count() == 2
    client.post(url, {"date": "2024-02-10", "usd_rate": ""})
    assert reference_rate(clinic, date(2024, 3, 1)).usd_rate == 2700


def test_un_praticien_ne_fixe_pas_le_taux(client, doctor):
    client.force_login(doctor)
    url = reverse("web:consultation-day-rate")
    assert client.post(url, {"date": "2024-01-10", "usd_rate": "1"}).status_code == 403
    assert url not in client.get(reverse(URL)).content.decode()


def test_la_comptabilite_n_a_pas_acces_au_calendrier(client, clinic):
    accountant = MembershipFactory.create(clinic=clinic, role=Membership.Role.ACCOUNTANT)
    client.force_login(accountant.user)
    assert client.get(reverse(URL)).status_code == 403


def test_le_dirham_n_est_plus_propose(clinic):
    assert clinic.currency == "USD"
    assert "MAD" not in dict(currencies.CURRENCIES)
