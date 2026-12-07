import csv
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NoReturn

import openpyxl
import pandas as pd
import xlrd

from testbench_defect_service.clients.excel.config import (
    ExcelDefectClientConfig,
    Transition,
    UserDefiendAttributes,
    control_field_names_match,
)
from testbench_defect_service.clients.excel.date_format import parse_date_pattern
from testbench_defect_service.log import logger
from testbench_defect_service.models.defects import (
    MAX_STR_LENGTH,
    Defect,
    Protocol,
    ProtocolCode,
    SyncContext,
    ValueType,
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


def read_header_columns_from_file_path(
    file_path: Path,
    config: ExcelDefectClientConfig,
    protocol: Protocol | None = None,
) -> dict[int, str]:
    header_values = _load_header_values(file_path, config, protocol)
    return dict(enumerate(header_values, start=1))


def get_column_mapping_for_config(
    config: ExcelDefectClientConfig, sync_context: SyncContext, protocol: Protocol | None = None
) -> dict[int, list[str]] | None:
    column_mapping: dict[int, list[str]] = {}

    status_column_no = None
    priority_column_no = None
    class_column_no = None

    for control_field in config.control_fields:
        if control_field_names_match(sync_context.statusAttribute, control_field.name):
            status_column_no = control_field.column_number
        if control_field_names_match(sync_context.priorityAttribute, control_field.name):
            priority_column_no = control_field.column_number
        if control_field_names_match(sync_context.classAttribute, control_field.name):
            class_column_no = control_field.column_number

    if _add_missing_control_field_errors(
        sync_context,
        protocol,
        status_column_no=status_column_no,
        priority_column_no=priority_column_no,
        class_column_no=class_column_no,
    ):
        return None

    base_columns = {
        "id": config.id_column_no,
        "title": config.title_column_no,
        "references": config.references_column_no,
        "reporter": config.discoverer_column_no,
        "lastEdited": config.lastedit_column_no,
        "description": config.description_column_no,
        "status": status_column_no,
        "classification": class_column_no,
        "priority": priority_column_no,
    }
    for field_name, column_number in base_columns.items():
        _register_column(column_mapping, column_number, field_name)

    for udf_config in config.udfs:
        _register_column(column_mapping, udf_config.column, udf_config.name)

    return column_mapping


def _add_missing_control_field_errors(
    sync_context: SyncContext,
    protocol: Protocol | None,
    *,
    status_column_no: int | None,
    priority_column_no: int | None,
    class_column_no: int | None,
) -> bool:
    messages: list[str] = []
    required_control_fields = (
        ("status", sync_context.statusAttribute, status_column_no),
        ("priority", sync_context.priorityAttribute, priority_column_no),
        ("classification", sync_context.classAttribute, class_column_no),
    )

    for defect_field, attribute_name, column_number in required_control_fields:
        if not attribute_name or column_number:
            continue
        messages.append(
            f"Cannot import Excel defects: sync attribute '{attribute_name}' for "
            f"'{defect_field}' is not configured in the Excel control fields."
        )

    if not messages:
        return False

    if protocol is None:
        raise ValueError("\n".join(messages))

    for message in messages:
        logger.warning(message)
        protocol.add_general_error(
            message,
            protocol_code=ProtocolCode.IMPORT_ERROR,
        )
    return True


def _register_column(
    column_mapping: dict[int, list[str]],
    column_number: int | None,
    field_name: str,
) -> None:
    if column_number is None or column_number <= 0:
        return
    column_idx = column_number - 1
    column_mapping.setdefault(column_idx, [])
    if field_name not in column_mapping[column_idx]:
        column_mapping[column_idx].append(field_name)


def map_and_rename_columns(
    sync_context: SyncContext,
    config: ExcelDefectClientConfig,
    header: dict[int, str],
    df: pd.DataFrame,
) -> pd.DataFrame:
    column_mapping = get_column_mapping_for_config(config, sync_context)
    if column_mapping is not None:
        rename_map = {
            logical_names[0]: header[idx + 1]
            for idx, logical_names in column_mapping.items()
            if logical_names and idx + 1 in header
        }
        df = df.rename(columns=rename_map)
    return df


def _load_header_values(
    file_path: Path,
    config: ExcelDefectClientConfig,
    protocol: Protocol | None = None,
) -> list[str]:
    suffix = file_path.suffix.lower()

    if suffix == ".xlsx":
        return _load_xlsx_header_values(file_path, config, protocol)

    if suffix == ".xls":
        return _load_xls_header_values(file_path, config, protocol)

    if suffix in (".csv", ".tsv", ".txt"):
        return _load_delimited_header_values(file_path, config)

    raise ValueError(f"Unsupported file format: {file_path.suffix}")


def _load_xlsx_header_values(
    file_path: Path,
    config: ExcelDefectClientConfig,
    protocol: Protocol | None = None,
) -> list[str]:
    header_row_idx = max(config.defects_data_header_line - 1, 0)
    sheet_name = resolve_visible_sheet_name(file_path, config, protocol)
    try:
        workbook = openpyxl.load_workbook(
            file_path,
            read_only=True,
            data_only=True,
            keep_links=False,
        )
    except KeyError as e:
        raise ValueError(
            f"File '{file_path}' does not appear to be a valid xlsx file (it may be corrupted or in"
            "a different format): {e}"
        ) from e
    try:
        worksheet = workbook[sheet_name]
        header_row = next(
            worksheet.iter_rows(
                min_row=header_row_idx + 1,
                max_row=header_row_idx + 1,
                values_only=True,
            ),
            None,
        )
    finally:
        workbook.close()

    if header_row is None:
        _raise_missing_header_row(file_path, config.defects_data_header_line)
    return _normalize_header_values(header_row)


def _load_xls_header_values(
    file_path: Path,
    config: ExcelDefectClientConfig,
    protocol: Protocol | None = None,
) -> list[str]:
    header_row_idx = max(config.defects_data_header_line - 1, 0)
    sheet_name = resolve_visible_sheet_name(file_path, config, protocol)
    workbook = xlrd.open_workbook(str(file_path), on_demand=True)
    try:
        worksheet = workbook.sheet_by_name(sheet_name)
        if header_row_idx >= worksheet.nrows:
            _raise_missing_header_row(file_path, config.defects_data_header_line)
        return _normalize_header_values(list(worksheet.row_values(header_row_idx)))
    finally:
        workbook.release_resources()


def resolve_delimited_separator(file_path: Path, config: ExcelDefectClientConfig) -> str:
    if file_path.suffix.lower() == ".tsv":
        return "\t"
    separator = config.separator or ","
    if len(separator) != 1:
        raise ValueError(f"Unsupported separator '{separator}' for '{file_path.name}'.")
    return separator


def _load_delimited_header_values(
    file_path: Path,
    config: ExcelDefectClientConfig,
) -> list[str]:
    separator = resolve_delimited_separator(file_path, config)

    last_error: UnicodeDecodeError | None = None
    for encoding in ("utf-8-sig", "windows-1252"):
        try:
            return _read_delimited_header_values(
                file_path,
                separator,
                encoding,
                config.defects_data_header_line,
            )
        except UnicodeDecodeError as exc:
            last_error = exc

    if last_error is not None:
        raise last_error

    _raise_missing_header_row(file_path, config.defects_data_header_line)
    return []  # type: ignore[unreachable]


def _read_delimited_header_values(
    file_path: Path,
    separator: str,
    encoding: str,
    header_line: int,
) -> list[str]:
    header_row_idx = max(header_line - 1, 0)
    with file_path.open("r", encoding=encoding, newline="") as handle:
        reader = csv.reader(handle, delimiter=separator)
        for row_index, row in enumerate(reader):
            if row_index == header_row_idx:
                return _normalize_header_values(row)
    _raise_missing_header_row(file_path, header_line)
    return []  # type: ignore[unreachable]


def resolve_visible_sheet_name(
    file_path: Path,
    config: ExcelDefectClientConfig,
    protocol: Protocol | None = None,
) -> str:
    visible_sheets = get_visible_sheets(file_path)
    if not visible_sheets:
        raise ValueError(f"No visible worksheets found in '{file_path.name}'.")
    return resolve_sheet_name(
        (config.worksheet_name or ""),
        visible_sheets,
        file_path.name,
        protocol,
    )


def _raise_missing_header_row(file_path: Path, header_line: int) -> NoReturn:
    raise ValueError(f"Header row {header_line} not found in '{file_path.name}'.")


def _normalize_header_values(values: list[Any] | tuple[Any, ...]) -> list[str]:
    header_values = [coerce_cell_to_string(value) for value in values]
    while header_values and header_values[-1] == "":
        header_values.pop()
    return header_values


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


def get_visible_sheets(file_path: Path) -> list[str]:
    suffix = file_path.suffix.lower()
    if suffix == ".xlsx":
        try:
            xlsx_workbook = openpyxl.load_workbook(
                file_path,
                read_only=True,
                data_only=True,
                keep_links=False,
            )
        except KeyError as e:
            raise ValueError(
                f"File '{file_path}' does not appear to be a valid xlsx file (it may be corrupted"
                f"or in a different format): {e}"
            ) from e
        try:
            return [
                sheet.title for sheet in xlsx_workbook.worksheets if sheet.sheet_state == "visible"
            ]
        finally:
            xlsx_workbook.close()

    if suffix == ".xls":
        with file_path.open("rb") as handle:
            magic_bytes = handle.read(4)
        if magic_bytes == b"PK\x03\x04":
            raise ValueError(
                f"File '{file_path.name}' has a .xls extension but contains xlsx content. "
                "Rename the file to .xlsx or convert it to the legacy .xls format."
            )
        xls_workbook = xlrd.open_workbook(str(file_path), on_demand=True)
        try:
            return [sheet.name for sheet in xls_workbook.sheets() if sheet.visibility == 0]
        finally:
            xls_workbook.release_resources()

    raise ValueError(f"Unsupported Excel file format: '{suffix}'.")


def resolve_sheet_name(
    configured_sheet_name: str | None,
    visible_sheets: list[str],
    file_name: str,
    protocol: Protocol | None = None,
) -> str:
    if not configured_sheet_name:
        return visible_sheets[0]
    if configured_sheet_name in visible_sheets:
        return configured_sheet_name

    warning_message = (
        f"Worksheet '{configured_sheet_name}' was not found or is hidden in '{file_name}'. "
        f"Falling back to '{visible_sheets[0]}'."
    )
    logger.warning(warning_message)
    if protocol is not None:
        protocol.add_general_warning(
            warning_message,
            protocol_code=ProtocolCode.IMPORT_WARNING,
        )
    return visible_sheets[0]


def first_defect_number(config: ExcelDefectClientConfig) -> int:
    """The number the first defect gets when the file carries no id to continue from.

    Only this case consults the setting: a file that already has ids has its own numbering,
    and jumping it to the configured value would renumber a live project. The key was accepted
    but ignored for a long time, so a config may hold any leftover - an unusable value falls
    back to 1 rather than failing the create.
    """
    raw_value = (config.defect_id_starting_value or "").strip()
    if not raw_value:
        return 1
    try:
        return int(raw_value)
    except ValueError:
        logger.warning(
            "Ignoring unusable defect id starting value '%s'; numbering starts at 1.",
            raw_value,
        )
        return 1


def next_defect_id(df: pd.DataFrame, config: ExcelDefectClientConfig) -> str:
    """The id for the next defect created in this file.

    Existing ids are recognised as the prefix, optional whitespace and digits, which is how
    the legacy connector matched them: a file numbered `Bug 0112` keeps counting whether the
    prefix is configured as `Bug ` or as `Bug`.

    Raises:
        ValueError: When the next number no longer fits into the configured digit count.
            Handing out a longer id instead would break the id format the file relies on.
    """
    prefix = config.id_prefix
    id_pattern = re.compile(rf"{re.escape(prefix)}\s*(\d+)")
    numeric_ids = [
        int(match.group(1))
        for id_val in df["id"]
        if (match := id_pattern.fullmatch(str(id_val).strip()))
    ]
    next_number = max(numeric_ids) + 1 if numeric_ids else first_defect_number(config)

    digits = config.defect_id_digit_numbers
    if digits > 0 and next_number > 10**digits - 1:
        raise ValueError(
            f"Cannot create a new defect id: number {next_number} does not fit into the "
            f"configured {digits} digit(s). Raise 'defect_id_digit_numbers' to continue."
        )

    logger.debug("Assigning new defect ID '%s%d' (prefix: '%s')", prefix, next_number, prefix)
    return prefix + str(next_number).rjust(digits, "0")


def add_defect_to_dataframe(
    defect: Defect,
    config: ExcelDefectClientConfig,
    df: pd.DataFrame,
    protocol: Protocol,
) -> pd.DataFrame:
    defect_id = next_defect_id(df, config)

    defect_info_data_frame = create_defect_data_frame(defect, config, defect_id, protocol)

    return pd.concat([df, defect_info_data_frame], ignore_index=True)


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
            "lastEdited": [_format_last_edited(defect.lastEdited, config)],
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


def _format_last_edited(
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


def duplicated_ids(df: pd.DataFrame) -> set[str]:
    """Ids carried by more than one row, which therefore identify no single defect."""
    if "id" not in df.columns:
        return set()
    ids = df["id"].astype(str).str.strip()
    populated = ids[ids != ""]
    return set(populated[populated.duplicated(keep=False)])


def describe_duplicated_id_rows(
    df: pd.DataFrame,
    config: ExcelDefectClientConfig,
) -> dict[str, str]:
    """For each ambiguous id, the phrase naming the file rows that carry it.

    Callers prefix the action they are refusing, so the same wording serves an import that
    skips the defect and an update that declines to guess which row to write. Row numbers come
    from the frame's position, which is what the file layout stays aligned to.
    """
    max_displayed_rows = 10
    first_data_file_row = config.defects_data_starting_line
    values = [str(value).strip() for value in df["id"]] if "id" in df.columns else []

    locations: dict[str, str] = {}
    for duplicate_id in sorted(duplicated_ids(df)):
        rows = [
            str(first_data_file_row + position)
            for position, value in enumerate(values)
            if value == duplicate_id
        ]
        overflow = len(rows) - max_displayed_rows
        suffix = f" (and {overflow} more)" if overflow > 0 else ""
        locations[duplicate_id] = (
            f"the same id is used at rows {', '.join(rows[:max_displayed_rows])}{suffix}"
        )
    return locations


def describe_ambiguous_id(
    df: pd.DataFrame,
    config: ExcelDefectClientConfig,
    defect_id: str,
) -> str:
    """Where an id occurs, worded for a caller that is declining to act on it."""
    location = describe_duplicated_id_rows(df, config).get(
        defect_id, "the same id is used by more than one row"
    )
    return f"{location}. Remove the duplicate rows and synchronize again."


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


def boolean_udf_labels(udf: UserDefiendAttributes) -> tuple[str, str]:
    """The cell contents standing for true and false, `true`/`false` unless configured."""
    return udf.trueValue or "true", udf.falseValue or "false"


def logical_field_names(sync_context: SyncContext) -> dict[str, str]:
    """Map each configured sync attribute name to the logical defect field it feeds."""
    mapping = {
        sync_context.statusAttribute: "status",
        sync_context.priorityAttribute: "priority",
        sync_context.classAttribute: "classification",
    }
    return {name: logical for name, logical in mapping.items() if name is not None}


def logical_field_for(control_field_name: str, sync_context: SyncContext) -> str | None:
    """The logical defect field a control field feeds under this sync context, if any."""
    for attribute, logical in logical_field_names(sync_context).items():
        if control_field_names_match(attribute, control_field_name):
            return logical
    return None


def defect_id_pattern(config: ExcelDefectClientConfig) -> re.Pattern[str]:
    """A valid defect id, as the legacy connector checked it: prefix, spaces, exact digit count.

    The number is the first group.
    """
    digits = config.defect_id_digit_numbers
    number = rf"\d{{{digits}}}" if digits > 0 else r"\d+"
    return re.compile(rf"{re.escape(config.id_prefix)}\s*({number})")


def check_imported_row(
    row: pd.Series,
    config: ExcelDefectClientConfig,
    sync_context: SyncContext,
    row_number: int,
    first_number: int,
) -> tuple[str | None, str | None]:
    """Check a row before it is imported, as the legacy connector did.

    Returns `(error, warning)`. A row with an error is not imported: an id that does not
    follow the configured format, or a status, priority or classification outside the values
    of its control field, would otherwise reach TestBench as if it were valid - the connector
    rejected such rows with `IMPORT_ERROR`. The warning is for an id numbered below the
    starting value, which the connector imported but pointed out.
    """
    defect_id = row_value(row, "id")
    match = defect_id_pattern(config).fullmatch(defect_id)
    if match is None:
        digits = config.defect_id_digit_numbers
        number = f"{digits} digit(s)" if digits > 0 else "a number"
        return (
            f"Skipping row {row_number}: defect id '{defect_id}' is not "
            f"'{config.id_prefix}' followed by {number}.",
            None,
        )

    for control_field in config.control_fields:
        logical = logical_field_for(control_field.name, sync_context)
        if logical is None or not control_field.values:
            continue
        value = row_value(row, logical)
        if value not in control_field.values:
            allowed = ", ".join(control_field.values)
            return (
                f"Skipping defect '{defect_id}' at row {row_number}: '{value}' is not a value "
                f"of control field '{control_field.name}' ({allowed}).",
                None,
            )

    if int(match.group(1)) < first_number:
        return (
            None,
            f"Defect '{defect_id}' at row {row_number} is numbered below the starting value "
            f"{first_number}.",
        )
    return None, None


def check_user_defined_fields(
    defect: Defect,
    config: ExcelDefectClientConfig,
    defect_id: str,
    protocol: Protocol,
    current_row: pd.Series | None = None,
) -> bool:
    """Check the attributes TestBench sends before they are written; False stops the write.

    - An attribute the configuration does not know has no column. The rest of the defect is
      written; a warning says the attribute was not.
    - A required text attribute - `required` in the configuration, or marked as a must
      field by TestBench - must end up with a value. One sent without a value keeps the cell
      on update (*current_row*), so that cell counts; on create there is none. The legacy
      connector refused such a defect, and so does this.
    """
    known = {udf.name: udf for udf in config.udfs}
    for field in defect.userDefinedFields or []:
        udf = known.get(field.name)
        if udf is None:
            protocol.add_warning(
                key=defect_id,
                message=(
                    f"Attribute '{field.name}' is not configured for the Excel client, so it "
                    "was not written."
                ),
                protocol_code=ProtocolCode.INVALID_ATTRIBUTES,
            )
            continue
        if udf.type is not ValueType.STRING or not (udf.required or field.mustField):
            continue
        value = field.value
        if value is None and current_row is not None:
            value = row_value(current_row, udf.name)
        if value is None or not value.strip():
            protocol.add_error(
                key=defect_id,
                message=(
                    f"Attribute '{field.name}' of defect '{defect_id}' is required but has no "
                    "value."
                ),
                protocol_code=ProtocolCode.INVALID_ATTRIBUTES,
            )
            return False
    return True


def validate_control_fields(
    defect: Defect,
    config: ExcelDefectClientConfig,
    sync_context: SyncContext,
    protocol: Protocol,
) -> bool:
    logical_names = logical_field_names(sync_context)
    validated: set[str] = set()

    for control_field in config.control_fields:
        logical = logical_field_for(control_field.name, sync_context)
        if logical is None:
            continue
        value = getattr(defect, logical)
        # A control field without values accepts any value, as documented; `values=[]` is
        # also the default, so without this check it refused every create and update.
        if control_field.values and value not in control_field.values:
            protocol.add_error(
                key=control_field.name,
                message=(
                    f"Value '{value}' is not a valid option for control field "
                    f"'{control_field.name}'. Allowed values: {control_field.values}."
                ),
                protocol_code=ProtocolCode.PUBLISH_ERROR,
            )
            return False
        validated.add(logical)

    missing_attributes = {
        attribute for attribute, logical in logical_names.items() if logical not in validated
    }
    if missing_attributes:
        # Without this the caller aborts with an empty protocol, leaving TestBench to report
        # a failed defect with no reason attached.
        for attribute_name in sorted(missing_attributes):
            message = (
                f"Sync attribute '{attribute_name}' is not configured as a control field in "
                "the Excel client configuration."
            )
            logger.warning(message)
            protocol.add_error(
                key=attribute_name,
                message=message,
                protocol_code=ProtocolCode.PUBLISH_ERROR,
            )
        return False

    return True


def _check_transitions_for_field(  # noqa
    transitions: list[Transition],
    df: pd.DataFrame,
    defect: Defect,
    logical_name: str,
    display_name: str,
    protocol: Protocol,
) -> bool:
    if logical_name not in df.columns:
        return True
    current_value = df[logical_name].values[0]
    new_value = getattr(defect, logical_name)
    if new_value == current_value:
        return True
    if any(
        transition.from_state == current_value and transition.to_state == new_value
        for transition in transitions
    ):
        return True
    # An error, not a warning: the update is refused, and a refusal reported as a mere
    # warning leaves TestBench believing the defect was published.
    defect_id = str(df["id"].values[0]) if "id" in df.columns else str(new_value)
    protocol.add_error(
        key=defect_id,
        message=(
            f"No valid transition from '{current_value}' to '{new_value}' is configured "
            f"for control field '{display_name}'."
        ),
        protocol_code=ProtocolCode.INVALID_ATTRIBUTES,
    )
    return False


def check_defect_transitions(
    defect: Defect,
    df: pd.DataFrame,
    config: ExcelDefectClientConfig,
    sync_context: SyncContext,
    protocol: Protocol,
) -> bool:
    status_has_own_transitions = False

    for control_field in config.control_fields:
        logical_name = logical_field_for(control_field.name, sync_context)
        if logical_name is None or not control_field.transitions:
            continue
        if logical_name == "status":
            status_has_own_transitions = True
        if not _check_transitions_for_field(
            control_field.transitions,
            df,
            defect,
            logical_name,
            control_field.name,
            protocol,
        ):
            return False

    if not status_has_own_transitions and config.transitions:
        # Deprecated top-level list: status only, kept for configs written before
        # transitions moved inside the control field.
        return _check_transitions_for_field(
            config.transitions, df, defect, "status", "status", protocol
        )

    return True
