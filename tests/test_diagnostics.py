"""Catalogue des prestations, laboratoire, imagerie, actes et facturation associée."""

from __future__ import annotations

from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from apps.accounts.models import Membership
from apps.billing import services as billing_services
from apps.billing.models import Invoice
from apps.catalog.models import ImagingExam, LabTest, LabTestParameter, MedicalAct
from apps.common.context import clinic_context
from apps.consultations import services as consultation_services
from apps.diagnostics import services
from apps.diagnostics.models import ExamStatus, LabRequest, flag_result
from apps.patients.models import Patient

from .factories import make_staff

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def team(clinic, other_clinic):
    roles = {
        "doctor": Membership.Role.DOCTOR,
        "nurse": Membership.Role.NURSE,
        "reception": Membership.Role.RECEPTION,
        "accountant": Membership.Role.ACCOUNTANT,
        "admin": Membership.Role.ADMIN,
    }
    members = {}
    for key, role in roles.items():
        user, membership = make_staff(clinic, role, last_name=key.title())
        members[key] = user
        members[f"{key}_membership"] = membership
    rival, rival_membership = make_staff(other_clinic, Membership.Role.DOCTOR)
    members.update(rival=rival, rival_membership=rival_membership)
    return members


@pytest.fixture
def patient(clinic):
    return Patient.objects.create(
        clinic=clinic, first_name="Yasmine", last_name="Idrissi", gender="F"
    )


@pytest.fixture
def catalog(clinic):
    with clinic_context(clinic):
        nfs = LabTest.objects.create(
            clinic=clinic, code="NFS", name="NFS", price="120.00"
        )
        LabTestParameter.objects.create(
            test=nfs,
            sequence=10,
            name="Hémoglobine",
            unit="g/dL",
            normal_range="12-17",
            normal_range_male="13-17",
            normal_range_female="12-16",
        )
        LabTestParameter.objects.create(
            test=nfs, sequence=20, name="Plaquettes", normal_range="150-400"
        )
        group = LabTest.objects.create(clinic=clinic, name="Groupage", price="80.00")
        xray = ImagingExam.objects.create(
            clinic=clinic,
            name="Radio thorax",
            price="250.00",
            report_template="Technique :",
        )
        act = MedicalAct.objects.create(
            clinic=clinic, name="Consultation générale", price="250.00"
        )
    return {"nfs": nfs, "group": group, "xray": xray, "act": act}


def make_consultation(clinic, patient, membership):
    with clinic_context(clinic):
        return consultation_services.start_consultation(
            clinic=clinic, patient=patient, practitioner=membership
        )


def lab_request(team, patient, catalog, **kwargs):
    defaults = {
        "clinic": patient.clinic,
        "patient": patient,
        "tests": [catalog["nfs"], catalog["group"]],
        "prescriber": team["doctor_membership"],
    }
    defaults.update(kwargs)
    with clinic_context(patient.clinic):
        return services.create_lab_request(**defaults)


# ---------------------------------------------------------------------------
# Interprétation des résultats
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "normal", "kind", "expected"),
    [
        ("11", "12-16", "QUANTITATIVE", "LOW"),
        ("12", "12-16", "QUANTITATIVE", "NORMAL"),
        ("14,5", "12-16", "QUANTITATIVE", "NORMAL"),
        ("16.1", "12 - 16", "QUANTITATIVE", "HIGH"),
        ("2.3", "<2.00", "QUANTITATIVE", "HIGH"),
        ("1.5", "<2.00", "QUANTITATIVE", "NORMAL"),
        ("6", "<6", "QUANTITATIVE", "HIGH"),
        ("0.3", ">0.40", "QUANTITATIVE", "LOW"),
        ("0.40", "≥0.40", "QUANTITATIVE", "NORMAL"),
        ("négatif", "Négatif", "QUALITATIVE", "NORMAL"),
        ("Positif", "Négatif", "QUALITATIVE", "ABNORMAL"),
        ("", "12-16", "QUANTITATIVE", ""),
        ("12", "", "QUANTITATIVE", ""),
        ("hémolysé", "12-16", "QUANTITATIVE", ""),
        ("12", "voir commentaire", "QUANTITATIVE", ""),
    ],
)
def test_flag_result(value, normal, kind, expected):
    assert flag_result(value, normal, kind) == expected


# ---------------------------------------------------------------------------
# Laboratoire
# ---------------------------------------------------------------------------


def test_lab_request_prepares_results_with_patient_specific_ranges(
    team, patient, catalog
):
    request = lab_request(team, patient, catalog)

    assert request.reference.startswith("LAB-")
    assert request.status == ExamStatus.REQUESTED
    assert [line.price for line in request.lines.all()] == [
        Decimal("120.00"),
        Decimal("80.00"),
    ]
    results = {result.name: result for result in request.results.all()}
    # Patiente : la norme féminine s'applique ; sans paramètre, un seul résultat.
    assert results["Hémoglobine"].normal_range == "12-16"
    assert results["Plaquettes"].normal_range == "150-400"
    assert "Groupage" in results
    assert request.total_price == Decimal("200.00")


def test_lab_request_price_is_a_snapshot(team, patient, catalog):
    request = lab_request(team, patient, catalog)
    catalog["nfs"].price = Decimal("999.00")
    catalog["nfs"].save()
    assert request.lines.first().price == Decimal("120.00")


def test_lab_request_requires_a_prescriber_without_consultation(team, patient, catalog):
    with pytest.raises(ValidationError):
        lab_request(team, patient, catalog, prescriber=None)
    request = lab_request(
        team, patient, catalog, prescriber=None, external_prescriber="Dr X"
    )
    assert request.prescriber_name == "Dr X"


def test_lab_request_refuses_catalog_items_of_another_clinic(
    team, patient, catalog, other_clinic
):
    with clinic_context(other_clinic):
        foreign = LabTest.objects.create(clinic=other_clinic, name="Étranger")
    with pytest.raises(ValidationError):
        lab_request(team, patient, catalog, tests=[foreign])
    with pytest.raises(ValidationError):
        lab_request(team, patient, catalog, tests=[])


def test_lab_results_workflow(team, patient, catalog):
    request = lab_request(team, patient, catalog)
    results = {result.name: result for result in request.results.all()}

    services.record_lab_results(
        request,
        {results["Hémoglobine"].pk: "10.2"},
        conclusion="Anémie",
        user=team["nurse"],
    )
    request.refresh_from_db()
    assert request.status == ExamStatus.IN_PROGRESS
    assert request.sampled_at is not None
    assert request.abnormal_count == 1

    with pytest.raises(ValidationError, match="manquants"):
        services.validate_lab_request(request, user=team["doctor"])

    services.record_lab_results(
        request,
        {results["Plaquettes"].pk: "250", results["Groupage"].pk: "O+"},
        user=team["nurse"],
    )
    services.validate_lab_request(request, user=team["doctor"])
    request.refresh_from_db()
    assert request.status == ExamStatus.DONE
    assert request.validated_by == team["doctor"]
    assert request.conclusion == "Anémie"

    with pytest.raises(ValidationError):
        services.record_lab_results(request, {results["Plaquettes"].pk: "10"})


def test_lab_validation_requires_results_first(team, patient, catalog):
    request = lab_request(team, patient, catalog)
    with pytest.raises(ValidationError):
        services.validate_lab_request(request)
    with pytest.raises(ValidationError):
        services.transition_lab_request(request, ExamStatus.DONE)


def test_lab_sampling_and_cancellation(team, patient, catalog):
    request = lab_request(team, patient, catalog)
    request = services.transition_lab_request(request, ExamStatus.SAMPLED)
    assert request.sampled_at is not None
    request = services.transition_lab_request(
        request, ExamStatus.CANCELLED, reason="Patient parti"
    )
    assert request.status == ExamStatus.CANCELLED
    assert request.cancellation_reason == "Patient parti"
    assert not request.is_billable
    with pytest.raises(ValidationError):
        services.transition_lab_request(request, ExamStatus.SAMPLED)


# ---------------------------------------------------------------------------
# Imagerie
# ---------------------------------------------------------------------------


def test_imaging_workflow(team, patient, catalog):
    with clinic_context(patient.clinic):
        request = services.create_imaging_request(
            clinic=patient.clinic,
            patient=patient,
            exams=[catalog["xray"]],
            prescriber=team["doctor_membership"],
        )
    assert request.reference.startswith("IMG-")
    line = request.lines.get()
    assert line.findings == ""  # le modèle n'est proposé qu'à la saisie

    services.record_imaging_reports(request, {line.pk: ("Technique : face", "")})
    request.refresh_from_db()
    assert request.status == ExamStatus.IN_PROGRESS
    with pytest.raises(ValidationError, match="Conclusion"):
        services.validate_imaging_request(request)

    services.record_imaging_reports(request, {line.pk: ("Technique : face", "Normal")})
    services.validate_imaging_request(request, user=team["doctor"])
    request.refresh_from_db()
    assert request.status == ExamStatus.DONE


# ---------------------------------------------------------------------------
# Consultation : actes et facturation
# ---------------------------------------------------------------------------


def test_consultation_acts_and_invoicing(team, patient, catalog):
    consultation = make_consultation(patient.clinic, patient, team["doctor_membership"])
    performed = consultation_services.add_act(
        consultation, act=catalog["act"], quantity=2
    )
    assert performed.unit_price == Decimal("250.00")
    lab = lab_request(team, patient, catalog, consultation=consultation, prescriber=None)
    assert lab.prescriber == team["doctor_membership"]

    with clinic_context(patient.clinic):
        invoice = billing_services.invoice_consultation(
            consultation, user=team["reception"]
        )
    assert invoice.status == Invoice.Status.DRAFT
    assert invoice.consultation == consultation
    assert invoice.amount_excl_tax == Decimal("700.00")  # 2 × 250 + 120 + 80
    assert invoice.lines.count() == 3

    performed.refresh_from_db()
    assert performed.is_invoiced
    with pytest.raises(ValidationError):
        consultation_services.remove_act(performed)
    with pytest.raises(ValidationError, match="Rien à facturer"):
        billing_services.invoice_consultation(consultation)
    with pytest.raises(ValidationError):
        services.transition_lab_request(lab, ExamStatus.CANCELLED, reason="x")

    # Facture annulée : les éléments redeviennent facturables.
    billing_services.cancel_invoice(invoice, reason="Erreur")
    assert billing_services.billable_items_for_consultation(consultation)
    consultation_services.remove_act(performed)
    assert not consultation.acts.exists()


def test_add_act_refuses_archived_or_foreign_acts(team, patient, catalog, other_clinic):
    consultation = make_consultation(patient.clinic, patient, team["doctor_membership"])
    catalog["act"].archive()
    with pytest.raises(ValidationError):
        consultation_services.add_act(consultation, act=catalog["act"])
    with clinic_context(other_clinic):
        foreign = MedicalAct.objects.create(clinic=other_clinic, name="Autre", price="1")
    with pytest.raises(ValidationError):
        consultation_services.add_act(consultation, act=foreign)


# ---------------------------------------------------------------------------
# Web
# ---------------------------------------------------------------------------


def test_doctor_requests_labs_from_consultation(client, team, patient, catalog):
    consultation = make_consultation(patient.clinic, patient, team["doctor_membership"])
    client.force_login(team["doctor"])
    url = reverse("web:lab-request-create") + f"?consultation={consultation.pk}"
    assert client.get(url).status_code == 200

    response = client.post(url, {"tests": [catalog["nfs"].pk], "is_urgent": "on"})
    assert response.status_code == 302
    request = LabRequest.objects.get(consultation=consultation)
    assert request.is_urgent
    assert request.prescriber == team["doctor_membership"]

    detail = client.get(reverse("web:consultation-detail", args=[consultation.pk]))
    assert request.reference in detail.content.decode()
    sheet = client.get(reverse("web:consultation-sheet", args=[consultation.pk]))
    assert sheet.status_code == 200
    assert "Fiche de consultation" in sheet.content.decode()


def test_results_entry_and_validation_via_web(client, team, patient, catalog):
    request = lab_request(team, patient, catalog, tests=[catalog["group"]])
    result = request.results.get()
    url = reverse("web:lab-request-detail", args=[request.pk])

    client.force_login(team["reception"])
    assert client.get(url).status_code == 200
    assert client.post(url, {f"result-{result.pk}": "A+"}).status_code == 403

    client.force_login(team["nurse"])
    response = client.post(url, {f"result-{result.pk}": "A+", "action": "validate"})
    assert response.status_code == 302
    request.refresh_from_db()
    assert request.status == ExamStatus.DONE
    printed = client.get(reverse("web:lab-request-print", args=[request.pk]))
    assert "A+" in printed.content.decode()


def test_exam_pages_are_clinic_scoped_and_role_restricted(client, team, patient, catalog):
    request = lab_request(team, patient, catalog)
    client.force_login(team["accountant"])
    assert client.get(reverse("web:lab-request-list")).status_code == 403
    client.force_login(team["rival"])
    assert (
        client.get(reverse("web:lab-request-detail", args=[request.pk])).status_code
        == 404
    )


def test_reception_invoices_exam_request(client, team, patient, catalog):
    request = lab_request(
        team, patient, catalog, prescriber=None, external_prescriber="Dr X"
    )
    client.force_login(team["reception"])
    response = client.post(
        reverse("web:invoice-from-exam", args=["laboratoire", request.pk])
    )
    assert response.status_code == 302
    request.refresh_from_db()
    assert request.invoice is not None
    assert request.invoice.amount_excl_tax == Decimal("200.00")


def test_catalog_management(client, team, catalog):
    client.force_login(team["doctor"])
    assert client.get(reverse("web:catalog-list") + "?onglet=analyses").status_code == 200
    assert client.get(reverse("web:catalog-create", args=["actes"])).status_code == 403

    client.force_login(team["admin"])
    response = client.post(
        reverse("web:catalog-create", args=["analyses"]),
        {
            "code": "crp",
            "name": "CRP",
            "sample_type": "BLOOD",
            "price": "90",
            "turnaround": "2 h",
            "notes": "",
            "params-TOTAL_FORMS": "1",
            "params-INITIAL_FORMS": "0",
            "params-MIN_NUM_FORMS": "0",
            "params-MAX_NUM_FORMS": "1000",
            "params-0-sequence": "10",
            "params-0-name": "CRP",
            "params-0-unit": "mg/L",
            "params-0-value_type": "QUANTITATIVE",
            "params-0-normal_range": "<6",
        },
    )
    assert response.status_code == 302
    test = LabTest.objects.get(code="CRP")
    assert test.parameters.get().normal_range == "<6"

    toggle = reverse("web:catalog-toggle", args=["analyses", test.pk])
    client.post(toggle)
    test.refresh_from_db()
    assert not test.is_active


def test_consultation_act_add_and_invoice_via_web(client, team, patient, catalog):
    consultation = make_consultation(patient.clinic, patient, team["doctor_membership"])
    client.force_login(team["doctor"])
    client.post(
        reverse("web:consultation-act-add", args=[consultation.pk]),
        {"act": catalog["act"].pk, "quantity": "1"},
    )
    assert consultation.acts.count() == 1

    client.force_login(team["reception"])
    response = client.post(
        reverse("web:invoice-from-consultation", args=[consultation.pk]),
        {"items": [f"consultationact-{consultation.acts.get().pk}"]},
    )
    invoice = Invoice.objects.get(consultation=consultation)
    assert response.url == reverse("web:invoice-detail", args=[invoice.pk])
    assert invoice.amount_excl_tax == Decimal("250.00")
