"""Routes web du laboratoire et de l'imagerie (namespace ``web``)."""

from __future__ import annotations

from django.urls import path

from . import views


def _routes(prefix: str, kind: str, name: str):
    extra = {"kind": kind}
    return [
        path(f"{prefix}/", views.request_list, extra, name=f"{name}-list"),
        path(f"{prefix}/nouveau/", views.request_create, extra, name=f"{name}-create"),
        path(f"{prefix}/<int:pk>/", views.request_detail, extra, name=f"{name}-detail"),
        path(
            f"{prefix}/<int:pk>/statut/<str:status>/",
            views.request_status,
            extra,
            name=f"{name}-status",
        ),
        path(
            f"{prefix}/<int:pk>/imprimer/",
            views.request_print,
            extra,
            name=f"{name}-print",
        ),
    ]


urlpatterns = [
    path(
        "laboratoire/<int:pk>/prelever/",
        views.samples_collect,
        name="lab-samples-collect",
    ),
    path(
        "laboratoire/<int:pk>/etiquettes/",
        views.samples_labels,
        name="lab-samples-labels",
    ),
    path(
        "laboratoire/echantillons/<int:pk>/tube/",
        views.sample_container,
        name="lab-sample-container",
    ),
    path(
        "laboratoire/echantillons/<int:pk>/rejeter/",
        views.sample_reject,
        name="lab-sample-reject",
    ),
    path(
        "imagerie/<int:pk>/pieces/",
        views.attachment_add,
        name="imaging-attachment-add",
    ),
    path(
        "imagerie/pieces/<int:pk>/",
        views.attachment_open,
        name="imaging-attachment",
    ),
    path(
        "imagerie/pieces/<int:pk>/retirer/",
        views.attachment_remove,
        name="imaging-attachment-remove",
    ),
    *_routes("laboratoire", "laboratoire", "lab-request"),
    *_routes("imagerie", "imagerie", "imaging-request"),
]
