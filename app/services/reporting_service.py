import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from io import BytesIO
from typing import Any
from zoneinfo import ZoneInfo

from openpyxl import Workbook
from openpyxl.styles import Font
from sqlalchemy.orm import Session

from app.core.permissions import PermissionKey
from app.core.scheduling_timezone import resolve_scheduling_timezone
from app.core.security import WorkspaceContext
from app.repositories.reporting_repository import (
    booking_report,
    dashboard_all_time_headlines,
    conversion_report,
    dashboard_lists,
    dashboard_period_counts,
    dashboard_snapshot,
    follow_up_report,
    lead_acquisition_report,
    leads_received_trend,
    reporting_selectors,
    source_performance_report,
)
from app.schemas.reporting import (
    AppliedDateRange,
    DashboardChartData,
    DashboardData,
    DashboardHeadlineData,
    DashboardListData,
    MetricData,
    ReportData,
    ReportSelectorData,
    ReportSelectorsData,
    ReportSourceSelectorData,
    ReportType,
    ReportingContextData,
    ReportingScope,
)


MAX_RANGE_DAYS = 366
EXPORT_ROW_LIMIT = 10_000


class ReportingValidationError(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class ReportingPermissionError(Exception):
    pass


class ReportingExportLimitError(Exception):
    pass


@dataclass(frozen=True)
class ReportingWindow:
    date_from: date
    date_to: date
    start_utc: datetime
    end_utc: datetime
    timezone_name: str
    calculated_at: datetime


def resolve_scope(context: WorkspaceContext, requested: ReportingScope | None) -> ReportingScope:
    can_team = PermissionKey.LEADS_ASSIGN.value in context.permissions
    scope = requested or (ReportingScope.TEAM if can_team else ReportingScope.OWN)
    if scope == ReportingScope.TEAM and not can_team:
        raise ReportingPermissionError
    return scope


def get_report_selectors(
    database_session: Session,
    context: WorkspaceContext,
) -> ReportSelectorsData:
    if PermissionKey.LEADS_VIEW.value not in context.permissions:
        raise ReportingPermissionError
    can_view_team = PermissionKey.LEADS_ASSIGN.value in context.permissions
    values = reporting_selectors(
        database_session,
        tenant_id=context.tenant.id,
        include_owners=can_view_team,
    )
    return ReportSelectorsData(
        sources=[ReportSourceSelectorData(**item) for item in values["sources"]],
        services=[ReportSelectorData(**item) for item in values["services"]],
        owners=[ReportSelectorData(**item) for item in values["owners"]],
        scopes=(
            [ReportingScope.OWN, ReportingScope.TEAM]
            if can_view_team
            else [ReportingScope.OWN]
        ),
    )


def resolve_window(
    context: WorkspaceContext,
    *,
    date_from: date | None,
    date_to: date | None,
    calculated_at: datetime | None = None,
) -> ReportingWindow:
    now = calculated_at or datetime.now(timezone.utc)
    timezone_name = resolve_scheduling_timezone(context.tenant.clinic_timezone)
    zone = ZoneInfo(timezone_name)
    local_today = now.astimezone(zone).date()
    start_date = date_from or (local_today - timedelta(days=29))
    end_date = date_to or local_today
    if start_date > end_date:
        raise ReportingValidationError("invalid_date_range", "date_from must not be after date_to")
    if (end_date - start_date).days + 1 > MAX_RANGE_DAYS:
        raise ReportingValidationError(
            "date_range_too_large", f"Date range cannot exceed {MAX_RANGE_DAYS} days"
        )
    start_utc = datetime.combine(start_date, time.min, zone).astimezone(timezone.utc)
    end_utc = datetime.combine(
        date.fromordinal(end_date.toordinal() + 1), time.min, zone
    ).astimezone(timezone.utc)
    return ReportingWindow(
        date_from=start_date,
        date_to=end_date,
        start_utc=start_utc,
        end_utc=end_utc,
        timezone_name=timezone_name,
        calculated_at=now,
    )


def _context(window: ReportingWindow, scope: ReportingScope) -> ReportingContextData:
    return ReportingContextData(
        scope=scope,
        scope_description=(
            "Authorized workspace team records"
            if scope == ReportingScope.TEAM
            else "Records assigned or responsible to the authenticated user under domain scope"
        ),
        timezone=window.timezone_name,
        calculated_at=window.calculated_at,
        date_range=AppliedDateRange(
            date_from=window.date_from,
            date_to=window.date_to,
            start_utc=window.start_utc,
            end_utc=window.end_utc,
        ),
    )


def get_dashboard(
    database_session: Session,
    context: WorkspaceContext,
    *,
    date_from: date | None,
    date_to: date | None,
    requested_scope: ReportingScope | None,
) -> DashboardData:
    if PermissionKey.LEADS_VIEW.value not in context.permissions:
        raise ReportingPermissionError
    scope = resolve_scope(context, requested_scope)
    window = resolve_window(context, date_from=date_from, date_to=date_to)
    team_scope = scope == ReportingScope.TEAM
    can_view_patients = PermissionKey.CUSTOMERS_VIEW.value in context.permissions
    headline_values = dashboard_all_time_headlines(
        database_session,
        tenant_id=context.tenant.id,
        user_id=context.user.id,
        team_scope=team_scope,
        include_patient_metrics=can_view_patients,
    )
    zone = ZoneInfo(window.timezone_name)
    local_today = window.calculated_at.astimezone(zone).date()
    today_start = datetime.combine(local_today, time.min, zone).astimezone(timezone.utc)
    tomorrow_start = datetime.combine(
        date.fromordinal(local_today.toordinal() + 1), time.min, zone
    ).astimezone(timezone.utc)
    snapshot = dashboard_snapshot(
        database_session,
        tenant_id=context.tenant.id,
        user_id=context.user.id,
        team_scope=team_scope,
        now_utc=window.calculated_at,
        today_start=today_start,
        tomorrow_start=tomorrow_start,
    )
    period = dashboard_period_counts(
        database_session,
        tenant_id=context.tenant.id,
        user_id=context.user.id,
        team_scope=team_scope,
        start_utc=window.start_utc,
        end_utc=window.end_utc,
    )
    compact_lists = dashboard_lists(
        database_session,
        tenant_id=context.tenant.id,
        user_id=context.user.id,
        team_scope=team_scope,
        now_utc=window.calculated_at,
        today_start=today_start,
        tomorrow_start=tomorrow_start,
    )
    days = (window.date_to - window.date_from).days + 1
    granularity = "day" if days <= 62 else "month"
    trend = leads_received_trend(
        database_session,
        tenant_id=context.tenant.id,
        user_id=context.user.id,
        team_scope=team_scope,
        start_utc=window.start_utc,
        end_utc=window.end_utc,
        timezone_name=window.timezone_name,
        granularity=granularity,
    )
    positions = [
        {"position_code": code, "count": count}
        for code, count in sorted(snapshot["positions"].items())
    ]
    current = [
        MetricData(code="contact_pending", label="Contact pending", value=snapshot["positions"].get("new_contact_pending", 0), unit="leads", definition="Current authorized active Leads whose operational position is new_contact_pending", drill_down={"route":"/api/leads","filters":{"operational_position":"new_contact_pending"}}),
        MetricData(code="today_pending_follow_ups", label="Today's pending Follow-ups", value=snapshot["today_follow_ups"], unit="tasks", definition="Open Follow-up tasks due during the current clinic-local day", drill_down={"route":"/api/follow-ups","filters":{"view":"today"}}),
        MetricData(code="overdue_follow_ups", label="Overdue Follow-ups", value=snapshot["overdue_follow_ups"], unit="tasks", definition="Open Follow-up tasks with due_at before calculated_at", drill_down={"route":"/api/follow-ups","filters":{"view":"overdue"}}),
        MetricData(code="today_active_bookings", label="Today's active bookings", value=snapshot["today_bookings"], unit="bookings", definition="Scheduled or confirmed bookings scheduled during the current clinic-local day", drill_down={"route":"/api/bookings","filters":{"view":"today"}}),
        MetricData(code="attendance_unresolved", label="Attendance unresolved", value=snapshot["attendance_unresolved"], unit="bookings", definition="Active bookings whose stored end time, or scheduled time fallback, is before calculated_at", drill_down={"route":"/api/bookings","filters":{"view":"past_unresolved"}}),
        MetricData(code="attended_conversion_pending", label="Attended conversion pending", value=snapshot["attended_conversion_pending"], unit="bookings", definition="Genuinely attended bookings whose Lead has no conversion record", drill_down=None),
        MetricData(code="needs_next_action", label="Needs next action", value=snapshot["positions"].get("needs_next_action", 0), unit="leads", definition="Current authorized active Leads with qualifying communication and no active Follow-up or booking", drill_down={"route":"/api/leads","filters":{"operational_position":"needs_next_action"}}),
    ]
    can_view_conversions = can_view_patients
    selected = [
        MetricData(code="leads_received", label="Leads received", value=period["leads_received"], unit="leads", definition="Leads with received_at inside the selected clinic-local date range"),
        MetricData(code="contact_attempts", label="Qualifying contact attempts", value=period["contact_attempts"], unit="attempts", definition="Stage 5 qualifying communication activities by actual occurred_at"),
        MetricData(code="bookings_created", label="Bookings created", value=period["bookings_created"], unit="bookings", definition="Booking records with created_at inside the selected range"),
        MetricData(code="visits_attended", label="Visits attended", value=period["visits_attended"], unit="bookings", definition="Genuine attended booking records by actual attended_at"),
        MetricData(code="leads_converted", label="Leads converted", value=(period["leads_converted"] if can_view_conversions else None), unit="conversions", availability=("available" if can_view_conversions else "unavailable"), unavailable_reason=(None if can_view_conversions else "customers_view_required"), definition="Unique Lead conversion records by converted_at; this is not divided by Leads received in the period"),
    ]
    overdue_items = []
    for row in compact_lists["overdue_follow_ups"]:
        overdue_items.append({"task_id": row["id"], "lead_id": row["lead_id"], "tracking_id": row["tracking_id"], "lead_name": f"{row['first_name']} {row['last_name']}", "due_at": row["due_at"], "timezone": row["timezone"], "status": row["status"], "assigned_staff":{"id":row["assigned_user_id"],"label":row["assigned_label"]}, "can_record_outcome": PermissionKey.LEADS_UPDATE.value in context.permissions})
    booking_items = []
    for row in compact_lists["today_bookings"]:
        booking_items.append({"booking_id":row["id"],"lead_id":row["lead_id"],"tracking_id":row["tracking_id"],"lead_name":f"{row['first_name']} {row['last_name']}","scheduled_at":row["scheduled_at"],"ends_at":row["ends_at"],"timezone":row["timezone"],"status":row["status"],"responsible_staff":{"id":row["responsible_user_id"],"label":row["responsible_label"]},"can_update":PermissionKey.LEADS_UPDATE.value in context.permissions})
    total_leads = int(headline_values["total_leads"] or 0)
    converted_leads = headline_values["converted_leads"]
    conversion_percentage = (
        round((int(converted_leads) / total_leads) * 100, 2)
        if can_view_patients and total_leads > 0 and converted_leads is not None
        else None
    )
    patient_unavailable_reason = (
        None if can_view_patients else "customers_view_required"
    )
    lead_scope_definition = (
        "all non-archived Leads in the workspace"
        if team_scope
        else "non-archived Leads assigned to the authenticated user"
    )
    patient_scope_definition = (
        "all canonical Customer/Patient records in the workspace"
        if team_scope
        else (
            "canonical Customer/Patient records directly assigned to the "
            "authenticated user or linked from one of that user's assigned Leads"
        )
    )
    headline_metrics = DashboardHeadlineData(
        total_leads=MetricData(
            code="total_leads",
            label="Total Leads",
            value=total_leads,
            unit="leads",
            definition=(
                f"Distinct {lead_scope_definition}, including converted, closed, "
                "disqualified and missing-received-at records"
            ),
        ),
        total_patients=MetricData(
            code="total_patients",
            label="Total Patients",
            value=headline_values["total_patients"],
            unit="patients",
            availability=("available" if can_view_patients else "unavailable"),
            unavailable_reason=patient_unavailable_reason,
            definition=(
                f"Distinct {patient_scope_definition}; the Customer model has no "
                "archive or inactive field, so no additional status exclusion is "
                "applied"
            ),
        ),
        converted_leads=MetricData(
            code="converted_leads",
            label="Converted Leads",
            value=converted_leads,
            unit="leads",
            availability=("available" if can_view_patients else "unavailable"),
            unavailable_reason=patient_unavailable_reason,
            definition=(
                f"Distinct Leads from the exact Total Leads population "
                f"({lead_scope_definition}) with a proven LeadConversion relationship"
            ),
        ),
        lead_to_patient_percentage=MetricData(
            code="lead_to_patient_percentage",
            label="Lead-to-Patient Conversion Rate",
            value=conversion_percentage,
            unit="percent",
            availability=("available" if can_view_patients else "unavailable"),
            unavailable_reason=patient_unavailable_reason,
            definition=(
                "Converted Leads divided by Total Leads from the same authorized "
                "all-time Lead population, multiplied by 100; null when Total "
                "Leads is zero"
            ),
        ),
    )
    return DashboardData(
        context=_context(window, scope), headline_metrics=headline_metrics,
        current_snapshot_metrics=current,
        selected_period_metrics=selected,
        lists=[DashboardListData(code="overdue_follow_ups",label="Overdue Follow-ups",items=overdue_items,drill_down={"route":"/api/follow-ups","filters":{"view":"overdue"}}), DashboardListData(code="today_bookings",label="Today's bookings",items=booking_items,drill_down={"route":"/api/bookings","filters":{"view":"today"}})],
        charts=[DashboardChartData(code="leads_received_trend",label="Leads received over time",bucket_granularity=granularity,items=trend,definition="Lead count bucketed by received_at in the clinic timezone"), DashboardChartData(code="active_lead_positions",label="Current active Lead positions",items=positions,definition="Current authorized active Leads grouped by operational-position precedence; unaffected by selected dates")],
        data_quality=[{"code":"missing_received_at_excluded","message":"Legacy Leads without received_at are excluded from received-date cohorts and trends"}],
    )


REPORT_DEFINITIONS: dict[ReportType, dict[str, str]] = {
    ReportType.LEAD_ACQUISITION: {"cohort":"Lead received_at", "counting_unit":"Lead"},
    ReportType.FOLLOW_UP_PERFORMANCE: {"cohort":"Follow-up task due_at", "counting_unit":"Follow-up task", "success":"Only an explicit linked outcome_code=connected is connected"},
    ReportType.BOOKING_ATTENDANCE: {"cohort":"Current booking scheduled_at", "counting_unit":"Booking record", "attendance_rate":"attended / (attended + no_show); null when denominator is zero"},
    ReportType.LEAD_CONVERSION: {"cohort":"Lead received_at", "counting_unit":"Lead", "conversion_rate":"Leads in cohort with one conversion record / cohort Leads"},
    ReportType.SOURCE_PERFORMANCE: {"cohort":"Lead received_at grouped by recorded source", "counting_unit":"Distinct Lead", "conversion_rate":"Converted cohort Leads / cohort Leads for the source"},
}


def get_report(
    database_session: Session, context: WorkspaceContext, *, report: ReportType,
    date_from: date | None, date_to: date | None, requested_scope: ReportingScope | None,
    filters: dict[str, Any], page: int, size: int, sort: str, descending: bool,
) -> ReportData:
    if PermissionKey.LEADS_VIEW.value not in context.permissions:
        raise ReportingPermissionError
    if report in {ReportType.LEAD_CONVERSION, ReportType.SOURCE_PERFORMANCE} and PermissionKey.CUSTOMERS_VIEW.value not in context.permissions:
        raise ReportingPermissionError
    scope = resolve_scope(context, requested_scope); window = resolve_window(context, date_from=date_from, date_to=date_to); team = scope == ReportingScope.TEAM
    common = dict(database_session=database_session, tenant_id=context.tenant.id, user_id=context.user.id, team_scope=team, start_utc=window.start_utc, end_utc=window.end_utc, filters=filters, page=page, size=size, descending=descending)
    if report == ReportType.LEAD_ACQUISITION:
        items,total,summary=lead_acquisition_report(**common, now_utc=window.calculated_at, sort=sort)
    elif report == ReportType.FOLLOW_UP_PERFORMANCE:
        items,total,summary=follow_up_report(**common, now_utc=window.calculated_at, sort=sort)
    elif report == ReportType.BOOKING_ATTENDANCE:
        items,total,summary=booking_report(**common, now_utc=window.calculated_at, sort=sort)
    elif report == ReportType.LEAD_CONVERSION:
        items,total,summary=conversion_report(**common, sort=sort)
    else:
        items,total,summary=source_performance_report(**common)
    return ReportData(report=report, context=_context(window, scope), applied_filters={k:v for k,v in filters.items() if v is not None}, definitions=REPORT_DEFINITIONS[report], summary=summary, items=items, page=page, size=size, total=total, data_quality=[{"code":"current_state_report","message":"Current owner, booking schedule and task state are reported as of calculated_at; historical backlog is not reconstructed"}])


def _safe_excel_value(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return "; ".join(f"{key}={_safe_excel_value(item)}" for key, item in value.items())
    if value is None:
        return None
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def build_report_workbook(report: ReportData) -> bytes:
    if report.total > EXPORT_ROW_LIMIT:
        raise ReportingExportLimitError(
            f"Export contains {report.total} rows; narrow filters to at most {EXPORT_ROW_LIMIT}"
        )
    workbook = Workbook(); sheet = workbook.active; sheet.title = "Report"
    headers = list(report.items[0].keys()) if report.items else []
    if headers:
        sheet.append(headers)
        for cell in sheet[1]: cell.font = Font(bold=True)
        for row in report.items: sheet.append([_safe_excel_value(row.get(key)) for key in headers])
    info = workbook.create_sheet("Information")
    info.append(["Report", report.report.value]); info.append(["Timezone", report.context.timezone]); info.append(["Generated at", report.context.calculated_at.isoformat()]); info.append(["Date from", report.context.date_range.date_from.isoformat()]); info.append(["Date to", report.context.date_range.date_to.isoformat()]); info.append(["Scope", report.context.scope.value])
    for key,value in report.applied_filters.items(): info.append([f"Filter: {key}", _safe_excel_value(value)])
    output=BytesIO(); workbook.save(output); return output.getvalue()
