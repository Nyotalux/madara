"""Administration Django du laboratoire et de l'imagerie."""

from __future__ import annotations

from django.contrib import admin

from .models import (
    ImagingAttachment,
    ImagingRequest,
    ImagingRequestLine,
    LabRequest,
    LabRequestLine,
    LabResult,
    LabSample,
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


@admin.register(LabSample)
class LabSampleAdmin(admin.ModelAdmin):
    list_display = (
        "reference",
        "request",
        "sample_type",
        "status",
        "collected_at",
        "collected_by",
        "clinic",
    )
    list_filter = ("status", "sample_type", "clinic")
    search_fields = ("reference", "container_code", "request__reference")
    raw_id_fields = ("request", "lines", "collected_by", "rejected_by")
    readonly_fields = ("reference", "created_at", "updated_at", "created_by")


@admin.register(ImagingAttachment)
class ImagingAttachmentAdmin(admin.ModelAdmin):
    list_display = ("title", "kind", "line", "created_at", "created_by", "clinic")
    list_filter = ("kind", "clinic")
    search_fields = ("title", "line__request__reference")
    raw_id_fields = ("line",)
    readonly_fields = ("created_at", "updated_at", "created_by")
