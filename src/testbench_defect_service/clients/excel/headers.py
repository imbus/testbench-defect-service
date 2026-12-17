"""Map the configured columns onto a file's header and pick the worksheet to read."""

from pathlib import Path

import openpyxl
import xlrd

from testbench_defect_service.clients.excel.config import (
    ExcelDefectClientConfig,
    control_field_names_match,
)
from testbench_defect_service.log import logger
from testbench_defect_service.models.defects import (
    Protocol,
    ProtocolCode,
    SyncContext,
)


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


def resolve_delimited_separator(file_path: Path, config: ExcelDefectClientConfig) -> str:
    if file_path.suffix.lower() == ".tsv":
        return "\t"
    separator = config.separator or ","
    if len(separator) != 1:
        raise ValueError(f"Unsupported separator '{separator}' for '{file_path.name}'.")
    return separator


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
