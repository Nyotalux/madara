"""Décorateurs et aides pour les vues web (exigence de clinique, rôles)."""

from __future__ import annotations

from functools import wraps

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.utils.translation import gettext_lazy as _


def require_clinic(view):
    """Exige une clinique active.

    Sans clinique, l'administrateur plateforme va choisir laquelle ouvrir ; un
    autre compte voit une page d'explication (le renvoyer à la connexion
    bouclerait, puisqu'il est déjà connecté).
    """

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not getattr(request, "clinic", None):
            if request.user.is_platform_staff:
                messages.warning(request, _("Ouvrez une clinique pour continuer."))
                return redirect("web:platform-home")
            return render(request, "accounts/no_clinic.html", status=403)
        return view(request, *args, **kwargs)

    return wrapper


def require_platform_staff(view):
    """Réserve la vue aux administrateurs de la plateforme (superadmin)."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_platform_staff:
            raise PermissionDenied(_("Réservé à l'administrateur de la plateforme."))
        return view(request, *args, **kwargs)

    return wrapper


def require_roles(*roles):
    """Autorise uniquement les rôles indiqués dans la clinique courante."""

    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            user = request.user
            if user.is_platform_staff:
                return view(request, *args, **kwargs)
            membership = getattr(request, "clinic_membership", None)
            if membership is None or membership.role not in roles:
                raise PermissionDenied(_("Accès refusé pour votre rôle."))
            return view(request, *args, **kwargs)

        wrapper.required_roles = roles
        return wrapper

    return decorator
