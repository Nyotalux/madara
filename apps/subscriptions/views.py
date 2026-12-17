"""Abonnements : gestion par le superadmin, consultation par la clinique."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from apps.accounts.models import Clinic
from apps.common import currencies
from apps.common.decorators import (
    require_clinic,
    require_platform_staff,
    require_roles,
)

from . import services
from .forms import BlockForm, PaymentForm, PlanForm, SubscriptionForm
from .models import Plan, Subscription, SubscriptionPayment

#: Filtre « sans abonnement », en plus des états d'un abonnement.
NONE = "NONE"


# ---------------------------------------------------------------------------
# Superadmin
# ---------------------------------------------------------------------------


@login_required
@require_platform_staff
def subscription_list(request):
    """Toutes les cliniques et l'état de leur abonnement."""
    clinics = list(
        Clinic.objects.filter(is_active=True)
        .select_related("subscription__plan")
        .order_by("name")
    )
    counts = dict.fromkeys([*Subscription.State.values, NONE], 0)
    for clinic in clinics:
        subscription = services.subscription_of(clinic)
        clinic.state = subscription.state if subscription else NONE
        counts[clinic.state] += 1
    selected = request.GET.get("etat", "")
    if selected in counts:
        clinics = [clinic for clinic in clinics if clinic.state == selected]
    month_start = timezone.localdate().replace(day=1)
    return render(
        request,
        "subscriptions/platform_list.html",
        {
            "clinics": clinics,
            "selected": selected,
            "tabs": [
                (value, label, counts[value])
                for value, label in [
                    *Subscription.State.choices,
                    (NONE, _("Sans abonnement")),
                ]
            ],
            "total": sum(counts.values()),
            "collected": [
                (total, currencies.symbol(code))
                for code, total in services.collected_by_currency(month_start)
            ],
            "has_plans": Plan.objects.filter(is_active=True).exists(),
        },
    )


def _render_detail(request, clinic, **forms):
    subscription = Subscription.objects.filter(clinic=clinic).first()
    return render(
        request,
        "subscriptions/platform_detail.html",
        {
            "clinic": clinic,
            "subscription": subscription,
            "payments": subscription.payments.all() if subscription else [],
            "last_payment": (
                services.last_payment(subscription) if subscription else None
            ),
            "form": SubscriptionForm(instance=subscription),
            "payment_form": PaymentForm(subscription=subscription),
            "block_form": BlockForm(),
            "history": services.history(clinic)[:15],
            **forms,
        },
    )


@login_required
@require_platform_staff
def subscription_detail(request, pk: int):
    """Abonnement d'une clinique : formule, paiements, blocage."""
    clinic = get_object_or_404(Clinic, pk=pk)
    if request.method != "POST":
        return _render_detail(request, clinic)
    form = SubscriptionForm(
        request.POST, instance=Subscription.objects.filter(clinic=clinic).first()
    )
    if not form.is_valid():
        return _render_detail(request, clinic, form=form)
    services.configure(clinic, by=request.user, **form.cleaned_data)
    messages.success(request, _("Abonnement enregistré."))
    return redirect("web:platform-subscription", pk=clinic.pk)


@login_required
@require_platform_staff
@require_POST
def payment_add(request, pk: int):
    clinic = get_object_or_404(Clinic, pk=pk)
    form = PaymentForm(
        request.POST, subscription=Subscription.objects.filter(clinic=clinic).first()
    )
    if not form.is_valid():
        return _render_detail(request, clinic, payment_form=form)
    payment = services.record_payment(clinic, by=request.user, **form.cleaned_data)
    messages.success(
        request,
        _("Paiement %(number)s enregistré : période jusqu'au %(date)s.")
        % {"number": payment.number, "date": f"{payment.ends_on:%d/%m/%Y}"},
    )
    return redirect("web:platform-subscription", pk=clinic.pk)


@login_required
@require_platform_staff
@require_POST
def payment_cancel(request, pk: int, payment_pk: int):
    payment = get_object_or_404(
        SubscriptionPayment, pk=payment_pk, subscription__clinic_id=pk
    )
    try:
        services.cancel_payment(payment, by=request.user)
    except ValidationError as error:
        messages.error(request, " ".join(error.messages))
    else:
        messages.success(request, _("Paiement annulé, échéance précédente rétablie."))
    return redirect("web:platform-subscription", pk=pk)


@login_required
@require_platform_staff
@require_POST
def clinic_block(request, pk: int):
    """Coupe l'accès de tout le personnel de la clinique."""
    clinic = get_object_or_404(Clinic, pk=pk)
    form = BlockForm(request.POST)
    if not form.is_valid():
        return _render_detail(request, clinic, block_form=form)
    services.block_clinic(clinic, reason=form.cleaned_data["reason"], by=request.user)
    messages.success(request, _("%(clinic)s est bloquée.") % {"clinic": clinic.name})
    return redirect("web:platform-subscription", pk=clinic.pk)


@login_required
@require_platform_staff
@require_POST
def clinic_unblock(request, pk: int):
    clinic = get_object_or_404(Clinic, pk=pk)
    services.unblock_clinic(clinic, by=request.user)
    messages.success(request, _("%(clinic)s est débloquée.") % {"clinic": clinic.name})
    return redirect("web:platform-subscription", pk=clinic.pk)


@login_required
@require_platform_staff
def plan_list(request):
    return render(request, "subscriptions/plan_list.html", {"plans": Plan.objects.all()})


@login_required
@require_platform_staff
def plan_edit(request, pk: int | None = None):
    """Création (sans ``pk``) ou modification d'une formule."""
    plan = get_object_or_404(Plan, pk=pk) if pk else None
    form = PlanForm(request.POST or None, instance=plan)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Formule enregistrée."))
        return redirect("web:platform-plans")
    return render(request, "subscriptions/plan_form.html", {"form": form, "plan": plan})


# ---------------------------------------------------------------------------
# Clinique (administrateur et médecins)
# ---------------------------------------------------------------------------


@login_required
@require_clinic
@require_roles(*services.VIEW_ROLES)
def clinic_subscription(request):
    """Abonnement de la clinique, en lecture seule ; visible même bloquée."""
    subscription = services.subscription_of(request.clinic)
    return render(
        request,
        "subscriptions/clinic_detail.html",
        {
            "subscription": subscription,
            "payments": (
                subscription.payments.filter(cancelled_at__isnull=True)
                if subscription
                else []
            ),
        },
    )


@login_required
def receipt(request, pk: int):
    """Reçu imprimable : le superadmin, l'administrateur et les médecins."""
    payment = get_object_or_404(
        SubscriptionPayment.objects.select_related("subscription__clinic"), pk=pk
    )
    if not request.user.is_platform_staff:
        membership = getattr(request, "clinic_membership", None)
        if (
            membership is None
            or membership.role not in services.VIEW_ROLES
            or membership.clinic_id != payment.subscription.clinic_id
            or payment.cancelled_at
        ):
            raise Http404
    return render(
        request,
        "subscriptions/receipt.html",
        {"payment": payment, "clinic": payment.subscription.clinic},
    )
