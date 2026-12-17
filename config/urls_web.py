"""Routage web unique, namespace « web ».

Django ne fusionne pas deux modules déclarant le même ``app_name`` : toutes les
applications contribute ici, et une seule fois, au namespace ``web``.
Les modules ``apps/<app>/urls_web.py`` exposent une simple liste de ``urlpatterns``.
"""

from __future__ import annotations

from django.urls import include, path

app_name = "web"

urlpatterns = [
    # --- Comptes, cliniques et personnel
    path("", include("apps.accounts.urls_web")),
    # --- Abonnements des cliniques
    path("", include("apps.subscriptions.urls_web")),
    # --- Tableau de bord (jalon 1)
    path("", include("apps.dashboard.urls_web")),
    # --- Dossiers patients (jalon 2)
    path("", include("apps.patients.urls_web")),
    # --- Agenda et rendez-vous (jalon 3)
    path("", include("apps.appointments.urls_web")),
    # --- Consultations et ordonnances (jalon 4)
    path("", include("apps.consultations.urls_web")),
    # --- Dossier médical (jalon 4)
    path("", include("apps.medical_records.urls_web")),
    # --- Notifications et rappels (jalon 5)
    path("", include("apps.notifications.urls_web")),
    # --- Facturation (jalon 6)
    path("", include("apps.billing.urls_web")),
    # --- Stock (jalon 6)
    path("", include("apps.inventory.urls_web")),
    # --- Salaires (jalon 6)
    path("", include("apps.payroll.urls_web")),
    # --- Catalogue des prestations et tarifs
    path("", include("apps.catalog.urls_web")),
    # --- Laboratoire et imagerie
    path("", include("apps.diagnostics.urls_web")),
]
