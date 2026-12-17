"""Administration Django des abonnements (lecture ; la gestion est sur le site)."""

from __future__ import annotations

from django.contrib import admin

from .models import Plan, Subscription, SubscriptionPayment


class ReadOnlyAdmin(admin.ModelAdmin):
    """Les écritures passent par le site, qui tient l'échéance et le journal."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Plan)
class PlanAdmin(admin.ModelAdmin):
    list_display = ("name", "price", "currency", "months", "is_active")


@admin.register(Subscription)
class SubscriptionAdmin(ReadOnlyAdmin):
    list_display = ("clinic", "plan", "ends_on", "is_blocked")
    list_filter = ("is_blocked", "plan")


@admin.register(SubscriptionPayment)
class SubscriptionPaymentAdmin(ReadOnlyAdmin):
    list_display = ("number", "subscription", "amount", "currency", "paid_on")
    date_hierarchy = "paid_on"
