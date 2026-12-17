"""Espace superadmin : comptes, mots de passe et cliniques de la plateforme."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext_lazy as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from apps.common.clinic import CLINIC_SESSION_KEY
from apps.common.decorators import require_platform_staff
from apps.common.pagination import paginate
from apps.subscriptions.forms import ClinicSetupForm
from apps.subscriptions.services import configure

from . import services
from .models import Clinic, Membership, User
from .platform_forms import (
    AccessForm,
    AccountFilterForm,
    AccountForm,
    ClinicForm,
    MembershipAccessForm,
)


def _open_access():
    """Accès ouverts du compte, à brancher dans ``Exists``."""
    return Membership.all_objects.filter(
        user=OuterRef("pk"), is_active=True, clinic__is_active=True
    )


def _orphans():
    return User.objects.filter(is_active=True, is_platform_staff=False).filter(
        ~Exists(_open_access())
    )


def _clinics():
    return (
        Clinic.objects.select_related("subscription")
        .annotate(
            staff_total=Count(
                "memberships", filter=Q(memberships__is_active=True), distinct=True
            ),
            patient_total=Count(
                "patients_patient_rel",
                filter=Q(patients_patient_rel__is_active=True),
                distinct=True,
            ),
        )
        .order_by("-is_active", "name")
    )


@login_required
@require_platform_staff
def platform_home(request):
    """Vue d'ensemble : cliniques, comptes, points à traiter."""
    users = User.objects.all()
    return render(
        request,
        "platform/home.html",
        {
            "clinics": _clinics(),
            "stats": {
                "clinics": Clinic.objects.filter(is_active=True).count(),
                "users": users.filter(is_active=True).count(),
                "temporary": users.filter(
                    is_active=True, must_change_password=True
                ).count(),
                "orphans": _orphans().count(),
            },
            "recent_users": users.order_by("-date_joined").prefetch_related(
                "membership_set__clinic"
            )[:6],
        },
    )


# ---------------------------------------------------------------------------
# Comptes
# ---------------------------------------------------------------------------


@login_required
@require_platform_staff
def user_list(request):
    form = AccountFilterForm(request.GET or None)
    users = User.objects.prefetch_related("membership_set__clinic")
    if form.is_valid():
        data = form.cleaned_data
        for word in data["q"].split():
            users = users.filter(
                Q(first_name__icontains=word)
                | Q(last_name__icontains=word)
                | Q(email__icontains=word)
                | Q(phone__icontains=word)
            )
        if data["role"] == "PLATFORM":
            users = users.filter(is_platform_staff=True)
        elif data["role"] or data["clinic"]:
            access = Membership.all_objects.filter(user=OuterRef("pk"), is_active=True)
            if data["role"]:
                access = access.filter(role=data["role"])
            if data["clinic"]:
                access = access.filter(clinic=data["clinic"])
            users = users.filter(Exists(access))
        if data["role"] == "PLATFORM" and data["clinic"]:
            users = users.filter(membership_set__clinic=data["clinic"]).distinct()
        if data["state"] in ("active", "inactive"):
            users = users.filter(is_active=data["state"] == "active")
        elif data["state"] == "temporary":
            users = users.filter(must_change_password=True)
        elif data["state"] == "orphan":
            users = users.filter(pk__in=_orphans().values("pk"))
    page = paginate(request, users.order_by("last_name", "first_name", "pk"))
    return render(
        request,
        "platform/user_list.html",
        {"form": form, "users": page["page_obj"].object_list, **page},
    )


@login_required
@require_platform_staff
@never_cache
def user_create(request):
    form = AccountForm(request.POST or None)
    platform = request.method == "POST" and "is_platform_staff" in request.POST
    access = AccessForm(request.POST or None, optional=platform)
    if request.method == "POST" and all([form.is_valid(), access.is_valid()]):
        with transaction.atomic():
            user, password = services.create_account(by=request.user, **form.cleaned_data)
            if access.cleaned_data["clinic"]:
                services.save_membership(
                    by=request.user, user=user, **_access_data(access)
                )
        return _show_password(request, user, password, created=True)
    return render(request, "platform/user_create.html", {"form": form, "access": access})


@login_required
@require_platform_staff
def user_detail(request, pk: int):
    """Fiche d'un compte : identité, accès aux cliniques, historique."""
    user = get_object_or_404(User, pk=pk)
    form = AccountForm(request.POST or None, instance=user, editor=request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        if form.changed_data:
            labels = ", ".join(str(form.fields[n].label) for n in form.changed_data)
            services.log_account_action(
                by=request.user, user=user, message=_("Modifié : %s") % labels
            )
        messages.success(request, _("Compte mis à jour."))
        return redirect("web:platform-user", pk=user.pk)
    return _render_user(request, user, form=form)


def _render_user(request, user, *, form=None, bound=None, access=None):
    # Relu en base : un formulaire invalide a pu modifier l'instance en mémoire.
    account = User.objects.get(pk=user.pk)
    memberships = [
        (
            membership,
            bound
            if bound is not None and bound.prefix == f"access-{membership.pk}"
            else MembershipAccessForm(membership=membership),
        )
        for membership in Membership.all_objects.filter(user=user)
        .select_related("clinic", "practitioner_profile")
        .order_by("clinic__name")
    ]
    return render(
        request,
        "platform/user_detail.html",
        {
            "account": account,
            "form": form or AccountForm(instance=account, editor=request.user),
            "memberships": memberships,
            "access": access or AccessForm(exclude_user=user),
            "history": services.account_history(user)[:15],
            "is_self": user.pk == request.user.pk,
        },
    )


def _access_data(form) -> dict:
    data = form.cleaned_data
    return {
        "clinic": data["clinic"],
        "role": data["role"],
        "specialty": data["specialty"],
        "license_number": data["license_number"],
    }


@login_required
@require_platform_staff
@require_POST
def access_add(request, pk: int):
    """Ouvre à ce compte l'accès à une clinique de plus."""
    user = get_object_or_404(User, pk=pk)
    form = AccessForm(request.POST, exclude_user=user)
    if not form.is_valid():
        return _render_user(request, user, access=form)
    services.save_membership(by=request.user, user=user, **_access_data(form))
    messages.success(request, _("Accès ajouté."))
    return redirect("web:platform-user", pk=user.pk)


@login_required
@require_platform_staff
@require_POST
def access_update(request, pk: int, membership_pk: int):
    """Change le rôle d'un accès, le suspend ou le rouvre."""
    user = get_object_or_404(User, pk=pk)
    membership = get_object_or_404(Membership.all_objects, pk=membership_pk, user=user)
    form = MembershipAccessForm(request.POST, membership=membership)
    if not form.is_valid():
        return _render_user(request, user, bound=form)
    services.save_membership(
        by=request.user, user=user, clinic=membership.clinic, **form.cleaned_data
    )
    messages.success(request, _("Accès mis à jour."))
    return redirect("web:platform-user", pk=user.pk)


@login_required
@require_platform_staff
@require_POST
def user_toggle(request, pk: int):
    """Désactive ou réactive un compte (jamais de suppression)."""
    user = get_object_or_404(User, pk=pk)
    activate = request.POST.get("active") == "1"
    try:
        services.set_account_active(user, activate, by=request.user)
    except ValidationError as error:
        messages.error(request, " ".join(error.messages))
    else:
        messages.success(
            request, _("Compte réactivé.") if activate else _("Compte désactivé.")
        )
    return redirect("web:platform-user", pk=user.pk)


@login_required
@require_platform_staff
@never_cache
def user_reset_password(request, pk: int):
    """Confirme puis génère un mot de passe temporaire, affiché une seule fois."""
    user = get_object_or_404(User, pk=pk)
    if user.pk == request.user.pk:
        messages.info(request, _("Changez votre propre mot de passe ici."))
        return redirect("web:profile")
    if request.method == "POST":
        password = services.reset_password(user, by=request.user)
        return _show_password(request, user, password)
    return render(request, "platform/user_reset.html", {"account": user})


def _show_password(request, user, password, *, created=False):
    return render(
        request,
        "platform/user_password.html",
        {"account": user, "password": password, "created": created},
    )


# ---------------------------------------------------------------------------
# Cliniques
# ---------------------------------------------------------------------------


@login_required
@require_platform_staff
def clinic_list(request):
    return render(request, "platform/clinic_list.html", {"clinics": _clinics()})


@login_required
@require_platform_staff
@never_cache
def clinic_create(request):
    """Nouvelle clinique, avec son abonnement et son premier administrateur."""
    form = ClinicForm(request.POST or None, request.FILES or None)
    setup = ClinicSetupForm(request.POST or None)
    if request.method == "POST" and all([form.is_valid(), setup.is_valid()]):
        account = setup.admin_account()
        with transaction.atomic():
            clinic = form.save()
            configure(
                clinic,
                plan=setup.cleaned_data["plan"],
                ends_on=setup.cleaned_data["ends_on"],
                by=request.user,
            )
            if account:
                user, password = services.create_account(by=request.user, **account)
                services.save_membership(
                    by=request.user,
                    user=user,
                    clinic=clinic,
                    role=Membership.Role.ADMIN,
                )
        messages.success(request, _("Clinique créée : %(name)s.") % {"name": clinic.name})
        if account:
            return _show_password(request, user, password, created=True)
        return redirect("web:platform-subscription", pk=clinic.pk)
    return render(
        request,
        "platform/clinic_form.html",
        {"form": form, "setup": setup, "clinic": None},
    )


@login_required
@require_platform_staff
def clinic_edit(request, pk: int):
    clinic = get_object_or_404(Clinic, pk=pk)
    form = ClinicForm(request.POST or None, request.FILES or None, instance=clinic)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        messages.success(
            request, _("Clinique enregistrée : %(name)s.") % {"name": saved.name}
        )
        return redirect("web:platform-clinics")
    return render(request, "platform/clinic_form.html", {"form": form, "clinic": clinic})


@login_required
@require_platform_staff
@require_POST
def clinic_open(request, pk: int):
    """Entre dans une clinique avec les droits de la plateforme."""
    clinic = get_object_or_404(Clinic, pk=pk, is_active=True)
    request.session[CLINIC_SESSION_KEY] = clinic.pk
    return redirect("web:dashboard")
