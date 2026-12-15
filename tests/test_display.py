"""Pages dont l'affichage était cassé sans qu'aucune règle métier n'échoue."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.appointments.models import Appointment
from apps.billing.models import Invoice, InvoiceLine
from apps.common.context import clinic_context
from apps.inventory.models import Product, StockMovement
from apps.patients.models import Patient

pytestmark = pytest.mark.django_db


@pytest.fixture
def patient(clinic):
    return Patient.objects.create(
        clinic=clinic, first_name="Yasmine", last_name="Idrissi"
    )


def page(client, name, *args):
    response = client.get(reverse(f"web:{name}", args=args))
    assert response.status_code == 200
    return response.content.decode()


def test_invoice_print_renders_grouped_amounts(client, clinic, clinic_admin, patient):
    with clinic_context(clinic):
        invoice = Invoice.objects.create(clinic=clinic, patient=patient)
        InvoiceLine.objects.create(
            invoice=invoice, label="Bilan", quantity=1, unit_price=Decimal("12500")
        )
    client.force_login(clinic_admin)
    html = page(client, "invoice-print", invoice.pk).replace(" ", "\xa0")
    assert "css/app.css" in html
    assert "12\xa0500,00" in html


def test_reporting_shows_the_payroll_period(client, clinic_admin):
    client.force_login(clinic_admin)
    html = page(client, "reporting")
    assert "{{" not in html
    assert timezone.localdate().strftime("%Y-%m") in html


def test_stock_movements_show_the_quantity(client, clinic, clinic_admin):
    with clinic_context(clinic):
        product = Product.objects.create(clinic=clinic, name="Gants", unit="boîte")
        StockMovement.objects.create(
            clinic=clinic,
            product=product,
            kind=StockMovement.Kind.values[0],
            quantity=Decimal("24"),
            stock_before=0,
            stock_after=24,
        )
    client.force_login(clinic_admin)
    assert "<td>24 boîte</td>" in page(client, "movement-list")
    assert "<td>24 boîte</td>" in page(client, "product-detail", product.pk)


def test_password_page_opens_without_errors(client, clinic_admin):
    client.force_login(clinic_admin)
    html = page(client, "change-password")
    assert "field__error" not in html
    assert "autofocus" not in html


@pytest.mark.parametrize(
    ("status", "cancelled_step"), [("CONFIRMED", False), ("CANCELLED", True)]
)
def test_timeline_hides_exits_that_did_not_happen(
    client, clinic, clinic_admin, doctor_membership, patient, status, cancelled_step
):
    start = timezone.now() + timedelta(days=2)
    with clinic_context(clinic):
        appointment = Appointment.objects.create(
            clinic=clinic,
            patient=patient,
            practitioner=doctor_membership,
            start_at=start,
            end_at=start + timedelta(minutes=20),
            status=status,
        )
    client.force_login(clinic_admin)
    response = client.get(reverse("web:appointment-detail", args=[appointment.pk]))
    steps = [step["value"] for step in response.context["timeline"]]
    assert ("CANCELLED" in steps) is cancelled_step
    assert "NO_SHOW" not in steps


def test_week_view_uses_french_days(client, clinic_admin):
    client.force_login(clinic_admin)
    html = client.get(reverse("web:agenda"), {"vue": "semaine"}).content.decode()
    assert "Semaine du" in html
    assert "Lun " in html
    assert "Tue " not in html
