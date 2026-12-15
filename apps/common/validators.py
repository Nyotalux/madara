"""Validateurs réutilisables."""

from __future__ import annotations

from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

EXTENSION_ERROR = _("Type de fichier non autorisé : %(extensions)s")
SIZE_ERROR = _("Fichier trop volumineux : maximum %(size)s Mo.")


def validate_document_file(uploaded_file):
    """Vérifie extension et taille des pièces jointes (scans, ordonnances...)."""
    _validate_file(
        uploaded_file,
        allowed=settings.UPLOAD_ALLOWED_EXTENSIONS,
        max_size_mb=settings.MAX_UPLOAD_SIZE_MB,
    )


def validate_imaging_file(uploaded_file):
    """Pièces d'imagerie : DICOM accepté en plus, avec un plafond plus élevé."""
    _validate_file(
        uploaded_file,
        allowed=settings.IMAGING_ALLOWED_EXTENSIONS,
        max_size_mb=settings.MAX_IMAGING_UPLOAD_SIZE_MB,
    )


def _validate_file(uploaded_file, *, allowed, max_size_mb):
    name = getattr(uploaded_file, "name", "") or ""
    extension = name.rsplit(".", 1)[-1].lower() if "." in name else ""

    if extension not in allowed:
        raise ValidationError(EXTENSION_ERROR, params={"extensions": ", ".join(allowed)})

    max_bytes = max_size_mb * 1024 * 1024
    size = getattr(uploaded_file, "size", None)
    if size is not None and size > max_bytes:
        raise ValidationError(SIZE_ERROR, params={"size": max_size_mb})
