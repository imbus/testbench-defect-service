"""Timestamps in a defect file: local wall time, and the configured date pattern."""

from datetime import datetime, timezone

from testbench_defect_service.clients.excel.config import (
    ExcelDefectClientConfig,
)
from testbench_defect_service.clients.excel.date_format import parse_date_pattern


def to_local_wall_time(value: datetime) -> datetime:
    """Render an aware timestamp as the naive wall-clock time of the machine running this.

    A date in a spreadsheet carries no time zone; whoever reads the file takes it as local
    time, and so did the legacy connector. Writing UTC wall-clock time instead put every
    timestamp off by the UTC offset for the people looking at the file.
    """
    if value.tzinfo is None:
        return value
    return value.astimezone().replace(tzinfo=None)


def from_local_wall_time(value: datetime) -> datetime:
    """Read a naive spreadsheet timestamp as local time and return it as aware UTC."""
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc)
    try:
        return value.astimezone().astimezone(timezone.utc)
    except (OSError, OverflowError, ValueError):
        # Outside what the platform can convert (Windows rejects dates before 1970).
        return value.replace(tzinfo=timezone.utc)


def to_excel_number_format(simple_date_format: str | None) -> str:
    """Translate the configured date pattern into the number format of an Excel date cell."""
    if not simple_date_format:
        return "yyyy-mm-dd hh:mm:ss"
    return parse_date_pattern(simple_date_format).excel


def format_last_edited(
    value: datetime | None,
    config: ExcelDefectClientConfig,
) -> str:
    if value is None:
        return ""
    if config.simple_date_format:
        return parse_date_pattern(config.simple_date_format).format(to_local_wall_time(value))
    return value.isoformat()


def to_python_datetime_format(simple_date_format: str | None) -> str | None:
    """The `strptime` pattern for a `SimpleDateFormat` pattern, translated token by token."""
    if not simple_date_format:
        return None
    return parse_date_pattern(simple_date_format).strptime
