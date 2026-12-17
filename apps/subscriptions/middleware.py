"""Middleware : coupe l'accès du personnel d'une clinique bloquée."""

from __future__ import annotations

from django.shortcuts import render

from .services import VIEW_ROLES, is_blocked_for, subscription_of

#: Pages gardées : se déconnecter, changer de clinique, voir son abonnement.
ALLOWED_VIEWS = {
    "login",
    "logout",
    "profile",
    "change-password",
    "switch-clinic",
    "clinic-subscription",
    "clinic-subscription-receipt",
    "medical-record-shared",
    "medical-record-shared-document",
}


class BlockedClinicMiddleware:
    """Site web seulement ; l'API est couverte par ``ClinicContextMixin``."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = request.resolver_match
        if match.namespace != "web" or match.url_name in ALLOWED_VIEWS:
            return None
        clinic = getattr(request, "clinic", None)
        if not is_blocked_for(getattr(request, "user", None), clinic):
            return None
        membership = request.clinic_membership
        return render(
            request,
            "subscriptions/blocked.html",
            {
                "subscription": subscription_of(clinic),
                "can_view": membership is not None and membership.role in VIEW_ROLES,
            },
            status=403,
        )
