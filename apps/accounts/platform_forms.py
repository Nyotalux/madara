"""Formulaires de l'espace superadmin : comptes, accès et cliniques."""

from __future__ import annotations

from zoneinfo import available_timezones

from django import forms
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from apps.common.currencies import currency_choices

from .models import Clinic, Membership, Specialty, User


class AccountForm(forms.ModelForm):
    """Identité d'un compte et droit d'administrer la plateforme."""

    class Meta:
        model = User
        fields = ["first_name", "last_name", "email", "phone", "is_platform_staff"]
        labels = {"is_platform_staff": _("Superadmin de la plateforme")}
        help_texts = {
            "is_platform_staff": _("Accès à toutes les cliniques et à cet espace.")
        }

    def __init__(self, *args, editor=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["last_name"].required = True
        if self.instance.pk and editor is not None and editor.pk == self.instance.pk:
            # Se retirer soi-même ce droit fermerait l'espace sans retour.
            self.fields["is_platform_staff"].disabled = True

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exclude(pk=self.instance.pk).exists():
            raise ValidationError(_("Un compte utilise déjà cette adresse."))
        return email

    def save(self, commit=True):
        user = super().save(commit=False)
        if user.pk and "is_platform_staff" in self.changed_data:
            if not user.is_platform_staff:
                # L'administration Django s'ouvre avec ces deux droits.
                user.is_staff = user.is_superuser = False
        if commit:
            user.save()
        return user


class AccessForm(forms.Form):
    """Rôle dans une clinique, avec les mentions portées sur les ordonnances."""

    clinic = forms.ModelChoiceField(label=_("Clinique"), queryset=Clinic.objects.none())
    role = forms.ChoiceField(
        label=_("Rôle"), choices=[("", "---------"), *Membership.Role.choices]
    )
    specialty = forms.ModelChoiceField(
        label=_("Spécialité"),
        queryset=Specialty.objects.all(),
        required=False,
        help_text=_("Soignants : imprimée sur les ordonnances."),
    )
    license_number = forms.CharField(
        label=_("N° de licence"),
        max_length=60,
        required=False,
        help_text=_("Soignants : imprimé sur les ordonnances."),
    )

    def __init__(self, *args, optional=False, exclude_user=None, **kwargs):
        super().__init__(*args, **kwargs)
        clinics = Clinic.objects.filter(is_active=True)
        if exclude_user is not None:
            clinics = clinics.exclude(memberships__user=exclude_user)
        self.fields["clinic"].queryset = clinics
        if optional:
            self.fields["clinic"].required = False
            self.fields["role"].required = False

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("clinic") and not cleaned.get("role"):
            if "role" not in self.errors:
                self.add_error("role", _("Choisissez un rôle pour cette clinique."))
        return cleaned


class MembershipAccessForm(forms.Form):
    """Modification d'un accès existant."""

    role = forms.ChoiceField(label=_("Rôle"), choices=Membership.Role.choices)
    specialty = forms.ModelChoiceField(
        label=_("Spécialité"), queryset=Specialty.objects.all(), required=False
    )
    license_number = forms.CharField(
        label=_("N° de licence"), max_length=60, required=False
    )
    is_active = forms.BooleanField(label=_("Accès ouvert"), required=False)

    def __init__(self, *args, membership, **kwargs):
        profile = getattr(membership, "practitioner_profile", None)
        kwargs.setdefault("prefix", f"access-{membership.pk}")
        kwargs["initial"] = {
            "role": membership.role,
            "is_active": membership.is_active,
            "specialty": profile.specialty_id if profile else None,
            "license_number": profile.license_number if profile else "",
        }
        super().__init__(*args, **kwargs)


class AccountFilterForm(forms.Form):
    """Filtres de la liste des comptes."""

    q = forms.CharField(
        label=_("Recherche"),
        required=False,
        widget=forms.TextInput(attrs={"placeholder": _("Nom, e-mail, téléphone…")}),
    )
    clinic = forms.ModelChoiceField(
        label=_("Clinique"),
        queryset=Clinic.objects.all(),
        required=False,
        empty_label=_("Toutes"),
    )
    role = forms.ChoiceField(
        label=_("Rôle"),
        required=False,
        choices=[("", _("Tous")), *Membership.Role.choices, ("PLATFORM", "Superadmin")],
    )
    state = forms.ChoiceField(
        label=_("État"),
        required=False,
        choices=[
            ("", _("Tous")),
            ("active", _("Actifs")),
            ("inactive", _("Désactivés")),
            ("temporary", _("Mot de passe temporaire")),
            ("orphan", _("Sans clinique")),
        ],
    )


class ClinicForm(forms.ModelForm):
    """Fiche d'une clinique (en-tête des factures et ordonnances)."""

    class Meta:
        model = Clinic
        fields = [
            "name",
            "legal_name",
            "address",
            "city",
            "country",
            "phone",
            "emergency_phone",
            "email",
            "website",
            "tax_identifier",
            "license_number",
            "logo",
            "currency",
            "timezone",
            "tax_rate",
            "appointment_slot_minutes",
            "is_active",
        ]
        widgets = {"address": forms.Textarea(attrs={"rows": 2})}
        help_texts = {
            "tax_rate": _("0,20 = 20 % ; 0 = exonéré."),
            "is_active": _("Décochée, son personnel n'y a plus accès."),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["currency"] = forms.ChoiceField(
            label=_("Devise des tarifs"),
            choices=currency_choices(self.instance.currency),
            help_text=_("En changer ne convertit ni les tarifs ni les factures passées."),
        )

    @property
    def sections(self):
        """Champs regroupés pour la mise en page."""
        groups = [
            (_("Identité"), ["name", "legal_name", "logo", "license_number"]),
            (
                _("Coordonnées"),
                [
                    "address",
                    "city",
                    "country",
                    "phone",
                    "emergency_phone",
                    "email",
                    "website",
                ],
            ),
            (
                _("Réglages"),
                [
                    "currency",
                    "tax_rate",
                    "tax_identifier",
                    "timezone",
                    "appointment_slot_minutes",
                    "is_active",
                ],
            ),
        ]
        return [(title, [self[name] for name in names]) for title, names in groups]

    def clean_tax_rate(self):
        # Les factures attendent un ratio : 20 au lieu de 0,20 les bloquerait.
        value = self.cleaned_data["tax_rate"]
        if value > 1:
            raise ValidationError(_("Le taux de TVA est un ratio entre 0 et 1."))
        return value

    def clean_timezone(self):
        value = self.cleaned_data["timezone"]
        if value not in available_timezones():
            raise ValidationError(_("Fuseau inconnu (ex. : Africa/Casablanca)."))
        return value
