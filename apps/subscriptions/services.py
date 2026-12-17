"""Règles des abonnements : échéances, paiements et blocage d'une clinique."""

from __future__ import annotations

from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from django.utils.formats import number_format
from django.utils.translation import gettext as _

from apps.accounts.models import Clinic, Membership

from .models import Plan, Subscription, SubscriptionPayment

#: Rôles qui voient l'abonnement et ses paiements dans leur clinique.
VIEW_ROLES = (Membership.Role.ADMIN, Membership.Role.DOCTOR)


def subscription_of(clinic) -> Subscription | None:
    if clinic is None:
        return None
    return getattr(clinic, "subscription", None)


def is_blocked_for(user, clinic) -> bool:
    """L'accès est coupé à tout le personnel, jamais au superadmin."""
    if user is None or not user.is_authenticated or user.is_platform_staff:
        return False
    subscription = subscription_of(clinic)
    return subscription is not None and subscription.is_blocked


def _log(clinic, by, message: str) -> None:
    LogEntry.objects.create(
        user_id=by.pk,
        content_type=ContentType.objects.get_for_model(Clinic),
        object_id=str(clinic.pk),
        object_repr=str(clinic)[:200],
        action_flag=CHANGE,
        change_message=message,
    )


def history(clinic):
    return LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(Clinic), object_id=str(clinic.pk)
    ).select_related("user")


def _locked(clinic) -> Subscription:
    Subscription.objects.get_or_create(clinic=clinic)
    return Subscription.objects.select_for_update().get(clinic=clinic)


def period_end(start: date, months: int) -> date:
    """Dernier jour d'une période : du 10 janvier, un mois mène au 9 février."""
    index = start.year * 12 + start.month - 1 + months
    year, month = index // 12, index % 12 + 1
    last_day = monthrange(year, month)[1]
    if start.day > last_day:
        return date(year, month, last_day)
    return date(year, month, start.day) - timedelta(days=1)


def next_start(subscription: Subscription | None) -> date:
    """La période suivante prolonge l'abonnement en cours, ou repart d'aujourd'hui."""
    today = timezone.localdate()
    if subscription is None or subscription.ends_on is None:
        return today
    return max(today, subscription.ends_on + timedelta(days=1))


@transaction.atomic
def configure(clinic, *, plan: Plan | None, ends_on: date | None, by) -> Subscription:
    """Choisit la formule et l'échéance, sans paiement (essai, accord, correction)."""
    subscription = _locked(clinic)
    if (subscription.plan, subscription.ends_on) != (plan, ends_on):
        subscription.plan = plan
        subscription.ends_on = ends_on
        subscription.save(update_fields=["plan", "ends_on", "updated_at"])
        _log(
            clinic,
            by,
            _("Abonnement : %(plan)s, %(date)s")
            % {
                "plan": plan.name if plan else _("sans formule"),
                "date": _("jusqu'au %s") % f"{ends_on:%d/%m/%Y}"
                if ends_on
                else _("sans échéance"),
            },
        )
    return subscription


@transaction.atomic
def record_payment(
    clinic,
    *,
    amount,
    currency: str,
    months: int,
    starts_on: date,
    paid_on: date,
    method: str,
    reference: str = "",
    unblock: bool = False,
    by,
) -> SubscriptionPayment:
    """Enregistre un paiement reçu et repousse l'échéance."""
    subscription = _locked(clinic)
    payment = SubscriptionPayment(
        subscription=subscription,
        plan_name=subscription.plan.name if subscription.plan else "",
        amount=amount,
        currency=currency,
        method=method,
        reference=reference,
        paid_on=paid_on,
        starts_on=starts_on,
        ends_on=period_end(starts_on, months),
        previous_ends_on=subscription.ends_on,
        created_by=by,
    )
    payment.full_clean()
    payment.save()
    # Un paiement en retard pour une période passée ne raccourcit rien.
    subscription.ends_on = max(payment.ends_on, subscription.ends_on or payment.ends_on)
    subscription.save(update_fields=["ends_on", "updated_at"])
    _log(
        clinic,
        by,
        _("Paiement %(number)s : %(amount)s %(currency)s")
        % {
            "number": payment.number,
            "amount": number_format(payment.amount, 2),
            "currency": payment.currency_label,
        },
    )
    if unblock and subscription.is_blocked:
        unblock_clinic(clinic, by=by)
    return payment


def last_payment(subscription) -> SubscriptionPayment | None:
    return subscription.payments.filter(cancelled_at__isnull=True).first()


@transaction.atomic
def cancel_payment(payment: SubscriptionPayment, *, by) -> None:
    """Annule le dernier paiement (erreur de saisie) et rend l'échéance d'avant."""
    subscription = _locked(payment.subscription.clinic)
    if last_payment(subscription) != payment:
        raise ValidationError(_("Seul le dernier paiement peut être annulé."))
    payment.cancelled_at = timezone.now()
    payment.cancelled_by = by
    payment.save(update_fields=["cancelled_at", "cancelled_by", "updated_at"])
    subscription.ends_on = payment.previous_ends_on
    subscription.save(update_fields=["ends_on", "updated_at"])
    _log(
        subscription.clinic,
        by,
        _("Paiement %(number)s annulé") % {"number": payment.number},
    )


@transaction.atomic
def block_clinic(clinic, *, reason: str, by) -> None:
    subscription = _locked(clinic)
    if subscription.is_blocked:
        return
    subscription.is_blocked = True
    subscription.blocked_reason = reason
    subscription.blocked_at = timezone.now()
    subscription.save(
        update_fields=["is_blocked", "blocked_reason", "blocked_at", "updated_at"]
    )
    _log(clinic, by, _("Clinique bloquée : %(reason)s") % {"reason": reason})


@transaction.atomic
def unblock_clinic(clinic, *, by) -> None:
    subscription = _locked(clinic)
    if not subscription.is_blocked:
        return
    subscription.is_blocked = False
    subscription.blocked_reason = ""
    subscription.blocked_at = None
    subscription.save(
        update_fields=["is_blocked", "blocked_reason", "blocked_at", "updated_at"]
    )
    _log(clinic, by, _("Clinique débloquée"))


def collected_by_currency(since: date) -> list[tuple[str, Decimal]]:
    """Encaissé depuis une date, devise par devise (jamais additionnées)."""
    return list(
        SubscriptionPayment.objects.filter(cancelled_at__isnull=True, paid_on__gte=since)
        .order_by("currency")
        .values_list("currency")
        .annotate(total=Sum("amount"))
    )
