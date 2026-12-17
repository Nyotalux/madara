"""Formulaires des horaires de travail et des absences."""

from __future__ import annotations

from django import forms
from django.utils.translation import gettext_lazy as _


def _time_field(label):
    return forms.TimeField(
        label=label,
        required=False,
        widget=forms.TimeInput(
            attrs={"type": "time", "class": "form-control"}, format="%H:%M"
        ),
    )


class DayHoursForm(forms.Form):
    """Une journée de la semaine type."""

    works = forms.BooleanField(label=_("Travaille"), required=False)
    start_time = _time_field(_("De"))
    end_time = _time_field(_("À"))

    def clean(self):
        cleaned = super().clean()
        start, end = cleaned.get("start_time"), cleaned.get("end_time")
        if cleaned.get("works") and not self.errors and not (start and end):
            raise forms.ValidationError(_("Indiquez les heures de début et de fin."))
        if start and end and end <= start:
            raise forms.ValidationError(_("La fin doit être après le début."))
        return cleaned


class ConsultationDurationForm(forms.Form):
    duration = forms.IntegerField(
        label=_("Durée d'une consultation (minutes)"),
        min_value=5,
        max_value=240,
        widget=forms.NumberInput(attrs={"class": "form-control", "step": 5}),
        help_text=_("Découpe les créneaux proposés à la prise de rendez-vous."),
    )


class AbsenceForm(forms.Form):
    """Congé, formation, empêchement ; sans heure, la journée est entière."""

    start_date = forms.DateField(
        label=_("Du"),
        widget=forms.DateInput(attrs={"type": "date", "class": "form-control"}),
    )
    start_time = _time_field(_("À partir de (facultatif)"))
    end_date = forms.DateField(
        label=_("Au"),
        widget=forms.DateInput(attrs={"type": "date", "class": "form-control"}),
    )
    end_time = _time_field(_("Jusqu'à (facultatif)"))
    reason = forms.CharField(
        label=_("Motif"),
        max_length=160,
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": _("Congé, formation…")}
        ),
    )

    def clean(self):
        cleaned = super().clean()
        first, last = cleaned.get("start_date"), cleaned.get("end_date")
        if first and last:
            start, end = cleaned.get("start_time"), cleaned.get("end_time")
            if last < first or (last == first and start and end and end <= start):
                raise forms.ValidationError(_("La fin doit être après le début."))
        return cleaned
