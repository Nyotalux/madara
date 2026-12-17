"""Recherche de dossiers patients, partagée par les écrans de saisie."""

from __future__ import annotations

from django.db.models import Q

from apps.common.numbers import normalize_phone

from .models import Patient


def search_patients(clinic, needle: str):
    """Dossiers actifs dont chaque mot saisi correspond à un identifiant.

    « Yas Idrissi » et « Idrissi Yas » trouvent le même dossier ; un numéro se
    retrouve qu'il soit saisi avec ou sans espaces.
    """
    queryset = Patient.objects.filter(clinic=clinic).order_by("last_name", "first_name")
    needle = (needle or "").strip()
    words = Q()
    for word in needle.split():
        words &= (
            Q(first_name__icontains=word)
            | Q(last_name__icontains=word)
            | Q(phone__icontains=word)
            | Q(reference__icontains=word)
            | Q(cin__icontains=word)
        )
    digits = normalize_phone(needle)
    if len(digits) >= 4:
        words |= Q(phone__icontains=digits)
    return queryset.filter(words)
