"""Encaisser une facture dans une autre devise que la sienne."""

from __future__ import annotations

from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.billing import services
from apps.billing.models import Invoice, Payment
from apps.patients.models import Patient

pytestmark = pytest.mark.django_db


def invoice(clinic, price, currency="", rate=None):
    patient = Patient.objects.create(clinic=clinic, first_name="Yas", last_name="Idrissi")
    return services.create_invoice(
        clinic=clinic,
        patient=patient,
        lines=[{"label": "Soin", "unit_price": price}],
        tax_rate=0,
        currency=currency,
        exchange_rate=rate,
        status="ISSUED",
    )


def pay(target, amount, currency="", rate=None):
    return services.add_payment(
        target, amount=amount, method="CASH", currency=currency, exchange_rate=rate
    )


def test_facture_en_dollars_payee_en_francs(client, receptionist, clinic):
    services.set_reference_rate(clinic, timezone.localdate(), Decimal("2800"))
    bill = invoice(clinic, "50")
    client.force_login(receptionist)
    url = reverse("web:invoice-payment", args=[bill.pk])
    form = client.get(url).context["form"]
    assert form.currency_data["CDF"]["rate"] == "2800"

    data = {"method": "CASH", "paid_at": "2026-12-17T10:00", "currency": "CDF"}
    response = client.post(url, {**data, "amount": "70000"})
    assert response.context["form"].errors["exchange_rate"]
    data["exchange_rate"] = "2800"
    client.post(url, {**data, "amount": "70 000,00"})
    bill.refresh_from_db()
    assert (bill.status, bill.amount_due) == (Invoice.Status.PARTIAL, 25)
    payment = bill.payments.get()
    assert (payment.amount, payment.received_amount) == (25, 70000)

    response = client.post(url, {**data, "amount": "80000"})
    assert "70000.00 FC" in response.content.decode()  # le maximum, en francs
    client.post(url, {**data, "amount": "70000"})
    bill.refresh_from_db()
    assert bill.status == Invoice.Status.PAID
    html = client.get(reverse("web:invoice-detail", args=[bill.pk])).content.decode()
    assert "1 $ = 2800 FC" in html
    assert services.collected_total(Payment.objects.filter(clinic=clinic)) == 50


def test_l_arrondi_ne_laisse_pas_de_reste(clinic):
    bill = invoice(clinic, "10000", "CDF", 2800)
    pay(bill, "3.58", "USD", 2800)  # 10 024 FC : le plus petit montant suffisant
    assert (bill.amount_due, bill.status) == (0, Invoice.Status.PAID)
    assert bill.payments.get().amount == 10000

    other = invoice(clinic, "10000", "CDF", 2800)
    with pytest.raises(ValidationError):
        pay(other, "3.59", "USD", 2800)


def test_la_facture_convertie_propose_son_propre_taux(clinic):
    services.set_reference_rate(clinic, timezone.localdate(), Decimal("2900"))
    bill = invoice(clinic, "28000", "CDF", 2800)
    assert services.suggested_payment_rates(bill)["USD"] == 2800


def test_regle_dans_la_meme_devise_comme_avant(clinic):
    bill = invoice(clinic, "50")
    payment = pay(bill, "50")
    assert not payment.is_converted
    assert (payment.received_currency, payment.received_amount) == ("USD", 50)


@pytest.mark.parametrize(
    "amount, currency, rate",
    [("100", "CDF", None), ("100", "JPY", 1), ("1", "CDF", 2800)],
)
def test_reglements_refuses(clinic, amount, currency, rate):
    bill = invoice(clinic, "50")
    with pytest.raises(ValidationError):
        pay(bill, amount, currency, rate)
    assert not Payment.objects.exists()


def test_retirer_un_reglement_en_francs(clinic):
    bill = invoice(clinic, "50")
    services.delete_payment(pay(bill, "140000", "CDF", 2800))
    bill.refresh_from_db()
    assert bill.amount_due == 50


def test_api(clinic, receptionist):
    bill = invoice(clinic, "50")
    api = APIClient()
    api.force_authenticate(receptionist)
    response = api.post(
        reverse("invoice-pay", args=[bill.pk]),
        {
            "amount": "140000",
            "currency": "CDF",
            "exchange_rate": "2800",
            "method": "CASH",
        },
        format="json",
    )
    assert response.status_code == 200, response.content
    assert response.json()["status"] == "PAID"
