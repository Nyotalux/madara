"""Routes web du catalogue des prestations (namespace ``web``)."""

from __future__ import annotations

from django.urls import path

from . import views

urlpatterns = [
    path("tarifs/", views.catalog_list, name="catalog-list"),
    path("tarifs/<str:kind>/nouveau/", views.catalog_create, name="catalog-create"),
    path("tarifs/<str:kind>/<int:pk>/modifier/", views.catalog_edit, name="catalog-edit"),
    path(
        "tarifs/<str:kind>/<int:pk>/archiver/",
        views.catalog_toggle,
        name="catalog-toggle",
    ),
]
