import re
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import UploadFile
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.permissions import PermissionKey
from app.core.security import WorkspaceContext
from app.models.lead_dropdown import LeadDropdownOption
from app.models.service import Service
from app.providers.groq import GroqProvider
from app.repositories.clinic_intake_repository import list_eligible_assignees
from app.repositories.lead_dropdown_repository import (
    list_active_lead_dropdowns,
    list_active_service_interests,
)
from app.schemas.lead_voice import (
    ClinicLeadVoiceDraft,
    ClinicLeadVoiceExtractResponse,
    ClinicVoiceConfirmationRequired,
    ClinicVoiceFieldProvenance,
    ClinicVoiceIssue,
    GroqClinicLeadExtraction,
)
from app.services.lead_voice_extraction_service import extract_clinic_lead_fields
from app.services.lead_voice_service import (
    _deduplicated_warnings,
    _names_differ,
    _normalize_name_whitespace,
    _split_generic_name,
    _validate_name,
    _validate_phone,
    _validate_with_lead_fields,
    transcribe_lead_voice_upload,
)
from app.utils.lead_normalization import normalize_optional_whatsapp_number


LOOKUP_CANDIDATE_FIELDS: dict[str, tuple[str, str]] = {
    "best_contact_time": ("best_contact_time_id", "best_contact_time"),
    "preferred_language": ("preferred_language_id", "preferred_language"),
    "lead_source": ("lead_source_id", "lead_source"),
    "primary_concern": ("primary_concern_id", "primary_concern"),
    "initial_lead_status": ("initial_lead_status_id", "initial_lead_status"),
    "referrer_role": ("referrer_role_id", "referrer_role"),
    "diagnosis_status": ("diagnosis_status_id", "diagnosis_status"),
    "current_provider_status": ("current_provider_status_id", "current_provider_status"),
    "medication_trial_status": ("medication_trial_status_id", "medication_trial_status"),
    "psychotherapy_status": ("psychotherapy_status_id", "psychotherapy_status"),
    "previous_tms": ("previous_tms_id", "previous_tms"),
    "insurance_status": ("insurance_status_id", "insurance_status"),
    "implant_flag": ("implant_flag_id", "implant_flag"),
    "neurological_flag": ("neurological_flag_id", "neurological_flag"),
}
CONFIRMATION_REQUIRED_FIELDS = frozenset(
    {
        "okay_voicemail",
        "okay_sms",
        "primary_concern_id",
        "patient_referral_consent",
        "diagnosis_status_id",
        "current_provider_status_id",
        "medication_trial_status_id",
        "psychotherapy_status_id",
        "previous_tms_id",
        "insurance_status_id",
        "implant_flag_id",
        "neurological_flag_id",
        "clinical_handoff_note",
    }
)
TEXT_FIELD_LIMITS: dict[str, int] = {
    "inquiry_summary": 10_000,
    "referrer_name": 200,
    "referrer_organization": 200,
    "clinical_handoff_note": 10_000,
    "internal_note": 10_000,
}
TEXT_SOURCE_TO_DRAFT = {
    "inquiry_summary": "inquiry_summary",
    "referrer_name": "referrer_name",
    "referrer_organization": "referrer_organization",
    "clinical_handoff_note": "clinical_handoff_note",
    "internal_note": "internal_note",
}
CONTACT_METHOD_ALIASES: dict[str, str] = {
    "phone": "phone_call",
    "phone call": "phone_call",
    "call": "phone_call",
    "ফোন": "phone_call",
    "ফোন কল": "phone_call",
    "কল": "phone_call",
    "text": "text_message",
    "text message": "text_message",
    "sms": "text_message",
    "টেক্সট": "text_message",
    "টেক্সট মেসেজ": "text_message",
    "এসএমএস": "text_message",
    "email": "email",
    "e-mail": "email",
    "ইমেইল": "email",
}
# Deliberately small and explicit. These aliases expand spoken variants to
# exact option codes/labels; they are never fuzzy service/clinical matching.
LOOKUP_ALIASES: dict[str, dict[str, tuple[str, ...]]] = {
    "preferred_language": {
        "bangla": ("bangla", "bengali", "বাংলা"),
        "bengali": ("bangla", "bengali", "বাংলা"),
        "বাংলা": ("bangla", "bengali", "বাংলা"),
        "english": ("english", "ইংরেজি"),
        "ইংরেজি": ("english", "ইংরেজি"),
    },
}
RELATIVE_DATETIME_PATTERN = re.compile(
    r"^(today|tomorrow|আজ|আগামীকাল)(?:\s+(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?)?$",
    re.IGNORECASE,
)
BANGLA_DIGIT_TRANSLATION = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")


class ClinicVoiceContextError(Exception):
    def __init__(self, field: str, message: str) -> None:
        self.field = field
        self.message = message
        super().__init__(message)


def _match_key(value: object) -> str:
    text = " ".join(str(value).strip().casefold().replace("_", " ").split())
    return text.rstrip(".,;:")


def _ascii_digits(value: str) -> str:
    return value.translate(BANGLA_DIGIT_TRANSLATION)


def _clean_candidate(value: object, *, maximum: int = 500) -> str | None:
    if value is None:
        return None
    cleaned = str(value).strip()
    return cleaned[:maximum] or None


def _validated_evidence(
    extraction: GroqClinicLeadExtraction,
    source_field: str,
    transcript: str,
) -> str | None:
    evidence = _clean_candidate(extraction.evidence.get(source_field), maximum=500)
    if evidence is None:
        return None
    if evidence.casefold() not in transcript.casefold():
        return None
    return evidence


def _resolve_lookup(
    candidate: str,
    *,
    group: str,
    options: list[LeadDropdownOption],
) -> tuple[LeadDropdownOption | None, str]:
    candidate_key = _match_key(candidate)
    accepted_keys = {candidate_key}
    accepted_keys.update(LOOKUP_ALIASES.get(group, {}).get(candidate_key, ()))
    accepted_keys = {_match_key(value) for value in accepted_keys}
    matches = [
        option
        for option in options
        if accepted_keys.intersection({_match_key(option.code), _match_key(option.label)})
    ]
    if len(matches) == 1:
        return matches[0], "resolved"
    return None, "ambiguous" if len(matches) > 1 else "unmatched"


def _resolve_service(candidate: str, services: list[Service]) -> tuple[Service | None, str]:
    candidate_key = _match_key(candidate)
    matches = [
        service
        for service in services
        if candidate_key
        in {_match_key(service.service_name), _match_key(service.service_short_name)}
    ]
    if len(matches) == 1:
        return matches[0], "resolved"
    return None, "ambiguous" if len(matches) > 1 else "unmatched"


def _validate_temporal_context(
    reference_timestamp: datetime | None,
    timezone_name: str | None,
) -> ZoneInfo | None:
    if reference_timestamp is None and timezone_name is None:
        return None
    if reference_timestamp is None or timezone_name is None:
        raise ClinicVoiceContextError(
            "temporal_context",
            "reference_timestamp and timezone must be supplied together",
        )
    if reference_timestamp.tzinfo is None or reference_timestamp.utcoffset() is None:
        raise ClinicVoiceContextError(
            "reference_timestamp", "reference_timestamp must include a timezone offset"
        )
    try:
        return ZoneInfo(timezone_name.strip())
    except (ZoneInfoNotFoundError, ValueError) as exception:
        raise ClinicVoiceContextError("timezone", "timezone must be a valid IANA name") from exception


def _resolve_datetime_candidate(
    candidate: str,
    *,
    field: str,
    reference_timestamp: datetime | None,
    zone: ZoneInfo | None,
) -> tuple[datetime | None, str | None]:
    cleaned = _ascii_digits(candidate.strip())
    try:
        parsed = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
    except ValueError:
        parsed = None
    if parsed is not None:
        if parsed.tzinfo is not None and parsed.utcoffset() is not None:
            return parsed, None
        if zone is not None:
            return parsed.replace(tzinfo=zone), None
        return None, "A local date/time requires the supplied IANA timezone"

    match = RELATIVE_DATETIME_PATTERN.fullmatch(" ".join(cleaned.split()))
    if match is None:
        return None, "Date/time is ambiguous; use an explicit timezone-aware value"
    if reference_timestamp is None or zone is None:
        return None, "Relative date/time requires reference_timestamp and timezone"
    day_word, hour_text, minute_text, meridiem = match.groups()
    local_reference = reference_timestamp.astimezone(zone)
    day_offset = 1 if day_word.casefold() in {"tomorrow", "আগামীকাল"} else 0
    target_date = local_reference.date() + timedelta(days=day_offset)
    if hour_text is None:
        if field == "received_at" and day_offset == 0:
            return local_reference, None
        return None, "A relative due date requires an explicit time"
    hour = int(hour_text)
    minute = int(minute_text or 0)
    if meridiem:
        if not 1 <= hour <= 12:
            return None, "Relative time is invalid"
        hour = hour % 12 + (12 if meridiem.casefold() == "pm" else 0)
    if hour > 23 or minute > 59:
        return None, "Relative time is invalid"
    return datetime.combine(target_date, time(hour, minute), tzinfo=zone), None


def _serialize_proposed(value: Any) -> str | int | bool:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (str, int, bool)):
        return value
    return str(value)


def _build_clinic_draft(
    database_session: Session,
    context: WorkspaceContext,
    extraction: GroqClinicLeadExtraction,
    *,
    transcript: str,
    reference_timestamp: datetime | None,
    zone: ZoneInfo | None,
) -> ClinicLeadVoiceExtractResponse:
    draft: dict[str, Any] = {field: None for field in ClinicLeadVoiceDraft.model_fields}
    issues: list[ClinicVoiceIssue] = []
    provenance: list[ClinicVoiceFieldProvenance] = []
    confirmations: list[ClinicVoiceConfirmationRequired] = []
    warnings: list[str] = []
    if extraction.review_warnings:
        # Provider-authored warnings are not returned verbatim because they can
        # contain transcript fragments or unnecessary contact information.
        warnings.append(
            "Review the extracted clinic draft; one or more dictated values were uncertain."
        )
    if extraction.scheduling_instruction_detected is True:
        warnings.append(
            "Spoken follow-up or appointment instructions were not applied; "
            "select and confirm Immediate action manually."
        )

    def record(
        field: str,
        value: Any,
        *,
        source_field: str,
        candidate: str | bool,
    ) -> None:
        evidence = _validated_evidence(extraction, source_field, transcript)
        provenance.append(
            ClinicVoiceFieldProvenance(field=field, candidate=candidate, evidence=evidence)
        )
        if evidence is None:
            warnings.append(f"Confirm {field}; transcript evidence was unavailable or invalid.")
        if field in CONFIRMATION_REQUIRED_FIELDS:
            confirmations.append(
                ClinicVoiceConfirmationRequired(
                    field=field,
                    proposed_value=_serialize_proposed(value),
                    candidate=candidate,
                    evidence=evidence,
                    reason="Explicit human confirmation is required before applying this field.",
                )
            )
        else:
            draft[field] = value

    def unresolved(
        field: str,
        candidate: str | bool,
        code: str,
        message: str,
    ) -> None:
        issues.append(
            ClinicVoiceIssue(field=field, code=code, message=message, candidate=candidate)
        )

    explicit_first = _normalize_name_whitespace(extraction.explicit_first_name)
    explicit_last = _normalize_name_whitespace(extraction.explicit_last_name)
    generic_name = _normalize_name_whitespace(extraction.generic_full_name)
    for field, value, source_field in (
        ("first_name", explicit_first, "explicit_first_name"),
        ("last_name", explicit_last, "explicit_last_name"),
    ):
        if value is not None:
            try:
                record(field, _validate_name(field, value), source_field=source_field, candidate=value)
            except (ValidationError, ValueError):
                unresolved(field, value, "invalid_name", "Name is ambiguous and requires correction")
    if generic_name is not None:
        try:
            generic_first, generic_last = _split_generic_name(generic_name)
            if explicit_first is None and explicit_last is None:
                record(
                    "first_name",
                    generic_first,
                    source_field="generic_full_name",
                    candidate=generic_name,
                )
                if generic_last is not None:
                    record(
                        "last_name",
                        generic_last,
                        source_field="generic_full_name",
                        candidate=generic_name,
                    )
            elif _names_differ(explicit_first, generic_first) or _names_differ(explicit_last, generic_last):
                warnings.append(
                    "Explicit first_name/last_name were preserved because they conflict with the generic full name."
                )
        except (ValidationError, ValueError):
            unresolved("name", generic_name, "invalid_name", "Name is ambiguous and requires correction")
    if extraction.name_split_uncertain:
        warnings.append("Confirm first_name and last_name; the full-name split is uncertain.")

    for source_field, target_field in TEXT_SOURCE_TO_DRAFT.items():
        candidate = _clean_candidate(getattr(extraction, source_field), maximum=TEXT_FIELD_LIMITS[target_field])
        if candidate is not None:
            record(target_field, candidate, source_field=source_field, candidate=candidate)

    if extraction.phone:
        candidate = _clean_candidate(extraction.phone)
        assert candidate is not None
        try:
            record("phone", _validate_phone(candidate), source_field="phone", candidate=candidate)
        except (ValidationError, ValueError):
            unresolved("phone", candidate, "invalid_phone", "Phone is invalid or ambiguous")
    explicit_whatsapp: str | None = None
    whatsapp_candidate_is_unlabeled_duplicate = False
    if extraction.phone and extraction.whatsapp_number and extraction.whatsapp_same_as_phone is not True:
        phone_digits = "".join(
            character
            for character in _ascii_digits(extraction.phone)
            if character.isdigit()
        )
        whatsapp_digits = "".join(
            character
            for character in _ascii_digits(extraction.whatsapp_number)
            if character.isdigit()
        )
        phone_evidence = _validated_evidence(extraction, "phone", transcript)
        whatsapp_evidence = _validated_evidence(extraction, "whatsapp_number", transcript)
        whatsapp_candidate_is_unlabeled_duplicate = bool(
            phone_digits
            and phone_digits == whatsapp_digits
            and (whatsapp_evidence is None or whatsapp_evidence == phone_evidence)
        )
        if whatsapp_candidate_is_unlabeled_duplicate:
            unresolved(
                "whatsapp_number",
                extraction.whatsapp_number,
                "unlabeled_duplicate_number",
                "One unlabeled number cannot populate both phone and WhatsApp",
            )

    if extraction.whatsapp_number and not whatsapp_candidate_is_unlabeled_duplicate:
        candidate = _clean_candidate(extraction.whatsapp_number)
        assert candidate is not None
        try:
            explicit_whatsapp = normalize_optional_whatsapp_number(
                _ascii_digits(candidate)
            )
            record(
                "whatsapp_number",
                explicit_whatsapp,
                source_field="whatsapp_number",
                candidate=candidate,
            )
        except ValueError as exception:
            unresolved(
                "whatsapp_number",
                candidate,
                "invalid_or_ambiguous_whatsapp_number",
                str(exception),
            )

    if extraction.whatsapp_same_as_phone is True:
        phone_candidate = _clean_candidate(extraction.phone)
        if phone_candidate is None:
            unresolved(
                "whatsapp_number",
                True,
                "missing_mobile_for_whatsapp_copy",
                "WhatsApp was stated as the same as mobile, but no mobile candidate was supplied",
            )
        else:
            try:
                copied_whatsapp = normalize_optional_whatsapp_number(
                    _ascii_digits(phone_candidate)
                )
                if explicit_whatsapp is None:
                    record(
                        "whatsapp_number",
                        copied_whatsapp,
                        source_field="whatsapp_same_as_phone",
                        candidate=phone_candidate,
                    )
                elif copied_whatsapp != explicit_whatsapp:
                    warnings.append(
                        "The explicit WhatsApp number was preserved even though the speaker also said WhatsApp is the same as mobile."
                    )
            except ValueError as exception:
                if explicit_whatsapp is None:
                    unresolved(
                        "whatsapp_number",
                        phone_candidate,
                        "invalid_or_ambiguous_whatsapp_number",
                        str(exception),
                    )
    if extraction.referrer_phone:
        candidate = _clean_candidate(extraction.referrer_phone)
        assert candidate is not None
        try:
            record(
                "referrer_phone",
                _validate_phone(candidate),
                source_field="referrer_phone",
                candidate=candidate,
            )
        except (ValidationError, ValueError):
            unresolved("referrer_phone", candidate, "invalid_phone", "Phone is invalid or ambiguous")
    if extraction.email:
        candidate = _clean_candidate(extraction.email)
        assert candidate is not None
        try:
            email = _validate_with_lead_fields("email", candidate)
            record("email", email, source_field="email", candidate=candidate)
        except ValidationError:
            unresolved("email", candidate, "invalid_email", "Email format is invalid")
    if extraction.date_of_birth:
        candidate = _clean_candidate(extraction.date_of_birth)
        assert candidate is not None
        try:
            parsed_date = date.fromisoformat(_ascii_digits(candidate))
            if parsed_date > date.today():
                raise ValueError
            record("date_of_birth", parsed_date, source_field="date_of_birth", candidate=candidate)
        except ValueError:
            unresolved(
                "date_of_birth",
                candidate,
                "ambiguous_date",
                "DOB must be an explicit non-future YYYY-MM-DD date",
            )

    if extraction.contact_method:
        candidate = _clean_candidate(extraction.contact_method)
        assert candidate is not None
        method = CONTACT_METHOD_ALIASES.get(_match_key(candidate))
        if method is None:
            unresolved("contact_method", candidate, "unmatched_contact_method", "Contact method was not recognized")
        else:
            record("contact_method", method, source_field="contact_method", candidate=candidate)

    lookups = list_active_lead_dropdowns(database_session)
    for source_field, (target_field, group) in LOOKUP_CANDIDATE_FIELDS.items():
        candidate = _clean_candidate(getattr(extraction, source_field))
        if candidate is None:
            continue
        option, resolution = _resolve_lookup(candidate, group=group, options=lookups[group])
        if option is None:
            unresolved(
                target_field,
                candidate,
                f"{resolution}_lookup",
                "Selection is ambiguous" if resolution == "ambiguous" else "No active selection matched",
            )
        else:
            record(target_field, option.id, source_field=source_field, candidate=candidate)

    if extraction.service_interest:
        candidate = _clean_candidate(extraction.service_interest)
        assert candidate is not None
        service, resolution = _resolve_service(
            candidate,
            list_active_service_interests(database_session, context.tenant.id),
        )
        if service is None:
            unresolved(
                "service_interest_id",
                candidate,
                f"{resolution}_service",
                "Service is ambiguous" if resolution == "ambiguous" else "No active workspace service matched",
            )
        else:
            record(
                "service_interest_id",
                service.oid,
                source_field="service_interest",
                candidate=candidate,
            )

    if extraction.assigned_owner:
        candidate = _clean_candidate(extraction.assigned_owner)
        assert candidate is not None
        if PermissionKey.LEADS_ASSIGN.value not in context.permissions:
            unresolved(
                "assigned_owner_id",
                candidate,
                "assignee_permission_required",
                "Caller cannot resolve or assign Lead owners",
            )
        else:
            matches = [
                record_item
                for record_item in list_eligible_assignees(
                    database_session, tenant_id=context.tenant.id
                )
                if _match_key(record_item.label) == _match_key(candidate)
            ]
            if len(matches) != 1:
                unresolved(
                    "assigned_owner_id",
                    candidate,
                    "ambiguous_assignee" if len(matches) > 1 else "unmatched_assignee",
                    "Eligible assignee is ambiguous" if len(matches) > 1 else "No eligible assignee matched",
                )
            else:
                record(
                    "assigned_owner_id",
                    matches[0].id,
                    source_field="assigned_owner",
                    candidate=candidate,
                )

    for source_field, target_field in (
        ("okay_voicemail", "okay_voicemail"),
        ("okay_sms", "okay_sms"),
        ("patient_referral_consent", "patient_referral_consent"),
    ):
        value = getattr(extraction, source_field)
        if value is not None:
            record(target_field, value, source_field=source_field, candidate=value)

    for source_field, target_field in (("received_at", "received_at"),):
        candidate = _clean_candidate(getattr(extraction, source_field))
        if candidate is None:
            continue
        value, error = _resolve_datetime_candidate(
            candidate,
            field=target_field,
            reference_timestamp=reference_timestamp,
            zone=zone,
        )
        if value is None:
            unresolved(target_field, candidate, "ambiguous_datetime", error or "Date/time is ambiguous")
        else:
            record(target_field, value, source_field=source_field, candidate=candidate)

    return ClinicLeadVoiceExtractResponse(
        transcript=transcript,
        extracted_fields=ClinicLeadVoiceDraft.model_validate(draft),
        unresolved_issues=issues,
        field_provenance=provenance,
        confirmation_required=confirmations,
        review_warnings=_deduplicated_warnings(warnings),
    )


async def extract_clinic_lead_voice_draft(
    database_session: Session,
    context: WorkspaceContext,
    upload: UploadFile,
    provider: GroqProvider,
    *,
    requester_key: str,
    reference_timestamp: datetime | None,
    timezone_name: str | None,
) -> ClinicLeadVoiceExtractResponse:
    zone = _validate_temporal_context(reference_timestamp, timezone_name)
    transcript = await transcribe_lead_voice_upload(
        upload,
        provider,
        requester_key=requester_key,
    )
    extraction = await extract_clinic_lead_fields(
        provider,
        transcript=transcript,
        model=settings.groq_extraction_model,
    )
    return _build_clinic_draft(
        database_session,
        context,
        extraction,
        transcript=transcript,
        reference_timestamp=reference_timestamp,
        zone=zone,
    )
