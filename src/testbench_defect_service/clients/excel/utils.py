"""Rows and cells of a defect file: reading values out, building the cells of a defect."""

import math
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from testbench_defect_service.clients.excel.config import (
    ExcelDefectClientConfig,
    UserDefinedAttributeConfig,
)
from testbench_defect_service.clients.excel.dates import (
    format_last_edited,
)
from testbench_defect_service.models.defects import (
    MAX_STR_LENGTH,
    Defect,
    Protocol,
    ProtocolCode,
    max_length_255,
)


def describe_write_error(exc: OSError | ValueError, file_path: Path) -> str:
    """Turn a write failure into a message that says what to do about it.

    A file that is open in Excel is readable but denies writers, so the raw
    '[Errno 13] Permission denied' surfaces without hinting at the cause.
    """
    if isinstance(exc, PermissionError):
        return (
            f"Cannot write to '{file_path.name}': the file is open in another program "
            "(for example Excel) or is write-protected. Please close the file and run the "
            "synchronization again."
        )
    return str(exc)


def coerce_cell_to_string(value: Any, date_format: str | None = None) -> str:
    if value is None or value is pd.NaT:
        return ""
    if isinstance(value, float) and math.isnan(value):
        return ""
    if isinstance(value, datetime) and date_format:
        return value.strftime(date_format)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


#: Rows a worksheet can hold. `.xls` is only read, so only `.xlsx` is ever written past.
_SHEET_ROW_LIMITS = {".xlsx": 1_048_576, ".xls": 65_536}
#: How close to the limit a new defect starts a warning - the margin the legacy connector
#: used for `.xls` (65 500 of 65 536).
_ROW_LIMIT_MARGIN = 36


def row_limit_problem(file_type: str | None, file_row: int) -> tuple[str | None, str | None]:
    """`(error, warning)` for a new defect in line *file_row* of a workbook of *file_type*.

    Past the last row of the sheet the write would produce a workbook Excel cannot open;
    close to it a warning gives time to start a new file. Delimited files have no limit.
    """
    limit = _SHEET_ROW_LIMITS.get((file_type or "").lower())
    if limit is None:
        return None, None
    if file_row > limit:
        return (
            f"The worksheet is full: a {file_type} sheet holds at most {limit} rows. Move "
            "older defects to another file to create new ones.",
            None,
        )
    if file_row > limit - _ROW_LIMIT_MARGIN:
        return (
            None,
            f"The worksheet is nearly full: line {file_row} of at most {limit}. Move older "
            "defects to another file soon.",
        )
    return None, None


def defect_row_values(
    defect: Defect,
    config: ExcelDefectClientConfig,
    defect_id: str,
    protocol: Protocol,
) -> dict[str, Any]:
    """The cells one defect occupies, keyed by logical field name.

    `lastEdited` stays a datetime here: only the writer knows whether the target can hold a
    real date cell or needs it rendered as text.
    """
    frame = create_defect_data_frame(defect, config, defect_id, protocol)
    values: dict[str, Any] = {str(name): frame[name].iloc[0] for name in frame.columns}
    values["lastEdited"] = defect.lastEdited
    return values


# The fields the defect model cuts to `MAX_STR_LENGTH` on their way to TestBench.
_SHORTENED_FIELDS = ("title", "reporter", "status", "classification", "priority")


def keep_shortened_cells(values: dict[str, Any], current_row: pd.Series) -> None:
    """Leave a long cell alone when TestBench only sends back the shortened form of it.

    TestBench holds at most 255 characters of these fields, so a longer cell reaches it cut to
    252 plus `...`. An update sends that back; writing it would cut the text in the file too,
    although nobody changed it.
    """
    for field in _SHORTENED_FIELDS:
        current = row_value(current_row, field)
        if len(current) > MAX_STR_LENGTH and values.get(field) == max_length_255(current):
            values.pop(field)


def _cell_for_optional_field(value: str | None) -> str:
    """Render an optional defect field as the cell it belongs in.

    ``DataFrame.update`` skips NA values, so leaving None in the frame would keep whatever the
    file said before. TestBench sends the whole defect on update, so a field that arrives empty
    is one the user emptied, and the cell has to follow. Note this applies to the fields the
    payload always carries - a *missing* field means 'not synced' and is expressed by leaving
    its column out of the frame entirely.
    """
    return value if value is not None else ""


def create_defect_data_frame(
    defect: Defect, config: ExcelDefectClientConfig, defect_id: str, protocol: Protocol
):

    defect_info_data_frame = pd.DataFrame(
        {
            "id": [defect_id],
            "title": [_cell_for_optional_field(defect.title)],
            "description": [_cell_for_optional_field(defect.description)],
            "reporter": [_cell_for_optional_field(defect.reporter)],
            "status": [defect.status],
            "classification": [defect.classification],
            "priority": [defect.priority],
            "lastEdited": [format_last_edited(defect.lastEdited, config)],
            "references": [
                config.references_separator.join(defect.references if defect.references else [])
            ],
        }
    )

    if defect.userDefinedFields:
        for udf in defect.userDefinedFields:
            # `None` leaves the cell as it is; only an empty string empties it. TestBench sends
            # `null` for a checkbox attribute it has no string for, and writing that as an
            # empty cell cleared the value from Excel on every update.
            if udf.value is not None:
                defect_info_data_frame[udf.name] = udf.value

    return defect_info_data_frame


def row_value(row: pd.Series, field_name: str) -> str:
    if field_name not in row.index:
        return ""
    value = row[field_name]
    return "" if value is None else str(value).strip()


def optional_row_value(row: pd.Series, field_name: str) -> str | None:
    value = row_value(row, field_name)
    return value or None


def is_blank_cell(value: Any) -> bool:
    """True when a cell holds no content: None, NaT, NaN, or whitespace only."""
    if value is None or value is pd.NaT:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    return str(value).strip() == ""


def is_blank_row(row: pd.Series) -> bool:
    """True when every mapped cell in the row is blank.

    An empty row in a defect file is layout, not data. The reader, the defect
    builder and the write mappers all have to agree on what counts as one.
    """
    return all(is_blank_cell(value) for value in row)


def split_references(raw_value: str, config: ExcelDefectClientConfig) -> list[str]:
    separator = config.references_separator or ";"
    if not raw_value:
        return []
    return [part.strip() for part in raw_value.split(separator) if part.strip()]


def parse_boolean_udf_value(
    raw_value: str,
    true_value: str | None,
    false_value: str | None,
) -> bool | None:
    normalized = raw_value.strip().lower()
    normalized_true = (true_value or "true").strip().lower()
    normalized_false = (false_value or "false").strip().lower()

    if normalized == normalized_true:
        return True
    if normalized == normalized_false:
        return False
    return None


def add_general_warning_once(
    protocol: Protocol,
    message: str,
    protocol_code: ProtocolCode,
) -> None:
    existing_warnings = protocol.generalWarnings or []
    if any(entry.message == message and entry.code == protocol_code for entry in existing_warnings):
        return
    protocol.add_general_warning(message, protocol_code=protocol_code)


def boolean_udf_labels(udf: UserDefinedAttributeConfig) -> tuple[str, str]:
    """The cell contents standing for true and false, `true`/`false` unless configured."""
    return udf.trueValue or "true", udf.falseValue or "false"
