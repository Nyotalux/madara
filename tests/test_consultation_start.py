"""Démarrer une consultation : trouver un patient par son nom, ou le créer."""

from __future__ import annotations

import pytest
from django.urls import reverse

from apps.consultations.models import Consultation
from apps.patients.models import Patient

pytestmark = pytest.mark.django_db

START = "web:consultation-create"


@pytest.fixture
def patient(clinic):
    return Patient.objects.create(
        clinic=clinic, first_name="Yas", last_name="Idrissi", phone="+212612345678"
    )


@pytest.fixture
def web(client, doctor):
    client.force_login(doctor)
    return client


@pytest.mark.parametrize(
    "needle", ["", "yas", "Yas Idrissi", "idrissi yas", "+212 612 34 56 78"]
)
def test_le_patient_est_propose(web, patient, other_clinic, needle):
    Patient.objects.create(clinic=other_clinic, first_name="Yas", last_name="Ailleurs")
    response = web.get(reverse("web:patient-picker"), {"q": needle})
    assert response.context["patients"] == [patient]
    assert "Idrissi Yas" in response.content.decode()


def test_aucun_resultat_propose_un_nouveau_dossier(web, patient):
    html = web.get(reverse("web:patient-picker"), {"q": "Zola <b>"}).content.decode()
    assert "Aucun patient trouvé" in html
    assert 'data-new-patient="Zola &lt;b&gt;"' in html
    assert "<b>" not in html


def test_demarrer_avec_un_patient_choisi(web, patient):
    page = web.get(reverse(START), {"patient": patient.pk})
    assert page.context["selected_patient"] == patient
    web.post(reverse(START), {"patient": patient.pk, "kind": "FIRST"})
    assert Consultation.objects.get().patient == patient


def test_un_nom_ecrit_sans_choix_ne_demarre_rien(web, patient):
    response = web.post(reverse(START), {"q": "Idrissi", "kind": "FIRST"})
    html = response.content.decode()
    assert "Choisissez un patient dans la liste" in html
    assert 'value="Idrissi"' in html
    assert not Consultation.objects.exists()


def test_creer_le_patient_et_demarrer(web, clinic):
    data = {"create_patient": "1", "kind": "FIRST", "new-last_name": "Zola"}
    response = web.post(reverse(START), data)
    assert response.context["new_patient_form"].errors["first_name"]
    assert not Patient.objects.exists()

    web.post(reverse(START), {**data, "new-first_name": "Ama"})
    patient = Consultation.objects.get().patient
    assert (patient.display_name, patient.clinic) == ("Zola Ama", clinic)
    assert patient.reference


def test_pas_de_dossier_si_la_consultation_est_refusee(web, monkeypatch):
    from django.core.exceptions import ValidationError

    def refuse(**_kwargs):
        raise ValidationError("Refusé")

    monkeypatch.setattr("apps.consultations.services.start_consultation", refuse)
    data = {"create_patient": "1", "kind": "FIRST", "new-last_name": "Zola"}
    response = web.post(reverse(START), {**data, "new-first_name": "Ama"})
    assert "Refusé" in response.content.decode()
    assert not Patient.objects.exists()
