"""Vues web du catalogue des prestations et tarifs.

Un écran à onglets (actes, analyses, imagerie) ; création, modification et
archivage sont réservés à l'administration et à la comptabilité. Une analyse se
saisit avec ses paramètres et leurs valeurs normales.
"""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from apps.common.decorators import require_clinic, require_roles
from apps.common.pagination import paginate

from .forms import (
    ImagingExamForm,
    LabTestForm,
    LabTestParameterFormSet,
    MedicalActForm,
)
from .models import LabTest
from .services import CATALOG_KINDS, CATALOG_READ_ROLES, CATALOG_WRITE_ROLES

FORMS = {
    "actes": MedicalActForm,
    "analyses": LabTestForm,
    "imagerie": ImagingExamForm,
}
TITLES = {
    "actes": (_("Nouvel acte"), _("Modifier l'acte")),
    "analyses": (_("Nouvelle analyse"), _("Modifier l'analyse")),
    "imagerie": (_("Nouvel examen d'imagerie"), _("Modifier l'examen d'imagerie")),
}
TABS = [
    ("actes", _("Actes et prestations")),
    ("analyses", _("Analyses de laboratoire")),
    ("imagerie", _("Imagerie")),
]


@login_required
@require_clinic
@require_roles(*CATALOG_READ_ROLES)
def catalog_list(request):
    """Tarifs de la clinique, par onglet, avec recherche et archives."""
    kind = request.GET.get("onglet") or "actes"
    if kind not in CATALOG_KINDS:
        kind = "actes"
    model = CATALOG_KINDS[kind]
    show_archived = request.GET.get("archives") == "1"

    items = model.all_objects.filter(clinic=request.clinic, is_active=not show_archived)
    needle = (request.GET.get("q") or "").strip()
    if needle:
        items = items.filter(Q(name__icontains=needle) | Q(code__icontains=needle))
    if model is LabTest:
        items = items.annotate(param_count=Count("parameters"))
    items = items.order_by("name")

    counts = {
        key: CATALOG_KINDS[key].objects.filter(clinic=request.clinic).count()
        for key in CATALOG_KINDS
    }
    page = paginate(request, items)
    return render(
        request,
        "catalog/catalog_list.html",
        {
            "kind": kind,
            "tabs": [(key, label, counts[key]) for key, label in TABS],
            "items": page["page_obj"].object_list,
            "result_count": items.count(),
            "q": needle,
            "show_archived": show_archived,
            "can_write": _can_write(request),
            **page,
        },
    )


@login_required
@require_clinic
@require_roles(*CATALOG_WRITE_ROLES)
def catalog_create(request, kind):
    return _edit(request, kind, instance=None)


@login_required
@require_clinic
@require_roles(*CATALOG_WRITE_ROLES)
def catalog_edit(request, kind, pk):
    model = _model_or_404(kind)
    instance = get_object_or_404(model.all_objects.filter(clinic=request.clinic), pk=pk)
    return _edit(request, kind, instance=instance)


@login_required
@require_clinic
@require_roles(*CATALOG_WRITE_ROLES)
def catalog_toggle(request, kind, pk):
    """Archive ou restaure une prestation (POST uniquement)."""
    model = _model_or_404(kind)
    item = get_object_or_404(model.all_objects.filter(clinic=request.clinic), pk=pk)
    if request.method == "POST":
        if item.is_active:
            item.archive(reason=_("Retiré du catalogue"))
            messages.warning(request, _("« %(name)s » archivé.") % {"name": item.name})
        else:
            item.restore()
            messages.success(request, _("« %(name)s » restauré.") % {"name": item.name})
    return redirect(f"{reverse('web:catalog-list')}?onglet={kind}")


# ---------------------------------------------------------------------------
# Aides
# ---------------------------------------------------------------------------


def _edit(request, kind, *, instance):
    model = _model_or_404(kind)
    form_class = FORMS[kind]
    form = form_class(request.POST or None, instance=instance)
    formset = None
    if model is LabTest:
        formset = LabTestParameterFormSet(
            request.POST or None,
            instance=instance or LabTest(),
            prefix="params",
        )

    if (
        request.method == "POST"
        and form.is_valid()
        and (formset is None or formset.is_valid())
    ):
        item = form.save(commit=False)
        item.clinic = request.clinic
        item.save()
        if formset is not None:
            formset.instance = item
            formset.save()
        messages.success(request, _("« %(name)s » enregistré.") % {"name": item.name})
        return redirect(f"{reverse('web:catalog-list')}?onglet={kind}")

    title_new, title_edit = TITLES[kind]
    return render(
        request,
        "catalog/catalog_form.html",
        {
            "kind": kind,
            "form": form,
            "formset": formset,
            "item": instance,
            "title": title_edit if instance else title_new,
            "cancel_url": f"{reverse('web:catalog-list')}?onglet={kind}",
        },
    )


def _model_or_404(kind):
    model = CATALOG_KINDS.get(kind)
    if model is None:
        raise Http404
    return model


def _can_write(request) -> bool:
    if request.user.is_platform_staff:
        return True
    membership = getattr(request, "clinic_membership", None)
    return bool(membership and membership.role in CATALOG_WRITE_ROLES)
