"""Fichiers médicaux privés : stockage hors de ``MEDIA_ROOT`` et lecture contrôlée.

Ces fichiers n'ont aucune URL directe. Chaque vue vérifie d'abord les droits
(clinique et rôle, ou lien de partage valide), puis appelle
:func:`private_file_response`.
"""

from __future__ import annotations

from django.core.files.storage import FileSystemStorage, InMemoryStorage, storages
from django.http import FileResponse, Http404

#: Dossiers privés, relatifs à la racine du stockage.
PRIVATE_FOLDERS = ("medical_records", "imaging")

#: Formats affichés par le navigateur ; les autres sont téléchargés.
INLINE_EXTENSIONS = frozenset({"jpg", "jpeg", "png", "webp", "pdf"})


class _NoPublicUrlMixin:
    def url(self, name):
        """Pas d'URL publique (vide plutôt qu'une erreur : l'admin la demande)."""
        return ""


class PrivateFileSystemStorage(_NoPublicUrlMixin, FileSystemStorage):
    """Disque local, dans ``PRIVATE_MEDIA_ROOT``."""


class PrivateInMemoryStorage(_NoPublicUrlMixin, InMemoryStorage):
    """Équivalent en mémoire pour les tests."""


def private_storage():
    """Stockage ``STORAGES["private"]``, résolu au chargement des modèles."""
    return storages["private"]


def private_file_response(file, *, basename: str) -> FileResponse:
    """Envoie un fichier privé ; les droits doivent déjà avoir été vérifiés."""
    try:
        handle = file.open("rb")
    except (FileNotFoundError, ValueError) as exc:
        raise Http404("Fichier introuvable.") from exc
    extension = file.name.rsplit(".", 1)[-1].lower()
    response = FileResponse(
        handle,
        as_attachment=extension not in INLINE_EXTENSIONS,
        filename=f"{basename}.{extension}",
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response
