"""Vues web (interface du personnel)."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.views import LoginView, LogoutView
from django.db.models import Count
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from apps.appointments.services import clinic_timezone
from apps.common.clinic import CLINIC_SESSION_KEY
from apps.common.decorators import require_clinic, require_roles
from apps.subscriptions.services import is_blocked_for

from .forms import LoginForm, MembershipForm, UserProfileForm
from .models import Clinic, Membership, OpeningHour
from .schedule import can_edit_schedule, upcoming_absences
from .services import PRACTITIONER_ROLES

WEEKDAY_CHOICES = OpeningHour._meta.get_field("weekday").choices


# ---------------------------------------------------------------------------
# Authentification
# ---------------------------------------------------------------------------


class MadaraLoginView(LoginView):
    """Connexion e-mail + mot de passe, avec mémorisation de la clinique."""

    template_name = "accounts/login.html"
    authentication_form = LoginForm
    redirect_authenticated_user = True

    def form_valid(self, form):
        super().form_valid(form)
        requested = self.request.POST.get("clinic")
        clinic = None
        if requested:
            clinic = self.request.user.clinics.filter(pk=requested).first()
        else:
            membership = self.request.user.primary_membership
            clinic = membership.clinic if membership is not None else None
        if clinic is not None:
            self.request.session[CLINIC_SESSION_KEY] = clinic.pk
        home = (
            "web:platform-home"
            if self.request.user.is_platform_staff
            else "web:dashboard"
        )
        return HttpResponseRedirect(self.get_redirect_url() or reverse(home))

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        context["clinics"] = user.clinics.all() if user.is_authenticated else []
        return context


class MadaraLogoutView(LogoutView):
    def get_success_url(self):
        return reverse("web:login")


# ---------------------------------------------------------------------------
# Cliniques
# ---------------------------------------------------------------------------


@login_required
def switch_clinic(request):
    """Change la clinique courante (session)."""
    if request.method != "POST":
        return redirect("web:dashboard")

    clinic_id = request.POST.get("clinic")
    clinic = get_object_or_404(request.user.accessible_clinics, pk=clinic_id)
    request.session[CLINIC_SESSION_KEY] = clinic.pk
    messages.success(request, _("Clinique active : %(clinic)s") % {"clinic": clinic})
    return redirect(request.POST.get("next") or reverse("web:dashboard"))


@login_required
def clinic_detail(request, slug):
    """Fiche d'une clinique, pour ses membres et le superadmin."""
    clinic = get_object_or_404(request.user.accessible_clinics, slug=slug)
    if is_blocked_for(request.user, clinic):
        # Bloquée, elle ne se consulte pas non plus depuis une autre clinique.
        raise Http404
    staff = clinic.memberships.filter(is_active=True).select_related("user")
    return render(
        request,
        "accounts/clinic_detail.html",
        {
            "clinic": clinic,
            "staff": staff,
            "doctors": staff.filter(role=Membership.Role.DOCTOR),
        },
    )


# ---------------------------------------------------------------------------
# Profil
# ---------------------------------------------------------------------------


@login_required
def profile(request):
    if request.method == "POST":
        form = UserProfileForm(request.POST, request.FILES, instance=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, _("Profil mis à jour."))
            return redirect("web:profile")
    else:
        form = UserProfileForm(instance=request.user)

    password_form = _password_form(request.user)

    return render(
        request,
        "accounts/profile.html",
        {"form": form, "password_form": password_form},
    )


def _password_form(user, data=None):
    """Sans ``autofocus`` : il ferait défiler le profil jusqu'au mot de passe."""
    form = PasswordChangeForm(user=user, data=data)
    form.fields["old_password"].widget.attrs.pop("autofocus", None)
    return form


@login_required
def change_password(request):
    form = _password_form(
        request.user, request.POST if request.method == "POST" else None
    )
    if form.is_valid() and (
        request.user.must_change_password
        and form.cleaned_data["new_password1"] == form.cleaned_data["old_password"]
    ):
        form.add_error(
            "new_password1", _("Choisissez un mot de passe différent du temporaire.")
        )
    if form.is_valid():
        form.user.must_change_password = False
        user = form.save()
        update_session_auth_hash(request, user)
        messages.success(request, _("Mot de passe modifié."))
        return redirect("web:profile")

    return render(
        request,
        "accounts/profile.html",
        {
            "form": UserProfileForm(instance=request.user),
            "password_form": form,
        },
    )


# ---------------------------------------------------------------------------
# Personnel
# ---------------------------------------------------------------------------


@login_required
@require_clinic
def staff_list(request):
    clinic = request.clinic
    memberships = (
        Membership.all_objects.filter(clinic=clinic)
        .select_related("user", "practitioner_profile")
        .order_by("is_active", "user__last_name")
    )
    role_filter = request.GET.get("role")
    if role_filter:
        memberships = memberships.filter(role=role_filter.upper())

    counts = (
        Membership.objects.filter(clinic=clinic)
        .values("role")
        .annotate(total=Count("id"))
    )
    count_by_role = {row["role"]: row["total"] for row in counts}
    role_rows = [
        (value, label, count_by_role.get(value, 0))
        for value, label in Membership.Role.choices
    ]

    return render(
        request,
        "accounts/staff_list.html",
        {
            "memberships": memberships,
            "role_filter": role_filter,
            "role_counts": count_by_role,
            "role_rows": role_rows,
        },
    )


@login_required
@require_clinic
@require_roles(Membership.Role.ADMIN)
def staff_create(request):
    form = MembershipForm(request.POST or None, clinic=request.clinic)
    if request.method == "POST" and form.is_valid():
        membership = form.save()
        messages.success(
            request,
            _("Membre du personnel enregistré : %(name)s") % {"name": membership.user},
        )
        return redirect("web:staff-detail", pk=membership.pk)

    return render(
        request,
        "accounts/staff_form.html",
        {"form": form, "membership": None, "title": _("Nouveau membre du personnel")},
    )


@login_required
@require_clinic
@require_roles(Membership.Role.ADMIN)
def staff_edit(request, pk):
    membership = get_object_or_404(
        Membership.all_objects.select_related("user"), pk=pk, clinic=request.clinic
    )
    initial = {
        "email": membership.user.email,
        "first_name": membership.user.first_name,
        "last_name": membership.user.last_name,
    }
    form = MembershipForm(
        request.POST or None,
        instance=membership,
        initial=initial,
        clinic=request.clinic,
    )
    if request.method == "POST" and form.is_valid():
        membership = form.save()
        messages.success(request, _("Fiche du personnel mise à jour."))
        return redirect("web:staff-detail", pk=membership.pk)

    return render(
        request,
        "accounts/staff_form.html",
        {
            "form": form,
            "membership": membership,
            "title": f"{membership.user} — modifier",
        },
    )


@login_required
@require_clinic
def staff_detail(request, pk):
    """Fiche d'un membre du personnel (lecture seule pour tout le personnel)."""
    membership = get_object_or_404(
        Membership.all_objects.select_related("user", "practitioner_profile"),
        pk=pk,
        clinic=request.clinic,
    )
    opening_hours = membership.opening_hours.all()

    return render(
        request,
        "accounts/staff_detail.html",
        {
            "membership": membership,
            "opening_hours": opening_hours,
            "absences": upcoming_absences(membership, clinic_timezone(request.clinic)),
            "is_practitioner": membership.role in PRACTITIONER_ROLES,
            "can_edit_schedule": can_edit_schedule(
                user=request.user,
                own_membership=request.clinic_membership,
                membership=membership,
            ),
        },
    )
