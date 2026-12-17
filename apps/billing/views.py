"""Vues web de la facturation (jalon 6).

Liste filtrable avec compteurs, création avec lignes dynamiques (formset),
émission, encaissement, impression et annulation. Les praticiens n'ont pas
accès à la facturation (cf. ``apps.billing.permissions`` et les décorateurs).
"""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.catalog.services import price_list
from apps.common.decorators import require_clinic, require_roles
from apps.common.pagination import paginate
from apps.inventory.services import sellable_products

from .forms import (
    ConsultationBillingForm,
    InvoiceFilterForm,
    InvoiceForm,
    InvoiceLineFormSet,
    PaymentForm,
    ProductLineFormSet,
)
from .models import Invoice, Payment
from .services import (
    BILLING_CANCEL_ROLES,
    BILLING_READ_ROLES,
    BILLING_WRITE_ROLES,
    add_payment,
    bill_consultation,
    cancel_invoice,
    change_currency,
    collected_total,
    consultations_to_bill,
    convert_lines,
    create_invoice,
    delete_payment,
    invoice_exam_request,
    issue_invoice,
    overdue_invoices,
    product_line,
    unpaid_invoices,
)

INVOICE_SCOPED_STATUSES = {
    "dues": (Invoice.Status.ISSUED, Invoice.Status.PARTIAL),
    "en-cours": (Invoice.Status.ISSUED, Invoice.Status.PARTIAL),
    "payees": (Invoice.Status.PAID,),
}


# ---------------------------------------------------------------------------
# Lecture
# ---------------------------------------------------------------------------


@login_required
@require_clinic
@require_roles(*BILLING_READ_ROLES)
def invoice_list(request):
    """Factures de la clinique : recherche, état, impayés, compteurs."""
    clinic = request.clinic
    invoices = Invoice.objects.filter(clinic=clinic).select_related(
        "patient", "consultation"
    )

    form = InvoiceFilterForm(request.GET or None)
    needle = (request.GET.get("q") or "").strip()
    if len(needle) >= 2:
        invoices = invoices.filter(
            Q(reference__icontains=needle)
            | Q(patient__first_name__icontains=needle)
            | Q(patient__last_name__icontains=needle)
            | Q(patient__phone__icontains=needle)
        )
    status = request.GET.get("status") or ""
    if status in Invoice.Status.values:
        invoices = invoices.filter(status=status)
    reglement = request.GET.get("impayees") or ""
    if reglement == "dues":
        invoices = overdue_invoices().filter(clinic=clinic)
    elif reglement == "en-cours":
        invoices = invoices.filter(
            status__in=(Invoice.Status.ISSUED, Invoice.Status.PARTIAL)
        )
    elif reglement == "payees":
        invoices = invoices.filter(status=Invoice.Status.PAID)

    page = paginate(request, invoices)
    today = timezone.localdate()
    month_start = today.replace(day=1)
    stats = {
        "issued": Invoice.objects.filter(
            clinic=clinic, status=Invoice.Status.ISSUED
        ).count(),
        "overdue": overdue_invoices(clinic).count(),
        "collected_month": collected_total(
            Payment.objects.filter(clinic=clinic, paid_at__gte=month_start)
        ),
        "outstanding": sum(
            invoice.amount_due_base for invoice in unpaid_invoices(clinic)
        ),
    }
    context = {
        "form": form,
        "invoices": page["page_obj"].object_list,
        "result_count": invoices.count(),
        "stats": stats,
        "today": today,
        **page,
    }
    return render(request, "billing/invoice_list.html", context)


@login_required
@require_clinic
@require_roles(*BILLING_READ_ROLES)
def invoice_detail(request, pk: int):
    """Fiche facture : lignes, règlements, actions disponibles."""
    invoice = _invoice_or_404(request, pk)
    context = {
        "invoice": invoice,
        "can_write": _has_role(request, BILLING_WRITE_ROLES),
        "can_cancel": _has_role(request, BILLING_CANCEL_ROLES),
    }
    return render(request, "billing/invoice_detail.html", context)


@login_required
@require_clinic
@require_roles(*BILLING_READ_ROLES)
def invoice_print(request, pk: int):
    """Version imprimable (lecture seule, sans actions)."""
    invoice = _invoice_or_404(request, pk)
    return render(request, "billing/invoice_print.html", {"invoice": invoice})


# ---------------------------------------------------------------------------
# Écriture
# ---------------------------------------------------------------------------


@login_required
@require_clinic
@require_roles(*BILLING_WRITE_ROLES)
def invoice_create(request):
    """Nouvelle facture : en-tête, prestations et articles du stock."""
    clinic = request.clinic
    form = InvoiceForm(clinic=clinic)
    formset = InvoiceLineFormSet()
    products = sellable_products(clinic)
    product_options = {"prefix": "products", "form_kwargs": {"products": products}}
    product_formset = ProductLineFormSet(**product_options)

    if request.method == "POST":
        form = InvoiceForm(request.POST, clinic=clinic)
        formset = InvoiceLineFormSet(request.POST)
        if "products-TOTAL_FORMS" in request.POST:
            product_formset = ProductLineFormSet(request.POST, **product_options)
        products_valid = not product_formset.is_bound or product_formset.is_valid()
        if form.is_valid() and formset.is_valid() and products_valid:
            lines = [
                cleaned
                for subform in formset
                for cleaned in [subform.cleaned_line()]
                if cleaned
            ]
            quotation = {
                "currency": form.cleaned_data["currency"],
                "exchange_rate": form.cleaned_data["exchange_rate"],
            }
            try:
                if product_formset.is_bound:
                    sold = [
                        product_line(clinic, row["product"], row.get("quantity") or 1)
                        for row in product_formset.cleaned_data
                        if row.get("product")
                    ]
                    lines += convert_lines(clinic, sold, **quotation)
                invoice = create_invoice(
                    clinic=clinic,
                    patient=form.cleaned_data["patient"],
                    consultation=form.cleaned_data.get("consultation"),
                    tax_rate=form.cleaned_data.get("tax_rate"),
                    due_days=form.cleaned_data.get("due_days"),
                    status=(
                        Invoice.Status.ISSUED
                        if request.POST.get("emit") == "1"
                        else Invoice.Status.DRAFT
                    ),
                    notes=form.cleaned_data.get("notes") or "",
                    lines=lines,
                    **quotation,
                    user=request.user,
                )
            except ValidationError as error:
                messages.error(request, _format_error(error))
            else:
                messages.success(
                    request,
                    _("Facture %(reference)s créée.") % {"reference": invoice.reference},
                )
                return redirect("web:invoice-detail", pk=invoice.pk)
        messages.error(request, _("Vérifiez le formulaire de facture."))

    return render(
        request,
        "billing/invoice_form.html",
        {
            "form": form,
            "formset": formset,
            "product_formset": product_formset,
            "has_products": products.exists(),
            "price_list": price_list(clinic),
        },
    )


@login_required
@require_clinic
@require_roles(*BILLING_WRITE_ROLES)
def invoice_edit(request, pk: int):
    """Modification d'un brouillon : en-tête et lignes."""
    invoice = _invoice_or_404(request, pk)
    if invoice.status != Invoice.Status.DRAFT:
        messages.error(
            request,
            _("Seul un brouillon est modifiable ; la facture %(reference)s est émise.")
            % {"reference": invoice.reference},
        )
        return redirect("web:invoice-detail", pk=invoice.pk)

    form = InvoiceForm(request.POST or None, instance=invoice, clinic=request.clinic)
    if request.method == "POST":
        if form.is_valid():
            try:
                with transaction.atomic():
                    invoice = form.save()
                    change_currency(
                        invoice,
                        currency=form.cleaned_data["currency"],
                        exchange_rate=form.cleaned_data["exchange_rate"],
                    )
            except ValidationError as error:
                messages.error(request, _format_error(error))
            else:
                messages.success(request, _("Facture mise à jour."))
                return redirect("web:invoice-detail", pk=invoice.pk)
        else:
            messages.error(request, _("Vérifiez le formulaire."))

    return render(
        request,
        "billing/invoice_form.html",
        {"form": form, "invoice": invoice, "editing": True},
    )


@login_required
@require_clinic
@require_roles(*BILLING_WRITE_ROLES)
def invoice_issue(request, pk: int):
    """Émet un brouillon : échéance calculée, lignes verrouillées."""
    invoice = _invoice_or_404(request, pk)
    if request.method == "POST":
        try:
            issue_invoice(invoice, user=request.user)
        except ValidationError as error:
            messages.error(request, _format_error(error))
        else:
            messages.success(
                request,
                _("Facture %(reference)s émise.") % {"reference": invoice.reference},
            )
    return redirect("web:invoice-detail", pk=invoice.pk)


@login_required
@require_clinic
@require_roles(*BILLING_CANCEL_ROLES)
def invoice_cancel(request, pk: int):
    """Annule une facture sans règlement (motif obligatoire)."""
    invoice = _invoice_or_404(request, pk)
    if request.method == "POST":
        reason = (request.POST.get("reason") or "").strip()
        try:
            cancel_invoice(invoice, reason=reason, user=request.user)
        except ValidationError as error:
            messages.error(request, _format_error(error))
        else:
            messages.success(
                request,
                _("Facture %(reference)s annulée.") % {"reference": invoice.reference},
            )
    return redirect("web:invoice-detail", pk=invoice.pk)


@login_required
@require_clinic
@require_roles(*BILLING_WRITE_ROLES)
def invoice_payment(request, pk: int):
    """Encaisse un règlement (partiel ou solde)."""
    invoice = _invoice_or_404(request, pk)
    form = PaymentForm(request.POST or None, invoice=invoice)
    if request.method == "POST" and form.is_valid():
        try:
            payment = add_payment(
                invoice,
                amount=form.cleaned_data["amount"],
                method=form.cleaned_data["method"],
                currency=form.cleaned_data["currency"],
                exchange_rate=form.cleaned_data["exchange_rate"],
                paid_at=form.cleaned_data.get("paid_at"),
                reference=form.cleaned_data.get("reference") or "",
                user=request.user,
            )
        except ValidationError as error:
            form.add_error(None, _format_error(error))
        else:
            messages.success(
                request,
                _("Règlement de %(montant)s enregistré.")
                % {"montant": f"{payment.received_amount:.2f} {payment.received_label}"},
            )
            return redirect("web:invoice-detail", pk=invoice.pk)
    return render(
        request,
        "billing/payment_form.html",
        {"form": form, "invoice": invoice},
    )


@login_required
@require_clinic
@require_roles(*BILLING_WRITE_ROLES)
def payment_delete(request, pk: int, payment_pk: int):
    """Retire un règlement (erreur de saisie) et recalcule la facture."""
    invoice = _invoice_or_404(request, pk)
    payment = get_object_or_404(Payment.objects.filter(invoice=invoice), pk=payment_pk)
    if request.method == "POST":
        delete_payment(payment, user=request.user)
        messages.success(request, _("Règlement retiré."))
    return redirect("web:invoice-detail", pk=invoice.pk)


# ---------------------------------------------------------------------------
# Aides
# ---------------------------------------------------------------------------
# Facturation depuis la consultation ou une demande d'examens
# ---------------------------------------------------------------------------


@login_required
@require_clinic
@require_roles(*BILLING_WRITE_ROLES)
def billing_pending(request):
    """Consultations qui n'ont encore donné lieu à aucune facture."""
    consultations = consultations_to_bill(request.clinic)
    needle = (request.GET.get("q") or "").strip()
    if needle:
        consultations = consultations.filter(
            Q(patient__first_name__icontains=needle)
            | Q(patient__last_name__icontains=needle)
            | Q(patient__reference__icontains=needle)
            | Q(reference__icontains=needle)
        )
    page = paginate(request, consultations)
    return render(
        request,
        "billing/pending_list.html",
        {"consultations": page["page_obj"].object_list, "needle": needle, **page},
    )


@login_required
@require_clinic
@require_roles(*BILLING_WRITE_ROLES)
def invoice_from_consultation(request, pk: int):
    """Choix de ce qu'on facture : consultation, actes, examens, médicaments."""
    from apps.consultations.models import Consultation

    consultation = get_object_or_404(
        Consultation.objects.filter(clinic=request.clinic), pk=pk
    )
    form = ConsultationBillingForm(request.POST or None, consultation=consultation)
    if request.method == "POST" and form.is_valid():
        issue = request.POST.get("emit") == "1"
        try:
            invoice = bill_consultation(
                consultation,
                fee_act=form.cleaned_data.get("fee_act"),
                item_keys=form.cleaned_data["items"],
                medicines=form.medicines(),
                currency=form.cleaned_data["currency"],
                exchange_rate=form.cleaned_data["exchange_rate"],
                issue=issue,
                user=request.user,
            )
        except ValidationError as error:
            messages.error(request, _format_error(error))
        else:
            message = (
                _("Facture %(reference)s émise.")
                if issue
                else _(
                    "Facture %(reference)s préparée en brouillon : "
                    "vérifiez-la puis émettez-la."
                )
            )
            messages.success(request, message % {"reference": invoice.reference})
            return redirect("web:invoice-detail", pk=invoice.pk)
    return render(
        request,
        "billing/consultation_billing.html",
        {
            "form": form,
            "consultation": consultation,
            "invoices": consultation.invoices.all(),
        },
    )


@login_required
@require_clinic
@require_roles(*BILLING_WRITE_ROLES)
def invoice_from_exam(request, kind: str, pk: int):
    """Facture brouillon d'une demande d'analyses ou d'imagerie."""
    from apps.diagnostics.views import SPECS

    spec = SPECS.get(kind)
    if spec is None:
        raise Http404
    exam_request = get_object_or_404(
        spec.model.objects.filter(clinic=request.clinic), pk=pk
    )
    if request.method != "POST":
        return redirect(f"web:{spec.url}-detail", pk=exam_request.pk)
    try:
        invoice = invoice_exam_request(exam_request, user=request.user)
    except ValidationError as error:
        messages.error(request, _format_error(error))
        return redirect(f"web:{spec.url}-detail", pk=exam_request.pk)
    messages.success(
        request,
        _("Facture %(reference)s préparée en brouillon : vérifiez-la puis émettez-la.")
        % {"reference": invoice.reference},
    )
    return redirect("web:invoice-detail", pk=invoice.pk)


# ---------------------------------------------------------------------------


def _invoice_or_404(request, pk: int) -> Invoice:
    return get_object_or_404(
        Invoice.objects.filter(clinic=request.clinic).select_related("patient"),
        pk=pk,
    )


def _has_role(request, roles) -> bool:
    if request.user.is_platform_staff:
        return True
    membership = getattr(request, "clinic_membership", None)
    return bool(membership and membership.role in roles)


def _format_error(error: ValidationError) -> str:
    if hasattr(error, "message_dict"):
        parts = []
        for _field, messages_list in error.message_dict.items():
            parts.extend(str(message) for message in messages_list)
        return " ".join(parts)
    return " ".join(str(message) for message in error.messages)
