"""Abonnements : gestion superadmin, consultation, blocage, création de clinique."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import Clinic, Membership, User
from apps.subscriptions import services
from apps.subscriptions.models import Plan, Subscription, SubscriptionPayment

pytestmark = pytest.mark.django_db


@pytest.fixture
def plan():
    return Plan.objects.create(name="Standard", price=Decimal("50"), months=1)


def pay(clinic, by, **kwargs):
    today = timezone.localdate()
    values = {
        "amount": Decimal("50"),
        "currency": "USD",
        "months": 1,
        "starts_on": today,
        "paid_on": today,
        "method": "CASH",
        **kwargs,
    }
    return services.record_payment(clinic, by=by, **values)


# -- échéances ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("start", "months", "end"),
    [
        (date(2026, 1, 10), 1, date(2026, 2, 9)),
        (date(2026, 1, 1), 12, date(2026, 12, 31)),
        (date(2026, 1, 31), 1, date(2026, 2, 28)),
        (date(2026, 12, 15), 1, date(2027, 1, 14)),
    ],
)
def test_period_end(start, months, end):
    assert services.period_end(start, months) == end


def test_states(clinic):
    today = timezone.localdate()
    subscription = Subscription(clinic=clinic)
    assert subscription.state == "ACTIVE"
    for days, state in [(30, "ACTIVE"), (7, "ENDING"), (0, "ENDING"), (-1, "EXPIRED")]:
        subscription.ends_on = today + timedelta(days=days)
        assert subscription.state == state
    subscription.is_blocked = True
    assert subscription.state == "BLOCKED"


def test_payments_follow_each_other_and_can_be_undone(clinic, platform_admin):
    first = pay(clinic, platform_admin)
    subscription = Subscription.objects.get(clinic=clinic)
    assert subscription.ends_on == first.ends_on
    assert services.next_start(subscription) == first.ends_on + timedelta(days=1)
    second = pay(clinic, platform_admin, starts_on=services.next_start(subscription))
    with pytest.raises(ValidationError):
        services.cancel_payment(first, by=platform_admin)
    services.cancel_payment(second, by=platform_admin)
    subscription.refresh_from_db()
    assert subscription.ends_on == first.ends_on
    with pytest.raises(ValidationError):
        services.cancel_payment(second, by=platform_admin)


def test_late_payment_for_a_past_period_never_shortens(clinic, platform_admin):
    current = pay(clinic, platform_admin)
    pay(clinic, platform_admin, starts_on=timezone.localdate() - timedelta(days=90))
    assert Subscription.objects.get(clinic=clinic).ends_on == current.ends_on


# -- superadmin --------------------------------------------------------------


def test_platform_pages_are_for_superadmin_only(
    client, clinic, clinic_admin, doctor, plan
):
    urls = [
        reverse("web:platform-subscriptions"),
        reverse("web:platform-plans"),
        reverse("web:platform-plan-create"),
        reverse("web:platform-plan-edit", args=[plan.pk]),
        reverse("web:platform-subscription", args=[clinic.pk]),
    ]
    actions = [
        reverse("web:platform-subscription-block", args=[clinic.pk]),
        reverse("web:platform-subscription-unblock", args=[clinic.pk]),
        reverse("web:platform-subscription-pay", args=[clinic.pk]),
    ]
    for user in (clinic_admin, doctor):
        client.force_login(user)
        assert {client.get(url).status_code for url in urls} == {403}
        assert {client.post(url, {"reason": "x"}).status_code for url in actions} == {403}
    assert not Subscription.objects.exists()


def test_superadmin_manages_plan_payment_and_filters(
    client, clinic, other_clinic, platform_admin
):
    client.force_login(platform_admin)
    client.post(
        reverse("web:platform-plan-create"),
        {
            "name": "Pro",
            "price": "1 200,50",
            "currency": "USD",
            "months": 12,
            "is_active": "on",
        },
    )
    plan = Plan.objects.get()
    assert plan.price == Decimal("1200.50")

    detail = reverse("web:platform-subscription", args=[clinic.pk])
    client.post(detail, {"plan": plan.pk, "ends_on": ""})
    initial = client.get(detail).context["payment_form"].initial
    assert (initial["amount"], initial["months"]) == (plan.price, 12)

    today = timezone.localdate()
    response = client.post(
        reverse("web:platform-subscription-pay", args=[clinic.pk]),
        {
            "amount": "1 200,50",
            "currency": "USD",
            "months": 12,
            "starts_on": today.isoformat(),
            "paid_on": today.isoformat(),
            "method": "TRANSFER",
        },
    )
    assert response.status_code == 302
    payment = SubscriptionPayment.objects.get()
    assert (payment.amount, payment.plan_name) == (Decimal("1200.50"), "Pro")
    assert payment.created_by == platform_admin

    listing = reverse("web:platform-subscriptions")
    page = client.get(listing)
    assert page.context["collected"] == [(Decimal("1200.50"), "$")]
    assert client.get(listing, {"etat": "ACTIVE"}).context["clinics"] == [clinic]
    assert client.get(listing, {"etat": "NONE"}).context["clinics"] == [other_clinic]


def test_invalid_forms_are_redisplayed(client, clinic, platform_admin):
    client.force_login(platform_admin)
    for name in ("platform-subscription-pay", "platform-subscription-block"):
        response = client.post(reverse(f"web:{name}", args=[clinic.pk]), {})
        assert response.status_code == 200
        assert "field__error" in response.content.decode()
    assert not Subscription.objects.filter(is_blocked=True).exists()


# -- côté clinique -----------------------------------------------------------


def test_admin_and_doctor_see_their_subscription_only(
    client,
    clinic,
    other_clinic,
    clinic_admin,
    doctor,
    nurse,
    receptionist,
    accountant,
    platform_admin,
):
    mine = pay(clinic, platform_admin)
    theirs = pay(other_clinic, platform_admin)
    page = reverse("web:clinic-subscription")
    for user in (clinic_admin, doctor):
        client.force_login(user)
        html = client.get(page).content.decode()
        assert mine.number in html
        assert theirs.number not in html
        receipt = "web:clinic-subscription-receipt"
        assert client.get(reverse(receipt, args=[mine.pk])).status_code == 200
        assert client.get(reverse(receipt, args=[theirs.pk])).status_code == 404
    for user in (nurse, receptionist, accountant):
        client.force_login(user)
        assert client.get(page).status_code == 403
        assert client.get(reverse(receipt, args=[mine.pk])).status_code == 404


def test_expiry_warns_but_keeps_access(client, clinic, clinic_admin, nurse):
    Subscription.objects.create(
        clinic=clinic, ends_on=timezone.localdate() - timedelta(days=3)
    )
    client.force_login(clinic_admin)
    response = client.get(reverse("web:dashboard"))
    assert response.status_code == 200
    assert "est échu depuis" in response.content.decode()
    client.force_login(nurse)
    response = client.get(reverse("web:dashboard"))
    assert response.status_code == 200
    assert "est échu depuis" not in response.content.decode()


# -- blocage -----------------------------------------------------------------


def test_block_closes_the_site_then_unblock_reopens(
    client, clinic, clinic_admin, doctor, nurse, platform_admin
):
    client.force_login(platform_admin)
    client.post(
        reverse("web:platform-subscription-block", args=[clinic.pk]),
        {"reason": "Facture de mai impayée"},
    )
    pages = [reverse(f"web:{n}") for n in ("dashboard", "patient-list", "staff-list")]
    for user in (clinic_admin, doctor, nurse):
        client.force_login(user)
        for url in pages:
            response = client.get(url)
            assert response.status_code == 403
            assert "bloqué" in response.content.decode()
        sees_reason = user != nurse
        assert ("Facture de mai" in response.content.decode()) is sees_reason
        assert client.get(reverse("web:profile")).status_code == 200
        expected = 200 if sees_reason else 403
        assert client.get(reverse("web:clinic-subscription")).status_code == expected
    assert client.post(reverse("web:logout")).status_code == 302

    client.force_login(platform_admin)
    client.post(reverse("web:platform-clinic-open", args=[clinic.pk]))
    assert client.get(reverse("web:patient-list")).status_code == 200
    client.post(reverse("web:platform-subscription-unblock", args=[clinic.pk]))
    client.force_login(nurse)
    assert client.get(reverse("web:patient-list")).status_code == 200
    messages = [entry.change_message for entry in services.history(clinic)]
    assert messages == ["Clinique débloquée", "Clinique bloquée : Facture de mai impayée"]


def test_block_closes_the_api(clinic, other_clinic, doctor, platform_admin):
    api = APIClient()
    api.force_authenticate(doctor)
    assert api.get("/api/v1/patients/").status_code == 200
    services.block_clinic(clinic, reason="Impayé", by=platform_admin)
    doctor = User.objects.get(pk=doctor.pk)
    api.force_authenticate(doctor)
    response = api.get("/api/v1/patients/")
    assert response.status_code == 403
    assert "bloqué" in response.json()["error"]["message"]
    assert api.get("/api/v1/me/").status_code == 200

    # Le même médecin travaille toujours dans son autre clinique.
    Membership.objects.create(user=doctor, clinic=other_clinic, role="DOCTOR")
    response = api.get("/api/v1/patients/", HTTP_X_CLINIC=str(other_clinic.pk))
    assert response.status_code == 200

    api.force_authenticate(platform_admin)
    response = api.get("/api/v1/patients/", HTTP_X_CLINIC=str(clinic.pk))
    assert response.status_code == 200


def test_blocked_member_can_switch_to_another_clinic(
    client, clinic, other_clinic, doctor, platform_admin
):
    Membership.objects.create(user=doctor, clinic=other_clinic, role="DOCTOR")
    services.block_clinic(clinic, reason="Impayé", by=platform_admin)
    client.force_login(doctor)
    client.post(reverse("web:switch-clinic"), {"clinic": clinic.pk})
    assert client.get(reverse("web:patient-list")).status_code == 403
    client.post(reverse("web:switch-clinic"), {"clinic": other_clinic.pk})
    assert client.get(reverse("web:patient-list")).status_code == 200


def test_payment_can_unblock(client, clinic, platform_admin):
    services.block_clinic(clinic, reason="Impayé", by=platform_admin)
    pay(clinic, platform_admin)
    assert Subscription.objects.get(clinic=clinic).is_blocked
    pay(clinic, platform_admin, unblock=True)
    assert not Subscription.objects.get(clinic=clinic).is_blocked


def test_staff_agenda_stops_while_blocked(clinic, doctor, platform_admin):
    from apps.appointments.tasks import send_daily_agenda

    assert send_daily_agenda()["clinics"] == 1
    services.block_clinic(clinic, reason="Impayé", by=platform_admin)
    assert send_daily_agenda()["clinics"] == 0


# -- création d'une clinique -------------------------------------------------


def clinic_data(**kwargs):
    return {
        "name": "Clinique Ngaliema",
        "country": "RDC",
        "currency": "USD",
        "timezone": "Africa/Kinshasa",
        "tax_rate": "0",
        "appointment_slot_minutes": "30",
        "is_active": "on",
        **kwargs,
    }


def test_create_clinic_with_subscription_and_admin(client, platform_admin, plan):
    client.force_login(platform_admin)
    url = reverse("web:platform-clinic-create")
    assert client.get(url).status_code == 200
    ends_on = timezone.localdate() + timedelta(days=30)
    response = client.post(
        url,
        clinic_data(
            **{
                "setup-plan": plan.pk,
                "setup-ends_on": ends_on.isoformat(),
                "setup-first_name": "Grace",
                "setup-last_name": "Mbuyi",
                "setup-email": "Grace@example.cd",
            }
        ),
    )
    clinic = Clinic.objects.get(name="Clinique Ngaliema")
    assert (clinic.subscription.plan, clinic.subscription.ends_on) == (plan, ends_on)
    user = User.objects.get(email="grace@example.cd")
    assert user.must_change_password
    assert user.memberships.get().role == Membership.Role.ADMIN
    assert user.memberships.get().clinic == clinic
    assert user.check_password(response.context["password"])


def test_create_clinic_alone(client, platform_admin):
    client.force_login(platform_admin)
    client.post(reverse("web:platform-clinic-create"), clinic_data())
    assert Clinic.objects.get().subscription.state == "ACTIVE"
    assert User.objects.count() == 1


@pytest.mark.parametrize(
    "extra",
    [
        {"setup-last_name": "Mbuyi"},
        {"setup-email": "grace@example.cd"},
        {"setup-email": "PLATEFORME@example.ma", "setup-last_name": "Mbuyi"},
    ],
)
def test_incomplete_admin_creates_nothing(client, platform_admin, extra):
    client.force_login(platform_admin)
    response = client.post(reverse("web:platform-clinic-create"), clinic_data(**extra))
    assert response.status_code == 200
    assert not Clinic.objects.exists()
    assert User.objects.count() == 1
