import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.core.config import settings
from app.core.lead_catalogs import LeadSource
from app.core.permissions import PermissionKey, RoleKey
from app.core.security import WorkspaceContext
from app.imports.lead_excel import (
    CLINIC_TEMPLATE_VERSION,
    LOOKUP_IMPORT_FIELDS,
    LeadImportFileError,
    build_import_template,
    parse_workbook,
)
from app.models.lead import Lead, LeadImportBatch, LeadImportRow
from app.models.lead_dropdown import LeadDropdownOption
from app.models.service import Service
from app.repositories.clinic_intake_repository import list_eligible_assignees
from app.repositories.lead_dropdown_repository import (
    list_active_lead_dropdowns,
    list_active_service_interests,
)
from app.repositories.lead_repository import (
    Page,
    add_lead_event,
    get_active_duplicate,
    get_existing_active_emails,
    get_import_batch,
    get_import_batch_by_hash,
    list_import_error_rows,
    list_import_rows,
    list_import_rows_page,
)
from app.repositories.workspace_repository import add_authorization_audit
from app.schemas.clinic_intake import ClinicLeadCreateRequest
from app.schemas.lead import validation_errors
from app.services.clinic_intake_service import (
    ClinicIntakeValidationError,
    add_validated_clinic_lead,
    validate_clinic_lead_create,
)
from app.services.lead_service import (
    LeadAssignmentError,
    LeadDuplicateError,
    LeadPermissionError,
)


class LeadImportNotFoundError(Exception):
    pass


class LeadImportExpiredError(Exception):
    pass


class LeadImportStateError(Exception):
    pass


def _get_owned_batch(
    database_session: Session,
    context: WorkspaceContext,
    batch_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> LeadImportBatch:
    batch = get_import_batch(
        database_session,
        tenant_id=context.tenant.id,
        batch_id=batch_id,
        for_update=for_update,
    )
    if batch is None:
        raise LeadImportNotFoundError
    if context.role != RoleKey.OWNER.value and batch.created_by != context.user.id:
        raise LeadImportNotFoundError
    return batch


def _match_key(value: object) -> str:
    return " ".join(str(value).strip().casefold().replace("_", " ").split())


def _resolve_lookup(
    candidate: object,
    options: list[LeadDropdownOption],
) -> tuple[int | None, str | None]:
    key = _match_key(candidate)
    matches = [
        option
        for option in options
        if key in {_match_key(option.code), _match_key(option.label)}
    ]
    if len(matches) == 1:
        return matches[0].id, None
    if len(matches) > 1:
        return None, "Value matches multiple active options; use the unique stable code"
    return None, "No active option matched this code or label"


def _resolve_service(candidate: object, services: list[Service]) -> tuple[int | None, str | None]:
    key = _match_key(candidate)
    matches = [
        service
        for service in services
        if key in {_match_key(service.service_name), _match_key(service.service_short_name)}
    ]
    if len(matches) == 1:
        return matches[0].oid, None
    if len(matches) > 1:
        return None, "Service name/short name is ambiguous in this workspace"
    return None, "No active service in this workspace matched"


def _contact_method(value: object) -> str | None:
    key = _match_key(value)
    aliases = {
        "phone call": "phone_call",
        "phone": "phone_call",
        "call": "phone_call",
        "text message": "text_message",
        "text": "text_message",
        "sms": "text_message",
        "email": "email",
        "e mail": "email",
    }
    return aliases.get(key)


def _json_safe(values: dict[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(values, default=str))


def _row_errors(exception: Exception) -> list[dict[str, str]]:
    if isinstance(exception, ValidationError):
        return validation_errors(exception)
    if isinstance(exception, ClinicIntakeValidationError):
        return [{"field": exception.field, "message": exception.message}]
    if isinstance(exception, LeadAssignmentError):
        return [{"field": "assigned_owner_id", "message": "Assigned owner is not eligible in this workspace"}]
    if isinstance(exception, LeadPermissionError):
        return [{"field": "assigned_owner_id", "message": "Lead assignment permission is required"}]
    if isinstance(exception, LeadDuplicateError):
        return [{"field": "email", "message": "Active email already exists in this workspace"}]
    return [{"field": "row", "message": "Row could not be validated safely"}]


def _resolve_row(
    database_session: Session,
    context: WorkspaceContext,
    raw: dict[str, Any],
    *,
    lookups: dict[str, list[LeadDropdownOption]],
    services: list[Service],
) -> tuple[dict[str, Any], list[dict[str, str]], list[dict[str, str]]]:
    values = dict(raw)
    # clinic-v1 exposed Preferred name. It is retained as a recognized legacy
    # header so old workbooks still parse, but it is no longer an active clinic
    # field and must not repopulate the retired value on new Leads.
    values.pop("preferred_name", None)
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    for import_field, group in LOOKUP_IMPORT_FIELDS.items():
        if import_field not in values:
            continue
        resolved, message = _resolve_lookup(values.pop(import_field), lookups[group])
        target_field = f"{import_field}_id"
        if message:
            errors.append({"field": import_field, "message": message})
        else:
            values[target_field] = resolved

    if "service_interest" in values:
        resolved, message = _resolve_service(values.pop("service_interest"), services)
        if message:
            errors.append({"field": "service_interest", "message": message})
        else:
            values["service_interest_id"] = resolved
    if "contact_method" in values:
        resolved_contact = _contact_method(values["contact_method"])
        if resolved_contact is None:
            errors.append(
                {
                    "field": "contact_method",
                    "message": "Use phone_call, text_message, email, or a documented display label",
                }
            )
        else:
            values["contact_method"] = resolved_contact
    if "assigned_owner_id" in values:
        try:
            values["assigned_owner_id"] = uuid.UUID(str(values["assigned_owner_id"]).strip())
        except ValueError:
            errors.append(
                {"field": "assigned_owner_id", "message": "Assigned owner ID must be a valid UUID"}
            )
    if errors:
        return _json_safe(values), errors, warnings

    try:
        payload = ClinicLeadCreateRequest.model_validate(values)
        validated = validate_clinic_lead_create(
            database_session,
            context,
            payload,
            check_duplicate=False,
        )
    except (ValidationError, ClinicIntakeValidationError, LeadAssignmentError, LeadPermissionError) as exception:
        return _json_safe(values), _row_errors(exception), warnings

    for field in (
        "referrer_name",
        "referrer_role_id",
        "referrer_organization",
        "referrer_phone",
        "patient_referral_consent",
    ):
        original = getattr(payload, field)
        normalized = validated.clinic_values.get(field)
        if original not in (None, False, "") and normalized in (None, False, ""):
            warnings.append(
                {
                    "field": field,
                    "message": "Value will be cleared because the selected lead source is not a referral source",
                }
            )
    normalized = payload.model_dump(
        mode="json",
        exclude={"immediate_action"},
        exclude_none=True,
    )
    if warnings:
        normalized["_warnings"] = warnings
    return normalized, [], warnings


def build_clinic_import_template(
    database_session: Session,
    context: WorkspaceContext,
) -> bytes:
    assignees = list_eligible_assignees(database_session, tenant_id=context.tenant.id)
    return build_import_template(
        dropdowns=list_active_lead_dropdowns(database_session),
        services=list_active_service_interests(database_session, context.tenant.id),
        assignees=((str(item.id), item.label) for item in assignees),
    )


def preview_import(
    database_session: Session,
    context: WorkspaceContext,
    *,
    file_name: str,
    file_bytes: bytes,
    mapping_json: str | None,
) -> LeadImportBatch:
    if not file_name.casefold().endswith(".xlsx"):
        raise LeadImportFileError("Only .xlsx files are supported")
    if len(file_bytes) > settings.lead_import_max_file_bytes:
        raise LeadImportFileError(f"File exceeds the {settings.lead_import_max_file_bytes} byte limit")
    parsed = parse_workbook(
        file_bytes,
        mapping_json=mapping_json,
        max_rows=settings.lead_import_max_rows,
    )
    snapshot_hash = hashlib.sha256(
        (
            parsed.file_sha256
            + json.dumps(parsed.mapping, sort_keys=True, separators=(",", ":"))
            + (parsed.template_version or "legacy-header-detected")
        ).encode("utf-8")
    ).hexdigest()
    existing_batch = get_import_batch_by_hash(
        database_session,
        tenant_id=context.tenant.id,
        created_by=context.user.id,
        snapshot_hash=snapshot_hash,
    )
    if existing_batch is not None:
        return existing_batch

    lookups = list_active_lead_dropdowns(database_session)
    services = list_active_service_interests(database_session, context.tenant.id)
    resolved_rows: list[tuple[Any, dict[str, Any], list[dict[str, str]], list[dict[str, str]]]] = []
    candidate_emails: set[str] = set()
    for parsed_row in parsed.rows:
        data = dict(parsed_row.data)
        errors = list(parsed_row.errors)
        warnings = list(parsed_row.warnings)
        if not errors:
            data, resolved_errors, resolved_warnings = _resolve_row(
                database_session,
                context,
                data,
                lookups=lookups,
                services=services,
            )
            errors.extend(resolved_errors)
            warnings.extend(resolved_warnings)
        email = data.get("email")
        if not errors and email:
            candidate_emails.add(str(email))
        resolved_rows.append((parsed_row, data, errors, warnings))

    existing_emails = get_existing_active_emails(
        database_session, context.tenant.id, candidate_emails
    )
    seen_emails: set[str] = set()
    summary = {
        "total": len(parsed.rows),
        "valid": 0,
        "warning": 0,
        "invalid": 0,
        "duplicate": 0,
        "inserted": 0,
        "skipped": 0,
        "failed": 0,
    }
    batch = LeadImportBatch(
        tenant_id=context.tenant.id,
        created_by=context.user.id,
        file_name=file_name[:255],
        file_sha256=parsed.file_sha256,
        snapshot_hash=snapshot_hash,
        mapping=parsed.mapping,
        summary=summary,
        status="previewed",
        expires_at=datetime.now(timezone.utc)
        + timedelta(hours=settings.lead_import_retention_hours),
    )
    database_session.add(batch)
    database_session.flush()

    for parsed_row, data, errors, warnings in resolved_rows:
        email = str(data.get("email") or "").casefold()
        if errors:
            row_status = "invalid"
        elif email and (email in existing_emails or email in seen_emails):
            row_status = "duplicate"
            errors.append(
                {
                    "field": "email",
                    "message": "Active email already exists in this workspace or import",
                }
            )
        else:
            row_status = "valid"
            if email:
                seen_emails.add(email)
        summary[row_status] += 1
        if warnings:
            summary["warning"] += 1
            data["_warnings"] = warnings
        row_hash = hashlib.sha256(
            json.dumps(data, sort_keys=True, default=str, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        database_session.add(
            LeadImportRow(
                batch_id=batch.id,
                tenant_id=context.tenant.id,
                row_number=parsed_row.row_number,
                row_hash=row_hash,
                normalized_data=data,
                status=row_status,
                errors=errors,
            )
        )
    batch.summary = dict(summary)
    flag_modified(batch, "summary")
    add_authorization_audit(
        database_session,
        tenant_id=context.tenant.id,
        actor_user_id=context.user.id,
        action="lead.import.previewed",
        target_membership_id=context.membership.id,
        details={"batch_id": str(batch.id), "summary": dict(summary), "template": CLINIC_TEMPLATE_VERSION},
    )
    try:
        database_session.commit()
    except IntegrityError:
        database_session.rollback()
        existing_batch = get_import_batch_by_hash(
            database_session,
            tenant_id=context.tenant.id,
            created_by=context.user.id,
            snapshot_hash=snapshot_hash,
        )
        if existing_batch is not None:
            return existing_batch
        raise
    database_session.refresh(batch)
    return batch


def _create_imported_lead(
    database_session: Session,
    context: WorkspaceContext,
    batch: LeadImportBatch,
    row: LeadImportRow,
) -> Lead:
    raw_data = dict(row.normalized_data)
    raw_data.pop("_warnings", None)
    # Imports are intentionally Lead-only. Legacy routing values remain data,
    # but they never become task/booking side effects.
    raw_data["immediate_action"] = {"type": "none"}
    payload = ClinicLeadCreateRequest.model_validate(raw_data)
    validated = validate_clinic_lead_create(
        database_session,
        context,
        payload,
        check_duplicate=True,
    )
    lead = add_validated_clinic_lead(
        database_session,
        context,
        payload,
        validated,
        source=LeadSource.IMPORT.value,
        import_batch_id=batch.id,
    )
    add_lead_event(
        database_session,
        lead=lead,
        actor_user_id=context.user.id,
        event_type="lead.created",
        details={
            "source": LeadSource.IMPORT.value,
            "clinic_intake": True,
            "batch_id": str(batch.id),
            "row_number": row.row_number,
        },
    )
    add_authorization_audit(
        database_session,
        tenant_id=context.tenant.id,
        actor_user_id=context.user.id,
        action="lead.clinic_intake.imported",
        target_membership_id=context.membership.id,
        details={"lead_id": str(lead.id), "batch_id": str(batch.id), "row_number": row.row_number},
    )
    return lead


def commit_import(
    database_session: Session,
    context: WorkspaceContext,
    batch_id: uuid.UUID,
) -> LeadImportBatch:
    batch = _get_owned_batch(database_session, context, batch_id, for_update=True)
    if batch.status in {"completed", "completed_with_errors"}:
        return batch
    now = datetime.now(timezone.utc)
    expires_at = batch.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= now:
        raise LeadImportExpiredError
    if batch.status != "previewed":
        raise LeadImportStateError

    batch.status = "committing"
    database_session.flush()
    rows = list_import_rows(database_session, batch.id, statuses={"valid"})
    for row in rows:
        email = str(row.normalized_data.get("email") or "").casefold()
        if email and get_active_duplicate(database_session, context.tenant.id, email) is not None:
            row.status = "duplicate"
            row.errors = [{"field": "email", "message": "Active email already exists in this workspace"}]
            continue
        try:
            with database_session.begin_nested():
                lead = _create_imported_lead(database_session, context, batch, row)
                row.lead_id = lead.id
                row.status = "inserted"
        except LeadDuplicateError:
            row.status = "duplicate"
            row.errors = [{"field": "email", "message": "Active email already exists in this workspace"}]
        except (ValidationError, ClinicIntakeValidationError, LeadAssignmentError, LeadPermissionError) as exception:
            row.status = "failed"
            row.errors = _row_errors(exception)
        except IntegrityError:
            row.status = "failed"
            row.errors = [{"field": "row", "message": "Row conflicted with a current database constraint"}]

    all_rows = list_import_rows(database_session, batch.id)
    warning_count = sum(bool(row.normalized_data.get("_warnings")) for row in all_rows)
    summary = {
        "total": len(all_rows),
        "valid": sum(row.status == "valid" for row in all_rows),
        "warning": warning_count,
        "invalid": sum(row.status == "invalid" for row in all_rows),
        "duplicate": sum(row.status == "duplicate" for row in all_rows),
        "inserted": sum(row.status == "inserted" for row in all_rows),
        "skipped": sum(row.status in {"invalid", "duplicate"} for row in all_rows),
        "failed": sum(row.status == "failed" for row in all_rows),
    }
    batch.summary = summary
    flag_modified(batch, "summary")
    batch.status = (
        "completed_with_errors"
        if summary["failed"] or summary["invalid"] or summary["duplicate"]
        else "completed"
    )
    batch.committed_at = now
    add_authorization_audit(
        database_session,
        tenant_id=context.tenant.id,
        actor_user_id=context.user.id,
        action="lead.import.committed",
        target_membership_id=context.membership.id,
        details={"batch_id": str(batch.id), "summary": summary},
    )
    database_session.commit()
    database_session.refresh(batch)
    return batch


def get_batch(
    database_session: Session,
    context: WorkspaceContext,
    batch_id: uuid.UUID,
) -> LeadImportBatch:
    return _get_owned_batch(database_session, context, batch_id)


def get_batch_errors(
    database_session: Session,
    context: WorkspaceContext,
    batch_id: uuid.UUID,
    *,
    page: int,
    size: int,
) -> Page:
    batch = _get_owned_batch(database_session, context, batch_id)
    return list_import_error_rows(database_session, batch.id, page=page, size=size)


def get_batch_rows(
    database_session: Session,
    context: WorkspaceContext,
    batch_id: uuid.UUID,
    *,
    page: int,
    size: int,
) -> Page:
    batch = _get_owned_batch(database_session, context, batch_id)
    return list_import_rows_page(database_session, batch.id, page=page, size=size)


def get_batch_error_download_rows(
    database_session: Session,
    context: WorkspaceContext,
    batch_id: uuid.UUID,
) -> list[LeadImportRow]:
    batch = _get_owned_batch(database_session, context, batch_id)
    return [row for row in list_import_rows(database_session, batch.id) if row.errors]
