"""Factures en dollars, francs congolais ou euros : taux, conversion, totaux."""

from __future__ import annotations

from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from rest_framework.test import APIClient

from apps.billing import services
from apps.billing.models import Invoice, Payment
from apps.catalog.models import MedicalAct
from apps.common import currencies
from apps.consultations.services import start_consultation
from apps.inventory.services import create_product
from apps.patients.models import Patient

pytestmark = pytest.mark.django_db


@pytest.fixture
def clinic(clinic):
    clinic.currency = "USD"
    clinic.tax_rate = 0
    clinic.save()
    return clinic


@pytest.fixture
def patient(clinic):
    return Patient.objects.create(clinic=clinic, first_name="Yas", last_name="Idrissi")


def invoice_in(clinic, patient, currency="", rate=None, price="28000", **extra):
    return services.create_invoice(
        clinic=clinic,
        patient=patient,
        lines=[{"label": "Soin", "quantity": 1, "unit_price": price}],
        currency=currency,
        exchange_rate=rate,
        **extra,
    )


def form_data(patient, **extra):
    return {
        "patient": patient.pk,
        "tax_rate": "0",
        "form-TOTAL_FORMS": "1",
        "form-INITIAL_FORMS": "0",
        "products-TOTAL_FORMS": "1",
        "products-INITIAL_FORMS": "0",
        **extra,
    }


def test_le_taux_se_lit_dans_le_meme_sens_des_deux_cotes():
    assert currencies.quote("CDF", "USD", Decimal("2800.000000")) == "1 $ = 2800 FC"
    assert currencies.quote("USD", "CDF", Decimal("2800")) == "1 $ = 2800 FC"
    assert currencies.from_base(10, "CDF", "USD", Decimal(2800)) == 28000
    assert currencies.from_base(28000, "USD", "CDF", Decimal(2800)) == 10
    assert currencies.to_base(28000, "CDF", "USD", Decimal(2800)) == 10
    with pytest.raises(ValidationError):
        currencies.from_base(5, "USD", "CDF", Decimal(2800))  # 0,00 $


def test_sans_devise_la_facture_reste_dans_celle_de_la_clinique(clinic, patient):
    invoice = invoice_in(clinic, patient)
    assert (invoice.currency, invoice.exchange_rate) == ("USD", 1)
    assert not invoice.is_converted


@pytest.mark.parametrize("currency, rate", [("CDF", None), ("CDF", 0), ("JPY", 150)])
def test_taux_manquant_ou_devise_inconnue_refuses(clinic, patient, currency, rate):
    with pytest.raises(ValidationError):
        invoice_in(clinic, patient, currency, rate)
    assert not Invoice.objects.exists()


def test_les_totaux_sont_ramenes_dans_la_devise_de_la_clinique(
    client, clinic_admin, clinic, patient
):
    francs = invoice_in(clinic, patient, "CDF", 2800, status="ISSUED")  # 10 $
    invoice_in(clinic, patient, "EUR", "1.10", price="100", status="ISSUED")  # 110 $
    invoice_in(clinic, patient, price="5", status="ISSUED")
    services.add_payment(francs, amount="14000", method="CASH")
    assert services.collected_total(Payment.objects.filter(clinic=clinic)) == 5

    client.force_login(clinic_admin)
    stats = client.get(reverse("web:invoice-list")).context["stats"]
    assert stats["collected_month"] == 5
    assert stats["outstanding"] == 120
    assert client.get(reverse("web:dashboard")).context["total_invoiced"] == 125
    report = client.get(reverse("web:reporting")).context["billing_stats"]
    assert (report["total_invoiced"], report["total_collected"]) == (125, 5)


def test_facture_en_francs_depuis_le_formulaire(client, receptionist, clinic, patient):
    product = create_product(
        clinic=clinic,
        name="Paracétamol",
        category="MEDICINE",
        sale_price="1.50",
        initial_quantity=10,
    )
    client.force_login(receptionist)
    url = reverse("web:invoice-create")
    codes = [
        code for code, _ in client.get(url).context["form"].fields["currency"].choices
    ]
    assert codes == ["USD", "CDF", "EUR"]
    data = form_data(
        patient,
        currency="CDF",
        emit="1",
        **{
            "products-0-product": product.pk,
            "products-0-quantity": "2",
            "form-0-label": "Pansement",
            "form-0-unit_price": "5000",
        },
    )
    response = client.post(url, data)
    assert "1 $ = … FC" in response.context["form"].errors["exchange_rate"][0]
    assert not Invoice.objects.exists()

    client.post(url, {**data, "exchange_rate": "2800"})
    invoice = Invoice.objects.get()
    assert invoice.total == Decimal("13400")  # 2 × 4 200 + 5 000 saisis en francs
    for name in ("invoice-detail", "invoice-print"):
        html = client.get(reverse(f"web:{name}", args=[invoice.pk])).content.decode()
        assert "1 $ = 2800 FC" in html
    # Le dernier taux est proposé à la facture suivante.
    assert client.get(url).context["form"].currency_data["CDF"]["rate"] == "2800"


def test_changer_la_devise_d_un_brouillon(client, receptionist, clinic, patient):
    lines = services.convert_lines(
        clinic,
        [{"label": "Acte", "quantity": 1, "unit_price": Decimal("10")}],
        "CDF",
        2800,
    )
    lines.append({"label": "Saisi", "quantity": 1, "unit_price": "1400"})
    invoice = services.create_invoice(
        clinic=clinic, patient=patient, lines=lines, currency="CDF", exchange_rate=2800
    )
    client.force_login(receptionist)
    url = reverse("web:invoice-edit", args=[invoice.pk])
    assert client.get(url).context["form"]["exchange_rate"].value() == "2800"

    def prices(**data):
        response = client.post(url, {"patient": patient.pk, "tax_rate": "0", **data})
        assert response.status_code == 302
        return [line.unit_price for line in invoice.lines.all()]

    # Seul le tarif de la clinique suit le taux ; le prix saisi en francs reste.
    assert prices(currency="CDF", exchange_rate="2900") == [29000, 1400]
    assert prices(currency="USD") == [10, Decimal("0.48")]
    invoice.refresh_from_db()
    assert (invoice.currency, invoice.exchange_rate) == ("USD", 1)

    services.issue_invoice(invoice)
    with pytest.raises(ValidationError):
        services.change_currency(invoice, currency="CDF", exchange_rate=2800)


def test_consultation_facturee_en_francs(
    client, receptionist, clinic, patient, doctor_membership
):
    fee = MedicalAct.objects.create(
        clinic=clinic, name="Consultation", price=20, category="CONSULTATION"
    )
    consultation = start_consultation(
        clinic=clinic, patient=patient, practitioner=doctor_membership
    )
    client.force_login(receptionist)
    client.post(
        reverse("web:invoice-from-consultation", args=[consultation.pk]),
        {"fee_act": fee.pk, "currency": "CDF", "exchange_rate": "2800,5", "emit": "1"},
    )
    invoice = Invoice.objects.get()
    assert invoice.total == 56010
    assert invoice.total_base == 20


def test_grand_montant_en_francs(clinic, patient):
    invoice = invoice_in(clinic, patient, "CDF", 2800, "280000000", status="ISSUED")
    services.add_payment(invoice, amount="280000000", method="TRANSFER")
    assert invoice.status == Invoice.Status.PAID


def test_api(clinic, patient, receptionist):
    api = APIClient()
    api.force_authenticate(receptionist)
    data = {
        "patient": patient.pk,
        "currency": "CDF",
        "lines": [{"label": "Soin", "unit_price": "28000"}],
    }
    url = reverse("invoice-list")
    assert api.post(url, data, format="json").status_code == 400
    response = api.post(url, {**data, "exchange_rate": "2800"}, format="json")
    assert response.status_code == 201, response.content
    detail = api.get(reverse("invoice-detail", args=[Invoice.objects.get().pk])).json()
    assert (detail["currency"], detail["total_base"]) == ("CDF", "10.00")
