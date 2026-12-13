"""Catalogue des prestations et tarifs de la clinique.

Trois référentiels, chacun avec son prix, alimentent la consultation, les
examens complémentaires et la facturation :

- ``MedicalAct`` : actes et prestations (consultation, acte technique, soins) ;
- ``LabTest`` et ses ``LabTestParameter`` : analyses de laboratoire, avec les
  valeurs normales (générales ou par sexe) qui servent à signaler les résultats
  anormaux ;
- ``ImagingExam`` : examens d'imagerie, avec un modèle de compte rendu qui
  pré-remplit le rapport du radiologue.

Les prix sont recopiés au moment de l'usage (acte réalisé, demande d'examen) :
une révision du tarif ne modifie pas ce qui a déjà été prescrit ou facturé.
"""

from __future__ import annotations

from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.common.models import BaseModel, CommentMixin

PRICE_FIELD_KWARGS = {
    "max_digits": 10,
    "decimal_places": 2,
    "default": Decimal("0"),
    "validators": [MinValueValidator(Decimal("0"))],
}


class CatalogItem(BaseModel, CommentMixin):
    """Socle commun : code court, désignation, prix."""

    code = models.CharField(
        _("code"),
        max_length=20,
        blank=True,
        help_text=_("Code court facultatif (ex. : NFS, CS, RX-TH)."),
    )
    name = models.CharField(_("désignation"), max_length=160)
    price = models.DecimalField(_("tarif"), **PRICE_FIELD_KWARGS)

    class Meta:
        abstract = True
        ordering = ["name"]

    def __str__(self):
        return f"{self.code} — {self.name}" if self.code else self.name

    @property
    def display_name(self) -> str:
        return str(self)


class MedicalAct(CatalogItem):
    """Acte ou prestation facturable réalisé pendant une consultation."""

    class Category(models.TextChoices):
        CONSULTATION = "CONSULTATION", _("Consultation")
        PROCEDURE = "PROCEDURE", _("Acte technique")
        NURSING = "NURSING", _("Soins infirmiers")
        OTHER = "OTHER", _("Autre prestation")

    category = models.CharField(
        _("catégorie"),
        max_length=16,
        choices=Category.choices,
        default=Category.PROCEDURE,
    )
    duration_minutes = models.PositiveSmallIntegerField(
        _("durée indicative (min)"), null=True, blank=True
    )

    class Meta(CatalogItem.Meta):
        verbose_name = _("acte")
        verbose_name_plural = _("actes")
        indexes = [models.Index(fields=["clinic", "category"])]


class LabTest(CatalogItem):
    """Analyse de laboratoire (examen biologique)."""

    class SampleType(models.TextChoices):
        BLOOD = "BLOOD", _("Sang")
        URINE = "URINE", _("Urines")
        STOOL = "STOOL", _("Selles")
        SWAB = "SWAB", _("Prélèvement (écouvillon)")
        CSF = "CSF", _("Liquide céphalo-rachidien")
        OTHER = "OTHER", _("Autre")

    sample_type = models.CharField(
        _("type de prélèvement"),
        max_length=8,
        choices=SampleType.choices,
        default=SampleType.BLOOD,
    )
    turnaround = models.CharField(
        _("délai de rendu"),
        max_length=40,
        blank=True,
        help_text=_("Ex. : 2 h, 24 h, 3 jours."),
    )

    class Meta(CatalogItem.Meta):
        verbose_name = _("analyse")
        verbose_name_plural = _("analyses")

    @property
    def parameter_count(self) -> int:
        return self.parameters.count()


class LabTestParameter(models.Model):
    """Paramètre mesuré par une analyse, avec ses valeurs de référence.

    Les intervalles s'écrivent ``3.5-5.5``, ``<200`` ou ``>60`` pour un résultat
    chiffré ; pour un résultat qualitatif, la valeur attendue (``Négatif``).
    """

    class ValueType(models.TextChoices):
        QUANTITATIVE = "QUANTITATIVE", _("Chiffré")
        QUALITATIVE = "QUALITATIVE", _("Qualitatif")

    test = models.ForeignKey(
        LabTest,
        verbose_name=_("analyse"),
        on_delete=models.CASCADE,
        related_name="parameters",
    )
    sequence = models.PositiveSmallIntegerField(_("ordre"), default=10)
    name = models.CharField(_("paramètre"), max_length=120)
    unit = models.CharField(_("unité"), max_length=30, blank=True)
    value_type = models.CharField(
        _("type de résultat"),
        max_length=12,
        choices=ValueType.choices,
        default=ValueType.QUANTITATIVE,
    )
    normal_range = models.CharField(
        _("valeurs normales"),
        max_length=60,
        blank=True,
        help_text=_("Ex. : 3.5-5.5, <200, >60, Négatif."),
    )
    normal_range_male = models.CharField(
        _("valeurs normales (homme)"), max_length=60, blank=True
    )
    normal_range_female = models.CharField(
        _("valeurs normales (femme)"), max_length=60, blank=True
    )

    class Meta:
        verbose_name = _("paramètre d'analyse")
        verbose_name_plural = _("paramètres d'analyse")
        ordering = ["sequence", "id"]

    def __str__(self):
        return f"{self.test.name} — {self.name}"

    def range_for(self, gender: str = "") -> str:
        """Intervalle applicable au sexe du patient (``M``, ``F`` ou inconnu)."""
        if gender == "M" and self.normal_range_male:
            return self.normal_range_male
        if gender == "F" and self.normal_range_female:
            return self.normal_range_female
        return self.normal_range


class ImagingExam(CatalogItem):
    """Examen d'imagerie médicale."""

    class Modality(models.TextChoices):
        XRAY = "XRAY", _("Radiographie")
        ULTRASOUND = "ULTRASOUND", _("Échographie")
        CT = "CT", _("Scanner")
        MRI = "MRI", _("IRM")
        MAMMOGRAPHY = "MAMMOGRAPHY", _("Mammographie")
        OTHER = "OTHER", _("Autre")

    modality = models.CharField(
        _("modalité"),
        max_length=12,
        choices=Modality.choices,
        default=Modality.XRAY,
    )
    report_template = models.TextField(
        _("modèle de compte rendu"),
        blank=True,
        help_text=_("Texte proposé au radiologue lors de la saisie du compte rendu."),
    )

    class Meta(CatalogItem.Meta):
        verbose_name = _("examen d'imagerie")
        verbose_name_plural = _("examens d'imagerie")
        indexes = [models.Index(fields=["clinic", "modality"])]
