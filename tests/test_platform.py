"""Espace superadmin : comptes, réinitialisation de mot de passe, cliniques."""

from __future__ import annotations

import re

import pytest
from django.contrib.admin.models import LogEntry
from django.urls import reverse
from rest_framework.test import APIClient

from apps.accounts import services
from apps.accounts.models import Clinic, Membership, User

from .factories import PASSWORD, UserFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def superadmin(client, platform_admin):
    client.force_login(platform_admin)
    return platform_admin


def shown_password(response) -> str:
    html = response.content.decode()
    return re.search(r'id="temporary-password">([^<]+)<', html).group(1)


def new_account(clinic):
    return {
        "first_name": "Ines",
        "last_name": "Alaoui",
        "email": "ines@example.ma",
        "phone": "",
        "clinic": clinic.pk,
        "role": "DOCTOR",
        "specialty": "",
        "license_number": "L-42",
    }


@pytest.mark.parametrize("role", ["clinic_admin", "doctor", "accountant"])
def test_espace_reserve_au_superadmin(client, request, role, doctor_membership):
    target = doctor_membership.user
    client.force_login(request.getfixturevalue(role))
    for name, args in (
        ("platform-home", []),
        ("platform-users", []),
        ("platform-user-create", []),
        ("platform-user", [target.pk]),
        ("platform-user-reset", [target.pk]),
        ("platform-clinics", []),
        ("platform-clinic-create", []),
    ):
        url = reverse(f"web:{name}", args=args)
        assert client.get(url).status_code == 403
        assert client.post(url).status_code == 403
    assert (
        client.post(reverse("web:platform-user-toggle", args=[target.pk])).status_code
        == 403
    )
    target.refresh_from_db()
    assert target.check_password(PASSWORD)


def test_les_pages_s_affichent(client, superadmin, doctor_membership, clinic):
    for name, args in (
        ("platform-home", []),
        ("platform-users", []),
        ("platform-user-create", []),
        ("platform-user", [doctor_membership.user_id]),
        ("platform-user", [superadmin.pk]),
        ("platform-user-reset", [doctor_membership.user_id]),
        ("platform-clinics", []),
        ("platform-clinic-create", []),
        ("platform-clinic-edit", [clinic.pk]),
    ):
        assert client.get(reverse(f"web:{name}", args=args)).status_code == 200, name


def test_filtres_de_la_liste(client, superadmin, doctor, receptionist, clinic):
    orphan = UserFactory.create()

    def found(**params):
        response = client.get(reverse("web:platform-users"), params)
        return set(response.context["users"])

    assert found(role="DOCTOR") == {doctor}
    assert found(clinic=clinic.pk) == {doctor, receptionist}
    assert found(role="PLATFORM") == {superadmin}
    assert found(state="orphan") == {orphan}
    assert found(q=doctor.email) == {doctor}


def test_creation_puis_choix_du_mot_de_passe(client, superadmin, clinic):
    response = client.post(reverse("web:platform-user-create"), new_account(clinic))
    password = shown_password(response)
    user = User.objects.get(email="ines@example.ma")
    membership = user.memberships.get()
    assert membership.role == Membership.Role.DOCTOR
    assert membership.practitioner_profile.license_number == "L-42"
    assert membership.opening_hours.count() == 5
    assert not LogEntry.objects.filter(change_message__contains=password).exists()

    client.logout()
    client.post(reverse("web:login"), {"username": user.email, "password": password})
    change = reverse("web:change-password")
    assert client.get(reverse("web:dashboard")).url == change

    def choose(new):
        return client.post(
            change,
            {"old_password": password, "new_password1": new, "new_password2": new},
        )

    assert choose(password).status_code == 200  # le temporaire est refusé
    assert choose("UnAutreSecret-2026").status_code == 302
    assert client.get(reverse("web:dashboard")).status_code == 200


def test_clinique_obligatoire_sauf_pour_un_superadmin(client, superadmin, clinic):
    url = reverse("web:platform-user-create")
    data = {**new_account(clinic), "clinic": "", "role": ""}
    assert client.post(url, data).context["access"].errors
    assert not User.objects.filter(email="ines@example.ma").exists()
    platform = {**data, "is_platform_staff": "on"}
    assert client.post(url, {**platform, "clinic": clinic.pk}).context["access"].errors
    client.post(url, platform)
    assert User.objects.get(email="ines@example.ma").is_platform_staff


def test_reinitialisation_ferme_les_sessions_et_les_jetons(client, superadmin, doctor):
    session = client.__class__()
    session.force_login(doctor)
    api = APIClient()
    login = {"email": doctor.email, "password": PASSWORD}
    token = api.post(reverse("login"), login).json()["access"]
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    assert api.get(reverse("me")).status_code == 200

    url = reverse("web:platform-user-reset", args=[doctor.pk])
    client.get(url)
    doctor.refresh_from_db()
    assert doctor.check_password(PASSWORD)  # ouvrir la page ne change rien

    response = client.post(url)
    password = shown_password(response)
    assert "no-store" in response["Cache-Control"]
    doctor.refresh_from_db()
    assert doctor.check_password(password)
    assert doctor.must_change_password
    assert session.get(reverse("web:dashboard")).status_code == 302
    assert api.get(reverse("me")).status_code == 401
    api.credentials()
    login["password"] = password
    assert api.post(reverse("login"), login).status_code == 400
    assert LogEntry.objects.filter(object_id=str(doctor.pk), user=superadmin).exists()


def test_le_superadmin_ne_peut_pas_s_enfermer_dehors(client, superadmin):
    client.post(reverse("web:platform-user-toggle", args=[superadmin.pk]), {"active": 0})
    client.post(
        reverse("web:platform-user", args=[superadmin.pk]),
        {"last_name": "X", "email": superadmin.email},
    )
    superadmin.refresh_from_db()
    assert superadmin.is_active and superadmin.is_platform_staff


def test_retirer_le_droit_superadmin_ferme_aussi_l_admin_django(client, superadmin):
    other = UserFactory.create(is_platform_staff=True, is_staff=True, is_superuser=True)
    client.post(
        reverse("web:platform-user", args=[other.pk]),
        {"last_name": "Autre", "email": other.email},
    )
    other.refresh_from_db()
    assert not (other.is_platform_staff or other.is_staff or other.is_superuser)


def test_acces_ajoute_puis_suspendu(client, superadmin, receptionist, other_clinic):
    client.post(
        reverse("web:platform-access-add", args=[receptionist.pk]),
        {"clinic": other_clinic.pk, "role": "RECEPTION"},
    )
    membership = receptionist.memberships.get(clinic=other_clinic)
    prefix = f"access-{membership.pk}"
    client.post(
        reverse("web:platform-access-update", args=[receptionist.pk, membership.pk]),
        {f"{prefix}-role": "ADMIN"},
    )
    membership.refresh_from_db()
    assert membership.role == "ADMIN"
    assert not membership.is_active


def test_compte_desactive(client, superadmin, doctor):
    url = reverse("web:platform-user-toggle", args=[doctor.pk])
    client.post(url, {"active": "0"})
    doctor.refresh_from_db()
    assert not doctor.is_active


def test_superadmin_sans_clinique_puis_dans_une_clinique(client, superadmin, clinic):
    assert client.get(reverse("web:dashboard")).url == reverse("web:platform-home")
    client.post(reverse("web:platform-clinic-open", args=[clinic.pk]))
    response = client.get(reverse("web:dashboard"))
    assert response.status_code == 200
    assert response.context["clinic"] == clinic


def test_compte_sans_clinique_ne_boucle_pas(client):
    client.force_login(UserFactory.create())
    response = client.get(reverse("web:dashboard"), follow=True)
    assert response.status_code == 403
    assert "Aucune clinique" in response.content.decode()


def test_creation_d_une_clinique(client, superadmin):
    data = {
        "name": "Clinique Atlas",
        "country": "Maroc",
        "currency": "MAD",
        "timezone": "Africa/Casablanca",
        "appointment_slot_minutes": 20,
        "is_active": "on",
    }
    url = reverse("web:platform-clinic-create")
    assert client.post(url, {**data, "tax_rate": "20"}).status_code == 200
    assert client.post(url, {**data, "tax_rate": "0.20"}).status_code == 302
    assert Clinic.objects.get(name="Clinique Atlas").slug == "clinique-atlas"


def test_l_admin_de_clinique_modifie_sans_toucher_au_mot_de_passe(
    client, clinic_admin, clinic, doctor_membership, platform_admin
):
    client.force_login(clinic_admin)
    data = {"last_name": "Nouveau", "base_salary": "0", "password": "Pirate-2026-xyz"}
    user = doctor_membership.user
    response = client.post(
        reverse("web:staff-edit", args=[doctor_membership.pk]),
        {**data, "email": user.email, "role": "DOCTOR"},
    )
    assert response.status_code == 302
    user.refresh_from_db()
    assert user.last_name == "Nouveau"
    assert user.check_password(PASSWORD)

    # L'identité d'un superadmin ne se change pas depuis une clinique.
    access = Membership.objects.create(user=platform_admin, clinic=clinic, role="ADMIN")
    client.post(
        reverse("web:staff-edit", args=[access.pk]),
        {**data, "email": "pirate@example.ma", "role": "ADMIN"},
    )
    platform_admin.refresh_from_db()
    assert platform_admin.email == "plateforme@example.ma"


def test_mots_de_passe_temporaires_distincts():
    passwords = {services.generate_temporary_password() for _index in range(50)}
    assert len(passwords) == 50
