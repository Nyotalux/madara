"""Formulaires des demandes d'examens complémentaires."""

from __future__ import annotations

from django import forms
from django.conf import settings
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import Membership
from apps.appointments.forms import practitioners_of
from apps.catalog.models import ImagingExam, LabTest
from apps.patients.models import Patient

from .models import ExamStatus, ImagingAttachment, ImagingRequestLine


class _ExamRequestForm(forms.Form):
    """En-tête commun : patient, prescripteur, urgence, renseignements cliniques."""

    patient = forms.ModelChoiceField(queryset=Patient.objects.none(), label=_("Patient"))
    prescriber = forms.ModelChoiceField(
        queryset=Membership.objects.none(),
        label=_("Prescripteur"),
        required=False,
    )
    external_prescriber = forms.CharField(
        label=_("Ou prescripteur externe"),
        required=False,
        max_length=120,
        widget=forms.TextInput(attrs={"placeholder": _("Dr …, cabinet …")}),
    )
    is_urgent = forms.BooleanField(label=_("Urgent"), required=False)
    clinical_info = forms.CharField(
        label=_("Renseignements cliniques"),
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    notes = forms.CharField(
        label=_("Notes internes"),
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    items_field = ""

    def __init__(
        self, *args, clinic=None, consultation=None, lock_prescriber=None, **kwargs
    ):
        super().__init__(*args, **kwargs)
        self.consultation = consultation
        if clinic is not None:
            self.fields["patient"].queryset = Patient.objects.filter(clinic=clinic)
            self.fields["prescriber"].queryset = practitioners_of(clinic)
        if consultation is not None:
            self.fields["patient"].queryset = Patient.objects.filter(
                pk=consultation.patient_id
            )
            self.fields["patient"].initial = consultation.patient_id
            self.fields["patient"].disabled = True
            self.fields["prescriber"].queryset = Membership.objects.filter(
                pk=consultation.practitioner_id
            )
            self.fields["prescriber"].initial = consultation.practitioner_id
            self.fields["prescriber"].disabled = True
            self.fields["external_prescriber"].disabled = True
        elif lock_prescriber is not None:
            self.fields["prescriber"].initial = lock_prescriber.pk
        for field in self.fields.values():
            if isinstance(
                field.widget, (forms.CheckboxInput, forms.CheckboxSelectMultiple)
            ):
                continue
            field.widget.attrs["class"] = "form-control"

    def clean(self):
        data = super().clean()
        if (
            self.consultation is None
            and not data.get("prescriber")
            and not (data.get("external_prescriber") or "").strip()
        ):
            self.add_error(
                "prescriber", _("Indiquez un prescripteur de la clinique ou externe.")
            )
        return data


class LabRequestForm(_ExamRequestForm):
    tests = forms.ModelMultipleChoiceField(
        queryset=LabTest.objects.none(),
        label=_("Analyses"),
        widget=forms.CheckboxSelectMultiple,
        error_messages={"required": _("Choisissez au moins une analyse.")},
    )

    def __init__(self, *args, clinic=None, **kwargs):
        super().__init__(*args, clinic=clinic, **kwargs)
        if clinic is not None:
            self.fields["tests"].queryset = LabTest.objects.filter(
                clinic=clinic, is_active=True
            ).order_by("name")


class ImagingRequestForm(_ExamRequestForm):
    exams = forms.ModelMultipleChoiceField(
        queryset=ImagingExam.objects.none(),
        label=_("Examens"),
        widget=forms.CheckboxSelectMultiple,
        error_messages={"required": _("Choisissez au moins un examen.")},
    )

    def __init__(self, *args, clinic=None, **kwargs):
        super().__init__(*args, clinic=clinic, **kwargs)
        if clinic is not None:
            self.fields["exams"].queryset = ImagingExam.objects.filter(
                clinic=clinic, is_active=True
            ).order_by("modality", "name")


class ExamFilterForm(forms.Form):
    q = forms.CharField(
        label=_("Recherche"),
        required=False,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": _("Patient, référence, code échantillon…"),
            }
        ),
    )
    status = forms.ChoiceField(
        label=_("Statut"),
        required=False,
        choices=[("", _("Tous")), ("OPEN", _("À traiter")), *ExamStatus.choices],
        widget=forms.Select(attrs={"class": "form-control"}),
    )
    urgent = forms.BooleanField(label=_("Urgentes seulement"), required=False)


class ExamCancelForm(forms.Form):
    reason = forms.CharField(
        label=_("Motif de l'annulation"),
        max_length=255,
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )


class SampleRejectForm(forms.Form):
    reason = forms.CharField(
        label=_("Motif du rejet"),
        max_length=255,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": _("Hémolysé, insuffisant…")}
        ),
    )


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    """Plusieurs fichiers dans un seul champ ; renvoie toujours une liste."""

    widget = MultipleFileInput

    def clean(self, data, initial=None):
        files = data if isinstance(data, (list, tuple)) else [data]
        return [super(MultipleFileField, self).clean(file, initial) for file in files]


class ImagingAttachmentForm(forms.Form):
    """Dépôt de clichés ou du compte rendu signé (contrôlés par le service)."""

    line = forms.ModelChoiceField(
        queryset=ImagingRequestLine.objects.none(), label=_("Examen"), empty_label=None
    )
    kind = forms.ChoiceField(label=_("Nature"), choices=ImagingAttachment.Kind.choices)
    title = forms.CharField(
        label=_("Intitulé"),
        required=False,
        max_length=150,
        help_text=_("À défaut, le nom du fichier."),
    )
    files = MultipleFileField(label=_("Fichiers"))

    def __init__(self, *args, exam_request, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["line"].queryset = exam_request.lines.all()
        self.fields["files"].help_text = _(
            "%(extensions)s — %(size)s Mo maximum par fichier."
        ) % {
            "extensions": ", ".join(settings.IMAGING_ALLOWED_EXTENSIONS).upper(),
            "size": settings.MAX_IMAGING_UPLOAD_SIZE_MB,
        }
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-control"
