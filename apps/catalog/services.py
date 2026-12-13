"""Règles d'accès et requêtes du catalogue des prestations."""

from __future__ import annotations

from .models import ImagingExam, LabTest, MedicalAct

#: Consultation des tarifs : toute l'équipe de la clinique.
CATALOG_READ_ROLES = ("ADMIN", "RECEPTION", "DOCTOR", "NURSE", "ACCOUNTANT")
#: Gestion des tarifs : administration de la clinique et comptabilité.
CATALOG_WRITE_ROLES = ("ADMIN", "ACCOUNTANT")

#: Onglets du catalogue : clé d'URL -> modèle.
CATALOG_KINDS = {
    "actes": MedicalAct,
    "analyses": LabTest,
    "imagerie": ImagingExam,
}


def active_acts(clinic):
    return MedicalAct.objects.filter(clinic=clinic, is_active=True)


def active_lab_tests(clinic):
    return LabTest.objects.filter(clinic=clinic, is_active=True)


def active_imaging_exams(clinic):
    return ImagingExam.objects.filter(clinic=clinic, is_active=True)


def price_list(clinic) -> list[dict]:
    """Toutes les prestations actives (libellé, prix) : aide à la saisie de facture."""
    rows = []
    for queryset in (
        active_acts(clinic),
        active_lab_tests(clinic),
        active_imaging_exams(clinic),
    ):
        rows.extend({"label": item.name, "price": item.price} for item in queryset)
    return sorted(rows, key=lambda row: row["label"].lower())
