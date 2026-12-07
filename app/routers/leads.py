import uuid
from datetime import datetime
from io import BytesIO
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, UploadFile, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.lead_catalogs import LeadStatus
from app.core.database import get_db
from app.core.permissions import PermissionKey
from app.core.scheduling_timezone import (
    ClinicTimezoneNotConfiguredError,
    SchedulingTimezoneOffsetMismatchError,
)
from app.core.rate_limit import RateLimitExceededError
from app.core.security import (
    WorkspaceContext,
    get_workspace_context,
    require_any_permission,
    require_permission,
)
from app.imports.lead_excel import LeadImportFileError, build_import_error_workbook
from app.models.lead import Lead, LeadImportBatch, LeadImportRow
from app.providers.groq import (
    GroqInvalidAudioError,
    GroqMalformedResponseError,
    GroqNotConfiguredError,
    GroqProvider,
    GroqProviderError,
    GroqRateLimitError,
    GroqTimeoutError,
    get_groq_provider,
)
from app.schemas.lead import (
    AllLeadConversionFilter,
    AllLeadFilterParams,
    AllLeadListData,
    AllLeadListItem,
    AllLeadListResponse,
    AllLeadOperationalPosition,
    AllLeadPatientReference,
    AllLeadServiceReference,
    AllLeadUserReference,
    LeadCreateRequest,
    LeadData,
    LeadDeleteResponse,
    LeadFilterParams,
    LeadImportBatchData,
    LeadImportBatchResponse,
    LeadImportErrorsData,
    LeadImportErrorsResponse,
    LeadImportRowData,
    LeadImportRowError,
    LeadListData,
    LeadListResponse,
    LeadResponse,
    LeadServiceOption,
    LeadServiceOptionsData,
    LeadServiceOptionsResponse,
    LeadUpdateRequest,
)
from app.schemas.lead_operational import OperationalPositionCode
from app.schemas.reporting import ReportingScope
from app.schemas.lead_voice import ClinicLeadVoiceExtractResponse, LeadVoiceExtractResponse
from app.schemas.lead_dropdown import (
    LeadDropdownOptionData,
    LeadDropdownOptionsData,
    LeadDropdownOptionsResponse,
    ServiceInterestOptionData,
)
from app.schemas.clinic_intake import (
    ClinicActionServiceData,
    ClinicActionUserData,
    ClinicImmediateActionSummary,
    ClinicIntakeData,
    ClinicLeadCreateRequest,
    ClinicLeadData,
    ClinicLeadResponse,
    ClinicLeadUpdateRequest,
    ClinicLookupSelection,
    ClinicServiceSelection,
    EligibleAssigneeData,
    EligibleAssigneeListResponse,
)
from app.schemas.lead_assignment import (
    LeadAssignmentHistoryData,
    LeadAssignmentHistoryListData,
    LeadAssignmentHistoryListResponse,
)
from app.schemas.lead_activity import (
    LeadActivityAmendRequest,
    LeadActivityData,
    LeadActivityCreateRequest,
    LeadActivityListData,
    LeadActivityListResponse,
    LeadActivityResponse,
)
from app.services.lead_activity_service import (
    LeadActivityNotFoundError,
    LeadActivityReferenceError,
    LeadActivityValidationError,
    amend_manual_lead_activity,
    create_manual_lead_activity,
    get_lead_activity_timeline,
)
from app.services.lead_import_service import (
    LeadImportExpiredError,
    LeadImportNotFoundError,
    LeadImportStateError,
    build_clinic_import_template,
    commit_import,
    get_batch,
    get_batch_error_download_rows,
    get_batch_errors,
    get_batch_rows,
    preview_import,
)
from app.services.lead_voice_service import (
    EmptyLeadAudioError,
    LeadAudioTooLargeError,
    LeadAudioTooLongError,
    SilentLeadAudioError,
    UnsupportedLeadAudioError,
    extract_lead_voice_draft,
)
from app.services.clinic_lead_voice_service import (
    ClinicVoiceContextError,
    extract_clinic_lead_voice_draft,
)
from app.services.lead_dropdown_service import get_lead_dropdown_options
from app.services.clinic_intake_service import (
    ClinicCreateIdempotencyConflictError,
    ClinicIntakeNotFoundError,
    ClinicIntakeValidationError,
    ClinicLeadCreateResult,
    ClinicLeadRecord,
    create_clinic_lead,
    get_clinic_lead,
    get_eligible_assignees,
    update_clinic_lead,
)
from app.services.lead_task_service import LeadTaskAssignmentError, LeadTaskPermissionError
from app.services.lead_engagement_service import (
    LeadEngagementAssignmentError,
    LeadEngagementPermissionError,
    LeadEngagementReferenceError,
)
from app.services.lead_service import (
    LeadAssignmentError,
    LeadAssignmentDispositionError,
    LeadConflictError,
    LeadDuplicateError,
    LeadExplicitConversionRequiredError,
    LeadFieldValidationError,
    LeadNotFoundError,
    LeadPermissionError,
    LeadScopeError,
    LeadTransitionError,
    archive_lead,
    create_lead,
    get_lead_for_context,
    get_lead_assignment_history,
    get_leads,
    get_service_filter_options,
    update_lead,
)
from app.services.customer_service import lead_lifecycle_capabilities
from app.services.lead_operational_service import attach_lead_operational_summaries
from app.services.all_lead_service import (
    AllLeadScopePermissionError,
    get_all_leads,
)

router = APIRouter()
lead_form_options_access = require_any_permission(
    PermissionKey.LEADS_CREATE,
    PermissionKey.LEADS_UPDATE,
)


def _lead_data(lead: Lead, context: WorkspaceContext) -> LeadData:
    return LeadData.model_validate(lead).model_copy(
        update=lead_lifecycle_capabilities(context, lead)
    )


def _all_lead_data(record) -> AllLeadListItem:
    lead = record.lead
    operational = lead.operational_summary
    if operational is None:
        raise RuntimeError("Lead operational summary was not loaded")
    can_view_patient = bool(
        record.patient_id is not None
        and operational.capabilities.can_view_patient
    )
    return AllLeadListItem(
        id=lead.id,
        tracking_id=lead.tracking_id,
        name=" ".join(part for part in (lead.first_name, lead.last_name) if part),
        first_name=lead.first_name,
        last_name=lead.last_name,
        phone=lead.phone,
        whatsapp_number=lead.whatsapp_number,
        email=lead.email,
        service_interest=(
            AllLeadServiceReference(
                id=lead.service_interest_id,
                label=record.service_label,
            )
            if lead.service_interest_id is not None
            else None
        ),
        lifecycle_status=lead.status,
        operational_summary=AllLeadOperationalPosition(
            position_code=operational.position_code,
            position_label=operational.position_label,
        ),
        assigned_user=(
            AllLeadUserReference(
                id=lead.assigned_user_id,
                label=record.assigned_user_label,
            )
            if lead.assigned_user_id is not None
            else None
        ),
        is_converted=record.conversion_id is not None,
        patient_reference=(
            AllLeadPatientReference(id=record.patient_id)
            if can_view_patient
            else None
        ),
        can_view_lead=True,
        can_view_patient=can_view_patient,
    )


def _clinic_lead_data(record: ClinicLeadRecord) -> ClinicLeadData:
    def lookup(field: str) -> ClinicLookupSelection | None:
        option = record.lookups[field]
        if option is None:
            return None
        return ClinicLookupSelection(
            id=option.id,
            code=option.code,
            label=option.label,
            is_active=option.is_active,
        )

    intake = record.lead
    return ClinicLeadData(
        id=record.lead.id,
        tracking_id=record.lead.tracking_id,
        first_name=record.lead.first_name,
        last_name=record.lead.last_name,
        email=record.lead.email,
        phone=record.lead.phone,
        whatsapp_number=record.lead.whatsapp_number,
        assigned_owner_id=record.lead.assigned_user_id,
        row_version=record.lead.row_version,
        intake=ClinicIntakeData(
            preferred_name=intake.preferred_name,
            date_of_birth=intake.date_of_birth,
            contact_method=intake.contact_method,
            best_contact_time=lookup("best_contact_time_id"),
            preferred_language=lookup("preferred_language_id"),
            okay_voicemail=intake.okay_voicemail,
            okay_sms=intake.okay_sms,
            lead_source=lookup("lead_source_id"),
            received_at=intake.received_at,
            service_interest=ClinicServiceSelection(
                id=record.service.oid,
                label=record.service.service_name,
                is_active=(
                    record.service.status == "active"
                    and record.service.deleted_at is None
                ),
            ),
            primary_concern=lookup("primary_concern_id"),
            inquiry_summary=intake.inquiry_summary,
            initial_lead_status=lookup("initial_lead_status_id"),
            referrer_name=intake.referrer_name,
            referrer_role=lookup("referrer_role_id"),
            referrer_organization=intake.referrer_organization,
            referrer_phone=intake.referrer_phone,
            patient_referral_consent=intake.patient_referral_consent,
            diagnosis_status=lookup("diagnosis_status_id"),
            current_provider_status=lookup("current_provider_status_id"),
            medication_trial_status=lookup("medication_trial_status_id"),
            psychotherapy_status=lookup("psychotherapy_status_id"),
            previous_tms=lookup("previous_tms_id"),
            insurance_status=lookup("insurance_status_id"),
            implant_flag=lookup("implant_flag_id"),
            neurological_flag=lookup("neurological_flag_id"),
            clinical_handoff_note=intake.clinical_handoff_note,
            safety_flag=lookup("safety_flag_id"),
            next_action=lookup("next_action_id"),
            follow_up_due=intake.follow_up_due,
            internal_note=intake.internal_note,
            entered_by_user_id=intake.clinic_intake_created_by,
            created_at=intake.clinic_intake_created_at,
            updated_by_user_id=intake.clinic_intake_updated_by,
            updated_at=intake.clinic_intake_updated_at,
        ),
    )


def _clinic_action_summary(result: ClinicLeadCreateResult) -> ClinicImmediateActionSummary:
    if result.task is not None:
        return ClinicImmediateActionSummary(
            type="follow_up",
            task_id=result.task.id,
            status=result.task.status,
            due_at=result.task.due_at,
            timezone=result.task.timezone,
            contact_method=result.task.contact_method,
            assignee=ClinicActionUserData(
                id=result.task.assigned_user_id,
                label=result.assignee_label or "Unavailable workspace user",
            ),
        )
    if result.booking is not None:
        return ClinicImmediateActionSummary(
            type="appointment",
            booking_id=result.booking.id,
            status=result.booking.status,
            scheduled_at=result.booking.scheduled_at,
            timezone=result.booking.timezone,
            assignee=ClinicActionUserData(
                id=result.booking.responsible_user_id,
                label=result.assignee_label or "Unavailable workspace user",
            ),
            service=(
                ClinicActionServiceData(
                    id=result.action_service.oid,
                    label=result.action_service.service_name,
                )
                if result.action_service is not None
                else None
            ),
        )
    return ClinicImmediateActionSummary(type="none")


def _batch_data(batch: LeadImportBatch) -> LeadImportBatchData:
    return LeadImportBatchData(
        id=batch.id,
        status=batch.status,
        file_name=batch.file_name,
        mapping=batch.mapping,
        summary=batch.summary,
        expires_at=batch.expires_at,
        created_at=batch.created_at,
        committed_at=batch.committed_at,
    )


def _row_data(row: LeadImportRow) -> LeadImportRowData:
    values = dict(row.normalized_data)
    warnings = values.pop("_warnings", [])
    return LeadImportRowData(
        row_number=row.row_number,
        status=row.status,
        errors=[LeadImportRowError.model_validate(error) for error in row.errors],
        warnings=[LeadImportRowError.model_validate(item) for item in warnings],
        values=values,
        lead_id=row.lead_id,
    )


def _raise_lead_error(exception: Exception) -> None:
    if isinstance(exception, LeadNotFoundError):
        raise HTTPException(status_code=404, detail="Lead not found") from exception
    if isinstance(exception, LeadDuplicateError):
        raise HTTPException(
            status_code=409,
            detail={
                "message": "An active lead with this email already exists",
                "existing_lead": {
                    "id": str(exception.existing.id),
                    "tracking_id": exception.existing.tracking_id,
                },
            },
        ) from exception
    if isinstance(exception, LeadConflictError):
        raise HTTPException(status_code=409, detail="Lead was modified by another request") from exception
    if isinstance(exception, LeadAssignmentError):
        raise HTTPException(status_code=400, detail="Assignee must be an active member of this workspace") from exception
    if isinstance(exception, LeadAssignmentDispositionError):
        raise HTTPException(status_code=400, detail=str(exception)) from exception
    if isinstance(exception, LeadTransitionError):
        raise HTTPException(status_code=400, detail="Invalid lead state or field combination") from exception
    if isinstance(exception, LeadFieldValidationError):
        raise HTTPException(
            status_code=422,
            detail={
                "message": "Invalid lead data",
                "errors": exception.errors,
            },
        ) from exception
    if isinstance(exception, LeadExplicitConversionRequiredError):
        raise HTTPException(
            status_code=400,
            detail="Use the explicit lead conversion endpoint",
        ) from exception
    if isinstance(exception, (LeadScopeError, LeadPermissionError)):
        raise HTTPException(status_code=403, detail="Lead operation is not authorized") from exception
    raise exception


def _raise_clinic_error(exception: Exception) -> None:
    if isinstance(exception, ClinicTimezoneNotConfiguredError):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "clinic_timezone_not_configured",
                "message": "Configure the workspace clinic timezone before scheduling",
            },
        ) from exception
    if isinstance(exception, SchedulingTimezoneOffsetMismatchError):
        raise HTTPException(
            status_code=422,
            detail={
                "code": "scheduling_timezone_offset_mismatch",
                "message": str(exception),
            },
        ) from exception
    if isinstance(exception, ClinicIntakeNotFoundError):
        raise HTTPException(status_code=404, detail="Clinic intake not found") from exception
    if isinstance(exception, ClinicIntakeValidationError):
        raise HTTPException(
            status_code=422,
            detail={
                "message": "Invalid clinic intake data",
                "errors": [{"field": exception.field, "message": exception.message}],
            },
        ) from exception
    if isinstance(exception, ClinicCreateIdempotencyConflictError):
        raise HTTPException(
            status_code=409,
            detail="Idempotency-Key was already used with a different request",
        ) from exception
    if isinstance(exception, (LeadTaskAssignmentError, LeadEngagementAssignmentError)):
        raise HTTPException(
            status_code=400,
            detail="Immediate action assignee must be an active member of this workspace",
        ) from exception
    if isinstance(exception, LeadEngagementReferenceError):
        raise HTTPException(status_code=422, detail=str(exception)) from exception
    if isinstance(exception, (LeadTaskPermissionError, LeadEngagementPermissionError)):
        raise HTTPException(
            status_code=403,
            detail="Immediate action is not authorized",
        ) from exception
    _raise_lead_error(exception)


def _raise_activity_error(exception: Exception) -> None:
    if isinstance(exception, LeadActivityNotFoundError):
        raise HTTPException(status_code=404, detail="Lead activity not found") from exception
    if isinstance(exception, LeadActivityReferenceError):
        raise HTTPException(status_code=400, detail=str(exception)) from exception
    if isinstance(exception, LeadActivityValidationError):
        raise HTTPException(status_code=422, detail="Invalid amended activity data") from exception
    _raise_lead_error(exception)


def _require_clinic_import_permissions(context: WorkspaceContext) -> None:
    required = {
        PermissionKey.LEADS_IMPORT.value,
        PermissionKey.LEADS_CREATE.value,
        PermissionKey.LEADS_ASSIGN.value,
    }
    if not required.issubset(context.permissions):
        raise HTTPException(
            status_code=403,
            detail="Clinic import requires leads.import, leads.create, and leads.assign",
        )


@router.get("/import-template")
def download_import_template(
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.LEADS_IMPORT)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
) -> StreamingResponse:
    _require_clinic_import_permissions(context)
    return StreamingResponse(
        BytesIO(build_clinic_import_template(database_session, context)),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": 'attachment; filename="lead-import-template.xlsx"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/imports/preview", response_model=LeadImportBatchResponse, status_code=201)
async def preview_lead_import(
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.LEADS_IMPORT)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
    file: Annotated[UploadFile, File(description="A macro-free .xlsx workbook")],
    mapping: Annotated[str | None, Form()] = None,
) -> LeadImportBatchResponse:
    _require_clinic_import_permissions(context)
    file_bytes = await file.read(settings.lead_import_max_file_bytes + 1)
    try:
        batch = preview_import(
            database_session,
            context,
            file_name=file.filename or "upload.xlsx",
            file_bytes=file_bytes,
            mapping_json=mapping,
        )
    except LeadImportFileError as exception:
        raise HTTPException(status_code=400, detail=str(exception)) from exception
    return LeadImportBatchResponse(success=True, message="Import preview created", data=_batch_data(batch))


@router.post("/imports/{batch_id}/commit", response_model=LeadImportBatchResponse)
def commit_lead_import(
    batch_id: uuid.UUID,
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.LEADS_IMPORT)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
) -> LeadImportBatchResponse:
    _require_clinic_import_permissions(context)
    try:
        batch = commit_import(database_session, context, batch_id)
    except LeadImportNotFoundError as exception:
        raise HTTPException(status_code=404, detail="Import batch not found") from exception
    except LeadImportExpiredError as exception:
        raise HTTPException(status_code=409, detail="Import preview has expired") from exception
    except LeadImportStateError as exception:
        raise HTTPException(status_code=409, detail="Import batch cannot be committed in its current state") from exception
    return LeadImportBatchResponse(success=True, message="Import committed", data=_batch_data(batch))


@router.get("/imports/{batch_id}", response_model=LeadImportBatchResponse)
def read_lead_import(
    batch_id: uuid.UUID,
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.LEADS_IMPORT)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
) -> LeadImportBatchResponse:
    try:
        batch = get_batch(database_session, context, batch_id)
    except LeadImportNotFoundError as exception:
        raise HTTPException(status_code=404, detail="Import batch not found") from exception
    return LeadImportBatchResponse(success=True, data=_batch_data(batch))


@router.get("/imports/{batch_id}/errors", response_model=LeadImportErrorsResponse)
def read_lead_import_errors(
    batch_id: uuid.UUID,
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.LEADS_IMPORT)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 50,
) -> LeadImportErrorsResponse:
    try:
        result = get_batch_errors(database_session, context, batch_id, page=page, size=size)
    except LeadImportNotFoundError as exception:
        raise HTTPException(status_code=404, detail="Import batch not found") from exception
    return LeadImportErrorsResponse(
        success=True,
        data=LeadImportErrorsData(
            items=[_row_data(row) for row in result.items],
            page=page,
            size=size,
            total=result.total,
        ),
    )


@router.get("/imports/{batch_id}/rows", response_model=LeadImportErrorsResponse)
def read_lead_import_rows(
    batch_id: uuid.UUID,
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.LEADS_IMPORT)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 50,
) -> LeadImportErrorsResponse:
    try:
        result = get_batch_rows(
            database_session, context, batch_id, page=page, size=size
        )
    except LeadImportNotFoundError as exception:
        raise HTTPException(status_code=404, detail="Import batch not found") from exception
    return LeadImportErrorsResponse(
        success=True,
        data=LeadImportErrorsData(
            items=[_row_data(row) for row in result.items],
            page=page,
            size=size,
            total=result.total,
        ),
    )


@router.get("/imports/{batch_id}/errors.xlsx")
def download_lead_import_errors(
    batch_id: uuid.UUID,
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.LEADS_IMPORT)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
) -> StreamingResponse:
    try:
        rows = get_batch_error_download_rows(
            database_session, context, batch_id
        )
    except LeadImportNotFoundError as exception:
        raise HTTPException(status_code=404, detail="Import batch not found") from exception
    return StreamingResponse(
        BytesIO(build_import_error_workbook(rows)),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="lead-import-{batch_id}-errors.xlsx"',
            "Cache-Control": "no-store",
        },
    )


@router.post("", response_model=LeadResponse, status_code=status.HTTP_201_CREATED)
def create_lead_route(
    payload: LeadCreateRequest,
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.LEADS_CREATE)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
) -> LeadResponse:
    try:
        lead = create_lead(database_session, context, payload)
    except Exception as exception:
        _raise_lead_error(exception)
        raise
    return LeadResponse(
        success=True,
        message="Lead created",
        data=_lead_data(lead, context),
    )


@router.post(
    "/clinic",
    response_model=ClinicLeadResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_clinic_lead_route(
    payload: ClinicLeadCreateRequest,
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.LEADS_CREATE)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> ClinicLeadResponse:
    try:
        result = create_clinic_lead(
            database_session,
            context,
            payload,
            idempotency_key=idempotency_key,
        )
    except Exception as exception:
        _raise_clinic_error(exception)
        raise
    return ClinicLeadResponse(
        message=(
            "Clinic lead creation replayed"
            if result.idempotent_replay
            else "Clinic lead created"
        ),
        data=_clinic_lead_data(result.record),
        immediate_action=_clinic_action_summary(result),
        idempotent_replay=result.idempotent_replay,
    )


@router.get(
    "/{lead_id}/activities",
    response_model=LeadActivityListResponse,
)
def list_lead_activities_route(
    lead_id: uuid.UUID,
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.LEADS_VIEW)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> LeadActivityListResponse:
    try:
        result = get_lead_activity_timeline(
            database_session,
            context,
            lead_id,
            page=page,
            size=size,
        )
    except Exception as exception:
        _raise_activity_error(exception)
        raise
    return LeadActivityListResponse(
        success=True,
        data=LeadActivityListData(
            items=[LeadActivityData.model_validate(item) for item in result.items],
            page=page,
            size=size,
            total=result.total,
        ),
    )


@router.get(
    "/{lead_id}/assignment-history",
    response_model=LeadAssignmentHistoryListResponse,
)
def list_lead_assignment_history_route(
    lead_id: uuid.UUID,
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.LEADS_VIEW)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> LeadAssignmentHistoryListResponse:
    try:
        result = get_lead_assignment_history(
            database_session,
            context,
            lead_id,
            page=page,
            size=size,
        )
    except Exception as exception:
        _raise_lead_error(exception)
        raise
    return LeadAssignmentHistoryListResponse(
        success=True,
        data=LeadAssignmentHistoryListData(
            items=[
                LeadAssignmentHistoryData.model_validate(item) for item in result.items
            ],
            page=page,
            size=size,
            total=result.total,
        ),
    )


@router.post(
    "/{lead_id}/activities",
    response_model=LeadActivityResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_lead_activity_route(
    lead_id: uuid.UUID,
    payload: LeadActivityCreateRequest,
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.LEADS_UPDATE)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
) -> LeadActivityResponse:
    try:
        activity = create_manual_lead_activity(
            database_session,
            context,
            lead_id,
            payload,
        )
    except Exception as exception:
        _raise_activity_error(exception)
        raise
    return LeadActivityResponse(
        success=True,
        message="Lead activity recorded",
        data=LeadActivityData.model_validate(activity),
    )


@router.post(
    "/{lead_id}/activities/{activity_id}/amendments",
    response_model=LeadActivityResponse,
    status_code=status.HTTP_201_CREATED,
)
def amend_lead_activity_route(
    lead_id: uuid.UUID,
    activity_id: uuid.UUID,
    payload: LeadActivityAmendRequest,
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.LEADS_UPDATE)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
) -> LeadActivityResponse:
    try:
        amendment = amend_manual_lead_activity(
            database_session,
            context,
            lead_id,
            activity_id,
            payload,
        )
    except Exception as exception:
        _raise_activity_error(exception)
        raise
    return LeadActivityResponse(
        success=True,
        message="Lead activity amendment recorded",
        data=LeadActivityData.model_validate(amendment),
    )


@router.get("", response_model=LeadListResponse)
def list_leads_route(
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.LEADS_VIEW)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
    search: str | None = None,
    name: str | None = None,
    email: str | None = None,
    company: str | None = None,
    country: str | None = None,
    industry: str | None = None,
    service_requested: str | None = None,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    email_status: str | None = None,
    source: str | None = None,
    assigned_user_id: uuid.UUID | None = None,
    priority: str | None = None,
    email_state: str | None = None,
    email_stage: str | None = None,
    operational_position: str | None = None,
    has_overdue_follow_up: bool | None = None,
) -> LeadListResponse:
    try:
        filters = LeadFilterParams(
            search=search,
            name=name,
            email=email,
            company=company,
            country=country,
            industry=industry,
            service_requested=service_requested,
            status=status_filter,
            email_status=email_status,
            source=source,
            assigned_user_id=assigned_user_id,
            priority=priority,
            email_state=email_state,
            email_stage=email_stage,
            operational_position=operational_position,
            has_overdue_follow_up=has_overdue_follow_up,
        )
        result = get_leads(database_session, context, page=page, size=size, filters=filters)
    except ValueError as exception:
        raise HTTPException(status_code=422, detail="Invalid lead filter") from exception
    return LeadListResponse(
        success=True,
        data=LeadListData(
            items=[_lead_data(lead, context) for lead in result.items],
            page=page,
            size=size,
            total=result.total,
        ),
    )


@router.get("/all", response_model=AllLeadListResponse)
def list_all_leads_route(
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.LEADS_VIEW)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
    search: Annotated[str | None, Query(max_length=255)] = None,
    service_id: Annotated[int | None, Query(ge=1)] = None,
    status_filter: Annotated[LeadStatus | None, Query(alias="status")] = None,
    operational_position: OperationalPositionCode | None = None,
    assigned_user_id: uuid.UUID | None = None,
    conversion: AllLeadConversionFilter = AllLeadConversionFilter.ALL,
    scope: ReportingScope | None = None,
) -> AllLeadListResponse:
    filters = AllLeadFilterParams(
        search=search,
        service_id=service_id,
        status=status_filter,
        operational_position=operational_position,
        assigned_user_id=assigned_user_id,
        conversion=conversion,
    )
    try:
        result = get_all_leads(
            database_session,
            context,
            page=page,
            size=size,
            filters=filters,
            requested_scope=scope,
        )
    except AllLeadScopePermissionError as exception:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "all_leads_scope_not_authorized",
                "message": "The requested All Leads population is not authorized",
            },
        ) from exception
    applied_filters = filters.model_dump(mode="json", exclude_none=True)
    if applied_filters.get("conversion") == AllLeadConversionFilter.ALL.value:
        applied_filters.pop("conversion", None)
    if applied_filters.get("operational_position") == OperationalPositionCode.ALL.value:
        applied_filters.pop("operational_position", None)
    return AllLeadListResponse(
        data=AllLeadListData(
            items=[_all_lead_data(record) for record in result.items],
            page=page,
            size=size,
            total=result.total,
            scope=result.scope,
            scope_description=(
                "Authorized workspace team Leads"
                if result.scope == ReportingScope.TEAM
                else "Leads assigned to the authenticated user"
            ),
            applied_filters=applied_filters,
            calculated_at=result.calculated_at,
        )
    )


@router.get(
    "/dropdown-options",
    response_model=LeadDropdownOptionsResponse,
)
def list_lead_dropdown_options_route(
    context: Annotated[WorkspaceContext, Depends(lead_form_options_access)],
    database_session: Annotated[Session, Depends(get_db)],
) -> LeadDropdownOptionsResponse:
    try:
        result = get_lead_dropdown_options(database_session, context)
    except Exception as exception:
        _raise_clinic_error(exception)
        raise
    groups = {
        key: [
            LeadDropdownOptionData(id=item.id, code=item.code, label=item.label)
            for item in items
        ]
        for key, items in result.groups.items()
    }
    return LeadDropdownOptionsResponse(
        data=LeadDropdownOptionsData(
            **groups,
            service_interest=[
                ServiceInterestOptionData(id=item.oid, label=item.service_name)
                for item in result.service_interest
            ],
        )
    )


@router.get(
    "/eligible-assignees",
    response_model=EligibleAssigneeListResponse,
)
def list_eligible_lead_assignees_route(
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.LEADS_ASSIGN)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
) -> EligibleAssigneeListResponse:
    try:
        records = get_eligible_assignees(database_session, context)
    except Exception as exception:
        _raise_clinic_error(exception)
        raise
    return EligibleAssigneeListResponse(
        data=[EligibleAssigneeData(id=record.id, label=record.label) for record in records]
    )


@router.get(
    "/service-requested-options",
    response_model=LeadServiceOptionsResponse,
)
def list_lead_service_options_route(
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.LEADS_VIEW)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 50,
    search: Annotated[str | None, Query(max_length=200)] = None,
) -> LeadServiceOptionsResponse:
    result = get_service_filter_options(
        database_session,
        context,
        page=page,
        size=size,
        search=search,
    )
    return LeadServiceOptionsResponse(
        success=True,
        data=LeadServiceOptionsData(
            items=[
                LeadServiceOption(label=item.label, value=item.value)
                for item in result.items
            ],
            page=page,
            size=size,
            total=result.total,
        ),
    )


@router.post(
    "/voice-extract",
    response_model=LeadVoiceExtractResponse | ClinicLeadVoiceExtractResponse,
)
async def extract_lead_from_voice_route(
    audio: Annotated[UploadFile, File(description="Supported lead dictation audio")],
    context: Annotated[WorkspaceContext, Depends(get_workspace_context)],
    provider: Annotated[GroqProvider, Depends(get_groq_provider)],
    database_session: Annotated[Session, Depends(get_db)],
    mode: Annotated[Literal["general", "clinic"], Form()] = "general",
    reference_timestamp: Annotated[datetime | None, Form()] = None,
    timezone_name: Annotated[str | None, Form(alias="timezone")] = None,
) -> LeadVoiceExtractResponse | ClinicLeadVoiceExtractResponse:
    try:
        required_permission = (
            PermissionKey.LEADS_CREATE
            if mode == "clinic"
            else PermissionKey.LEADS_VIEW
        )
        if required_permission.value not in context.permissions:
            raise HTTPException(
                status_code=403,
                detail="Insufficient workspace permission",
            )
        if mode == "clinic":
            return await extract_clinic_lead_voice_draft(
                database_session,
                context,
                audio,
                provider,
                requester_key=f"{context.tenant.id}:{context.user.id}",
                reference_timestamp=reference_timestamp,
                timezone_name=timezone_name,
            )
        return await extract_lead_voice_draft(
            audio,
            provider,
            requester_key=f"{context.tenant.id}:{context.user.id}",
        )
    except ClinicVoiceContextError as exception:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "Invalid clinic voice context",
                "errors": [{"field": exception.field, "message": exception.message}],
            },
        ) from exception
    except UnsupportedLeadAudioError as exception:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Unsupported audio type",
        ) from exception
    except LeadAudioTooLargeError as exception:
        raise HTTPException(status_code=413, detail="Audio file is too large") from exception
    except LeadAudioTooLongError as exception:
        raise HTTPException(
            status_code=422,
            detail="Audio duration exceeds the configured limit",
        ) from exception
    except (EmptyLeadAudioError, SilentLeadAudioError, GroqInvalidAudioError) as exception:
        raise HTTPException(
            status_code=422,
            detail="Audio is empty, silent, or invalid",
        ) from exception
    except (RateLimitExceededError, GroqRateLimitError) as exception:
        raise HTTPException(
            status_code=429,
            detail="Voice extraction rate limit exceeded; try again later",
        ) from exception
    except GroqNotConfiguredError as exception:
        raise HTTPException(
            status_code=503,
            detail="Voice extraction is not configured",
        ) from exception
    except GroqTimeoutError as exception:
        raise HTTPException(
            status_code=504,
            detail="Voice extraction provider timed out",
        ) from exception
    except (GroqMalformedResponseError, GroqProviderError) as exception:
        raise HTTPException(
            status_code=502,
            detail="Voice extraction provider is unavailable",
        ) from exception


@router.get(
    "/{lead_id}/clinic-intake",
    response_model=ClinicLeadResponse,
)
def get_clinic_lead_route(
    lead_id: uuid.UUID,
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.LEADS_VIEW)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
) -> ClinicLeadResponse:
    try:
        record = get_clinic_lead(database_session, context, lead_id)
    except Exception as exception:
        _raise_clinic_error(exception)
        raise
    return ClinicLeadResponse(data=_clinic_lead_data(record))


@router.patch(
    "/{lead_id}/clinic-intake",
    response_model=ClinicLeadResponse,
)
def update_clinic_lead_route(
    lead_id: uuid.UUID,
    payload: ClinicLeadUpdateRequest,
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.LEADS_UPDATE)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
) -> ClinicLeadResponse:
    try:
        record = update_clinic_lead(database_session, context, lead_id, payload)
    except Exception as exception:
        _raise_clinic_error(exception)
        raise
    return ClinicLeadResponse(
        message="Clinic intake updated",
        data=_clinic_lead_data(record),
    )


@router.get("/{lead_id}", response_model=LeadResponse)
def get_lead_route(
    lead_id: uuid.UUID,
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.LEADS_VIEW)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
) -> LeadResponse:
    try:
        lead = get_lead_for_context(database_session, context, lead_id)
        attach_lead_operational_summaries(database_session, context, [lead])
    except Exception as exception:
        _raise_lead_error(exception)
        raise
    return LeadResponse(success=True, data=_lead_data(lead, context))


@router.patch("/{lead_id}", response_model=LeadResponse)
def update_lead_route(
    lead_id: uuid.UUID,
    payload: LeadUpdateRequest,
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.LEADS_UPDATE)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
) -> LeadResponse:
    try:
        lead = update_lead(database_session, context, lead_id, payload)
    except Exception as exception:
        _raise_lead_error(exception)
        raise
    return LeadResponse(
        success=True,
        message="Lead updated",
        data=_lead_data(lead, context),
    )


@router.delete("/{lead_id}", response_model=LeadDeleteResponse)
def delete_lead_route(
    lead_id: uuid.UUID,
    context: Annotated[
        WorkspaceContext,
        Depends(require_permission(PermissionKey.LEADS_DELETE)),
    ],
    database_session: Annotated[Session, Depends(get_db)],
    row_version: Annotated[int, Query(ge=1)],
) -> LeadDeleteResponse:
    try:
        archive_lead(database_session, context, lead_id, row_version)
    except Exception as exception:
        _raise_lead_error(exception)
        raise
    return LeadDeleteResponse(success=True, message="Lead archived")
