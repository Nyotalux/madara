"""Administration Django du laboratoire et de l'imagerie."""

from __future__ import annotations

from django.contrib import admin

from .models import (
    ImagingRequest,
    ImagingRequestLine,
    LabRequest,
    LabRequestLine,
    LabResult,
)


class LabRequestLineInline(admin.TabularInline):
    model = LabRequestLine
    extra = 0
    raw_id_fields = ("test",)


class LabResultInline(admin.TabularInline):
    model = LabResult
    extra = 0
    fields = ("name", "value", "unit", "normal_range", "flag")
    readonly_fields = ("flag",)


@admin.register(LabRequest)
class LabRequestAdmin(admin.ModelAdmin):
    list_display = (
        "reference",
        "patient",
        "status",
        "is_urgent",
        "requested_at",
        "clinic",
    )
    list_filter = ("status", "is_urgent", "clinic")
    search_fields = ("reference", "patient__first_name", "patient__last_name")
    raw_id_fields = ("patient", "consultation", "prescriber", "invoice")
    readonly_fields = ("reference", "created_at", "updated_at", "created_by")
    inlines = [LabRequestLineInline, LabResultInline]


class ImagingRequestLineInline(admin.StackedInline):
    model = ImagingRequestLine
    extra = 0
    raw_id_fields = ("exam",)


@admin.register(ImagingRequest)
class ImagingRequestAdmin(admin.ModelAdmin):
    list_display = (
        "reference",
        "patient",
        "status",
        "is_urgent",
        "requested_at",
        "clinic",
    )
    list_filter = ("status", "is_urgent", "clinic")
    search_fields = ("reference", "patient__first_name", "patient__last_name")
    raw_id_fields = ("patient", "consultation", "prescriber", "invoice")
    readonly_fields = ("reference", "created_at", "updated_at", "created_by")
    inlines = [ImagingRequestLineInline]
