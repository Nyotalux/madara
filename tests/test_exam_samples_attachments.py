"""Échantillons de laboratoire, pièces d'imagerie et notification du prescripteur."""

from __future__ import annotations

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from apps.accounts.models import Membership
from apps.catalog.models import ImagingExam, LabTest
from apps.common.barcodes import code128_svg, code128_symbols
from apps.common.context import clinic_context
from apps.diagnostics import services
from apps.diagnostics.models import ExamStatus, ImagingAttachment, LabSample
from apps.notifications.models import Notification
from apps.patients.models import Patient

from .factories import make_staff

pytestmark = pytest.mark.django_db


@pytest.fixture
def team(clinic, other_clinic):
    members = {}
    for key in ("doctor", "nurse", "reception", "accountant"):
        members[key], members[f"{key}_membership"] = make_staff(
            clinic, getattr(Membership.Role, key.upper()), last_name=key.title()
        )
    members["rival"], _ = make_staff(other_clinic, Membership.Role.DOCTOR)
    return members


@pytest.fixture
def patient(clinic):
    return Patient.objects.create(
        clinic=clinic, first_name="Yasmine", last_name="Idrissi", gender="F"
    )


@pytest.fixture
def lab(clinic, patient, team):
    """Deux analyses de sang et une d'urines."""
    with clinic_context(clinic):
        tests = [
            LabTest.objects.create(clinic=clinic, name=name, sample_type=kind, price="10")
            for name, kind in (("NFS", "BLOOD"), ("CRP", "BLOOD"), ("ECBU", "URINE"))
        ]
        return services.create_lab_request(
            clinic=clinic,
            patient=patient,
            tests=tests,
            prescriber=team["doctor_membership"],
        )


@pytest.fixture
def imaging(clinic, patient, team):
    with clinic_context(clinic):
        exam = ImagingExam.objects.create(clinic=clinic, name="Radio thorax", price="250")
        return services.create_imaging_request(
            clinic=clinic,
            patient=patient,
            exams=[exam],
            prescriber=team["doctor_membership"],
        )


def fill(request, user=None):
    values = {result.pk: "5" for result in request.results.all()}
    return services.record_lab_results(request, values, user=user)


def upload(name="cliche.png", content=b"image"):
    return SimpleUploadedFile(name, content)


# -- Échantillons -----------------------------------------------------------


def test_sampling_creates_one_labelled_sample_per_type(lab, team):
    services.transition_lab_request(lab, ExamStatus.SAMPLED, user=team["nurse"])
    samples = {sample.sample_type: sample for sample in lab.samples.all()}
    assert set(samples) == {"BLOOD", "URINE"}
    assert {line.label for line in samples["BLOOD"].lines.all()} == {"NFS", "CRP"}
    assert samples["BLOOD"].reference.startswith("ECH-")
    assert samples["BLOOD"].reference != samples["URINE"].reference
    assert samples["BLOOD"].collected_by == team["nurse"]


def test_direct_entry_creates_samples_without_inventing_the_collector(lab, team):
    fill(lab, team["doctor"])
    assert lab.samples.count() == 2
    assert not lab.samples.filter(collected_by__isnull=False).exists()


def test_rejected_sample_clears_results_and_blocks_until_resampled(lab, team):
    services.transition_lab_request(lab, ExamStatus.SAMPLED, user=team["nurse"])
    fill(lab)
    blood = lab.samples.get(sample_type="BLOOD")
    with pytest.raises(ValidationError):
        services.reject_sample(blood, reason="  ")
    services.reject_sample(blood, reason="Hémolysé", user=team["doctor"])

    values = {result.name: result.value for result in lab.results.all()}
    assert values == {"NFS": "", "CRP": "", "ECBU": "5"}
    with pytest.raises(ValidationError, match="rejeté"):
        fill(lab)
    with pytest.raises(ValidationError, match="rejeté"):
        services.validate_lab_request(lab)
    with pytest.raises(ValidationError, match="déjà été rejeté"):
        services.reject_sample(blood, reason="Encore")

    created = services.collect_missing_samples(lab, user=team["nurse"])
    assert [sample.sample_type for sample in created] == ["BLOOD"]
    with pytest.raises(ValidationError):
        services.collect_missing_samples(lab)
    fill(lab)
    services.validate_lab_request(lab, user=team["nurse"])
    with pytest.raises(ValidationError, match="plus modifiable"):
        services.reject_sample(created[0], reason="Trop tard")


def test_request_without_samples_can_still_be_validated(lab):
    """Demandes prélevées avant le suivi des échantillons."""
    type(lab).objects.filter(pk=lab.pk).update(status=ExamStatus.SAMPLED)
    fill(lab)
    assert not lab.samples.exists()
    services.validate_lab_request(lab)
    lab.refresh_from_db()
    assert lab.is_done


def test_container_code_is_unique_per_clinic(lab):
    services.transition_lab_request(lab, ExamStatus.SAMPLED)
    blood, urine = lab.samples.all()
    services.set_sample_container(blood, " TUBE-1 ")
    with pytest.raises(ValidationError, match="TUBE-1"):
        services.set_sample_container(urine, "TUBE-1")
    services.set_sample_container(blood, "")
    services.set_sample_container(urine, "")


def test_samples_web_flow(client, lab, team):
    detail = reverse("web:lab-request-detail", args=[lab.pk])
    client.force_login(team["nurse"])
    client.post(reverse("web:lab-request-status", args=[lab.pk, "SAMPLED"]))
    sample = lab.samples.first()
    client.post(
        reverse("web:lab-sample-container", args=[sample.pk]),
        {"container_code": "TUBE-9"},
    )
    page = client.get(detail).content.decode()
    assert sample.reference in page and "TUBE-9" in page

    labels = client.get(reverse("web:lab-samples-labels", args=[lab.pk]))
    assert labels.content.decode().count('<svg class="barcode"') == 2
    for code in (sample.reference, "TUBE-9"):
        found = client.get(reverse("web:lab-request-list"), {"q": code})
        assert lab.reference in found.content.decode()
    missing = client.get(reverse("web:lab-request-list"), {"q": "TUBE-404"})
    assert lab.reference not in missing.content.decode()

    reject = reverse("web:lab-sample-reject", args=[sample.pk])
    assert client.get(reject).status_code == 405
    client.post(reject, {"reason": "Coagulé"})
    page = client.get(detail).content.decode()
    assert "Coagulé" in page and "À prélever à nouveau" in page
    client.post(reverse("web:lab-samples-collect", args=[lab.pk]))
    assert "À prélever à nouveau" not in client.get(detail).content.decode()


def test_samples_are_restricted(client, lab, team):
    services.transition_lab_request(lab, ExamStatus.SAMPLED)
    sample = lab.samples.first()
    url = reverse("web:lab-sample-reject", args=[sample.pk])
    for user, status in (("reception", 403), ("rival", 404)):
        client.force_login(team[user])
        assert client.post(url, {"reason": "x"}).status_code == status
    assert LabSample.all_objects.get(pk=sample.pk).status == "COLLECTED"


def test_code128_checksum_and_rendering():
    # Exemple de référence : « PJJ123C » en jeu B → clé 55.
    assert code128_symbols("PJJ123C") == [104, 48, 42, 42, 17, 18, 19, 35, 55, 106]
    # 10 symboles de 11 modules, plus 2 pour l'arrêt et 20 de marges.
    assert 'viewBox="0 0 132 40"' in code128_svg("PJJ123C")
    with pytest.raises(ValueError):
        code128_symbols("é")


# -- Pièces d'imagerie ------------------------------------------------------


def test_attachments_are_checked_before_any_is_saved(imaging, team):
    line = imaging.lines.get()
    with pytest.raises(ValidationError):
        services.add_imaging_attachments(
            line, files=[upload(), upload("virus.exe")], kind="IMAGE"
        )
    assert not ImagingAttachment.objects.exists()

    added = services.add_imaging_attachments(
        line, files=[upload(), upload("serie.dcm")], kind="IMAGE", user=team["nurse"]
    )
    assert [item.title for item in added] == ["cliche.png", "serie.dcm"]
    assert "cliche" not in added[0].file.name
    imaging.refresh_from_db()
    assert imaging.status == ExamStatus.IN_PROGRESS


def test_imaging_size_limit(imaging, settings):
    settings.MAX_IMAGING_UPLOAD_SIZE_MB = 0
    with pytest.raises(ValidationError, match="volumineux"):
        services.add_imaging_attachments(
            imaging.lines.get(), files=[upload()], kind="IMAGE"
        )


def test_signed_report_can_be_added_but_not_removed_after_validation(imaging, team):
    line = imaging.lines.get()
    services.record_imaging_reports(imaging, {line.pk: ("Face", "Normal")})
    services.validate_imaging_request(imaging, user=team["nurse"])
    (report,) = services.add_imaging_attachments(
        line, files=[upload("cr.pdf")], kind="REPORT"
    )
    with pytest.raises(ValidationError):
        services.remove_imaging_attachment(report)
    imaging.refresh_from_db()
    assert imaging.status == ExamStatus.DONE


def test_cancelled_request_refuses_attachments(imaging):
    services.transition_imaging_request(imaging, ExamStatus.CANCELLED, reason="x")
    with pytest.raises(ValidationError, match="annulée"):
        services.add_imaging_attachments(
            imaging.lines.get(), files=[upload()], kind="IMAGE"
        )


def test_attachments_web_flow_and_access(client, imaging, team):
    add = reverse("web:imaging-attachment-add", args=[imaging.pk])
    payload = {"line": imaging.lines.get().pk, "kind": "IMAGE", "title": "Thorax"}
    client.force_login(team["nurse"])
    client.post(add, {**payload, "files": [upload(), upload("b.dcm", b"dicom")]})
    picture, dicom = ImagingAttachment.objects.order_by("pk")
    assert [picture.title, dicom.title] == ["Thorax (1)", "Thorax (2)"]
    assert picture.created_by == team["nurse"]

    detail = reverse("web:imaging-request-detail", args=[imaging.pk])
    url = reverse("web:imaging-attachment", args=[picture.pk])
    assert url in client.get(detail).content.decode()

    response = client.get(url)
    assert b"".join(response.streaming_content) == b"image"
    assert response["Content-Type"] == "image/png"
    assert response["Content-Disposition"].startswith("inline")
    response = client.get(reverse("web:imaging-attachment", args=[dicom.pk]))
    assert response["Content-Disposition"].startswith("attachment")

    for user, status in (("accountant", 403), ("rival", 404)):
        client.force_login(team[user])
        assert client.get(url).status_code == status
    client.force_login(team["reception"])
    assert client.post(add, payload).status_code == 403
    client.logout()
    assert client.get(url).status_code == 302

    client.force_login(team["nurse"])
    client.post(reverse("web:imaging-attachment-remove", args=[picture.pk]))
    assert client.get(url).status_code == 404


# -- Notification du prescripteur -------------------------------------------


def test_prescriber_is_notified_once_with_a_link(client, lab, team):
    fill(lab, team["nurse"])
    services.validate_lab_request(lab, user=team["nurse"])
    services.validate_lab_request(lab, user=team["nurse"])

    notice = Notification.objects.get()
    assert notice.recipient == team["doctor"]
    assert notice.category == Notification.Category.EXAM_RESULT
    assert lab.reference in notice.body
    assert notice.link == reverse("web:lab-request-detail", args=[lab.pk])
    client.force_login(team["doctor"])
    inbox = client.get(reverse("web:notification-list")).content.decode()
    assert f'href="{notice.link}"' in inbox


def test_imaging_validation_notifies_the_prescriber(imaging, team):
    line = imaging.lines.get()
    services.record_imaging_reports(imaging, {line.pk: ("Face", "Normal")})
    services.validate_imaging_request(imaging, user=team["nurse"])
    notice = Notification.objects.get()
    assert notice.link == reverse("web:imaging-request-detail", args=[imaging.pk])


def test_no_notification_when_the_prescriber_validates(lab, team):
    fill(lab)
    services.validate_lab_request(lab, user=team["doctor"])
    assert not Notification.objects.exists()


def test_no_notification_for_an_external_prescriber(lab, team):
    type(lab).objects.filter(pk=lab.pk).update(
        prescriber=None, external_prescriber="Dr X"
    )
    fill(lab)
    services.validate_lab_request(lab, user=team["nurse"])
    assert not Notification.objects.exists()


def test_notification_failure_never_blocks_validation(lab, team, monkeypatch):
    def broken(**kwargs):
        raise RuntimeError("file indisponible")

    monkeypatch.setattr("apps.notifications.services.queue_notification", broken)
    fill(lab)
    services.validate_lab_request(lab, user=team["nurse"])
    lab.refresh_from_db()
    assert lab.is_done
