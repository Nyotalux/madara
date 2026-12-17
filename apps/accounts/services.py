"""Gestion des comptes par l'administrateur de la plateforme (superadmin).

Les mots de passe sont toujours générés : ils s'affichent une seule fois et
l'utilisateur doit en choisir un autre à sa première connexion. Chaque action
est journalisée dans ``django_admin_log``, sans le mot de passe.
"""

from __future__ import annotations

import secrets
from datetime import time

from django.contrib.admin.models import ADDITION, CHANGE, LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext as _

from .models import Membership, OpeningHour, PractitionerProfile, User

#: Sans caractères ambigus (0/O, 1/l/I) : le mot de passe se dicte ou se recopie.
PASSWORD_ALPHABET = "abcdefghjkmnpqrstuvwxyzACDEFGHJKLMNPQRTUVWXY2346789"
PRACTITIONER_ROLES = (Membership.Role.DOCTOR, Membership.Role.NURSE)


def generate_temporary_password() -> str:
    """Mot de passe aléatoire de 12 caractères, en trois groupes."""
    return "-".join(
        "".join(secrets.choice(PASSWORD_ALPHABET) for _index in range(4))
        for _group in range(3)
    )


def log_account_action(*, by, user, message: str, created: bool = False) -> None:
    LogEntry.objects.create(
        user_id=by.pk,
        content_type=ContentType.objects.get_for_model(User),
        object_id=str(user.pk),
        object_repr=str(user)[:200],
        action_flag=ADDITION if created else CHANGE,
        change_message=message,
    )


def account_history(user):
    """Actions de gestion menées sur ce compte, les plus récentes d'abord."""
    return LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(User), object_id=str(user.pk)
    ).select_related("user")


@transaction.atomic
def create_account(
    *, by, email, first_name="", last_name="", phone="", is_platform_staff=False
) -> tuple[User, str]:
    """Crée un compte ; renvoie aussi son mot de passe temporaire."""
    password = generate_temporary_password()
    user = User(
        email=email,
        first_name=first_name,
        last_name=last_name,
        phone=phone,
        is_platform_staff=is_platform_staff,
        must_change_password=True,
    )
    user.set_password(password)
    user.save()
    log_account_action(by=by, user=user, message=_("Compte créé"), created=True)
    return user, password


@transaction.atomic
def reset_password(user: User, *, by) -> str:
    """Remplace le mot de passe par un temporaire et ferme les sessions ouvertes.

    Sessions web et jetons mobiles dépendent de l'empreinte du mot de passe :
    la changer suffit à les invalider.
    """
    if user.pk == by.pk:
        raise ValidationError(_("Changez votre propre mot de passe depuis votre profil."))
    password = generate_temporary_password()
    user.set_password(password)
    user.must_change_password = True
    user.save(update_fields=["password", "must_change_password"])
    log_account_action(by=by, user=user, message=_("Mot de passe réinitialisé"))
    return password


@transaction.atomic
def set_account_active(user: User, active: bool, *, by) -> None:
    if user.pk == by.pk and not active:
        raise ValidationError(_("Vous ne pouvez pas désactiver votre propre compte."))
    user.is_active = active
    user.save(update_fields=["is_active"])
    log_account_action(
        by=by,
        user=user,
        message=_("Compte réactivé") if active else _("Compte désactivé"),
    )


@transaction.atomic
def save_membership(
    *, by, user, clinic, role, is_active=True, specialty=None, license_number=""
) -> Membership:
    """Donne (ou met à jour) le rôle d'un utilisateur dans une clinique.

    Un nouveau soignant reçoit des horaires par défaut : sans eux, aucun
    rendez-vous ne pourrait lui être donné.
    """
    membership, created = Membership.all_objects.get_or_create(
        user=user, clinic=clinic, defaults={"role": role, "is_active": is_active}
    )
    if not created:
        membership.role = role
        membership.is_active = is_active
        membership.save(update_fields=["role", "is_active", "updated_at"])

    if role in PRACTITIONER_ROLES:
        PractitionerProfile.objects.update_or_create(
            membership=membership,
            defaults={
                "profession": role,
                "specialty": specialty,
                "license_number": license_number,
            },
        )
        if not membership.opening_hours.exists():
            OpeningHour.objects.bulk_create(
                OpeningHour(
                    membership=membership,
                    weekday=weekday,
                    start_time=time(9),
                    end_time=time(17),
                )
                for weekday in range(5)
            )
    message = _("Accès à %(clinic)s : %(role)s") % {
        "clinic": clinic,
        "role": membership.get_role_display(),
    }
    if not is_active:
        message += " " + _("(suspendu)")
    log_account_action(by=by, user=user, message=message)
    return membership
