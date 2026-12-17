"""Facturer une consultation et ses médicaments ; imprimer l'ordonnance."""

from __future__ import annotations

from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from apps.billing import services
from apps.billing.models import Invoice
from apps.catalog.models import MedicalAct
from apps.consultations.services import add_prescription, start_consultation
from apps.inventory.services import create_product
from apps.patients.models import Patient

pytestmark = pytest.mark.django_db


@pytest.fixture
def fee(clinic):
    return MedicalAct.objects.create(
        clinic=clinic, name="Consultation générale", price=200, category="CONSULTATION"
    )


@pytest.fixture
def medicine(clinic):
    return create_product(
        clinic=clinic,
        name="Paracétamol 1 g",
        category="MEDICINE",
        sale_price="15",
        initial_quantity=10,
    )


@pytest.fixture
def consultation(clinic, doctor_membership):
    patient = Patient.objects.create(clinic=clinic, first_name="Yas", last_name="Idrissi")
    return start_consultation(
        clinic=clinic, patient=patient, practitioner=doctor_membership
    )


@pytest.fixture
def prescription(consultation):
    return add_prescription(
        consultation,
        items=[
            {"medication": "paracétamol 1 g", "dosage": "1 comprimé"},
            {"medication": "Autre chose"},
        ],
    )


def stock(product) -> Decimal:
    product.refresh_from_db()
    return product.stock_quantity


def test_facturer_consultation_et_medicament(
    client, receptionist, consultation, prescription, fee, medicine
):
    client.force_login(receptionist)
    pending = reverse("web:billing-pending")
    assert list(client.get(pending).context["consultations"]) == [consultation]
    url = reverse("web:invoice-from-consultation", args=[consultation.pk])
    detail = reverse("web:consultation-detail", args=[consultation.pk])
    assert url in client.get(detail).content.decode()

    form = client.get(url).context["form"]
    item, other = prescription.items.all()
    assert form.fields["fee_act"].initial == fee
    assert form.fields[f"product_{item.pk}"].initial == medicine  # reconnu par son nom
    assert form.fields[f"product_{other.pk}"].initial is None

    response = client.post(
        url,
        {
            "fee_act": fee.pk,
            f"product_{item.pk}": medicine.pk,
            f"quantity_{item.pk}": "2",
            "emit": "1",
        },
    )
    invoice = Invoice.objects.get()
    assert response.url == reverse("web:invoice-detail", args=[invoice.pk])
    assert invoice.status == Invoice.Status.ISSUED
    assert invoice.total == Decimal("230.00")
    assert stock(medicine) == 8
    assert list(client.get(pending).context["consultations"]) == []

    # Ni le tarif ni le médicament ne se refacturent.
    form = client.get(url).context["form"]
    assert "fee_act" not in form.fields
    assert form.prescribed == [other]
    item.refresh_from_db()
    with pytest.raises(ValidationError):
        services.bill_consultation(
            consultation,
            medicines=[{"item": item, "product": medicine, "quantity": 1}],
        )


def test_annulation_remet_en_stock_et_permet_de_refacturer(
    consultation, prescription, fee, medicine
):
    item = prescription.items.first()
    invoice = services.bill_consultation(
        consultation,
        fee_act=fee,
        medicines=[{"item": item, "product": medicine, "quantity": 3}],
    )
    assert stock(medicine) == 10  # un brouillon ne touche pas au stock
    services.issue_invoice(invoice)
    services.issue_invoice(Invoice.objects.get(pk=invoice.pk))  # double clic
    assert stock(medicine) == 7
    services.cancel_invoice(invoice)
    services.cancel_invoice(Invoice.objects.get(pk=invoice.pk))
    assert stock(medicine) == 10
    assert item in services.unbilled_prescription_items(consultation)
    assert len(services.billable_items_for_consultation(consultation)) == 1


def test_annuler_un_brouillon_n_ajoute_pas_de_stock(clinic, consultation, medicine):
    invoice = services.create_invoice(
        clinic=clinic,
        patient=consultation.patient,
        lines=[services.product_line(clinic, medicine, 2)],
    )
    services.cancel_invoice(invoice)
    assert stock(medicine) == 10


def test_stock_insuffisant_aucune_facture(
    client, receptionist, consultation, prescription, fee, medicine
):
    client.force_login(receptionist)
    item = prescription.items.first()
    response = client.post(
        reverse("web:invoice-from-consultation", args=[consultation.pk]),
        {
            "fee_act": fee.pk,
            f"product_{item.pk}": medicine.pk,
            f"quantity_{item.pk}": "11",
            "emit": "1",
        },
    )
    assert response.status_code == 200
    assert "Paracétamol 1 g : Sortie impossible" in response.content.decode()
    assert not Invoice.objects.exists()
    assert not consultation.acts.exists()
    assert stock(medicine) == 10


def test_produit_d_une_autre_clinique_refuse(
    client, receptionist, other_clinic, consultation, prescription
):
    foreign = create_product(
        clinic=other_clinic, name="Ailleurs", category="MEDICINE", sale_price="5"
    )
    client.force_login(receptionist)
    item = prescription.items.first()
    response = client.post(
        reverse("web:invoice-from-consultation", args=[consultation.pk]),
        {f"product_{item.pk}": foreign.pk, f"quantity_{item.pk}": "1"},
    )
    assert response.context["form"].errors
    assert not Invoice.objects.exists()


def test_les_praticiens_ne_facturent_pas(client, doctor, consultation):
    client.force_login(doctor)
    url = reverse("web:invoice-from-consultation", args=[consultation.pk])
    assert client.get(url).status_code == 403
    assert client.get(reverse("web:billing-pending")).status_code == 403


def test_vente_de_medicament_sans_consultation(
    client, receptionist, consultation, medicine
):
    """Le formulaire est renvoyé tel que le navigateur le poste."""
    client.force_login(receptionist)
    url = reverse("web:invoice-create")
    html = client.get(url).content.decode()
    for name in ("form-TOTAL_FORMS", "products-TOTAL_FORMS"):
        assert f'name="{name}"' in html
    client.post(
        url,
        {
            "patient": consultation.patient.pk,
            "tax_rate": "0",
            "due_days": "30",
            "form-TOTAL_FORMS": "1",
            "form-INITIAL_FORMS": "0",
            "products-TOTAL_FORMS": "2",
            "products-INITIAL_FORMS": "0",
            "products-0-product": medicine.pk,
            "products-0-quantity": "4",
            "products-1-quantity": "1",
            "emit": "1",
        },
    )
    invoice = Invoice.objects.get()
    assert invoice.total == Decimal("60.00")
    assert stock(medicine) == 6


def test_ordonnance_liste_et_impression(client, doctor, prescription, clinic):
    profile = prescription.practitioner.practitioner_profile
    profile.license_number = "L-2026"
    profile.save()
    client.force_login(doctor)
    page = client.get(reverse("web:prescription-list"), {"q": "paracétamol"})
    assert list(page.context["prescriptions"]) == [prescription]
    html = client.get(
        reverse("web:prescription-print", args=[prescription.pk])
    ).content.decode()
    for text in (clinic.name, "paracétamol 1 g", "L-2026", profile.specialty.name):
        assert text in html


def test_un_praticien_ne_voit_que_ses_ordonnances(client, nurse, prescription):
    client.force_login(nurse)
    assert not client.get(reverse("web:prescription-list")).context["prescriptions"]


def test_enregistrer_et_imprimer(client, doctor, consultation):
    client.force_login(doctor)
    response = client.post(
        reverse("web:prescription-create", args=[consultation.pk]),
        {
            "issued_at": "2026-12-17",
            "items-TOTAL_FORMS": "1",
            "items-INITIAL_FORMS": "0",
            "items-0-medication": "Amoxicilline",
            "print": "1",
        },
    )
    prescription = consultation.prescriptions.get()
    assert response.url == reverse("web:prescription-print", args=[prescription.pk])
