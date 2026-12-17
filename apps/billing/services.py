"""Règles de facturation : émission, règlements, impayés (jalon 6).

Fonctions module-level comme dans les autres apps : les vues web, l'API et les
tâches Celery passent toutes par ici. La clinique est toujours explicite et
les contrôles de montants se font sous verrou pessimiste sur la facture
(deux règlements simultanés ne peuvent pas dépasser le total).
"""

from __future__ import annotations

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.common import currencies

from .models import DailyRate, Invoice, InvoiceLine, Payment

#: Rôles habilités à consulter la facturation (les praticiens y sont exclus).
BILLING_READ_ROLES = ("ADMIN", "RECEPTION", "ACCOUNTANT")
#: Rôles habilités à facturer et encaisser.
BILLING_WRITE_ROLES = ("ADMIN", "RECEPTION", "ACCOUNTANT")
#: Rôles habilités à annuler une facture (acte financier sensible).
BILLING_CANCEL_ROLES = ("ADMIN", "ACCOUNTANT")

#: Délai d'échéance par défaut d'une facture émise, en jours.
DEFAULT_DUE_DAYS = 30


def resolve_currency(clinic, currency="", exchange_rate=None, *, base="") -> tuple:
    """Devise et taux validés ; par défaut, la devise de la clinique."""
    base = base or clinic.currency
    currency = currency or base
    if currency == base:
        return currency, Decimal("1")
    if currency not in currencies.BILLING_CURRENCIES:
        raise ValidationError({"currency": _("Devise non prise en charge.")})
    rate = Decimal(str(exchange_rate or 0))
    if rate <= 0:
        raise ValidationError(
            {
                "exchange_rate": _("Indiquez le taux de change (%(quote)s).")
                % {"quote": currencies.quote(currency, base)}
            }
        )
    return currency, rate


def reference_rate(clinic, day=None) -> DailyRate | None:
    """Taux du dollar en vigueur ce jour-là : le dernier fixé jusqu'à cette date."""
    day = day or timezone.localdate()
    return DailyRate.objects.filter(clinic=clinic, date__lte=day).first()


def set_reference_rate(clinic, day, usd_rate) -> None:
    """Fixe le taux d'une journée ; vide, elle reprend le taux précédent."""
    if usd_rate is None:
        DailyRate.objects.filter(clinic=clinic, date=day).delete()
        return
    DailyRate.objects.update_or_create(
        clinic=clinic, date=day, defaults={"usd_rate": usd_rate}
    )


def suggested_rates(clinic) -> dict:
    """Taux proposé par devise : celui de référence, sinon le dernier utilisé."""
    rates = dict(
        Invoice.objects.filter(clinic=clinic, base_currency=clinic.currency)
        .exclude(currency=clinic.currency)
        .order_by("currency", "-created_at", "-pk")
        .distinct("currency")
        .values_list("currency", "exchange_rate")
    )
    # Le taux de référence relie le dollar au franc, dans un sens ou dans l'autre.
    other = {"USD": "CDF", "CDF": "USD"}.get(clinic.currency)
    reference = reference_rate(clinic) if other else None
    if reference is not None:
        rates[other] = reference.usd_rate
    return rates


def suggested_payment_rates(invoice) -> dict:
    """Taux proposé par devise pour encaisser cette facture.

    Payée dans la devise de la clinique, une facture convertie reprend son propre
    taux : le patient doit la somme annoncée. Sinon, le taux de référence du jour,
    ou à défaut le dernier utilisé entre les deux devises.
    """
    rates = {}
    payments = (
        Payment.objects.filter(clinic=invoice.clinic, invoice__currency=invoice.currency)
        .exclude(received_currency__in=("", invoice.currency))
        .order_by("received_currency", "-created_at", "-pk")
        .distinct("received_currency")
    )
    rates.update(payments.values_list("received_currency", "exchange_rate"))
    other = {"USD": "CDF", "CDF": "USD"}.get(invoice.currency)
    reference = reference_rate(invoice.clinic) if other else None
    if reference is not None:
        rates[other] = reference.usd_rate
    if invoice.is_converted:
        rates[invoice.base_currency] = invoice.exchange_rate
    return rates


def credited_amount(invoice, amount, currency, rate, remaining) -> Decimal:
    """Part d'une somme reçue imputée sur la facture, dans sa devise.

    La plus petite somme qui solde la facture peut la dépasser d'une fraction de
    centime (3,58 $ pour 10 000 FC) : l'arrondi est alors ignoré.
    """
    credited = currencies.to_base(amount, currency, invoice.currency, rate)
    if currency != invoice.currency and credited > remaining:
        if amount <= currencies.amount_to_pay(
            remaining, currency, invoice.currency, rate
        ):
            return remaining
    return credited


def convert_lines(clinic, lines, currency="", exchange_rate=None) -> list[dict]:
    """Lignes au tarif de la clinique, converties dans la devise de la facture."""
    currency, rate = resolve_currency(clinic, currency, exchange_rate)
    return [
        {
            **line,
            "base_unit_price": line["unit_price"],
            "unit_price": currencies.from_base(
                line["unit_price"], currency, clinic.currency, rate
            ),
        }
        for line in lines
    ]


@transaction.atomic
def change_currency(invoice: Invoice, *, currency="", exchange_rate=None) -> Invoice:
    """Change la devise ou le taux d'un brouillon et recalcule ses lignes.

    Les tarifs de la clinique repartent du tarif d'origine ; un prix saisi à la
    main n'est converti que si la devise change.
    """
    _lock_status(invoice)
    if invoice.status != Invoice.Status.DRAFT:
        raise ValidationError(_("Seul un brouillon est modifiable."))
    base = invoice.base_currency
    currency, rate = resolve_currency(invoice.clinic, currency, exchange_rate, base=base)
    if (currency, rate) == (invoice.currency, invoice.exchange_rate):
        return invoice
    for line in invoice.lines.all():
        if line.base_unit_price is not None:
            origin = line.base_unit_price
        elif currency != invoice.currency:
            origin = invoice.to_base(line.unit_price)
        else:
            continue
        line.unit_price = currencies.from_base(origin, currency, base, rate)
        line.save(update_fields=["unit_price"])
    invoice.currency = currency
    invoice.exchange_rate = rate
    invoice.save(update_fields=["currency", "exchange_rate", "updated_at"])
    return invoice


def collected_total(payments) -> Decimal:
    """Somme de règlements, ramenée dans la devise de la clinique."""
    rows = (
        payments.order_by()
        .values("invoice__currency", "invoice__base_currency", "invoice__exchange_rate")
        .annotate(subtotal=models.Sum("amount"))
    )
    return sum(
        (
            currencies.to_base(
                row["subtotal"],
                row["invoice__currency"],
                row["invoice__base_currency"],
                row["invoice__exchange_rate"],
            )
            for row in rows
        ),
        Decimal("0"),
    )


@transaction.atomic
def create_invoice(
    *,
    clinic,
    patient,
    lines,
    consultation=None,
    tax_rate=None,
    due_days: int | None = None,
    status: str = Invoice.Status.DRAFT,
    notes: str = "",
    currency: str = "",
    exchange_rate=None,
    user=None,
) -> Invoice:
    """Crée une facture (brouillon ou directement émise) avec ses lignes.

    Les prix sont dans la devise de la facture : passer d'abord par
    :func:`convert_lines` pour des tarifs de la clinique.

    ``lines`` : liste de dictionnaires ``{"label", "quantity", "unit_price"}``,
    avec ``"product"`` pour un article du stock (sorti à l'émission).
    Les lignes vides (sans libellé ou à prix nul) sont ignorées ; une facture
    sans aucune ligne est refusée.
    """
    if patient.clinic_id != clinic.pk:
        raise ValidationError(_("Le patient n'appartient pas à cette clinique."))
    if consultation is not None and consultation.clinic_id != clinic.pk:
        raise ValidationError(_("La consultation n'appartient pas à cette clinique."))

    currency, exchange_rate = resolve_currency(clinic, currency, exchange_rate)

    cleaned = [
        {
            "product": item.get("product"),
            "base_unit_price": item.get("base_unit_price"),
            "label": str(item.get("label") or "").strip()[:160],
            "quantity": Decimal(str(item.get("quantity") or 1)),
            "unit_price": Decimal(str(item.get("unit_price") or 0)).quantize(
                Decimal("0.01")
            ),
        }
        for item in lines or []
    ]
    cleaned = [item for item in cleaned if item["label"] and item["unit_price"] > 0]
    if not cleaned:
        raise ValidationError(
            {"lines": _("Ajoutez au moins une prestation avec un prix.")}
        )
    for item in cleaned:
        if item["quantity"] <= 0:
            raise ValidationError(
                {"lines": _("Les quantités doivent être strictement positives.")}
            )

    if status not in {Invoice.Status.DRAFT, Invoice.Status.ISSUED}:
        raise ValidationError(
            _("Une facture se crée en brouillon ou est émise directement.")
        )

    invoice = Invoice(
        clinic=clinic,
        patient=patient,
        consultation=consultation,
        tax_rate=(
            Decimal(str(tax_rate))
            if tax_rate is not None
            else (clinic.tax_rate or Decimal("0"))
        ),
        notes=notes or "",
        currency=currency,
        base_currency=clinic.currency,
        exchange_rate=exchange_rate,
        status=status,
        created_by=user if getattr(user, "is_authenticated", False) else None,
    )
    invoice.full_clean(exclude=["due_at"])
    invoice.save()
    InvoiceLine.objects.bulk_create(
        [InvoiceLine(invoice=invoice, **item) for item in cleaned]
    )

    if status == Invoice.Status.ISSUED:
        _issue(invoice, due_days=due_days)
        _move_stock(invoice, "OUT", user=user)
    return invoice


def _issue(invoice: Invoice, *, due_days: int | None = None) -> None:
    """Émission : fixe l'échéance (facture déjà verrouillée par l'appelant)."""
    days = due_days or DEFAULT_DUE_DAYS
    invoice.due_at = timezone.localdate() + timezone.timedelta(days=days)
    invoice.status = Invoice.Status.ISSUED
    invoice.issued_at = timezone.now()
    invoice.save(update_fields=["due_at", "status", "issued_at", "updated_at"])


def _lock_status(invoice: Invoice) -> None:
    """Relit l'état sous verrou : un double clic n'agit pas deux fois."""
    locked = Invoice.all_objects.select_for_update().get(pk=invoice.pk)
    invoice.status = locked.status
    invoice.paid_amount = locked.paid_amount


def _move_stock(invoice: Invoice, kind: str, *, user=None) -> None:
    """Sort du stock (émission) ou y remet (annulation) les articles facturés."""
    from apps.inventory.services import record_movement

    label = _("Facture %(ref)s") if kind == "OUT" else _("Annulation facture %(ref)s")
    lines = invoice.lines.filter(product__isnull=False).select_related("product")
    # Ordre constant : deux émissions simultanées ne s'interbloquent pas.
    for line in lines.order_by("product_id", "pk"):
        try:
            record_movement(
                invoice.clinic,
                line.product,
                kind=kind,
                quantity=line.quantity,
                reason=str(label) % {"ref": invoice.reference},
                user=user,
            )
        except ValidationError as error:
            raise ValidationError(
                f"{line.product.name} : {' '.join(error.messages)}"
            ) from error


def product_line(clinic, product, quantity) -> dict:
    """Ligne de facture d'un article du stock, au prix de vente courant."""
    if product.clinic_id != clinic.pk or not product.is_active:
        raise ValidationError(_("Ce produit n'est pas disponible dans cette clinique."))
    if product.sale_price <= 0:
        raise ValidationError(
            _("%(name)s n'a pas de prix de vente : complétez sa fiche de stock.")
            % {"name": product.name}
        )
    return {
        "product": product,
        "label": product.name,
        "quantity": quantity,
        "unit_price": product.sale_price,
    }


@transaction.atomic
def issue_invoice(invoice: Invoice, *, due_days: int | None = None, user=None) -> Invoice:
    """Émet un brouillon : les lignes ne sont plus modifiables, la facture part."""
    if invoice.lines.count() == 0:
        raise ValidationError(_("Impossible d'émettre une facture sans prestation."))
    _lock_status(invoice)
    if invoice.status == Invoice.Status.ISSUED:
        return invoice
    invoice.transition_to(Invoice.Status.ISSUED, user=user)
    if invoice.due_at is None:
        _issue(invoice, due_days=due_days)
    _move_stock(invoice, "OUT", user=user)
    return invoice


@transaction.atomic
def cancel_invoice(invoice: Invoice, *, reason: str = "", user=None) -> Invoice:
    """Annule une facture sans règlement ; ses articles reviennent en stock."""
    _lock_status(invoice)
    if invoice.status == Invoice.Status.CANCELLED:
        return invoice
    was_issued = invoice.status != Invoice.Status.DRAFT
    if (invoice.paid_amount or Decimal("0")) > 0:
        raise ValidationError(
            _(
                "Une facture avec règlement ne peut pas être annulée "
                "(remboursement hors périmètre)."
            )
        )
    invoice.transition_to(Invoice.Status.CANCELLED, reason=reason, user=user)
    if was_issued:
        _move_stock(invoice, "IN", user=user)
    return invoice


@transaction.atomic
def add_payment(
    invoice: Invoice,
    *,
    amount,
    method: str,
    currency: str = "",
    exchange_rate=None,
    paid_at=None,
    reference: str = "",
    user=None,
) -> Payment:
    """Enregistre un règlement et met à jour l'état de la facture.

    ``amount`` est la somme reçue, dans ``currency`` (celle de la facture par
    défaut) ; elle est imputée sur la facture au taux donné.

    Un règlement supérieur au reste à payer est refusé ; le solde atteint,
    la facture passe « payée » (transition définitive).
    """
    if invoice.is_cancelled:
        raise ValidationError(_("Une facture annulée ne peut pas être réglée."))
    if invoice.status == Invoice.Status.DRAFT:
        raise ValidationError(_("Émettez la facture avant d'encaisser un règlement."))

    received = Decimal(str(amount)).quantize(Decimal("0.01"))
    if received <= 0:
        raise ValidationError({"amount": _("Le montant doit être strictement positif.")})
    currency, rate = resolve_currency(
        invoice.clinic, currency, exchange_rate, base=invoice.currency
    )

    # Verrou pessimiste : deux encaissements simultanés ne franchissent
    # jamais le total de la facture.
    locked = Invoice.all_objects.select_for_update().get(pk=invoice.pk)
    remaining = locked.total - (locked.paid_amount or Decimal("0"))
    amount = credited_amount(locked, received, currency, rate, remaining)
    if amount > remaining:
        most = currencies.amount_to_pay(remaining, currency, locked.currency, rate)
        raise ValidationError(
            {
                "amount": _("Le règlement dépasse le reste à payer (%(reste)s).")
                % {"reste": f"{most:.2f} {currencies.symbol(currency)}"}
            }
        )
    if amount <= 0:
        raise ValidationError(
            {"amount": _("Cette somme est trop faible pour la devise de la facture.")}
        )

    payment = Payment(
        clinic=invoice.clinic,
        invoice=invoice,
        amount=amount,
        received_currency=currency,
        received_amount=received,
        exchange_rate=rate,
        method=method,
        paid_at=paid_at or timezone.now(),
        reference=(reference or "").strip()[:60],
        created_by=user if getattr(user, "is_authenticated", False) else None,
    )
    payment.full_clean()
    payment.save()

    invoice.paid_amount = (invoice.paid_amount or Decimal("0")) + amount
    invoice.save(update_fields=["paid_amount", "updated_at"])
    if invoice.amount_due == 0:
        invoice.transition_to(Invoice.Status.PAID, user=user)
    elif invoice.can_transition_to(Invoice.Status.PARTIAL):
        invoice.transition_to(Invoice.Status.PARTIAL, user=user)
    return payment


def delete_payment(payment: Payment, *, user=None) -> None:
    """Retire un règlement (erreur de saisie) et recalcule la facture."""
    invoice = payment.invoice
    if invoice.status == Invoice.Status.PAID:
        invoice.paid_at = None
    invoice.paid_amount = max(
        (invoice.paid_amount or Decimal("0")) - payment.amount, Decimal("0")
    )
    invoice.save(update_fields=["paid_amount", "paid_at", "updated_at"])
    if invoice.status == Invoice.Status.PAID and invoice.amount_due > 0:
        invoice.status = Invoice.Status.PARTIAL
        invoice.save(update_fields=["status", "updated_at"])
    payment.delete()


def unpaid_invoices(clinic=None, *, as_of=None):
    """Factures émises ou partiellement payées, échues ou non.

    Voir :func:`overdue_invoices` pour les seuls impayés échus (relances).
    """
    as_of = as_of or timezone.localdate()
    queryset = Invoice.objects.filter(
        status__in=(Invoice.Status.ISSUED, Invoice.Status.PARTIAL)
    )
    if clinic is not None:
        queryset = queryset.filter(clinic=clinic)
    return queryset.select_related("patient", "clinic").order_by("due_at")


def overdue_invoices(clinic=None, *, as_of=None):
    """Impayés échus : base des relances et du rapport quotidien."""
    as_of = as_of or timezone.localdate()
    return unpaid_invoices(clinic, as_of=as_of).filter(due_at__lt=as_of)


# ---------------------------------------------------------------------------
# Facturation depuis la consultation et les examens
# ---------------------------------------------------------------------------


def billable_items_for_consultation(consultation) -> list:
    """Actes et demandes d'examens de la consultation pas encore facturés."""
    items = [
        act for act in consultation.acts.select_related("invoice") if not act.is_invoiced
    ]
    for related in ("labrequests", "imagingrequests"):
        items.extend(
            request
            for request in getattr(consultation, related)
            .filter(is_active=True)
            .select_related("invoice")
            .prefetch_related("lines")
            if request.is_billable
        )
    return items


def _lines_for(item) -> list[dict]:
    """Lignes de facture d'un acte réalisé ou d'une demande d'examens."""
    from apps.consultations.models import ConsultationAct

    if isinstance(item, ConsultationAct):
        return [
            {
                "label": item.label,
                "quantity": item.quantity,
                "unit_price": item.unit_price,
            }
        ]
    return [
        {
            "label": f"{line.label} ({item.reference})",
            "quantity": 1,
            "unit_price": line.price,
        }
        for line in item.lines.all()
    ]


@transaction.atomic
def invoice_billable_items(
    *,
    clinic,
    patient,
    items,
    consultation=None,
    extra_lines=(),
    currency="",
    exchange_rate=None,
    user=None,
) -> Invoice:
    """Crée une facture brouillon à partir d'actes et de demandes d'examens.

    Chaque élément facturé est rattaché à la facture : il ne pourra plus être
    facturé tant que celle-ci n'est pas annulée.
    """
    items = list(items or [])
    for item in items:
        owner = (
            getattr(item, "consultation", None)
            if not hasattr(item, "clinic_id")
            else item
        )
        if (
            owner is None
            or owner.clinic_id != clinic.pk
            or owner.patient_id != patient.pk
        ):
            raise ValidationError(_("Un élément à facturer concerne un autre patient."))
    lines = [line for item in items for line in _lines_for(item)] + list(extra_lines)
    if not lines:
        raise ValidationError(_("Rien à facturer : tout est déjà facturé."))
    invoice = create_invoice(
        clinic=clinic,
        patient=patient,
        consultation=consultation,
        lines=convert_lines(clinic, lines, currency, exchange_rate),
        currency=currency,
        exchange_rate=exchange_rate,
        user=user,
    )
    for item in items:
        item.invoice = invoice
        item.save(update_fields=["invoice"])
    return invoice


def invoice_consultation(consultation, *, user=None) -> Invoice:
    """Facture brouillon : actes réalisés et examens prescrits non facturés."""
    return bill_consultation(consultation, user=user)


def item_key(item) -> str:
    """Identifiant de formulaire d'un élément facturable (``labrequest-12``)."""
    return f"{item._meta.model_name}-{item.pk}"


def unbilled_prescription_items(consultation):
    """Médicaments prescrits pendant la consultation et pas encore facturés."""
    from apps.consultations.models import PrescriptionItem

    return (
        PrescriptionItem.objects.filter(
            prescription__consultation=consultation, prescription__is_active=True
        )
        .filter(
            models.Q(invoice__isnull=True)
            | models.Q(invoice__status=Invoice.Status.CANCELLED)
        )
        .select_related("prescription")
    )


def has_consultation_fee(consultation) -> bool:
    """La consultation elle-même figure déjà parmi les actes réalisés."""
    return consultation.acts.filter(act__category="CONSULTATION").exists()


def consultations_to_bill(clinic):
    """Consultations non annulées sans aucune facture en cours de validité."""
    from apps.consultations.models import Consultation

    invoices = Invoice.all_objects.filter(consultation=models.OuterRef("pk")).exclude(
        status=Invoice.Status.CANCELLED
    )
    return (
        Consultation.objects.filter(clinic=clinic)
        .exclude(status=Consultation.Status.CANCELLED)
        .filter(~models.Exists(invoices))
        .select_related("patient", "practitioner__user")
        .order_by("-started_at")
    )


@transaction.atomic
def bill_consultation(
    consultation,
    *,
    fee_act=None,
    item_keys=None,
    medicines=(),
    currency="",
    exchange_rate=None,
    issue=False,
    user=None,
) -> Invoice:
    """Facture une consultation : tarif, actes, examens et médicaments.

    ``fee_act`` ajoute le tarif de consultation aux actes réalisés ;
    ``item_keys`` limite aux éléments choisis (tous par défaut) ;
    ``medicines`` : ``{"item", "product", "quantity"}`` par ligne d'ordonnance.
    """
    from apps.consultations.models import Consultation
    from apps.consultations.services import add_act

    # Verrou : deux personnes ne facturent pas la même consultation en parallèle.
    consultation = Consultation.all_objects.select_for_update().get(pk=consultation.pk)
    if consultation.status == Consultation.Status.CANCELLED:
        raise ValidationError(_("Une consultation annulée ne se facture pas."))

    items = billable_items_for_consultation(consultation)
    if item_keys is not None:
        items = [item for item in items if item_key(item) in item_keys]
    if fee_act is not None:
        if has_consultation_fee(consultation):
            raise ValidationError(_("Le tarif de consultation est déjà saisi."))
        items.insert(0, add_act(consultation, act=fee_act, user=user))

    medicines = list(medicines)
    free = set(unbilled_prescription_items(consultation).values_list("pk", flat=True))
    if any(row["item"].pk not in free for row in medicines):
        raise ValidationError(_("Un médicament est déjà facturé."))

    invoice = invoice_billable_items(
        clinic=consultation.clinic,
        patient=consultation.patient,
        consultation=consultation,
        items=items,
        extra_lines=[
            product_line(consultation.clinic, row["product"], row["quantity"])
            for row in medicines
        ],
        currency=currency,
        exchange_rate=exchange_rate,
        user=user,
    )
    for row in medicines:
        row["item"].invoice = invoice
        row["item"].save(update_fields=["invoice"])
    if issue:
        issue_invoice(invoice, user=user)
    return invoice


def invoice_exam_request(exam_request, *, user=None) -> Invoice:
    """Facture brouillon d'une demande d'analyses ou d'imagerie."""
    if not exam_request.is_billable:
        raise ValidationError(_("Cette demande est déjà facturée ou annulée."))
    return invoice_billable_items(
        clinic=exam_request.clinic,
        patient=exam_request.patient,
        consultation=exam_request.consultation,
        items=[exam_request],
        user=user,
    )
