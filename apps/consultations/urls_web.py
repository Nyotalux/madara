"""Routes web des consultations et ordonnances (namespace ``web``)."""

from __future__ import annotations

from django.urls import path

from . import calendar_views, views

urlpatterns = [
    path("consultations/", views.consultation_list, name="consultation-list"),
    path(
        "consultations/calendrier/",
        calendar_views.consultation_calendar,
        name="consultation-calendar",
    ),
    path(
        "consultations/calendrier/notes/",
        calendar_views.day_note_add,
        name="consultation-day-note",
    ),
    path(
        "consultations/calendrier/notes/<int:pk>/retirer/",
        calendar_views.day_note_delete,
        name="consultation-day-note-delete",
    ),
    path(
        "consultations/calendrier/taux/",
        calendar_views.day_rate_set,
        name="consultation-day-rate",
    ),
    path("consultations/nouveau/", views.consultation_start, name="consultation-create"),
    path(
        "consultations/<int:pk>/",
        views.consultation_detail,
        name="consultation-detail",
    ),
    path(
        "consultations/<int:pk>/modifier/",
        views.consultation_edit,
        name="consultation-edit",
    ),
    path(
        "consultations/<int:pk>/terminer/",
        views.consultation_complete,
        name="consultation-complete",
    ),
    path(
        "consultations/<int:pk>/annuler/",
        views.consultation_cancel,
        name="consultation-cancel",
    ),
    path(
        "consultations/<int:pk>/ordonnance/",
        views.prescription_create,
        name="prescription-create",
    ),
    path(
        "consultations/<int:pk>/fiche/",
        views.consultation_sheet,
        name="consultation-sheet",
    ),
    path("consultations/<int:pk>/actes/", views.act_add, name="consultation-act-add"),
    path(
        "consultations/actes/<int:pk>/retirer/",
        views.act_remove,
        name="consultation-act-remove",
    ),
    path("ordonnances/", views.prescription_list, name="prescription-list"),
    path(
        "ordonnances/<int:pk>/imprimer/",
        views.prescription_print,
        name="prescription-print",
    ),
    # Démarrage depuis la salle d'attente : le rendez-vous porte la consultation.
    path(
        "rendez-vous/<int:pk>/consultation/",
        views.consultation_start,
        name="consultation-start",
    ),
]
