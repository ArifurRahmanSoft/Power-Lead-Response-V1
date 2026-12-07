import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from io import BytesIO
from typing import Any, Iterable

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.workbook.defined_name import DefinedName

from app.models.lead_dropdown import LeadDropdownOption
from app.models.service import Service


CLINIC_TEMPLATE_VERSION = "clinic-v3"
SUPPORTED_CLINIC_TEMPLATE_VERSIONS = frozenset(
    {"clinic-v1", "clinic-v2", CLINIC_TEMPLATE_VERSION}
)
CLINIC_COLUMN_HEADERS: tuple[tuple[str, str], ...] = (
    ("first_name", "Legal first name"),
    ("last_name", "Legal last name"),
    ("date_of_birth", "Date of birth"),
    ("phone", "Mobile phone"),
    ("whatsapp_number", "WhatsApp number"),
    ("email", "Email"),
    ("contact_method", "Preferred contact method"),
    ("best_contact_time", "Best time to contact"),
    ("preferred_language", "Preferred language"),
    ("okay_voicemail", "Voicemail permission"),
    ("okay_sms", "Care-related SMS consent"),
    ("lead_source", "Lead source"),
    ("received_at", "Received on"),
    ("service_interest", "Service interest"),
    ("primary_concern", "Primary concern"),
    ("inquiry_summary", "Inquiry summary"),
    ("initial_lead_status", "Initial intake status"),
    ("assigned_owner_id", "Assigned owner ID"),
    ("referrer_name", "Referring provider / contact"),
    ("referrer_role", "Referrer role"),
    ("referrer_organization", "Referrer organization"),
    ("referrer_phone", "Referrer phone"),
    ("patient_referral_consent", "Patient referral consent"),
    ("diagnosis_status", "Diagnosis status"),
    ("current_provider_status", "Current mental health provider"),
    ("medication_trial_status", "Prior medication trials"),
    ("psychotherapy_status", "Prior psychotherapy"),
    ("previous_tms", "Previous TMS"),
    ("insurance_status", "Insurance status"),
    ("implant_flag", "Metal or implanted device concern"),
    ("neurological_flag", "Seizure / neurological history"),
    ("clinical_handoff_note", "Clinical handoff note"),
    ("internal_note", "Internal routing note"),
)
LEGACY_CLINIC_COLUMN_HEADERS: tuple[tuple[str, str], ...] = (
    ("preferred_name", "Preferred name"),
    ("safety_flag", "Urgent safety concern"),
    ("next_action", "Next action"),
    ("follow_up_due", "Follow-up due"),
)
CLINIC_COLUMNS = tuple(field for field, _ in CLINIC_COLUMN_HEADERS)
# Import-level compatibility alias. Its contents now deliberately describe the
# clinic-only contract rather than the retired general-lead template.
CANONICAL_COLUMNS = CLINIC_COLUMNS
HEADER_BY_FIELD = dict(CLINIC_COLUMN_HEADERS)
REQUIRED_COLUMNS = frozenset(
    {
        "first_name",
        "last_name",
        "date_of_birth",
        "phone",
        "contact_method",
        "lead_source",
        "received_at",
        "service_interest",
        "primary_concern",
        "initial_lead_status",
        "assigned_owner_id",
    }
)
TEXT_ONLY_COLUMNS = frozenset(
    {
        "phone",
        "whatsapp_number",
        "referrer_phone",
        "assigned_owner_id",
        "received_at",
        "follow_up_due",
    }
)
BOOLEAN_COLUMNS = frozenset(
    {"okay_voicemail", "okay_sms", "patient_referral_consent"}
)
LOOKUP_IMPORT_FIELDS: dict[str, str] = {
    "best_contact_time": "best_contact_time",
    "preferred_language": "preferred_language",
    "lead_source": "lead_source",
    "primary_concern": "primary_concern",
    "initial_lead_status": "initial_lead_status",
    "referrer_role": "referrer_role",
    "diagnosis_status": "diagnosis_status",
    "current_provider_status": "current_provider_status",
    "medication_trial_status": "medication_trial_status",
    "psychotherapy_status": "psychotherapy_status",
    "previous_tms": "previous_tms",
    "insurance_status": "insurance_status",
    "implant_flag": "implant_flag",
    "neurological_flag": "neurological_flag",
    "safety_flag": "safety_flag",
    "next_action": "next_action",
}
LOOKUP_OR_ENUM_TEXT_COLUMNS = frozenset(
    {*LOOKUP_IMPORT_FIELDS, "contact_method", "service_interest"}
)
BOOLEAN_TEXT: dict[str, bool] = {
    "yes": True,
    "true": True,
    "no": False,
    "false": False,
}
CONTACT_METHODS = ("phone_call", "text_message", "email")


class LeadImportFileError(Exception):
    pass


@dataclass(frozen=True)
class ParsedLeadRow:
    row_number: int
    data: dict[str, Any]
    errors: list[dict[str, str]]
    warnings: list[dict[str, str]]
    row_hash: str


@dataclass(frozen=True)
class ParsedWorkbook:
    rows: list[ParsedLeadRow]
    mapping: dict[str, str]
    file_sha256: str
    template_version: str | None


def normalize_header(value: object) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(value).strip().casefold()).strip("_")


HEADER_ALIASES = {
    normalize_header(alias): field
    for field, label in (*CLINIC_COLUMN_HEADERS, *LEGACY_CLINIC_COLUMN_HEADERS)
    for alias in (field, label)
}

# These columns are not part of clinic-v3 and are never executable. If a user
# adds one, preview surfaces a stable warning instead of silently suggesting
# that scheduling occurred. Legacy next_action/follow_up_due remain separately
# recognized for clinic-v1/v2 compatibility.
UNSUPPORTED_IMMEDIATE_ACTION_HEADERS = frozenset(
    normalize_header(value)
    for value in (
        "Immediate action",
        "Action type",
        "Follow-up task",
        "Follow-up assignee",
        "Task due at",
        "Appointment",
        "Appointment date",
        "Appointment time",
        "Scheduled at",
    )
)


def _safe_cell(value: object) -> object:
    if isinstance(value, str) and value[:1] in {"=", "+", "-", "@"}:
        return "'" + value
    return value


def _range_name(value: str) -> str:
    return "clinic_" + re.sub(r"[^a-z0-9]+", "_", value.casefold()).strip("_")


def _add_named_validation(
    workbook: Workbook,
    sheet: Any,
    *,
    target_field: str,
    source_sheet: str,
    source_column: int,
    row_count: int,
    range_name: str,
) -> None:
    if row_count < 1:
        return
    source_letter = workbook[source_sheet].cell(1, source_column).column_letter
    workbook.defined_names.add(
        DefinedName(
            range_name,
            attr_text=f"'{source_sheet}'!${source_letter}$2:${source_letter}${row_count + 1}",
        )
    )
    validation = DataValidation(type="list", formula1=f"={range_name}", allow_blank=True)
    validation.error = "Select a current documented value"
    validation.errorTitle = "Invalid clinic value"
    sheet.add_data_validation(validation)
    target_index = CLINIC_COLUMNS.index(target_field) + 1
    target_letter = sheet.cell(1, target_index).column_letter
    validation.add(f"{target_letter}2:{target_letter}5001")


def build_import_template(
    *,
    dropdowns: dict[str, list[LeadDropdownOption]],
    services: list[Service],
    assignees: Iterable[tuple[str, str]],
) -> bytes:
    workbook = Workbook()
    leads = workbook.active
    leads.title = "Leads"
    instructions = workbook.create_sheet("Instructions", 0)
    lookup_sheet = workbook.create_sheet("Lookup References")
    service_sheet = workbook.create_sheet("Service References")
    owner_sheet = workbook.create_sheet("Eligible Owners")
    allowed_sheet = workbook.create_sheet("Allowed Values")
    metadata = workbook.create_sheet("_Template")
    metadata["A1"] = CLINIC_TEMPLATE_VERSION
    metadata.sheet_state = "hidden"

    instructions.append(["PowerLead Clinic Lead Import Template"])
    instructions.append(["Template version", CLINIC_TEMPLATE_VERSION])
    instructions.append(["Data entry", "Enter synthetic/authorized patient data only in the Leads sheet."])
    instructions.append(["Required columns", ", ".join(HEADER_BY_FIELD[field] for field in CLINIC_COLUMNS if field in REQUIRED_COLUMNS)])
    instructions.append(["DOB", "YYYY-MM-DD. Excel-native Date cells are accepted for DOB only."])
    instructions.append(["Date/time", "Received on requires timezone-aware ISO 8601 text, for example 2026-11-22T10:00:00+06:00. Legacy clinic-v1/v2 Follow-up due values use the same format."])
    instructions.append(["Phones and IDs", "Format Mobile phone, WhatsApp number, Referrer phone and Assigned owner ID as Text."])
    instructions.append(["WhatsApp number", "Optional. Use a valid full international number beginning with +. A local number cannot be normalized because clinic intake has no country field."])
    instructions.append(["Immediate actions", "This workbook creates Leads only. Create Follow-ups or Appointments through manual Lead entry or the explicit Lead Details actions."])
    instructions.append(["Preview", "Uploading and previewing validates rows only; it does not create Leads."])
    instructions.append(["Commit", "Only an explicit import commit creates eligible Leads. Import never creates tasks, appointments, communications or outbound messages."])
    instructions.append(["Consent", "Imported contact details do not grant email, SMS or WhatsApp messaging consent."])
    instructions.append(["Legacy routing", "Clinic-v1/v2 Urgent safety concern, Next action and Follow-up due columns remain readable but are not present or required in this template."])
    instructions.append(["Booleans", "Accepted values: Yes, No, true, false. Blank means not stated."])
    instructions.append(["Lookups", "Use an exact active code or display label from Lookup References; surrounding whitespace and case are normalized."])
    instructions.append(["Services", "Use an exact active service name or unique short name from Service References."])
    instructions.append(["Owners", "Use the eligible user's UUID from Eligible Owners, never a display name."])
    instructions.append(["Privacy", "No patient sample rows are included. Import does not send messages, book appointments or make clinical decisions."])
    instructions["A1"].font = Font(bold=True, size=14)
    instructions.column_dimensions["A"].width = 24
    instructions.column_dimensions["B"].width = 110

    leads.append([label for _, label in CLINIC_COLUMN_HEADERS])
    leads.freeze_panes = "A2"
    leads.auto_filter.ref = f"A1:{leads.cell(1, len(CLINIC_COLUMNS)).column_letter}1"
    header_fill = PatternFill("solid", fgColor="D9EAF7")
    for cell in leads[1]:
        cell.font = Font(bold=True)
        cell.fill = header_fill
    for index, (field, label) in enumerate(CLINIC_COLUMN_HEADERS, start=1):
        letter = leads.cell(1, index).column_letter
        leads.column_dimensions[letter].width = min(max(16, len(label) + 2), 34)
        if field in TEXT_ONLY_COLUMNS or field == "email":
            for row in range(2, 5002):
                leads.cell(row, index).number_format = "@"
        elif field == "date_of_birth":
            for row in range(2, 5002):
                leads.cell(row, index).number_format = "yyyy-mm-dd"

    lookup_column = 1
    for import_field, group in LOOKUP_IMPORT_FIELDS.items():
        if import_field not in CLINIC_COLUMNS:
            continue
        options = dropdowns.get(group, [])
        lookup_sheet.cell(1, lookup_column, f"{HEADER_BY_FIELD[import_field]} code")
        lookup_sheet.cell(1, lookup_column + 1, f"{HEADER_BY_FIELD[import_field]} label")
        for row, option in enumerate(options, start=2):
            lookup_sheet.cell(row, lookup_column, _safe_cell(option.code))
            lookup_sheet.cell(row, lookup_column + 1, _safe_cell(option.label))
        _add_named_validation(
            workbook,
            leads,
            target_field=import_field,
            source_sheet=lookup_sheet.title,
            source_column=lookup_column + 1,
            row_count=len(options),
            range_name=_range_name(import_field),
        )
        lookup_column += 2

    service_sheet.append(["Service name", "Short name"])
    for service in services:
        service_sheet.append([_safe_cell(service.service_name), _safe_cell(service.service_short_name)])
    _add_named_validation(
        workbook,
        leads,
        target_field="service_interest",
        source_sheet=service_sheet.title,
        source_column=1,
        row_count=len(services),
        range_name="clinic_service_interest",
    )

    owner_rows = list(assignees)
    owner_sheet.append(["User ID", "Display name"])
    for owner_id, label in owner_rows:
        owner_sheet.append([owner_id, _safe_cell(label)])
    owner_sheet.column_dimensions["A"].width = 38
    _add_named_validation(
        workbook,
        leads,
        target_field="assigned_owner_id",
        source_sheet=owner_sheet.title,
        source_column=1,
        row_count=len(owner_rows),
        range_name="clinic_assigned_owner_id",
    )

    allowed_sheet.append(["Preferred contact method", "Boolean"])
    for row, value in enumerate(CONTACT_METHODS, start=2):
        allowed_sheet.cell(row, 1, value)
    for row, value in enumerate(("Yes", "No", "true", "false"), start=2):
        allowed_sheet.cell(row, 2, value)
    _add_named_validation(
        workbook,
        leads,
        target_field="contact_method",
        source_sheet=allowed_sheet.title,
        source_column=1,
        row_count=len(CONTACT_METHODS),
        range_name="clinic_contact_method",
    )
    for boolean_field in BOOLEAN_COLUMNS:
        _add_named_validation(
            workbook,
            leads,
            target_field=boolean_field,
            source_sheet=allowed_sheet.title,
            source_column=2,
            row_count=4,
            range_name=f"clinic_{boolean_field}",
        )

    for sheet in (lookup_sheet, service_sheet, owner_sheet, allowed_sheet):
        sheet.freeze_panes = "A2"
        for cell in sheet[1]:
            cell.font = Font(bold=True)
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def parse_mapping(mapping_json: str | None) -> dict[str, str]:
    if not mapping_json:
        return {}
    try:
        raw = json.loads(mapping_json)
    except json.JSONDecodeError as exception:
        raise LeadImportFileError("Mapping must be a valid JSON object") from exception
    if not isinstance(raw, dict):
        raise LeadImportFileError("Mapping must be a JSON object")
    mapping: dict[str, str] = {}
    for source, target in raw.items():
        normalized_source = normalize_header(source)
        normalized_target = normalize_header(target)
        canonical = HEADER_ALIASES.get(normalized_target)
        if canonical is None:
            raise LeadImportFileError(f"Unknown clinic field: {target}")
        if canonical in mapping.values():
            raise LeadImportFileError(f"Clinic field mapped more than once: {target}")
        mapping[normalized_source] = canonical
    return mapping


def _parse_boolean(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().casefold()
        if normalized in BOOLEAN_TEXT:
            return BOOLEAN_TEXT[normalized]
    raise ValueError("Use Yes, No, true, or false")


def parse_workbook(
    file_bytes: bytes,
    *,
    mapping_json: str | None,
    max_rows: int,
) -> ParsedWorkbook:
    try:
        workbook = load_workbook(
            BytesIO(file_bytes),
            read_only=True,
            data_only=False,
            keep_links=False,
        )
    except Exception as exception:
        raise LeadImportFileError("The uploaded file is not a valid .xlsx workbook") from exception
    if "Leads" not in workbook.sheetnames:
        raise LeadImportFileError("Workbook must contain a Leads sheet; download the current clinic template")
    sheet = workbook["Leads"]
    if sheet.max_row > max_rows + 1:
        raise LeadImportFileError(f"Workbook exceeds the {max_rows} row limit")
    if sheet.max_column > 200:
        raise LeadImportFileError("Workbook exceeds the 200 column limit")
    template_version = None
    if "_Template" in workbook.sheetnames:
        template_version = str(workbook["_Template"]["A1"].value or "").strip()
        if template_version not in SUPPORTED_CLINIC_TEMPLATE_VERSIONS:
            raise LeadImportFileError("Unsupported clinic template version; download the current template")
    row_iterator = sheet.iter_rows()
    try:
        header_cells = next(row_iterator)
    except StopIteration as exception:
        raise LeadImportFileError("Workbook has no header row") from exception
    if any(cell.data_type == "f" for cell in header_cells):
        raise LeadImportFileError("Formula cells are not allowed in headers")

    source_headers = [normalize_header(cell.value) if cell.value is not None else "" for cell in header_cells]
    if not any(source_headers):
        raise LeadImportFileError("Workbook has no headers")
    explicit_mapping = parse_mapping(mapping_json)
    mapping: dict[str, str] = {}
    for source in source_headers:
        if not source:
            continue
        canonical = explicit_mapping.get(source) or HEADER_ALIASES.get(source)
        if canonical is not None:
            mapping[source] = canonical
    unsupported_action_indexes = {
        index
        for index, source in enumerate(source_headers)
        if source in UNSUPPORTED_IMMEDIATE_ACTION_HEADERS and source not in mapping
    }
    if len(set(mapping.values())) != len(mapping.values()):
        raise LeadImportFileError("Multiple source headers map to the same clinic field")
    missing = REQUIRED_COLUMNS - set(mapping.values())
    if missing:
        labels = [HEADER_BY_FIELD[field] for field in CLINIC_COLUMNS if field in missing]
        raise LeadImportFileError(
            "Missing required clinic columns: " + ", ".join(labels) + ". Download the current clinic template."
        )

    parsed_rows: list[ParsedLeadRow] = []
    for row_number, cells in enumerate(row_iterator, start=2):
        if len(parsed_rows) >= max_rows:
            raise LeadImportFileError(f"Workbook exceeds the {max_rows} row limit")
        if not any(cell.value not in (None, "") for cell in cells):
            continue
        values: dict[str, Any] = {}
        errors: list[dict[str, str]] = []
        warnings: list[dict[str, str]] = []
        unsupported_action_values = [
            cells[index]
            for index in unsupported_action_indexes
            if index < len(cells) and cells[index].value not in (None, "")
        ]
        if unsupported_action_values:
            if any(cell.data_type == "f" for cell in unsupported_action_values):
                errors.append(
                    {
                        "field": "immediate_action",
                        "message": "Formula cells are not allowed",
                    }
                )
            warnings.append(
                {
                    "field": "immediate_action",
                    "message": (
                        "Scheduling columns are ignored by clinic import; use manual "
                        "Lead entry or an explicit Lead Details action."
                    ),
                }
            )
        for index, cell in enumerate(cells):
            if index >= len(source_headers):
                break
            canonical = mapping.get(source_headers[index])
            if canonical is None:
                continue
            if cell.data_type == "f":
                errors.append({"field": canonical, "message": "Formula cells are not allowed"})
                continue
            value = cell.value
            if value in (None, ""):
                continue
            if canonical in TEXT_ONLY_COLUMNS and not isinstance(value, str):
                errors.append(
                    {"field": canonical, "message": "Value must be stored as Text to preserve formatting and timezone information"}
                )
                continue
            if canonical in LOOKUP_OR_ENUM_TEXT_COLUMNS and not isinstance(value, str):
                errors.append({"field": canonical, "message": "Use an exact documented code or label"})
                continue
            if canonical in BOOLEAN_COLUMNS:
                try:
                    values[canonical] = _parse_boolean(value)
                except ValueError as exception:
                    errors.append({"field": canonical, "message": str(exception)})
                continue
            if canonical == "date_of_birth" and isinstance(value, (date, datetime)):
                values[canonical] = (value.date() if isinstance(value, datetime) else value).isoformat()
                continue
            if canonical == "date_of_birth" and not isinstance(value, str):
                errors.append({"field": canonical, "message": "Use YYYY-MM-DD or an Excel Date cell"})
                continue
            values[canonical] = value.strip() if isinstance(value, str) else value

        for required in REQUIRED_COLUMNS:
            if required not in values:
                errors.append({"field": required, "message": f"{HEADER_BY_FIELD[required]} is required"})
        stable_json = json.dumps(values, sort_keys=True, default=str, separators=(",", ":"))
        parsed_rows.append(
            ParsedLeadRow(
                row_number=row_number,
                data=values,
                errors=errors,
                warnings=warnings,
                row_hash=hashlib.sha256(stable_json.encode("utf-8")).hexdigest(),
            )
        )
    if not parsed_rows:
        raise LeadImportFileError("Workbook contains no data rows")
    return ParsedWorkbook(
        rows=parsed_rows,
        mapping=mapping,
        file_sha256=hashlib.sha256(file_bytes).hexdigest(),
        template_version=template_version,
    )


def build_import_error_workbook(rows: Iterable[Any]) -> bytes:
    """Create a formula-safe error report without copying patient row values."""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Import Errors"
    sheet.append(["Excel row", "Status", "Field", "Message"])
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for row in rows:
        for error in row.errors:
            sheet.append(
                [
                    row.row_number,
                    _safe_cell(row.status),
                    _safe_cell(str(error.get("field", "row"))),
                    _safe_cell(str(error.get("message", "Invalid row"))),
                ]
            )
    sheet.freeze_panes = "A2"
    sheet.column_dimensions["A"].width = 12
    sheet.column_dimensions["B"].width = 16
    sheet.column_dimensions["C"].width = 30
    sheet.column_dimensions["D"].width = 90
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()
