"""Routes web des abonnements (namespace ``web``)."""

from __future__ import annotations

from django.urls import path

from . import views

urlpatterns = [
    path("abonnement/", views.clinic_subscription, name="clinic-subscription"),
    path("abonnement/recus/<int:pk>/", views.receipt, name="clinic-subscription-receipt"),
    # --- Superadmin
    path(
        "plateforme/abonnements/",
        views.subscription_list,
        name="platform-subscriptions",
    ),
    path("plateforme/abonnements/formules/", views.plan_list, name="platform-plans"),
    path(
        "plateforme/abonnements/formules/nouveau/",
        views.plan_edit,
        name="platform-plan-create",
    ),
    path(
        "plateforme/abonnements/formules/<int:pk>/",
        views.plan_edit,
        name="platform-plan-edit",
    ),
    path(
        "plateforme/abonnements/<int:pk>/",
        views.subscription_detail,
        name="platform-subscription",
    ),
    path(
        "plateforme/abonnements/<int:pk>/paiements/",
        views.payment_add,
        name="platform-subscription-pay",
    ),
    path(
        "plateforme/abonnements/<int:pk>/paiements/<int:payment_pk>/annuler/",
        views.payment_cancel,
        name="platform-subscription-pay-cancel",
    ),
    path(
        "plateforme/abonnements/<int:pk>/bloquer/",
        views.clinic_block,
        name="platform-subscription-block",
    ),
    path(
        "plateforme/abonnements/<int:pk>/debloquer/",
        views.clinic_unblock,
        name="platform-subscription-unblock",
    ),
]
