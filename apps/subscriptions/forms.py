"""Formulaires des abonnements (espace superadmin)."""

from __future__ import annotations

from decimal import Decimal

from django import forms
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import User
from apps.billing.forms import AmountField
from apps.common.currencies import currency_choices

from . import services
from .models import Plan, Subscription, SubscriptionPayment


def _date_input():
    return forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


class PlanForm(forms.ModelForm):
    class Meta:
        model = Plan
        fields = ["name", "description", "price", "currency", "months", "is_active"]
        localized_fields = ["price"]
        field_classes = {"price": AmountField}
        help_texts = {
            "is_active": _("Décochée, elle n'est plus proposée aux autres cliniques.")
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["currency"] = forms.ChoiceField(
            label=_("Devise"), choices=currency_choices(self.instance.currency)
        )


def _available_plans(current=None):
    return Plan.objects.filter(Q(is_active=True) | Q(pk=getattr(current, "pk", None)))


class SubscriptionForm(forms.ModelForm):
    """Formule et échéance, hors paiement."""

    class Meta:
        model = Subscription
        fields = ["plan", "ends_on"]
        widgets = {"ends_on": _date_input()}
        help_texts = {"ends_on": _("Vide : sans échéance.")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["plan"].queryset = _available_plans(self.instance.plan)
        self.fields["plan"].empty_label = _("Sans formule")


class PaymentForm(forms.Form):
    """Paiement reçu d'une clinique ; tout est prérempli depuis sa formule."""

    amount = AmountField(
        label=_("Montant reçu"),
        min_value=Decimal("0.01"),
        max_digits=14,
        decimal_places=2,
        localize=True,
    )
    currency = forms.ChoiceField(label=_("Devise"), choices=currency_choices)
    months = forms.IntegerField(label=_("Durée payée (mois)"), min_value=1, max_value=60)
    starts_on = forms.DateField(label=_("À partir du"), widget=_date_input())
    paid_on = forms.DateField(label=_("Payé le"), widget=_date_input())
    method = forms.ChoiceField(
        label=_("Moyen de paiement"), choices=SubscriptionPayment.Method.choices
    )
    reference = forms.CharField(label=_("Référence"), max_length=60, required=False)
    unblock = forms.BooleanField(
        label=_("Débloquer la clinique"), required=False, initial=True
    )

    def __init__(self, *args, subscription, **kwargs):
        plan = subscription.plan if subscription else None
        kwargs["initial"] = {
            "amount": plan.price if plan else None,
            "currency": plan.currency if plan else "USD",
            "months": plan.months if plan else 1,
            "starts_on": services.next_start(subscription),
            "paid_on": timezone.localdate(),
        }
        super().__init__(*args, **kwargs)
        if subscription is None or not subscription.is_blocked:
            del self.fields["unblock"]


class BlockForm(forms.Form):
    reason = forms.CharField(
        label=_("Motif"),
        max_length=255,
        help_text=_("Affiché à l'administrateur et aux médecins de la clinique."),
        widget=forms.TextInput(attrs={"placeholder": _("Abonnement impayé…")}),
    )


class ClinicSetupForm(forms.Form):
    """À la création d'une clinique : son abonnement et son premier administrateur."""

    plan = forms.ModelChoiceField(
        label=_("Formule"),
        queryset=Plan.objects.none(),
        required=False,
        empty_label=_("Choisir plus tard"),
    )
    ends_on = forms.DateField(
        label=_("Valable jusqu'au"),
        required=False,
        widget=_date_input(),
        help_text=_("Période d'essai, par exemple. Vide : sans échéance."),
    )
    first_name = forms.CharField(label=_("Prénom"), max_length=150, required=False)
    last_name = forms.CharField(label=_("Nom"), max_length=150, required=False)
    email = forms.EmailField(label=_("E-mail"), required=False)
    phone = forms.CharField(label=_("Téléphone"), max_length=20, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, prefix="setup", **kwargs)
        self.fields["plan"].queryset = _available_plans()

    @property
    def subscription_fields(self):
        return [self["plan"], self["ends_on"]]

    @property
    def admin_fields(self):
        return [self[name] for name in ("first_name", "last_name", "email", "phone")]

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if email and User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError(
                _(
                    "Un compte utilise déjà cette adresse : créez la clinique sans "
                    "administrateur, puis ajoutez-lui l'accès depuis « Comptes »."
                )
            )
        return email

    def clean(self):
        cleaned = super().clean()
        given = [cleaned.get(name) for name in ("first_name", "last_name", "phone")]
        if any(given) and not cleaned.get("email") and "email" not in self.errors:
            self.add_error("email", _("Indiquez l'e-mail de l'administrateur."))
        if cleaned.get("email") and not cleaned.get("last_name"):
            self.add_error("last_name", _("Indiquez le nom de l'administrateur."))
        return cleaned

    def admin_account(self) -> dict | None:
        data = self.cleaned_data
        if not data["email"]:
            return None
        return {key: data[key] for key in ("email", "first_name", "last_name", "phone")}
