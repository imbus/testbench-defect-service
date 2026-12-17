"""Checks a row must pass to be imported, and a defect from TestBench to be written."""

import pandas as pd

from testbench_defect_service.clients.excel.config import (
    ExcelDefectClientConfig,
    Transition,
    control_field_names_match,
)
from testbench_defect_service.clients.excel.ids import (
    defect_id_pattern,
)
from testbench_defect_service.clients.excel.utils import (
    row_value,
)
from testbench_defect_service.log import logger
from testbench_defect_service.models.defects import (
    Defect,
    Protocol,
    ProtocolCode,
    SyncContext,
    ValueType,
)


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
      connector refused such a defect, and so does this. One error names every such
      attribute and why it is required, so a single sync shows all that is missing.
    """
    known = {udf.name: udf for udf in config.udfs}
    missing: list[str] = []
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
            reason = (
                "required in the Excel client configuration"
                if udf.required
                else "a must field in TestBench"
            )
            missing.append(f"'{field.name}' ({reason})")
    if not missing:
        return True
    attributes = "Required attribute" if len(missing) == 1 else "Required attributes"
    verb = "has" if len(missing) == 1 else "have"
    protocol.add_error(
        key=defect_id,
        message=(
            f"Defect '{defect_id}' was not written to the Excel file. {attributes} "
            f"{', '.join(missing)} {verb} no value. Fill in the value in TestBench and "
            "synchronize again."
        ),
        protocol_code=ProtocolCode.INVALID_ATTRIBUTES,
    )
    return False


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


def _check_transitions_for_field(  # noqa: PLR0913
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
