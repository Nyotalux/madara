"""Routes web de l'app ``accounts`` (namespace ``web``)."""

from __future__ import annotations

from django.urls import path

from . import platform_views, views

urlpatterns = [
    path("connexion/", views.MadaraLoginView.as_view(), name="login"),
    path("deconnexion/", views.MadaraLogoutView.as_view(), name="logout"),
    path("clinique/switch/", views.switch_clinic, name="switch-clinic"),
    path("cliniques/<slug:slug>/", views.clinic_detail, name="clinic-detail"),
    path("profil/", views.profile, name="profile"),
    path("profil/mot-de-passe/", views.change_password, name="change-password"),
    path("personnel/", views.staff_list, name="staff-list"),
    path("personnel/nouveau/", views.staff_create, name="staff-create"),
    path("personnel/<int:pk>/", views.staff_detail, name="staff-detail"),
    path("personnel/<int:pk>/modifier/", views.staff_edit, name="staff-edit"),
    # --- Espace superadmin
    path("plateforme/", platform_views.platform_home, name="platform-home"),
    path("plateforme/comptes/", platform_views.user_list, name="platform-users"),
    path(
        "plateforme/comptes/nouveau/",
        platform_views.user_create,
        name="platform-user-create",
    ),
    path(
        "plateforme/comptes/<int:pk>/",
        platform_views.user_detail,
        name="platform-user",
    ),
    path(
        "plateforme/comptes/<int:pk>/mot-de-passe/",
        platform_views.user_reset_password,
        name="platform-user-reset",
    ),
    path(
        "plateforme/comptes/<int:pk>/etat/",
        platform_views.user_toggle,
        name="platform-user-toggle",
    ),
    path(
        "plateforme/comptes/<int:pk>/acces/",
        platform_views.access_add,
        name="platform-access-add",
    ),
    path(
        "plateforme/comptes/<int:pk>/acces/<int:membership_pk>/",
        platform_views.access_update,
        name="platform-access-update",
    ),
    path("plateforme/cliniques/", platform_views.clinic_list, name="platform-clinics"),
    path(
        "plateforme/cliniques/nouveau/",
        platform_views.clinic_edit,
        name="platform-clinic-create",
    ),
    path(
        "plateforme/cliniques/<int:pk>/",
        platform_views.clinic_edit,
        name="platform-clinic-edit",
    ),
    path(
        "plateforme/cliniques/<int:pk>/ouvrir/",
        platform_views.clinic_open,
        name="platform-clinic-open",
    ),
]
