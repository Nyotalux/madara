"""Formulaires web de la facturation (jalon 6)."""

from __future__ import annotations

from decimal import Decimal

from django import forms
from django.forms import formset_factory, modelformset_factory
from django.utils.translation import gettext_lazy as _

from apps.catalog.services import active_acts
from apps.common import currencies
from apps.consultations.models import Consultation
from apps.inventory.models import Product
from apps.inventory.services import sellable_products
from apps.patients.models import Patient

from . import services
from .models import Invoice, InvoiceLine, Payment


class CurrencyFieldsMixin:
    """Devise et taux de change, avec un taux proposé pour chacune."""

    def add_currency_fields(self, clinic, invoice=None):
        editing = invoice is not None and invoice.pk
        self.base_currency = invoice.base_currency if editing else clinic.currency
        current = invoice.currency if editing else self.base_currency
        choices = currencies.currency_choices(
            self.base_currency, codes=currencies.BILLING_CURRENCIES
        )
        rates = services.suggested_rates(clinic)
        if editing and invoice.is_converted:
            rates[current] = invoice.exchange_rate
        self.fields["currency"] = forms.ChoiceField(
            label=_("Devise de la facture"),
            choices=choices,
            initial=current,
            required=False,
        )
        self.fields["exchange_rate"] = forms.DecimalField(
            label=_("Taux de change"),
            min_value=Decimal("0.000001"),
            max_digits=16,
            decimal_places=6,
            required=False,
            localize=True,
            initial=(
                currencies.format_rate(invoice.exchange_rate)
                if editing and invoice.is_converted
                else None
            ),
            help_text=" ; ".join(
                currencies.quote(code, self.base_currency)
                for code, _label in choices
                if code != self.base_currency
            ),
        )
        #: Lu par le script de la page (``billing/_currency.html``).
        self.currency_data = {
            code: {
                "symbol": currencies.symbol(code),
                "quote": currencies.quote(code, self.base_currency),
                "strong": currencies.is_stronger(code, self.base_currency),
                "base": code == self.base_currency,
                "rate": currencies.format_rate(rates[code]) if code in rates else "",
            }
            for code, _label in choices
        }

    def clean(self):
        cleaned = super().clean()
        currency = cleaned.get("currency") or self.base_currency
        cleaned["currency"] = currency
        if currency == self.base_currency:
            cleaned["exchange_rate"] = Decimal("1")
        elif not cleaned.get("exchange_rate") and "exchange_rate" not in self.errors:
            self.add_error(
                "exchange_rate",
                _("Indiquez le taux de change (%(quote)s).")
                % {"quote": currencies.quote(currency, self.base_currency)},
            )
        return cleaned


class DailyRateForm(forms.Form):
    """Taux de référence du dollar pour une journée."""

    date = forms.DateField(widget=forms.HiddenInput())
    usd_rate = forms.DecimalField(
        label=_("1 $ en francs congolais (FC)"),
        min_value=Decimal("0.000001"),
        max_digits=16,
        decimal_places=6,
        required=False,
        localize=True,
        widget=forms.TextInput(
            attrs={"class": "form-control", "inputmode": "decimal", "placeholder": "2800"}
        ),
        help_text=_("Laissez vide pour reprendre le taux précédent."),
    )


class InvoiceForm(CurrencyFieldsMixin, forms.ModelForm):
    """En-tête de facture : patient, consultation d'origine, TVA, échéance."""

    due_days = forms.IntegerField(
        label=_("Délai de paiement (jours)"),
        initial=30,
        min_value=1,
        max_value=180,
        required=False,
        help_text=_("Échéance calculée à l'émission."),
    )

    class Meta:
        model = Invoice
        fields = ["patient", "consultation", "tax_rate", "notes"]
        widgets = {
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, clinic=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.clinic = clinic
        patient_queryset = Patient.objects.none()
        consultation_queryset = Consultation.objects.none()
        if clinic is not None:
            patient_queryset = Patient.objects.filter(clinic=clinic).order_by(
                "last_name", "first_name"
            )
            consultation_queryset = Consultation.objects.filter(clinic=clinic).order_by(
                "-created_at"
            )
        self.fields["patient"].queryset = patient_queryset
        self.fields["consultation"].queryset = consultation_queryset
        self.fields["consultation"].required = False
        self.fields["tax_rate"].help_text = _("0,20 = 20 % ; 0 = exonéré.")
        self.add_currency_fields(clinic, self.instance)

    def clean_tax_rate(self):
        value = self.cleaned_data.get("tax_rate")
        if value is None:
            return Decimal("0")
        if value < 0 or value > 1:
            raise forms.ValidationError(_("Le taux de TVA est un ratio entre 0 et 1."))
        return value


class InvoiceLineForm(forms.Form):
    """Ligne de prestation saisie manuellement (formset dynamique)."""

    label = forms.CharField(
        label=_("Prestation"),
        max_length=160,
        required=False,
        widget=forms.TextInput(
            attrs={"list": "catalogue-prestations", "data-catalog-label": "1"}
        ),
    )
    quantity = forms.DecimalField(
        label=_("Qté"),
        min_value=Decimal("0.01"),
        max_digits=6,
        decimal_places=2,
        initial=Decimal("1"),
        required=False,
        localize=True,
    )
    unit_price = forms.DecimalField(
        label=_("Prix unitaire"),
        min_value=Decimal("0"),
        max_digits=14,
        decimal_places=2,
        required=False,
        localize=True,
    )

    def cleaned_line(self) -> dict | None:
        """Ligne exploitable, ou ``None`` pour une rangée laissée vide."""
        label = (self.cleaned_data.get("label") or "").strip()
        quantity = self.cleaned_data.get("quantity") or Decimal("1")
        unit_price = self.cleaned_data.get("unit_price") or Decimal("0")
        if not label and unit_price == 0:
            return None
        if not label:
            raise forms.ValidationError(_("Chaque ligne exige une prestation."))
        return {"label": label, "quantity": quantity, "unit_price": unit_price}


InvoiceLineFormSet = formset_factory(InvoiceLineForm, extra=5, can_delete=False)


def _product_label(product) -> str:
    return _("%(name)s — %(price)s (stock : %(stock)s)") % {
        "name": product.name,
        "price": f"{product.sale_price:.2f} {product.clinic.currency_label}",
        "stock": f"{product.stock_quantity.normalize():f}",
    }


class ProductLineForm(forms.Form):
    """Médicament ou article du stock, vendu à son prix de vente."""

    product = forms.ModelChoiceField(
        label=_("Article"), queryset=Product.objects.none(), required=False
    )
    quantity = forms.DecimalField(
        label=_("Qté"),
        min_value=Decimal("0.01"),
        max_digits=6,
        decimal_places=2,
        initial=Decimal("1"),
        required=False,
        localize=True,
    )

    def __init__(self, *args, products=None, **kwargs):
        super().__init__(*args, **kwargs)
        if products is not None:
            self.fields["product"].queryset = products
        self.fields["product"].label_from_instance = _product_label


ProductLineFormSet = formset_factory(ProductLineForm, extra=3, can_delete=False)


class ConsultationBillingForm(CurrencyFieldsMixin, forms.Form):
    """Ce qu'on facture d'une consultation : tarif, actes, examens, médicaments."""

    fee_act = forms.ModelChoiceField(
        label=_("Tarif de consultation"), queryset=None, required=False
    )
    items = forms.MultipleChoiceField(
        label=_("Actes et examens"),
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )

    def __init__(self, *args, consultation, **kwargs):
        super().__init__(*args, **kwargs)
        clinic = consultation.clinic
        self.add_currency_fields(clinic)
        self.fee_recorded = services.has_consultation_fee(consultation)
        if self.fee_recorded:
            del self.fields["fee_act"]
        else:
            fees = active_acts(clinic).filter(category="CONSULTATION", price__gt=0)
            field = self.fields["fee_act"]
            field.queryset = fees
            field.empty_label = _("Aucun tarif : consultation non facturée")
            field.label_from_instance = lambda act: (
                f"{act.name} — {act.price:.2f} {clinic.currency_label}"
            )
            # Plusieurs tarifs : à l'utilisateur de dire lequel s'applique.
            field.initial = fees.first() if len(fees) == 1 else None

        billable = services.billable_items_for_consultation(consultation)
        self.fields["items"].choices = [
            (
                services.item_key(item),
                f"{_billable_label(item)} {clinic.currency_label}",
            )
            for item in billable
        ]
        self.fields["items"].initial = [services.item_key(item) for item in billable]

        products = sellable_products(clinic)
        by_name = {product.name.casefold(): product for product in products}
        self.prescribed = list(services.unbilled_prescription_items(consultation))
        for item in self.prescribed:
            product = forms.ModelChoiceField(
                label=_("Article du stock"),
                queryset=products,
                required=False,
                empty_label=_("Ne pas facturer"),
                initial=by_name.get(item.medication.strip().casefold()),
            )
            product.label_from_instance = _product_label
            self.fields[f"product_{item.pk}"] = product
            self.fields[f"quantity_{item.pk}"] = forms.DecimalField(
                label=_("Qté"),
                min_value=Decimal("0.01"),
                max_digits=6,
                decimal_places=2,
                initial=Decimal("1"),
                required=False,
                localize=True,
            )

    def medicine_rows(self):
        """Lignes d'ordonnance avec leurs deux champs, pour le gabarit."""
        for item in self.prescribed:
            yield item, self[f"product_{item.pk}"], self[f"quantity_{item.pk}"]

    def medicines(self) -> list[dict]:
        return [
            {
                "item": item,
                "product": self.cleaned_data[f"product_{item.pk}"],
                "quantity": self.cleaned_data.get(f"quantity_{item.pk}") or 1,
            }
            for item in self.prescribed
            if self.cleaned_data.get(f"product_{item.pk}")
        ]


def _billable_label(item) -> str:
    lines = services._lines_for(item)
    total = sum(Decimal(line["quantity"]) * line["unit_price"] for line in lines)
    return f"{', '.join(line['label'] for line in lines)} — {total:.2f}"


#: Édition d'un brouillon : mêmes lignes, attachées à la facture.
InvoiceLineModelFormSet = modelformset_factory(
    InvoiceLine,
    fields=["label", "quantity", "unit_price"],
    extra=0,
)


class PaymentForm(forms.ModelForm):
    """Encaissement d'un règlement (partiel ou solde)."""

    class Meta:
        model = Payment
        fields = ["amount", "method", "paid_at", "reference"]
        widgets = {
            "paid_at": forms.DateTimeInput(
                attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"
            ),
        }

    def __init__(self, *args, invoice=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.invoice = invoice
        if invoice is not None and self.instance.pk is None:
            self.fields["amount"].initial = invoice.amount_due
        self.fields["method"].initial = Payment.Method.CASH

    def clean_amount(self):
        amount = self.cleaned_data.get("amount")
        if amount is None:
            return amount
        if amount <= 0:
            raise forms.ValidationError(_("Le montant doit être strictement positif."))
        if self.invoice is not None and amount > self.invoice.amount_due:
            raise forms.ValidationError(
                _("Le règlement dépasse le reste à payer (%(reste)s).")
                % {"reste": f"{self.invoice.amount_due:.2f}"}
            )
        return amount


class InvoiceFilterForm(forms.Form):
    """Filtres de la liste : recherche, état, impayés, période."""

    q = forms.CharField(
        label=_("Recherche"),
        required=False,
        widget=forms.TextInput(
            attrs={"placeholder": _("Nom, téléphone, référence de facture…")}
        ),
    )
    status = forms.ChoiceField(
        label=_("État"),
        required=False,
        choices=[("", _("Tous"))]
        + [(value, label) for value, label in Invoice.Status.choices],
    )
    impayees = forms.ChoiceField(
        label=_("Règlement"),
        required=False,
        choices=[
            ("", _("Toutes")),
            ("dues", _("Impayées échues")),
            ("en-cours", _("À encaisser")),
            ("payees", _("Payées")),
        ],
    )


def parse_day(value, default=None):
    """``AAAA-MM-JJ`` -> date ; valeur absente ou invalide -> ``default``."""
    from datetime import datetime

    if not value:
        return default
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return default
