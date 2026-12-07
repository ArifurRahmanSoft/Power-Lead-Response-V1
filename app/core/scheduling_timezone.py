from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones


class ClinicTimezoneNotConfiguredError(Exception):
    pass


class InvalidSchedulingTimezoneError(Exception):
    pass


class SchedulingTimezoneOffsetMismatchError(Exception):
    pass


def validate_iana_timezone(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise InvalidSchedulingTimezoneError("Timezone is required")
    try:
        ZoneInfo(cleaned)
    except (ZoneInfoNotFoundError, ValueError) as exception:
        raise InvalidSchedulingTimezoneError(
            "Timezone must be a valid IANA timezone identifier"
        ) from exception
    return cleaned


def resolve_scheduling_timezone(
    configured_timezone: str | None,
    explicit_timezone: str | None = None,
) -> str:
    # An explicit override remains supported for legacy scheduling clients, but
    # it cannot replace the workspace-level requirement.
    if configured_timezone is None:
        raise ClinicTimezoneNotConfiguredError
    validate_iana_timezone(configured_timezone)
    return validate_iana_timezone(explicit_timezone or configured_timezone)


def normalize_scheduled_instant(value: datetime, timezone_name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise InvalidSchedulingTimezoneError(
            "Scheduled timestamp must include a timezone offset"
        )
    zone = ZoneInfo(validate_iana_timezone(timezone_name))
    expected_offset = value.astimezone(zone).utcoffset()
    if value.utcoffset() != expected_offset:
        raise SchedulingTimezoneOffsetMismatchError(
            "Scheduled timestamp offset does not match the effective timezone"
        )
    return value.astimezone(timezone.utc)


def clinic_local_day_bounds(
    now_utc: datetime,
    timezone_name: str,
) -> tuple[datetime, datetime]:
    zone = ZoneInfo(validate_iana_timezone(timezone_name))
    local_date = now_utc.astimezone(zone).date()
    start = datetime.combine(local_date, time.min, zone).astimezone(timezone.utc)
    end = datetime.combine(
        local_date.fromordinal(local_date.toordinal() + 1),
        time.min,
        zone,
    ).astimezone(timezone.utc)
    return start, end


def list_supported_timezones(*, search: str | None = None) -> list[str]:
    values = sorted(available_timezones(), key=str.casefold)
    if search:
        needle = search.strip().casefold()
        if needle:
            values = [value for value in values if needle in value.casefold()]
    return values
