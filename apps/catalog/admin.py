"""Administration Django du catalogue des prestations."""

from __future__ import annotations

from django.contrib import admin

from .models import ImagingExam, LabTest, LabTestParameter, MedicalAct


@admin.register(MedicalAct)
class MedicalActAdmin(admin.ModelAdmin):
    list_display = ("name", "code", "category", "price", "clinic", "is_active")
    list_filter = ("category", "is_active", "clinic")
    search_fields = ("name", "code")


class LabTestParameterInline(admin.TabularInline):
    model = LabTestParameter
    extra = 1


@admin.register(LabTest)
class LabTestAdmin(admin.ModelAdmin):
    list_display = ("name", "code", "sample_type", "price", "clinic", "is_active")
    list_filter = ("sample_type", "is_active", "clinic")
    search_fields = ("name", "code")
    inlines = [LabTestParameterInline]


@admin.register(ImagingExam)
class ImagingExamAdmin(admin.ModelAdmin):
    list_display = ("name", "code", "modality", "price", "clinic", "is_active")
    list_filter = ("modality", "is_active", "clinic")
    search_fields = ("name", "code")
