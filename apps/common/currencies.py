"""Devises de facturation et conversion au taux saisi.

Un taux se lit toujours « 1 [devise forte] = X [devise faible] », comme au
guichet : 1 $ = 2 800 FC, que la clinique compte en dollars ou en francs.
"""

from __future__ import annotations

from decimal import ROUND_UP, Decimal

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

CURRENCIES = [
    ("USD", _("Dollar ($)")),
    ("CDF", _("Franc congolais (FC)")),
    ("EUR", _("Euro (€)")),
]
#: Devises proposées sur une facture.
BILLING_CURRENCIES = ("USD", "CDF", "EUR")

SYMBOLS = {"USD": "$", "CDF": "FC", "EUR": "€"}

#: De la plus forte à la plus faible ; toute autre devise vient avant le franc.
_RANKS = {"EUR": 0, "USD": 1, "CDF": 9}

CENT = Decimal("0.01")


def symbol(code: str) -> str:
    return SYMBOLS.get(code, code)


def currency_choices(current: str = "", *, codes=None) -> list[tuple]:
    """Choix proposés, la devise ``current`` toujours comprise et en tête."""
    labels = dict(CURRENCIES)
    codes = list(codes or labels)
    if current:
        codes = [current, *(code for code in codes if code != current)]
    return [(code, labels.get(code, code)) for code in codes]


def is_stronger(currency: str, other: str) -> bool:
    """``currency`` est celle dont une unité s'exprime dans l'autre."""
    return _RANKS.get(currency, 5) < _RANKS.get(other, 5)


def to_base(amount, currency: str, base: str, rate) -> Decimal:
    """Montant en ``currency`` exprimé dans la devise de la clinique."""
    amount = Decimal(amount)
    if currency == base:
        return amount
    value = amount * rate if is_stronger(currency, base) else amount / rate
    return value.quantize(CENT)


def from_base(amount, currency: str, base: str, rate) -> Decimal:
    """Tarif de la clinique converti en ``currency``."""
    amount = Decimal(amount)
    if currency == base:
        return amount
    value = amount / rate if is_stronger(currency, base) else amount * rate
    converted = value.quantize(CENT)
    if amount > 0 and converted == 0:
        raise ValidationError(
            _("Converti en %(currency)s, un tarif devient nul : vérifiez le taux.")
            % {"currency": symbol(currency)}
        )
    return converted


def amount_to_pay(due, currency: str, invoice_currency: str, rate) -> Decimal:
    """Somme à remettre en ``currency`` pour solder ``due``, au centime supérieur."""
    due = Decimal(due)
    if currency == invoice_currency:
        return due
    value = due / rate if is_stronger(currency, invoice_currency) else due * rate
    return value.quantize(CENT, rounding=ROUND_UP)


def format_rate(rate) -> str:
    """``2800.000000`` -> ``2800`` ; ``9.850000`` -> ``9,85``."""
    return f"{Decimal(rate).normalize():f}".replace(".", ",")


def quote(currency: str, base: str, rate=None) -> str:
    """« 1 $ = 2800 FC » ; sans taux, « 1 $ = … FC »."""
    strong, weak = (currency, base) if is_stronger(currency, base) else (base, currency)
    value = format_rate(rate) if rate else "…"
    return f"1 {symbol(strong)} = {value} {symbol(weak)}"
