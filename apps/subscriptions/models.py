"""Abonnements : formules, échéance et blocage par clinique, paiements reçus.

Une échéance dépassée n'interrompt rien : seul le superadmin bloque une clinique.
L'application enregistre les paiements reçus, elle n'en prélève aucun.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone
from django.utils.formats import number_format
from django.utils.translation import gettext_lazy as _

from apps.common import currencies
from apps.common.models import TimeStampedModel

#: Nombre de jours avant l'échéance où la clinique est prévenue.
ENDING_SOON_DAYS = 7


class Plan(TimeStampedModel):
    """Formule proposée aux cliniques : un prix pour une durée."""

    name = models.CharField(_("nom"), max_length=80, unique=True)
    description = models.CharField(_("description"), max_length=255, blank=True)
    price = models.DecimalField(
        _("prix"),
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0"))],
    )
    currency = models.CharField(_("devise"), max_length=8, default="USD")
    months = models.PositiveSmallIntegerField(
        _("durée (mois)"),
        default=1,
        validators=[MinValueValidator(1), MaxValueValidator(60)],
    )
    is_active = models.BooleanField(_("proposée"), default=True)

    class Meta:
        verbose_name = _("formule")
        verbose_name_plural = _("formules")
        ordering = ["months", "price"]

    def __str__(self):
        return f"{self.name} — {number_format(self.price, 2)} {self.currency_label} / {self.months} mois"

    @property
    def currency_label(self) -> str:
        return currencies.symbol(self.currency)


class Subscription(TimeStampedModel):
    """Abonnement d'une clinique ; ``ends_on`` vide : sans échéance."""

    class State(models.TextChoices):
        BLOCKED = "BLOCKED", _("Bloqué")
        EXPIRED = "EXPIRED", _("Échu")
        ENDING = "ENDING", _("Bientôt échu")
        ACTIVE = "ACTIVE", _("Actif")

    clinic = models.OneToOneField(
        "accounts.Clinic",
        verbose_name=_("clinique"),
        on_delete=models.CASCADE,
        related_name="subscription",
    )
    plan = models.ForeignKey(
        Plan,
        verbose_name=_("formule"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="subscriptions",
    )
    ends_on = models.DateField(_("valable jusqu'au"), null=True, blank=True)
    is_blocked = models.BooleanField(_("bloqué"), default=False)
    blocked_reason = models.CharField(_("motif du blocage"), max_length=255, blank=True)
    blocked_at = models.DateTimeField(_("bloqué le"), null=True, blank=True)

    class Meta:
        verbose_name = _("abonnement")
        verbose_name_plural = _("abonnements")

    def __str__(self):
        return f"{self.clinic} ({self.state_label})"

    @property
    def state(self) -> str:
        if self.is_blocked:
            return self.State.BLOCKED
        today = timezone.localdate()
        if self.ends_on is None or self.ends_on > today + timedelta(
            days=ENDING_SOON_DAYS
        ):
            return self.State.ACTIVE
        return self.State.EXPIRED if self.ends_on < today else self.State.ENDING

    @property
    def state_label(self) -> str:
        return self.State(self.state).label


class SubscriptionPayment(TimeStampedModel):
    """Paiement reçu d'une clinique pour une période."""

    class Method(models.TextChoices):
        CASH = "CASH", _("Espèces")
        MOBILE = "MOBILE", _("Paiement mobile")
        TRANSFER = "TRANSFER", _("Virement")
        CARD = "CARD", _("Carte bancaire")
        CHECK = "CHECK", _("Chèque")

    subscription = models.ForeignKey(
        Subscription,
        verbose_name=_("abonnement"),
        on_delete=models.CASCADE,
        related_name="payments",
    )
    plan_name = models.CharField(_("formule"), max_length=80, blank=True)
    amount = models.DecimalField(
        _("montant reçu"),
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    currency = models.CharField(_("devise"), max_length=8)
    method = models.CharField(
        _("moyen de paiement"),
        max_length=12,
        choices=Method.choices,
        default=Method.CASH,
    )
    reference = models.CharField(_("référence"), max_length=60, blank=True)
    paid_on = models.DateField(_("payé le"))
    starts_on = models.DateField(_("début de la période"))
    ends_on = models.DateField(_("fin de la période"))
    previous_ends_on = models.DateField(null=True, blank=True, editable=False)
    cancelled_at = models.DateTimeField(
        _("annulé le"), null=True, blank=True, editable=False
    )
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        editable=False,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    class Meta:
        verbose_name = _("paiement d'abonnement")
        verbose_name_plural = _("paiements d'abonnement")
        ordering = ["-pk"]

    def __str__(self):
        return f"{self.number} — {number_format(self.amount, 2)} {self.currency_label}"

    @property
    def number(self) -> str:
        return f"ABO-{self.pk:06d}" if self.pk else "ABO"

    @property
    def currency_label(self) -> str:
        return currencies.symbol(self.currency)
