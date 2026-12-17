"""Middleware : mot de passe temporaire à remplacer avant toute navigation."""

from __future__ import annotations

from django.shortcuts import redirect

ALLOWED_VIEWS = {"web:change-password", "web:logout", "web:login"}


class TemporaryPasswordMiddleware:
    """Renvoie vers le choix d'un mot de passe tant qu'il est temporaire."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated or not user.must_change_password:
            return None
        if request.resolver_match.view_name in ALLOWED_VIEWS:
            return None
        return redirect("web:change-password")
