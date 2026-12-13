"""Formulaires du catalogue des prestations."""

from __future__ import annotations

from django import forms
from django.forms import inlineformset_factory
from django.utils.translation import gettext_lazy as _

from .models import ImagingExam, LabTest, LabTestParameter, MedicalAct


def _style(form: forms.BaseForm) -> None:
    for field in form.fields.values():
        if isinstance(field.widget, forms.CheckboxInput):
            continue
        css = field.widget.attrs.get("class", "")
        field.widget.attrs["class"] = f"{css} form-control".strip()


class _CatalogForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)
        self.fields["price"].widget.attrs.update({"step": "0.01", "min": "0"})

    def clean_name(self) -> str:
        return (self.cleaned_data.get("name") or "").strip()

    def clean_code(self) -> str:
        return (self.cleaned_data.get("code") or "").strip().upper()


class MedicalActForm(_CatalogForm):
    class Meta:
        model = MedicalAct
        fields = ["code", "name", "category", "price", "duration_minutes", "notes"]
        widgets = {"notes": forms.Textarea(attrs={"rows": 2})}


class LabTestForm(_CatalogForm):
    class Meta:
        model = LabTest
        fields = ["code", "name", "sample_type", "price", "turnaround", "notes"]
        widgets = {"notes": forms.Textarea(attrs={"rows": 2})}


class ImagingExamForm(_CatalogForm):
    class Meta:
        model = ImagingExam
        fields = ["code", "name", "modality", "price", "report_template", "notes"]
        widgets = {
            "report_template": forms.Textarea(
                attrs={
                    "rows": 8,
                    "placeholder": _("Technique :\n\nRésultats :\n\nConclusion :"),
                }
            ),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }


class LabTestParameterForm(forms.ModelForm):
    class Meta:
        model = LabTestParameter
        fields = [
            "sequence",
            "name",
            "unit",
            "value_type",
            "normal_range",
            "normal_range_male",
            "normal_range_female",
        ]
        widgets = {
            "sequence": forms.NumberInput(attrs={"min": 0, "style": "width:5rem"}),
            "name": forms.TextInput(attrs={"placeholder": _("Hémoglobine")}),
            "unit": forms.TextInput(attrs={"placeholder": _("g/dL")}),
            "normal_range": forms.TextInput(attrs={"placeholder": "12-16"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)


LabTestParameterFormSet = inlineformset_factory(
    LabTest,
    LabTestParameter,
    form=LabTestParameterForm,
    extra=3,
    can_delete=True,
)
