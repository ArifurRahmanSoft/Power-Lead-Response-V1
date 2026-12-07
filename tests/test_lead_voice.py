from copy import deepcopy
from typing import Any
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.jwt import create_access_token
from app.core.permissions import PermissionKey
from app.main import app
from app.models.lead import Lead, LeadEvent
from app.models.lead_booking import LeadBooking
from app.models.lead_task import LeadTask
from app.models.outbound_message import OutboundMessage
from app.models.service import Service
from app.models.membership import TenantMembership
from app.models.role import Permission, Role, RolePermission
from app.models.tenant import Tenant
from app.models.user import User
from app.providers.groq import (
    GroqMalformedResponseError,
    GroqProvider,
    GroqProviderError,
    GroqRateLimitError,
    GroqTimeoutError,
    GroqTranscription,
    get_groq_provider,
)
from app.repositories.lead_dropdown_repository import LOOKUP_MODELS
from app.schemas.lead_voice import (
    CLINIC_PROVIDER_FIELDS,
    GroqClinicLeadExtraction,
    GroqLeadExtraction,
)
from app.utils.password import hash_password


def voice_extraction(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        field: None for field in GroqLeadExtraction.model_fields
    }
    payload.update(
        whatsapp_same_as_phone=False,
        name_split_uncertain=False,
        review_warnings=[],
    )
    payload.update(overrides)
    return payload


def clinic_voice_extraction(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        field: None for field in GroqClinicLeadExtraction.model_fields
    }
    payload.update(
        evidence={field: None for field in CLINIC_PROVIDER_FIELDS},
        name_split_uncertain=False,
        review_warnings=[],
    )
    payload.update(overrides)
    return payload


class FakeGroqProvider:
    def __init__(
        self,
        *,
        transcript: str = "আমার নাম Arif Rahman, mobile 01712345678.",
        duration_seconds: float = 12.0,
        extraction: dict[str, Any] | None = None,
        transcription_error: Exception | None = None,
        extraction_error: Exception | None = None,
    ) -> None:
        self.transcript = transcript
        self.duration_seconds = duration_seconds
        self.extraction = extraction or voice_extraction()
        self.transcription_error = transcription_error
        self.extraction_error = extraction_error
        self.transcription_calls = 0
        self.extraction_calls = 0
        self.system_prompt = ""
        self.json_schema: dict[str, Any] = {}
        self.transcription_model = ""
        self.extraction_model = ""

    async def transcribe_audio(self, **kwargs: Any) -> GroqTranscription:
        self.transcription_calls += 1
        self.transcription_model = kwargs["model"]
        if self.transcription_error:
            raise self.transcription_error
        return GroqTranscription(
            text=self.transcript,
            duration_seconds=self.duration_seconds,
        )

    async def extract_structured(self, **kwargs: Any) -> dict[str, Any]:
        self.extraction_calls += 1
        self.extraction_model = kwargs["model"]
        self.system_prompt = kwargs["system_prompt"]
        self.json_schema = kwargs["json_schema"]
        if self.extraction_error:
            raise self.extraction_error
        return deepcopy(self.extraction)


def authenticated_headers(
    database_session: Session,
    *,
    permission_key: PermissionKey | None,
    active_membership: bool = True,
    cross_tenant_token: bool = False,
) -> dict[str, str]:
    suffix = uuid.uuid4().hex[:10]
    role = Role(
        key=f"voice-role-{suffix}",
        name=f"Voice Role {suffix}",
        tenant_id=None,
        is_system=True,
    )
    tenant = Tenant(name=f"Voice Tenant {suffix}", slug=f"voice-{suffix}")
    user = User(
        name="Voice User",
        login_id=f"voice.{suffix}",
        email=f"voice.{suffix}@example.com",
        password_hash=hash_password("voice-test-password"),
    )
    database_session.add_all([role, tenant, user])
    database_session.flush()
    if permission_key is not None:
        permission = Permission(
            key=permission_key.value,
            description=permission_key.value,
        )
        database_session.add(permission)
        database_session.flush()
        database_session.add(
            RolePermission(role_id=role.id, permission_id=permission.id)
        )
    membership = TenantMembership(
        tenant_id=tenant.id,
        user_id=user.id,
        role_id=role.id,
        is_active=active_membership,
    )
    database_session.add(membership)
    database_session.commit()
    token_tenant_id = tenant.id
    if cross_tenant_token:
        other_tenant = Tenant(
            name=f"Other Voice Tenant {suffix}",
            slug=f"other-voice-{suffix}",
        )
        database_session.add(other_tenant)
        database_session.commit()
        token_tenant_id = other_tenant.id
    token = create_access_token(
        user.id,
        user.email,
        scope="workspace",
        tenant_id=token_tenant_id,
        membership_id=membership.id,
    )
    return {"Authorization": f"Bearer {token}"}


def post_voice(
    client: TestClient,
    headers: dict[str, str],
    provider: object,
    *,
    content: bytes = b"mock audio bytes",
    filename: str = "lead.webm",
    content_type: str = "audio/webm",
    form: dict[str, str] | None = None,
):
    app.dependency_overrides[get_groq_provider] = lambda: provider
    try:
        return client.post(
            "/api/leads/voice-extract",
            headers=headers,
            files={"audio": (filename, content, content_type)},
            data=form or {},
        )
    finally:
        app.dependency_overrides.pop(get_groq_provider, None)


def clinic_voice_setup(
    database_session: Session,
    *,
    can_assign: bool = True,
) -> tuple[dict[str, str], Tenant, User, dict[str, object], Service]:
    suffix = uuid.uuid4().hex[:10]
    role = Role(
        key=f"clinic-voice-role-{suffix}",
        name=f"Clinic Voice Role {suffix}",
        tenant_id=None,
        is_system=True,
    )
    tenant = Tenant(name=f"Clinic Voice Tenant {suffix}", slug=f"clinic-voice-{suffix}")
    user = User(
        name="Synthetic Assignee",
        login_id=f"clinic.voice.{suffix}",
        email=f"clinic.voice.{suffix}@example.com",
        password_hash=hash_password("voice-test-password"),
    )
    database_session.add_all([role, tenant, user])
    database_session.flush()
    for permission_key in (
        PermissionKey.LEADS_CREATE,
        *([PermissionKey.LEADS_ASSIGN] if can_assign else []),
    ):
        permission = Permission(
            key=f"{permission_key.value}.{suffix}",
            description=permission_key.value,
        )
        # Permission resolution uses the stored key. Reuse an existing key if
        # another fixture already created it in this isolated database.
        existing = database_session.scalar(
            select(Permission).where(Permission.key == permission_key.value)
        )
        if existing is None:
            permission.key = permission_key.value
            database_session.add(permission)
            database_session.flush()
            existing = permission
        database_session.add(RolePermission(role_id=role.id, permission_id=existing.id))
    membership = TenantMembership(
        tenant_id=tenant.id,
        user_id=user.id,
        role_id=role.id,
        is_active=True,
    )
    database_session.add(membership)
    options: dict[str, object] = {}
    for group, model in LOOKUP_MODELS.items():
        option = model(
            code=f"{group}_synthetic",
            label=f"{group.replace('_', ' ').title()} Synthetic",
            sort_order=1,
        )
        database_session.add(option)
        options[group] = option
    service = Service(
        tenant_id=tenant.id,
        service_name="Synthetic TMS Consultation",
        service_short_name="STMS",
        status="active",
        created_by=user.id,
        updated_by=user.id,
    )
    database_session.add(service)
    database_session.commit()
    token = create_access_token(
        user.id,
        user.email,
        scope="workspace",
        tenant_id=tenant.id,
        membership_id=membership.id,
    )
    return {"Authorization": f"Bearer {token}"}, tenant, user, options, service


def test_voice_extract_bangla_mixed_leading_zero_and_missing_fields(
    client: TestClient,
    database_session: Session,
) -> None:
    headers = authenticated_headers(
        database_session, permission_key=PermissionKey.LEADS_VIEW
    )
    provider = FakeGroqProvider(
        extraction=voice_extraction(
            generic_full_name="Arif Rahman",
            email=" ARIF@EXAMPLE.COM ",
            phone="01712345678",
            country="Bangladesh",
            company_website="example.com",
            service_requested=" Website Design ",
        )
    )

    response = post_voice(client, headers, provider)

    assert response.status_code == 200
    body = response.json()
    assert body["transcript"].startswith("আমার নাম")
    assert body["extracted_fields"]["first_name"] == "Arif"
    assert body["extracted_fields"]["email"] == "arif@example.com"
    assert body["extracted_fields"]["phone"] == "01712345678"
    assert body["extracted_fields"]["country"] == "Bangladesh"
    assert body["extracted_fields"]["company_website"] == "https://example.com"
    assert body["extracted_fields"]["service_requested"] == "Website Design"
    assert body["extracted_fields"]["industry"] is None
    assert body["field_errors"] == []
    assert provider.transcription_model == "whisper-large-v3-turbo"
    assert provider.extraction_model == "openai/gpt-oss-20b"
    assert "mobile" in provider.system_prompt
    assert "untrusted data" in provider.system_prompt
    assert provider.json_schema["additionalProperties"] is False
    assert "service_requested" in provider.json_schema["required"]
    assert "generic_full_name" in provider.json_schema["required"]
    assert "whatsapp_number" in provider.json_schema["required"]
    assert database_session.scalar(select(func.count(Lead.id))) == 0

    create_without_create_permission = client.post(
        "/api/leads",
        headers=headers,
        json={
            "first_name": "Voice",
            "last_name": "Only",
            "email": "voice-only@example.com",
        },
    )
    assert create_without_create_permission.status_code == 403


def test_voice_extract_flags_invalid_fields_and_uncertain_name(
    client: TestClient,
    database_session: Session,
) -> None:
    headers = authenticated_headers(
        database_session, permission_key=PermissionKey.LEADS_VIEW
    )
    provider = FakeGroqProvider(
        extraction=voice_extraction(
            explicit_first_name="Arif123",
            explicit_last_name=None,
            email="not-an-email",
            phone="01ABC",
            name_split_uncertain=True,
        )
    )

    response = post_voice(client, headers, provider)

    assert response.status_code == 200
    body = response.json()
    assert body["extracted_fields"]["first_name"] is None
    assert body["extracted_fields"]["email"] is None
    assert body["extracted_fields"]["phone"] is None
    assert {error["field"] for error in body["field_errors"]} == {
        "first_name",
        "email",
        "phone",
    }
    assert any("split is uncertain" in warning for warning in body["review_warnings"])


def test_voice_extract_preserves_explicit_multiword_names(
    client: TestClient,
    database_session: Session,
) -> None:
    headers = authenticated_headers(
        database_session, permission_key=PermissionKey.LEADS_VIEW
    )
    provider = FakeGroqProvider(
        transcript="first name Arifur Rahman, last name Parvez",
        extraction=voice_extraction(
            explicit_first_name="  Arifur   Rahman ",
            explicit_last_name=" Parvez ",
        ),
    )

    response = post_voice(client, headers, provider)

    assert response.status_code == 200
    body = response.json()
    assert body["extracted_fields"]["first_name"] == "Arifur Rahman"
    assert body["extracted_fields"]["last_name"] == "Parvez"
    assert body["field_errors"] == []
    assert body["review_warnings"] == []


@pytest.mark.parametrize(
    ("transcript", "generic_name", "expected_first", "expected_last"),
    [
        ("name Arif", "Arif", "Arif", None),
        ("name Arifur Rahman", "Arifur Rahman", "Arifur", "Rahman"),
        (
            "name Arifur Rahman Parvez",
            "Arifur Rahman Parvez",
            "Arifur",
            "Rahman Parvez",
        ),
        (
            "নাম আরিফুর রহমান পারভেজ",
            "আরিফুর রহমান পারভেজ",
            "আরিফুর",
            "রহমান পারভেজ",
        ),
        (
            "name Jean-Luc   D'Arcy   Junior",
            "  Jean-Luc   D'Arcy   Junior  ",
            "Jean-Luc",
            "D'Arcy Junior",
        ),
    ],
)
def test_voice_extract_splits_only_generic_names_deterministically(
    client: TestClient,
    database_session: Session,
    transcript: str,
    generic_name: str,
    expected_first: str,
    expected_last: str | None,
) -> None:
    headers = authenticated_headers(
        database_session, permission_key=PermissionKey.LEADS_VIEW
    )
    provider = FakeGroqProvider(
        transcript=transcript,
        extraction=voice_extraction(generic_full_name=generic_name),
    )

    response = post_voice(client, headers, provider)

    assert response.status_code == 200
    body = response.json()
    assert body["extracted_fields"]["first_name"] == expected_first
    assert body["extracted_fields"]["last_name"] == expected_last
    assert body["field_errors"] == []
    assert body["review_warnings"] == []


def test_voice_extract_explicit_names_win_over_conflicting_generic_name(
    client: TestClient,
    database_session: Session,
) -> None:
    headers = authenticated_headers(
        database_session, permission_key=PermissionKey.LEADS_VIEW
    )
    provider = FakeGroqProvider(
        extraction=voice_extraction(
            explicit_first_name="Arifur Rahman",
            explicit_last_name="Parvez",
            generic_full_name="Different Person",
        )
    )

    response = post_voice(client, headers, provider)

    assert response.status_code == 200
    body = response.json()
    assert body["extracted_fields"]["first_name"] == "Arifur Rahman"
    assert body["extracted_fields"]["last_name"] == "Parvez"
    assert any(
        "conflict with the generic full name" in warning
        for warning in body["review_warnings"]
    )


def test_voice_extract_name_value_does_not_absorb_later_fields(
    client: TestClient,
    database_session: Session,
) -> None:
    headers = authenticated_headers(
        database_session, permission_key=PermissionKey.LEADS_VIEW
    )
    provider = FakeGroqProvider(
        transcript="name Arifur Rahman, email arif@example.com, company Acme",
        extraction=voice_extraction(
            generic_full_name="Arifur Rahman",
            email="arif@example.com",
            company="Acme",
        ),
    )

    response = post_voice(client, headers, provider)

    assert response.status_code == 200
    fields = response.json()["extracted_fields"]
    assert fields["first_name"] == "Arifur"
    assert fields["last_name"] == "Rahman"
    assert fields["email"] == "arif@example.com"
    assert fields["company"] == "Acme"


def test_voice_extract_keeps_phone_and_explicit_whatsapp_separate(
    client: TestClient,
    database_session: Session,
) -> None:
    headers = authenticated_headers(
        database_session, permission_key=PermissionKey.LEADS_VIEW
    )
    provider = FakeGroqProvider(
        transcript=(
            "mobile 01712345678, WhatsApp +8801812345678, country Bangladesh"
        ),
        extraction=voice_extraction(
            phone="01712345678",
            whatsapp_number="+8801812345678",
            country="Bangladesh",
        ),
    )

    response = post_voice(client, headers, provider)

    assert response.status_code == 200
    fields = response.json()["extracted_fields"]
    assert fields["phone"] == "01712345678"
    assert fields["whatsapp_number"] == "+8801812345678"


def test_voice_extract_copies_mobile_to_whatsapp_only_when_explicitly_requested(
    client: TestClient,
    database_session: Session,
) -> None:
    headers = authenticated_headers(
        database_session, permission_key=PermissionKey.LEADS_VIEW
    )
    copied_provider = FakeGroqProvider(
        transcript="mobile 01712345678, country Bangladesh, WhatsApp same as mobile",
        extraction=voice_extraction(
            phone="01712345678",
            country="Bangladesh",
            whatsapp_same_as_phone=True,
        ),
    )
    missing_provider = FakeGroqProvider(
        transcript="mobile 01712345678, country Bangladesh",
        extraction=voice_extraction(
            phone="01712345678",
            country="Bangladesh",
        ),
    )

    copied = post_voice(client, headers, copied_provider)
    missing = post_voice(client, headers, missing_provider)

    assert copied.status_code == 200
    assert copied.json()["extracted_fields"]["whatsapp_number"] == "+8801712345678"
    assert missing.status_code == 200
    assert missing.json()["extracted_fields"]["whatsapp_number"] is None


def test_voice_extract_missing_name_and_whatsapp_fields_remain_null(
    client: TestClient,
    database_session: Session,
) -> None:
    headers = authenticated_headers(
        database_session, permission_key=PermissionKey.LEADS_VIEW
    )
    provider = FakeGroqProvider(
        transcript="company Acme",
        extraction=voice_extraction(company="Acme"),
    )

    response = post_voice(client, headers, provider)

    assert response.status_code == 200
    fields = response.json()["extracted_fields"]
    assert fields["first_name"] is None
    assert fields["last_name"] is None
    assert fields["whatsapp_number"] is None
    assert response.json()["review_warnings"] == []


def test_voice_extract_rejects_ambiguous_local_whatsapp_without_country(
    client: TestClient,
    database_session: Session,
) -> None:
    headers = authenticated_headers(
        database_session, permission_key=PermissionKey.LEADS_VIEW
    )
    provider = FakeGroqProvider(
        transcript="WhatsApp 01712345678",
        extraction=voice_extraction(whatsapp_number="01712345678"),
    )

    response = post_voice(client, headers, provider)

    assert response.status_code == 200
    body = response.json()
    assert body["extracted_fields"]["whatsapp_number"] is None
    assert any(
        error["field"] == "whatsapp_number" and "recognized country" in error["message"]
        for error in body["field_errors"]
    )


def test_voice_extract_denies_users_without_lead_menu_access(
    client: TestClient,
    database_session: Session,
) -> None:
    headers = authenticated_headers(
        database_session, permission_key=PermissionKey.LEADS_CREATE
    )
    provider = FakeGroqProvider()

    unauthenticated = post_voice(client, {}, provider)
    assert unauthenticated.status_code == 401
    assert provider.transcription_calls == 0

    response = post_voice(client, headers, provider)

    assert response.status_code == 403
    assert provider.transcription_calls == 0


@pytest.mark.parametrize(
    "membership_options",
    [
        {"active_membership": False},
        {"cross_tenant_token": True},
    ],
)
def test_voice_extract_requires_active_matching_tenant_membership(
    client: TestClient,
    database_session: Session,
    membership_options: dict[str, bool],
) -> None:
    headers = authenticated_headers(
        database_session,
        permission_key=PermissionKey.LEADS_VIEW,
        **membership_options,
    )
    provider = FakeGroqProvider()

    response = post_voice(client, headers, provider)

    assert response.status_code == 403
    assert provider.transcription_calls == 0


@pytest.mark.parametrize(
    ("provider", "expected_status"),
    [
        (
            FakeGroqProvider(transcription_error=GroqRateLimitError()),
            429,
        ),
        (
            FakeGroqProvider(transcription_error=GroqTimeoutError()),
            504,
        ),
        (
            FakeGroqProvider(transcription_error=GroqProviderError()),
            502,
        ),
        (
            FakeGroqProvider(extraction_error=GroqMalformedResponseError()),
            502,
        ),
    ],
)
def test_voice_extract_handles_provider_failures_safely(
    client: TestClient,
    database_session: Session,
    provider: FakeGroqProvider,
    expected_status: int,
) -> None:
    headers = authenticated_headers(
        database_session, permission_key=PermissionKey.LEADS_VIEW
    )

    response = post_voice(client, headers, provider)

    assert response.status_code == expected_status
    assert "mock audio" not in response.text
    assert "Groq" not in response.text


def test_voice_extract_handles_malformed_structured_output(
    client: TestClient,
    database_session: Session,
) -> None:
    headers = authenticated_headers(
        database_session, permission_key=PermissionKey.LEADS_VIEW
    )
    provider = FakeGroqProvider(extraction={"first_name": "Only one key"})

    response = post_voice(client, headers, provider)

    assert response.status_code == 502
    assert response.json()["detail"] == "Voice extraction provider is unavailable"


def test_voice_extract_rejects_bad_audio_silence_duration_and_size(
    client: TestClient,
    database_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = authenticated_headers(
        database_session, permission_key=PermissionKey.LEADS_VIEW
    )
    provider = FakeGroqProvider()

    unsupported = post_voice(
        client,
        headers,
        provider,
        filename="lead.txt",
        content_type="text/plain",
    )
    assert unsupported.status_code == 415
    assert provider.transcription_calls == 0

    silent = post_voice(client, headers, FakeGroqProvider(transcript="   "))
    assert silent.status_code == 422

    too_long = post_voice(
        client,
        headers,
        FakeGroqProvider(duration_seconds=settings.lead_voice_max_duration_seconds + 1),
    )
    assert too_long.status_code == 422

    monkeypatch.setattr(settings, "lead_voice_max_upload_bytes", 3)
    too_large = post_voice(client, headers, provider, content=b"four")
    assert too_large.status_code == 413


def test_voice_extract_missing_key(
    client: TestClient,
    database_session: Session,
) -> None:
    headers = authenticated_headers(
        database_session, permission_key=PermissionKey.LEADS_VIEW
    )
    missing_key = post_voice(
        client,
        headers,
        GroqProvider(api_key=None, timeout_seconds=1),
    )
    assert missing_key.status_code == 503


def test_voice_extract_local_rate_limit(
    client: TestClient,
    database_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = authenticated_headers(
        database_session, permission_key=PermissionKey.LEADS_VIEW
    )
    provider = FakeGroqProvider()
    monkeypatch.setattr(settings, "lead_voice_rate_limit_requests", 1)
    first = post_voice(client, headers, provider)
    second = post_voice(client, headers, provider)
    assert first.status_code == 200
    assert second.status_code == 429


def test_clinic_voice_mode_resolves_workspace_values_without_mutation(
    client: TestClient,
    database_session: Session,
) -> None:
    headers, tenant, user, options, service = clinic_voice_setup(database_session)
    transcript = (
        "নাম আরিফুর রহমান, phone 01712345678, email arif@example.com, "
        "phone call, service Synthetic TMS Consultation, language Preferred "
        "Language Synthetic, owner Synthetic Assignee, received today, SMS permission no"
    )
    evidence = {field: None for field in CLINIC_PROVIDER_FIELDS}
    evidence.update(
        generic_full_name="নাম আরিফুর রহমান",
        phone="phone 01712345678",
        email="email arif@example.com",
        contact_method="phone call",
        preferred_language="Preferred Language Synthetic",
        service_interest="Synthetic TMS Consultation",
        assigned_owner="Synthetic Assignee",
        received_at="received today",
        okay_sms="SMS permission no",
    )
    provider = FakeGroqProvider(
        transcript=transcript,
        extraction=clinic_voice_extraction(
            generic_full_name="আরিফুর রহমান",
            phone="01712345678",
            email="arif@example.com",
            contact_method="phone call",
            preferred_language=options["preferred_language"].label,
            service_interest=service.service_name,
            assigned_owner=user.name,
            received_at="today",
            okay_sms=False,
            evidence=evidence,
        ),
    )

    response = post_voice(
        client,
        headers,
        provider,
        form={
            "mode": "clinic",
            "reference_timestamp": "2026-11-22T12:30:00+06:00",
            "timezone": "Asia/Dhaka",
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "clinic"
    draft = body["extracted_fields"]
    assert draft["first_name"] == "আরিফুর"
    assert draft["last_name"] == "রহমান"
    assert draft["phone"] == "01712345678"
    assert draft["email"] == "arif@example.com"
    assert draft["contact_method"] == "phone_call"
    assert draft["preferred_language_id"] == options["preferred_language"].id
    assert draft["service_interest_id"] == service.oid
    assert draft["assigned_owner_id"] == str(user.id)
    assert draft["received_at"] == "2026-11-22T12:30:00+06:00"
    assert "follow_up_due" not in draft
    assert "safety_flag_id" not in draft
    assert "next_action_id" not in draft
    # Explicit false consent/preference answers are proposals, not silently applied.
    assert draft["okay_sms"] is None
    confirmations = {item["field"]: item for item in body["confirmation_required"]}
    assert confirmations["okay_sms"]["proposed_value"] is False
    assert provider.json_schema["additionalProperties"] is False
    assert "tenant_id" not in provider.json_schema["properties"]
    assert database_session.scalar(select(func.count(Lead.id))) == 0
    assert database_session.scalar(select(func.count(LeadEvent.id))) == 0
    assert database_session.scalar(select(func.count(LeadTask.id))) == 0
    assert database_session.scalar(select(func.count(LeadBooking.id))) == 0
    assert database_session.scalar(select(func.count(OutboundMessage.id))) == 0


def test_clinic_voice_explicit_names_precede_generic_and_missing_booleans_stay_null(
    client: TestClient,
    database_session: Session,
) -> None:
    headers, _, _, _, _ = clinic_voice_setup(database_session)
    provider = FakeGroqProvider(
        transcript=(
            "first name Arifur Rahman, last name Parvez, full name Different Person"
        ),
        extraction=clinic_voice_extraction(
            explicit_first_name="Arifur Rahman",
            explicit_last_name="Parvez",
            generic_full_name="Different Person",
        ),
    )

    response = post_voice(client, headers, provider, form={"mode": "clinic"})

    assert response.status_code == 200
    body = response.json()
    assert body["extracted_fields"]["first_name"] == "Arifur Rahman"
    assert body["extracted_fields"]["last_name"] == "Parvez"
    assert body["extracted_fields"]["okay_sms"] is None
    assert body["extracted_fields"]["patient_referral_consent"] is None
    assert not {
        "okay_sms",
        "patient_referral_consent",
    }.intersection(item["field"] for item in body["confirmation_required"])
    assert any("conflict with the generic full name" in item for item in body["review_warnings"])


def test_clinic_voice_keeps_phone_and_whatsapp_separate_and_supports_explicit_copy(
    client: TestClient,
    database_session: Session,
) -> None:
    headers, _, _, _, _ = clinic_voice_setup(database_session)
    separate_evidence = {field: None for field in CLINIC_PROVIDER_FIELDS}
    separate_evidence.update(
        phone="mobile +12025550125",
        whatsapp_number="WhatsApp +14155552671",
    )
    separate = post_voice(
        client,
        headers,
        FakeGroqProvider(
            transcript="mobile +12025550125, WhatsApp +14155552671",
            extraction=clinic_voice_extraction(
                phone="+12025550125",
                whatsapp_number="+14155552671",
                evidence=separate_evidence,
            ),
        ),
        form={"mode": "clinic"},
    )
    assert separate.status_code == 200, separate.text
    assert separate.json()["extracted_fields"]["phone"] == "+12025550125"
    assert separate.json()["extracted_fields"]["whatsapp_number"] == "+14155552671"
    assert "preferred_name" not in separate.json()["extracted_fields"]

    unlabeled = post_voice(
        client,
        headers,
        FakeGroqProvider(
            transcript="+12025550125",
            extraction=clinic_voice_extraction(
                phone="+12025550125",
                whatsapp_number="+12025550125",
            ),
        ),
        form={"mode": "clinic"},
    )
    assert unlabeled.status_code == 200
    assert unlabeled.json()["extracted_fields"]["phone"] == "+12025550125"
    assert unlabeled.json()["extracted_fields"]["whatsapp_number"] is None
    assert any(
        item["code"] == "unlabeled_duplicate_number"
        for item in unlabeled.json()["unresolved_issues"]
    )

    copy_evidence = {field: None for field in CLINIC_PROVIDER_FIELDS}
    copy_evidence.update(
        phone="mobile +12025550125",
        whatsapp_same_as_phone="WhatsApp same as mobile",
    )
    copied = post_voice(
        client,
        headers,
        FakeGroqProvider(
            transcript="mobile +12025550125, WhatsApp same as mobile",
            extraction=clinic_voice_extraction(
                phone="+12025550125",
                whatsapp_same_as_phone=True,
                evidence=copy_evidence,
            ),
        ),
        form={"mode": "clinic"},
    )
    assert copied.status_code == 200, copied.text
    assert copied.json()["extracted_fields"]["phone"] == "+12025550125"
    assert copied.json()["extracted_fields"]["whatsapp_number"] == "+12025550125"
    provenance = {
        item["field"]: item for item in copied.json()["field_provenance"]
    }
    assert provenance["whatsapp_number"]["evidence"] == "WhatsApp same as mobile"

    missing = post_voice(
        client,
        headers,
        FakeGroqProvider(
            transcript="WhatsApp same as mobile",
            extraction=clinic_voice_extraction(whatsapp_same_as_phone=True),
        ),
        form={"mode": "clinic"},
    )
    assert missing.status_code == 200
    assert missing.json()["extracted_fields"]["whatsapp_number"] is None
    assert any(
        item["field"] == "whatsapp_number"
        and item["code"] == "missing_mobile_for_whatsapp_copy"
        for item in missing.json()["unresolved_issues"]
    )


def test_clinic_voice_scheduling_is_review_only_and_provider_warning_is_sanitized(
    client: TestClient,
    database_session: Session,
) -> None:
    headers, _, _, _, _ = clinic_voice_setup(database_session)
    evidence = {field: None for field in CLINIC_PROVIDER_FIELDS}
    evidence["scheduling_instruction_detected"] = "book a follow-up appointment"
    provider = FakeGroqProvider(
        transcript="Please book a follow-up appointment tomorrow at 10",
        extraction=clinic_voice_extraction(
            scheduling_instruction_detected=True,
            evidence=evidence,
            review_warnings=["Please book a follow-up appointment tomorrow at 10"],
        ),
    )

    response = post_voice(client, headers, provider, form={"mode": "clinic"})

    assert response.status_code == 200, response.text
    body = response.json()
    assert "immediate_action" not in body["extracted_fields"]
    assert body["review_warnings"] == [
        "Review the extracted clinic draft; one or more dictated values were uncertain.",
        "Spoken follow-up or appointment instructions were not applied; select and confirm Immediate action manually.",
    ]
    assert all("tomorrow at 10" not in warning for warning in body["review_warnings"])
    assert database_session.scalar(select(func.count(Lead.id))) == 0
    assert database_session.scalar(select(func.count(LeadEvent.id))) == 0
    assert database_session.scalar(select(func.count(LeadTask.id))) == 0
    assert database_session.scalar(select(func.count(LeadBooking.id))) == 0
    assert database_session.scalar(select(func.count(OutboundMessage.id))) == 0


def test_clinic_voice_reports_ambiguous_lookup_service_and_assignee(
    client: TestClient,
    database_session: Session,
) -> None:
    headers, tenant, user, options, service = clinic_voice_setup(database_session)
    concern_model = LOOKUP_MODELS["primary_concern"]
    duplicate_option = concern_model(
        code="second_primary_concern",
        label=options["primary_concern"].label,
        sort_order=2,
    )
    duplicate_user = User(
        name=user.name,
        login_id=f"duplicate.{uuid.uuid4().hex[:8]}",
        email=f"duplicate.{uuid.uuid4().hex[:8]}@example.com",
        password_hash=hash_password("voice-test-password"),
    )
    database_session.add_all([duplicate_option, duplicate_user])
    database_session.flush()
    membership = database_session.scalar(
        select(TenantMembership).where(TenantMembership.user_id == user.id)
    )
    database_session.add(
        TenantMembership(
            tenant_id=tenant.id,
            user_id=duplicate_user.id,
            role_id=membership.role_id,
            is_active=True,
        )
    )
    other_tenant = Tenant(name="Other Voice Workspace", slug=f"other-{uuid.uuid4().hex[:8]}")
    database_session.add(other_tenant)
    database_session.flush()
    other_service = Service(
        tenant_id=other_tenant.id,
        service_name="Other Tenant Service",
        service_short_name="OTS",
        status="active",
        created_by=user.id,
        updated_by=user.id,
    )
    database_session.add(other_service)
    database_session.commit()
    provider = FakeGroqProvider(
        transcript="primary concern synthetic, owner Synthetic Assignee, Other Tenant Service",
        extraction=clinic_voice_extraction(
            primary_concern=options["primary_concern"].label,
            assigned_owner=user.name,
            service_interest=other_service.service_name,
        ),
    )

    response = post_voice(client, headers, provider, form={"mode": "clinic"})

    assert response.status_code == 200
    issues = {item["field"]: item["code"] for item in response.json()["unresolved_issues"]}
    assert issues["primary_concern_id"] == "ambiguous_lookup"
    assert issues["assigned_owner_id"] == "ambiguous_assignee"
    assert issues["service_interest_id"] == "unmatched_service"
    assert response.json()["extracted_fields"]["service_interest_id"] is None


def test_clinic_voice_assignee_requires_assign_permission_and_mode_requires_create(
    client: TestClient,
    database_session: Session,
) -> None:
    create_headers, _, user, _, _ = clinic_voice_setup(database_session, can_assign=False)
    provider = FakeGroqProvider(
        transcript="assign Synthetic Assignee",
        extraction=clinic_voice_extraction(assigned_owner=user.name),
    )
    allowed = post_voice(client, create_headers, provider, form={"mode": "clinic"})
    assert allowed.status_code == 200
    assert allowed.json()["unresolved_issues"][0]["code"] == "assignee_permission_required"
    assert allowed.json()["extracted_fields"]["assigned_owner_id"] is None

    view_headers = authenticated_headers(
        database_session, permission_key=PermissionKey.LEADS_VIEW
    )
    denied_provider = FakeGroqProvider(extraction=clinic_voice_extraction())
    denied = post_voice(client, view_headers, denied_provider, form={"mode": "clinic"})
    assert denied.status_code == 403
    assert denied_provider.transcription_calls == 0


@pytest.mark.parametrize(
    ("form", "candidate", "expected_code"),
    [
        ({"mode": "clinic"}, "tomorrow at 10", "ambiguous_datetime"),
        (
            {
                "mode": "clinic",
                "reference_timestamp": "2026-11-22T12:30:00+06:00",
                "timezone": "Asia/Dhaka",
            },
            "11/23",
            "ambiguous_datetime",
        ),
    ],
)
def test_clinic_voice_leaves_ambiguous_dates_unresolved(
    client: TestClient,
    database_session: Session,
    form: dict[str, str],
    candidate: str,
    expected_code: str,
) -> None:
    headers, _, _, _, _ = clinic_voice_setup(database_session)
    provider = FakeGroqProvider(
        transcript=f"received {candidate}",
        extraction=clinic_voice_extraction(received_at=candidate),
    )

    response = post_voice(client, headers, provider, form=form)

    assert response.status_code == 200
    assert response.json()["extracted_fields"]["received_at"] is None
    issue = next(
        item for item in response.json()["unresolved_issues"] if item["field"] == "received_at"
    )
    assert issue["code"] == expected_code


def test_clinic_voice_rejects_invalid_context_and_malformed_output_without_provider_leaks(
    client: TestClient,
    database_session: Session,
) -> None:
    headers, _, _, _, _ = clinic_voice_setup(database_session)
    untouched_provider = FakeGroqProvider(extraction=clinic_voice_extraction())
    invalid_context = post_voice(
        client,
        headers,
        untouched_provider,
        form={
            "mode": "clinic",
            "reference_timestamp": "2026-11-22T12:30:00+06:00",
            "timezone": "Not/AZone",
        },
    )
    assert invalid_context.status_code == 422
    assert untouched_provider.transcription_calls == 0

    malformed_provider = FakeGroqProvider(extraction={"unexpected": "value"})
    malformed = post_voice(
        client, headers, malformed_provider, form={"mode": "clinic"}
    )
    assert malformed.status_code == 502
    assert "Groq" not in malformed.text
    assert database_session.scalar(select(func.count(Lead.id))) == 0
