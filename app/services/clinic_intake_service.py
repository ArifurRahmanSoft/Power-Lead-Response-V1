import uuid
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.lead_catalogs import ConsentStatus, EmailStatus, LeadPriority, LeadSource, LeadStatus
from app.core.permissions import PermissionKey
from app.core.security import WorkspaceContext
from app.models.lead import Lead
from app.models.lead_booking import LeadBooking
from app.models.lead_task import LeadTask
from app.models.clinic_lead_create_operation import ClinicLeadCreateOperation
from app.models.lead_dropdown import LeadDropdownOption
from app.models.service import Service
from app.repositories.clinic_intake_repository import (
    EligibleAssigneeRecord,
    get_lookup_option,
    get_clinic_create_operation,
    get_service_interest,
    get_tenant_user_label,
    list_eligible_assignees,
)
from app.repositories.lead_repository import add_lead_event, get_active_duplicate, get_lead
from app.repositories.workspace_repository import add_authorization_audit
from app.schemas.clinic_intake import (
    ClinicAppointmentImmediateAction,
    ClinicContactMethod,
    ClinicFollowUpImmediateAction,
    ClinicLeadCreateRequest,
    ClinicLeadUpdateRequest,
)
from app.schemas.lead_engagement import BookingCreateRequest, BookingSource, BookingStatus
from app.schemas.lead_task import LeadTaskCreateRequest, LeadTaskType
from app.schemas.lead import LeadUpdateRequest, validation_errors
from app.services.lead_service import (
    LeadConflictError,
    LeadDuplicateError,
    LeadFieldValidationError,
    LeadNotFoundError,
    LeadPermissionError,
    enforce_lead_scope,
    generate_tracking_id,
    update_lead,
    validate_lead_assignee,
)
from app.services.lead_engagement_service import add_booking
from app.services.lead_task_service import add_lead_task


LOOKUP_FIELDS: dict[str, str] = {
    "best_contact_time_id": "best_contact_time",
    "preferred_language_id": "preferred_language",
    "lead_source_id": "lead_source",
    "primary_concern_id": "primary_concern",
    "initial_lead_status_id": "initial_lead_status",
    "referrer_role_id": "referrer_role",
    "diagnosis_status_id": "diagnosis_status",
    "current_provider_status_id": "current_provider_status",
    "medication_trial_status_id": "medication_trial_status",
    "psychotherapy_status_id": "psychotherapy_status",
    "previous_tms_id": "previous_tms",
    "insurance_status_id": "insurance_status",
    "implant_flag_id": "implant_flag",
    "neurological_flag_id": "neurological_flag",
    "safety_flag_id": "safety_flag",
    "next_action_id": "next_action",
}
REFERRAL_SOURCE_CODES = frozenset({"provider_referral", "therapist_referral", "facility_hospital"})
REFERRAL_FIELDS = (
    "referrer_name",
    "referrer_role_id",
    "referrer_organization",
    "referrer_phone",
    "patient_referral_consent",
)
LEAD_EDIT_FIELDS = ("first_name", "last_name", "email", "phone", "whatsapp_number")
CLINIC_FIELDS = (
    "preferred_name",
    "date_of_birth",
    "contact_method",
    "best_contact_time_id",
    "preferred_language_id",
    "okay_voicemail",
    "okay_sms",
    "lead_source_id",
    "received_at",
    "service_interest_id",
    "primary_concern_id",
    "inquiry_summary",
    "initial_lead_status_id",
    "referrer_name",
    "referrer_role_id",
    "referrer_organization",
    "referrer_phone",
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
    "safety_flag_id",
    "next_action_id",
    "follow_up_due",
    "internal_note",
)


class ClinicIntakeNotFoundError(Exception):
    pass


class ClinicIntakeValidationError(Exception):
    def __init__(self, field: str, message: str) -> None:
        self.field = field
        self.message = message
        super().__init__(message)


class ClinicCreateIdempotencyConflictError(Exception):
    pass


@dataclass(frozen=True)
class ClinicLeadRecord:
    lead: Lead
    lookups: dict[str, LeadDropdownOption | None]
    service: Service


@dataclass(frozen=True)
class ValidatedClinicLeadCreate:
    email: str | None
    clinic_values: dict[str, Any]


@dataclass(frozen=True)
class ClinicLeadCreateResult:
    record: ClinicLeadRecord
    action_type: str
    task: LeadTask | None
    booking: LeadBooking | None
    action_service: Service | None
    assignee_label: str | None
    idempotent_replay: bool


def _validate_lookup_values(
    database_session: Session,
    *,
    changes: dict[str, Any],
    current: Lead | None,
) -> dict[str, LeadDropdownOption | None]:
    selected: dict[str, LeadDropdownOption | None] = {}
    for field, group in LOOKUP_FIELDS.items():
        if field not in changes:
            continue
        option_id = changes[field]
        if option_id is None:
            selected[field] = None
            continue
        unchanged = current is not None and getattr(current, field) == option_id
        option = get_lookup_option(
            database_session,
            group=group,
            option_id=option_id,
            active_only=not unchanged,
        )
        if option is None:
            raise ClinicIntakeValidationError(field, "Selection is invalid or inactive")
        selected[field] = option
    return selected


def _validate_service(
    database_session: Session,
    context: WorkspaceContext,
    *,
    service_id: int,
    current: Lead | None,
) -> Service:
    unchanged = current is not None and current.service_interest_id == service_id
    service = get_service_interest(
        database_session,
        tenant_id=context.tenant.id,
        service_id=service_id,
        active_only=not unchanged,
    )
    if service is None:
        raise ClinicIntakeValidationError(
            "service_interest_id",
            "Service is invalid, inactive, deleted, or belongs to another workspace",
        )
    return service


def _validate_contact_email(contact_method: str, email: str | None) -> None:
    if contact_method == ClinicContactMethod.EMAIL.value and email is None:
        raise ClinicIntakeValidationError("email", "Email is required when contact_method is email")


def _apply_referral_rule(values: dict[str, Any], *, source_code: str) -> None:
    if source_code not in REFERRAL_SOURCE_CODES:
        values.update(
            {
                "referrer_name": None,
                "referrer_role_id": None,
                "referrer_organization": None,
                "referrer_phone": None,
                "patient_referral_consent": False,
            }
        )
        return
    if not values.get("referrer_name"):
        raise ClinicIntakeValidationError("referrer_name", "Referrer name is required for this lead source")


def _require_clinic_record(lead: Lead) -> None:
    if lead.clinic_intake_created_at is None:
        raise ClinicIntakeNotFoundError


def _build_record(database_session: Session, lead: Lead) -> ClinicLeadRecord:
    _require_clinic_record(lead)
    lookups: dict[str, LeadDropdownOption | None] = {}
    for field, group in LOOKUP_FIELDS.items():
        option_id = getattr(lead, field)
        lookups[field] = (
            get_lookup_option(database_session, group=group, option_id=option_id, active_only=False)
            if option_id is not None
            else None
        )
    if lead.service_interest_id is None:
        raise ClinicIntakeValidationError("service_interest_id", "Stored service selection is unavailable")
    service = get_service_interest(
        database_session,
        tenant_id=lead.tenant_id,
        service_id=lead.service_interest_id,
        active_only=False,
    )
    if service is None:
        raise ClinicIntakeValidationError("service_interest_id", "Stored service selection is unavailable")
    return ClinicLeadRecord(lead=lead, lookups=lookups, service=service)


def validate_clinic_lead_create(
    database_session: Session,
    context: WorkspaceContext,
    payload: ClinicLeadCreateRequest,
    *,
    check_duplicate: bool = True,
) -> ValidatedClinicLeadCreate:
    """Shared manual/import clinic validation with no persistence."""
    if PermissionKey.LEADS_ASSIGN.value not in context.permissions:
        raise LeadPermissionError
    validate_lead_assignee(database_session, context, payload.assigned_owner_id)

    email = str(payload.email).lower() if payload.email is not None else None
    _validate_contact_email(payload.contact_method.value, email)
    if check_duplicate and email is not None:
        duplicate = get_active_duplicate(database_session, context.tenant.id, email)
        if duplicate is not None:
            raise LeadDuplicateError(duplicate)

    clinic_values = payload.model_dump(mode="python")
    for field in (*LEAD_EDIT_FIELDS, "assigned_owner_id", "immediate_action"):
        clinic_values.pop(field, None)
    clinic_values["contact_method"] = payload.contact_method.value
    selected = _validate_lookup_values(database_session, changes=clinic_values, current=None)
    _validate_service(
        database_session,
        context,
        service_id=payload.service_interest_id,
        current=None,
    )
    source = selected["lead_source_id"]
    assert source is not None
    _apply_referral_rule(clinic_values, source_code=source.code)
    return ValidatedClinicLeadCreate(email=email, clinic_values=clinic_values)


def add_validated_clinic_lead(
    database_session: Session,
    context: WorkspaceContext,
    payload: ClinicLeadCreateRequest,
    validated: ValidatedClinicLeadCreate,
    *,
    source: str,
    import_batch_id: uuid.UUID | None = None,
) -> Lead:
    """Add one validated clinic Lead to the current transaction."""
    now = datetime.now(timezone.utc)
    lead = Lead(
        tenant_id=context.tenant.id,
        tracking_id=generate_tracking_id(),
        first_name=payload.first_name,
        last_name=payload.last_name,
        email=validated.email,
        email_original=validated.email,
        phone=payload.phone,
        whatsapp_number=payload.whatsapp_number,
        email_status=EmailStatus.UNKNOWN.value,
        source=source,
        status=LeadStatus.NEW.value,
        priority=LeadPriority.NORMAL.value,
        assigned_user_id=payload.assigned_owner_id,
        consent_status=ConsentStatus.UNKNOWN.value,
        import_batch_id=import_batch_id,
        created_by=context.user.id,
        updated_by=context.user.id,
        clinic_intake_created_by=context.user.id,
        clinic_intake_updated_by=context.user.id,
        clinic_intake_created_at=now,
        clinic_intake_updated_at=now,
        **validated.clinic_values,
    )
    database_session.add(lead)
    database_session.flush()
    return lead


def _request_hash(payload: ClinicLeadCreateRequest) -> str:
    canonical = json.dumps(
        payload.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _normalize_idempotency_key(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not 8 <= len(cleaned) <= 120:
        raise ClinicIntakeValidationError(
            "idempotency_key", "Idempotency-Key must contain 8 to 120 characters"
        )
    if any(ord(character) < 33 or ord(character) > 126 for character in cleaned):
        raise ClinicIntakeValidationError(
            "idempotency_key", "Idempotency-Key must contain visible ASCII characters only"
        )
    return cleaned


def _result_from_operation(
    database_session: Session,
    context: WorkspaceContext,
    operation: ClinicLeadCreateOperation,
    *,
    request_hash: str,
) -> ClinicLeadCreateResult:
    if operation.request_hash != request_hash or operation.requested_by != context.user.id:
        raise ClinicCreateIdempotencyConflictError
    lead = get_lead(database_session, context.tenant.id, operation.lead_id)
    if lead is None:
        raise ClinicCreateIdempotencyConflictError
    task = database_session.get(LeadTask, operation.task_id) if operation.task_id else None
    booking = (
        database_session.get(LeadBooking, operation.booking_id)
        if operation.booking_id
        else None
    )
    if task is not None and (task.tenant_id != context.tenant.id or task.lead_id != lead.id):
        raise ClinicCreateIdempotencyConflictError
    if booking is not None and (
        booking.tenant_id != context.tenant.id or booking.lead_id != lead.id
    ):
        raise ClinicCreateIdempotencyConflictError
    action_service = None
    assignee_id = None
    if task is not None:
        assignee_id = task.assigned_user_id
    elif booking is not None:
        assignee_id = booking.responsible_user_id
        if booking.service_id is not None:
            action_service = get_service_interest(
                database_session,
                tenant_id=context.tenant.id,
                service_id=booking.service_id,
                active_only=False,
            )
    return ClinicLeadCreateResult(
        record=_build_record(database_session, lead),
        action_type=operation.action_type,
        task=task,
        booking=booking,
        action_service=action_service,
        assignee_label=(
            get_tenant_user_label(
                database_session,
                tenant_id=context.tenant.id,
                user_id=assignee_id,
            )
            if assignee_id is not None
            else None
        ),
        idempotent_replay=True,
    )


def _add_immediate_action(
    database_session: Session,
    context: WorkspaceContext,
    lead: Lead,
    payload: ClinicLeadCreateRequest,
) -> tuple[str, LeadTask | None, LeadBooking | None, Service | None, str | None]:
    action = payload.immediate_action
    if action.type == "none":
        return "none", None, None, None, None
    if PermissionKey.LEADS_UPDATE.value not in context.permissions:
        raise LeadPermissionError
    if isinstance(action, ClinicFollowUpImmediateAction):
        task = add_lead_task(
            database_session,
            context,
            lead.id,
            LeadTaskCreateRequest(
                assigned_user_id=action.assigned_user_id,
                task_type=LeadTaskType.FOLLOW_UP,
                title=action.purpose,
                notes=action.remarks,
                due_at=action.due_at,
                priority=action.priority,
                contact_method=action.contact_method.value,
            ),
        )
        return (
            "follow_up",
            task,
            None,
            None,
            get_tenant_user_label(
                database_session,
                tenant_id=context.tenant.id,
                user_id=task.assigned_user_id,
            ),
        )
    assert isinstance(action, ClinicAppointmentImmediateAction)
    booking = add_booking(
        database_session,
        context,
        lead.id,
        BookingCreateRequest(
            scheduled_at=action.scheduled_at,
            duration_minutes=action.duration_minutes,
            timezone=action.timezone,
            responsible_user_id=action.responsible_user_id,
            service_id=action.service_id,
            source=BookingSource.MANUAL,
            status=BookingStatus.SCHEDULED,
            notes=action.remarks,
        ),
        origin_type="lead_entry",
    )
    action_service = get_service_interest(
        database_session,
        tenant_id=context.tenant.id,
        service_id=action.service_id,
        active_only=False,
    )
    return (
        "appointment",
        None,
        booking,
        action_service,
        get_tenant_user_label(
            database_session,
            tenant_id=context.tenant.id,
            user_id=booking.responsible_user_id,
        ),
    )


def create_clinic_lead(
    database_session: Session,
    context: WorkspaceContext,
    payload: ClinicLeadCreateRequest,
    *,
    idempotency_key: str | None = None,
) -> ClinicLeadCreateResult:
    normalized_key = _normalize_idempotency_key(idempotency_key)
    request_hash = _request_hash(payload)
    if normalized_key is not None:
        existing_operation = get_clinic_create_operation(
            database_session,
            tenant_id=context.tenant.id,
            idempotency_key=normalized_key,
        )
        if existing_operation is not None:
            return _result_from_operation(
                database_session,
                context,
                existing_operation,
                request_hash=request_hash,
            )

    validated = validate_clinic_lead_create(database_session, context, payload)
    lead: Lead | None = None
    try:
        lead = add_validated_clinic_lead(
            database_session,
            context,
            payload,
            validated,
            source=LeadSource.MANUAL.value,
        )
        action_type, task, booking, action_service, assignee_label = _add_immediate_action(
            database_session, context, lead, payload
        )
        add_lead_event(
            database_session,
            lead=lead,
            actor_user_id=context.user.id,
            event_type="lead.created",
            details={"source": LeadSource.MANUAL.value, "clinic_intake": True},
        )
        add_authorization_audit(
            database_session,
            tenant_id=context.tenant.id,
            actor_user_id=context.user.id,
            action="lead.clinic_intake.created",
            target_membership_id=context.membership.id,
            details={"lead_id": str(lead.id), "tracking_id": lead.tracking_id},
        )
        if normalized_key is not None:
            database_session.add(
                ClinicLeadCreateOperation(
                    tenant_id=context.tenant.id,
                    requested_by=context.user.id,
                    idempotency_key=normalized_key,
                    request_hash=request_hash,
                    action_type=action_type,
                    lead_id=lead.id,
                    task_id=task.id if task is not None else None,
                    booking_id=booking.id if booking is not None else None,
                )
            )
            database_session.flush()
        database_session.commit()
    except IntegrityError as exception:
        database_session.rollback()
        if normalized_key is not None:
            existing_operation = get_clinic_create_operation(
                database_session,
                tenant_id=context.tenant.id,
                idempotency_key=normalized_key,
            )
            if existing_operation is not None:
                return _result_from_operation(
                    database_session,
                    context,
                    existing_operation,
                    request_hash=request_hash,
                )
        if validated.email is not None:
            duplicate = get_active_duplicate(
                database_session, context.tenant.id, validated.email
            )
            if duplicate is not None:
                raise LeadDuplicateError(duplicate) from exception
        raise
    except Exception:
        database_session.rollback()
        raise
    assert lead is not None
    database_session.refresh(lead)
    if task is not None:
        database_session.refresh(task)
    if booking is not None:
        database_session.refresh(booking)
    return ClinicLeadCreateResult(
        record=_build_record(database_session, lead),
        action_type=action_type,
        task=task,
        booking=booking,
        action_service=action_service,
        assignee_label=assignee_label,
        idempotent_replay=False,
    )


def get_clinic_lead(
    database_session: Session,
    context: WorkspaceContext,
    lead_id: uuid.UUID,
) -> ClinicLeadRecord:
    lead = get_lead(database_session, context.tenant.id, lead_id)
    if lead is None:
        raise LeadNotFoundError
    enforce_lead_scope(context, lead, write=False)
    _require_clinic_record(lead)
    return _build_record(database_session, lead)


def update_clinic_lead(
    database_session: Session,
    context: WorkspaceContext,
    lead_id: uuid.UUID,
    payload: ClinicLeadUpdateRequest,
) -> ClinicLeadRecord:
    lead = get_lead(database_session, context.tenant.id, lead_id, for_update=True)
    if lead is None:
        raise LeadNotFoundError
    enforce_lead_scope(context, lead, write=True)
    _require_clinic_record(lead)
    if lead.row_version != payload.row_version:
        raise LeadConflictError

    submitted = payload.model_dump(exclude_unset=True, mode="python")
    submitted.pop("row_version")
    assignment_reason = submitted.pop("assignment_reason", None)
    task_disposition = submitted.pop("pending_task_disposition", None)
    lead_changes = {field: submitted.pop(field) for field in LEAD_EDIT_FIELDS if field in submitted}
    if "assigned_owner_id" in submitted:
        lead_changes["assigned_user_id"] = submitted.pop("assigned_owner_id")
    clinic_changes = submitted

    _validate_lookup_values(database_session, changes=clinic_changes, current=lead)
    if "service_interest_id" in clinic_changes:
        _validate_service(
            database_session,
            context,
            service_id=clinic_changes["service_interest_id"],
            current=lead,
        )

    combined_clinic = {field: getattr(lead, field) for field in CLINIC_FIELDS}
    combined_clinic.update(clinic_changes)
    source = get_lookup_option(
        database_session,
        group="lead_source",
        option_id=combined_clinic["lead_source_id"],
        active_only=False,
    )
    if source is None:
        raise ClinicIntakeValidationError("lead_source_id", "Stored selection is unavailable")
    _apply_referral_rule(combined_clinic, source_code=source.code)
    for field in REFERRAL_FIELDS:
        if combined_clinic[field] != getattr(lead, field):
            clinic_changes[field] = combined_clinic[field]

    resulting_email = lead_changes.get("email", lead.email)
    resulting_contact_method = clinic_changes.get("contact_method", lead.contact_method)
    if isinstance(resulting_contact_method, ClinicContactMethod):
        resulting_contact_method = resulting_contact_method.value
    _validate_contact_email(str(resulting_contact_method), resulting_email)

    actual_lead_changes = {
        field: value for field, value in lead_changes.items() if value != getattr(lead, field)
    }
    actual_clinic_changes = {
        field: (value.value if isinstance(value, ClinicContactMethod) else value)
        for field, value in clinic_changes.items()
        if value != getattr(lead, field)
    }
    if actual_clinic_changes:
        now = datetime.now(timezone.utc)
        actual_clinic_changes.update(
            {"clinic_intake_updated_by": context.user.id, "clinic_intake_updated_at": now}
        )

    lead_payload_values: dict[str, Any] = {"row_version": payload.row_version, **actual_lead_changes}
    if "assigned_user_id" in actual_lead_changes:
        lead_payload_values["assignment_reason"] = assignment_reason
        lead_payload_values["pending_task_disposition"] = task_disposition
    try:
        lead_payload = (
            LeadUpdateRequest.model_validate(lead_payload_values)
            if actual_lead_changes
            else LeadUpdateRequest.model_construct(
                _fields_set={"row_version"}, row_version=payload.row_version
            )
        )
    except ValidationError as exception:
        raise LeadFieldValidationError(validation_errors(exception)) from exception

    if actual_clinic_changes:
        changed_fields = sorted(
            field for field in actual_clinic_changes if not field.startswith("clinic_intake_")
        )
        add_lead_event(
            database_session,
            lead=lead,
            actor_user_id=context.user.id,
            event_type="lead.clinic_intake.updated",
            details={"changed_fields": changed_fields},
        )
        add_authorization_audit(
            database_session,
            tenant_id=context.tenant.id,
            actor_user_id=context.user.id,
            action="lead.clinic_intake.updated",
            target_membership_id=context.membership.id,
            details={"lead_id": str(lead.id), "changed_fields": changed_fields},
        )

    update_lead(
        database_session,
        context,
        lead_id,
        lead_payload,
        allow_missing_email=True,
        additional_changes=actual_clinic_changes,
    )
    updated_lead = get_lead(database_session, context.tenant.id, lead_id)
    if updated_lead is None:
        raise ClinicIntakeNotFoundError
    return _build_record(database_session, updated_lead)


def get_eligible_assignees(
    database_session: Session,
    context: WorkspaceContext,
) -> list[EligibleAssigneeRecord]:
    return list_eligible_assignees(database_session, tenant_id=context.tenant.id)
