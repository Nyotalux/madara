"""Fichiers médicaux : aucune URL directe, lecture soumise aux droits."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import Membership
from apps.common.context import clinic_context
from apps.common.private_files import PrivateFileSystemStorage
from apps.diagnostics.models import ImagingAttachment
from apps.medical_records import services
from apps.medical_records.models import MedicalDocument, MedicalRecordShare
from apps.patients.models import Patient

from .factories import UserFactory, make_staff

pytestmark = pytest.mark.django_db

CONTENT = b"%PDF-1.4 contenu"


def add_document(clinic, name="bilan.pdf"):
    patient = Patient.objects.create(clinic=clinic, first_name="Yasmine", last_name="I.")
    with clinic_context(clinic):
        return services.add_document(
            services.ensure_record(patient),
            category=MedicalDocument.Category.LAB,
            title="Bilan",
            file=SimpleUploadedFile(name, CONTENT),
        )


@pytest.fixture
def document(clinic):
    return add_document(clinic)


@pytest.fixture
def share(clinic, document):
    with clinic_context(clinic):
        return services.create_share(document.record, days=7)


def body(response):
    return b"".join(response.streaming_content)


def test_medical_files_have_no_storage_url(document):
    for model in (MedicalDocument, ImagingAttachment):
        assert model._meta.get_field("file").storage.url("x.pdf") == ""
    assert document.file.url == ""


def test_staff_opens_document_according_to_clinic_and_role(
    client, document, doctor, accountant, other_clinic
):
    url = reverse("web:medical-document", args=[document.pk])
    assert client.get(url).status_code == 302  # connexion exigée

    client.force_login(doctor)
    response = client.get(url)
    assert body(response) == CONTENT
    assert response["Content-Type"] == "application/pdf"
    assert response["Content-Disposition"].startswith("inline")
    assert response["Cache-Control"] == "private, no-store"
    page = client.get(reverse("web:medical-record", args=[document.record.patient_id]))
    assert url in page.content.decode()
    assert document.file.name not in page.content.decode()

    client.force_login(accountant)
    assert client.get(url).status_code == 403
    client.force_login(make_staff(other_clinic, Membership.Role.DOCTOR)[0])
    assert client.get(url).status_code == 404

    document.archive()
    client.force_login(doctor)
    assert client.get(url).status_code == 404


def test_office_documents_are_downloaded_and_missing_files_are_404(
    client, clinic, doctor
):
    document = add_document(clinic, "lettre.docx")
    url = reverse("web:medical-document", args=[document.pk])
    client.force_login(doctor)
    assert client.get(url)["Content-Disposition"].startswith("attachment")
    document.file.storage.delete(document.file.name)
    assert client.get(url).status_code == 404


def shared_url(share, document):
    return reverse("web:medical-record-shared-document", args=[share.token, document.pk])


def test_shared_link_opens_only_its_own_documents(client, clinic, document, share):
    url = shared_url(share, document)
    page = client.get(reverse("web:medical-record-shared", args=[share.token]))
    assert url in page.content.decode()
    assert body(client.get(url)) == CONTENT
    assert client.get(shared_url(share, add_document(clinic))).status_code == 404
    document.archive()
    assert client.get(url).status_code == 404


def test_shared_link_works_for_a_colleague_of_another_clinic(
    client, document, share, other_clinic
):
    client.force_login(make_staff(other_clinic, Membership.Role.DOCTOR)[0])
    page = client.get(reverse("web:medical-record-shared", args=[share.token]))
    assert shared_url(share, document) in page.content.decode()
    assert client.get(shared_url(share, document)).status_code == 200


@pytest.mark.parametrize("ending", ["revoked", "expired"])
def test_shared_documents_close_with_the_link(client, document, share, ending):
    if ending == "revoked":
        services.revoke_share(share)
    else:
        MedicalRecordShare.all_objects.filter(pk=share.pk).update(
            expires_at=timezone.now() - timedelta(minutes=1)
        )
    assert client.get(shared_url(share, document)).status_code == 404


def test_api_exposes_an_authenticated_download(
    document, doctor, accountant, other_clinic
):
    api = APIClient()
    download = f"/api/v1/medical-documents/{document.pk}/download/"
    assert api.get(download).status_code == 401

    api.force_authenticate(user=doctor)
    payload = api.get(f"/api/v1/medical-documents/{document.pk}/").json()
    assert payload["file"] == f"http://testserver{download}"
    response = api.get(download, HTTP_ACCEPT="image/*")
    assert response.status_code == 200
    assert body(response) == CONTENT

    api.force_authenticate(user=accountant)
    assert api.get(download).status_code == 403
    api.force_authenticate(user=make_staff(other_clinic, Membership.Role.DOCTOR)[0])
    assert api.get(download).status_code == 404


def test_admin_form_still_renders(client, document):
    client.force_login(
        UserFactory.create(is_staff=True, is_superuser=True, is_platform_staff=True)
    )
    url = f"/admin/medical_records/medicaldocument/{document.pk}/change/"
    assert client.get(url).status_code == 200


def test_move_command_keeps_names_and_never_overwrites(tmp_path, settings, capsys):
    public, private = tmp_path / "media", tmp_path / "private"
    settings.MEDIA_ROOT, settings.PRIVATE_MEDIA_ROOT = public, private
    for name in ("medical_records/1/a.pdf", "imaging/2/b.png", "clinics/logo.png"):
        path = public / name
        path.parent.mkdir(parents=True)
        path.write_bytes(name.encode())

    call_command("move_private_media", dry_run=True)
    assert not private.exists()
    call_command("move_private_media")
    storage = PrivateFileSystemStorage(location=private)
    assert storage.open("medical_records/1/a.pdf").read() == b"medical_records/1/a.pdf"
    assert (private / "imaging/2/b.png").exists()
    assert not (public / "medical_records/1/a.pdf").exists()
    assert (public / "clinics/logo.png").exists()  # les médias publics restent
    call_command("move_private_media")  # relançable

    (public / "medical_records/1/a.pdf").write_bytes(b"autre")
    with pytest.raises(CommandError):
        call_command("move_private_media")
    assert (private / "medical_records/1/a.pdf").read_bytes() != b"autre"
