import re
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

from testbench_defect_service.clients.excel.date_format import parse_date_pattern
from testbench_defect_service.log import logger
from testbench_defect_service.models.config import PhaseCommands
from testbench_defect_service.models.defects import ValueType

#: The legacy `.properties` keys that `_normalize_legacy_excel_config` below reads, as
#: opposed to the scalar keys a field's own `validation_alias` reads. Whoever wants to know
#: which legacy keys this model understands - the `migrate` command, reporting the ones it
#: could not carry over - cannot see these on the model, so they are named here instead.
LEGACY_COMPOSITE_KEY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"controlFields"),
    re.compile(r".+\.columnNo"),
    re.compile(r".+\.value"),
    re.compile(r".+\.transition\d+"),
    re.compile(r".+\.transition\.number"),
    re.compile(r"udf\.attr\.number"),
    re.compile(r"udf\.attr\d+\..+"),
    re.compile(r"status\.controlfield\.name"),
    re.compile(r"(?:presync|postsync)\.(?:scheduled|manual|partial)\.command"),
)

_LEGACY_COMMAND_KEY = re.compile(r"(presync|postsync)\.(scheduled|manual|partial)\.command")
_LEGACY_STATUS_FIELD_KEY = "status.controlfield.name"

#: The DMProxy connector's sample configuration names the classification control field
#: `class`; this service's own examples say `classification`. A TestBench project stores
#: whichever name it was set up with, so the two are treated as one when a sync attribute is
#: matched to a control field - the field keeps the name it was configured with.
_CLASS_FIELD_NAMES = frozenset({"class", "classification"})


def control_field_names_match(attribute: str | None, field_name: str) -> bool:
    """Whether a sync attribute sent by TestBench addresses the control field *field_name*."""
    if attribute is None:
        return False
    if attribute == field_name:
        return True
    return attribute in _CLASS_FIELD_NAMES and field_name in _CLASS_FIELD_NAMES


def _legacy_list_separator(data: dict[str, Any]) -> str:
    """The character the legacy connector split `controlFields` and `<field>.value` at.

    That was `separator` - the same key that separates the columns of a delimited file - and
    a comma only where it is not set. Splitting at a comma regardless left a file with
    `separator=;` without a single control field.
    """
    separator = data.get("separator")
    return separator if isinstance(separator, str) and separator else ","


def _split_legacy_list(raw_value: Any, separator: str = ",") -> list[str]:
    if raw_value is None:
        return []
    if isinstance(raw_value, list):
        return [str(item).strip() for item in raw_value if str(item).strip()]
    return [part.strip() for part in str(raw_value).split(separator) if part.strip()]


def check_date_format(value: str | None) -> str | None:
    """Reject a `SimpleDateFormat` pattern that cannot be translated, when it is configured.

    Unknown letters used to pass through untranslated and ended up as text in every date
    written.
    """
    if value:
        parse_date_pattern(value)
    return value


def normalize_file_type(value: Any) -> str | None:
    """Spell a file type the way `file_type` stores it: lower case, with a leading dot."""
    if value is None:
        return None
    normalized = str(value).strip().lower()
    if not normalized:
        return None
    if not normalized.startswith("."):
        normalized = f".{normalized}"
    return normalized


#: The file types the client reads. Only `.xls` cannot be written - see `xls_access_problem`.
FileType = Literal[".xlsx", ".xls", ".csv", ".tsv", ".txt"]
LEGACY_XLS = ".xls"

#: Validation context key for a config merged from the global one and a project's overrides.
EFFECTIVE_CONFIG = "effective_config"


def access_label(file_type: str | None, readonly: bool) -> str | None:
    """How the startup summary describes a read-only Excel source, or None if it is writable."""
    if file_type == LEGACY_XLS:
        return "read-only (.xls)"
    return "read-only" if readonly else None


def change_timestamps_problem(
    global_column: int, project_column: int | None, where: str
) -> str | None:
    """Why *project_column* cannot override `lastedit_column_no`, or None when it can.

    TestBench asks once, for the whole client, whether defects carry change timestamps
    (`supports_changes_timestamps`). A project may move the column, but it may not switch
    the timestamps on or off: a project without a column would get the current time on
    every sync and win over every change made in TestBench, and a project with one would
    have its dates ignored.
    """
    if project_column is None or (project_column > 0) == (global_column > 0):
        return None
    switch = "off" if global_column > 0 else "on"
    return (
        f"{where}: lastedit_column_no = {project_column} would switch change timestamps "
        f"{switch}, but they are set for the whole client (lastedit_column_no = "
        f"{global_column}). A project can move the column, not switch the timestamps "
        "on or off; change lastedit_column_no in client_config instead."
    )


def xls_access_problem(file_type: str | None, readonly: bool | None, where: str) -> str | None:
    """Why *file_type* with *readonly* cannot be used, or None when it can.

    A `.xls` workbook can only be read. That is acceptable, but only as a choice someone
    made: TestBench then never writes back, which a configuration converted from the legacy
    connector - which did write `.xls` files - must not turn into unnoticed. *readonly* is
    None when no configuration layer set it, which is not that choice.
    """
    if file_type != LEGACY_XLS:
        return None
    convert = (
        "convert the workbook with `testbench-defect-service migrate workbook <folder> "
        "--config <config file>`, which also sets file_type to '.xlsx'"
    )
    if readonly is None:
        return (
            f"{where}: file_type '.xls' needs an explicit decision, because .xls workbooks "
            "can only be read. Either set readonly = true (Excel stays the leading side and "
            f"TestBench changes are not written back), or {convert} to sync both ways."
        )
    if not readonly:
        return (
            f"{where}: readonly = false, but .xls workbooks cannot be written. Set "
            f"readonly = true, or {convert}."
        )
    return None


def _normalize_control_field_name(name: str) -> str:
    """Trim the name and nothing else.

    The name is what TestBench is shown and what it sends back as the sync attribute, so it
    must stay the one from the configuration. Rewriting `class` to `classification` here
    broke every TestBench project still set up against the legacy connector's `class`.
    """
    return name.strip()


def _parse_legacy_control_fields(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Build the control fields `controlFields` lists.

    Raises:
        ValueError: When a listed field has no `<name>.columnNo`. The legacy connector
            refused to start then; dropping the field instead lost it without a word.
    """
    separator = _legacy_list_separator(data)
    result: list[dict[str, Any]] = []
    for raw_name in _split_legacy_list(data.get("controlFields"), separator):
        column_number = data.get(f"{raw_name}.columnNo")
        if column_number in (None, ""):
            hint = ""
            if separator != "," and "," in raw_name:
                hint = (
                    f" controlFields is split at the separator '{separator}', as the legacy "
                    "connector split it, not at ','."
                )
            raise ValueError(
                f"Control field '{raw_name}' is listed in controlFields, but "
                f"'{raw_name}.columnNo' is not set.{hint}"
            )
        result.append(
            {
                "name": _normalize_control_field_name(raw_name),
                "column_number": column_number,
                "values": _split_legacy_list(data.get(f"{raw_name}.value"), separator),
            }
        )
    return result


def _parse_legacy_transitions(data: dict[str, Any]) -> dict[str, list[str]]:
    """Collect `<prefix>.transitionN` values by prefix, unsplit.

    Where `New-In-Progress` divides depends on the states of the control field the group
    belongs to, which is only known once the group is attached - see
    `_split_legacy_transition`.
    """
    result: dict[str, list[str]] = {}
    for key in sorted(data):
        if key.endswith(".transition.number"):
            continue
        match = re.fullmatch(r"(.+)\.transition\d+", key)
        if not match:
            continue
        field_name = _normalize_control_field_name(match.group(1))
        result.setdefault(field_name, []).append(str(data[key]).strip())
    return result


def _split_legacy_transition(raw: str, prefix: str, values: list[Any]) -> dict[str, str]:
    """Split a legacy `<from>-<to>` transition, where state names may contain `-` too.

    The connector read `New.transition1=New-In-Progress` as leading away from `New`, the
    state the key names, and took the rest as the target. A group keyed by the control field
    (`status.transition1`) names no state, so it is split where both sides are states of the
    field. Splitting at the first `-` turned `In-Progress-Done` into `In` -> `Progress-Done`.

    Raises:
        ValueError: When no split, or more than one, gives two states of the field.
    """
    states = {str(value) for value in values}
    if prefix in states and raw.startswith(f"{prefix}-"):
        return {"from_state": prefix, "to_state": raw[len(prefix) + 1 :].strip()}

    splits = [
        (raw[:index].strip(), raw[index + 1 :].strip())
        for index, char in enumerate(raw)
        if char == "-"
    ]
    if states:
        splits = [split for split in splits if split[0] in states and split[1] in states]
    if len(splits) == 1:
        from_state, to_state = splits[0]
        return {"from_state": from_state, "to_state": to_state}

    location = f"Transition '{raw}' ({prefix}.transitionN)"
    if not splits:
        expected = "two of its states" if states else "two states"
        raise ValueError(f"{location} is not '<from>-<to>' with {expected} on either side.")
    raise ValueError(
        f"{location} can be read as more than one '<from>-<to>' pair. Rename the states, or "
        "key the transitions by the state they leave: '<from>.transition1=<from>-<to>'."
    )


def _control_field_owning_state(control_fields: list[dict[str, Any]], state: str) -> int | None:
    """Return the index of the first control field that lists *state* among its values."""
    for index, field in enumerate(control_fields):
        if any(str(value) == state for value in field.get("values") or []):
            return index
    return None


def _index_of_control_field(control_fields: list[dict[str, Any]], name: str | None) -> int | None:
    """Return the index of the control field called *name*, if there is one."""
    if not name:
        return None
    for index, field in enumerate(control_fields):
        field_name = _normalize_control_field_name(str(field.get("name", "")))
        if field_name and control_field_names_match(name, field_name):
            return index
    return None


def _attach_legacy_transitions(
    normalized: dict[str, Any],
    legacy_transitions: dict[str, list[str]],
    status_field_name: str | None = None,
) -> None:
    """Attach each legacy transition group to the control field it belongs to.

    A group's key prefix is either the control field itself (`status.transition1`) or the
    state the transitions lead away from (`New.transition1=New-InProgress`, the spelling the
    DMProxy connector ships). State-keyed groups therefore all land on the same control
    field and have to accumulate; a field that already declares `transitions` explicitly
    keeps them.

    A state-keyed group goes to the field `status.controlfield.name` names when that field
    lists the state, which is the only place the connector looked. Without that key it goes
    to the first field listing the state.
    """
    control_fields = [
        field for field in normalized.get("control_fields") or [] if isinstance(field, dict)
    ]
    status_index = _index_of_control_field(control_fields, status_field_name)

    collected: dict[int, list[dict[str, str]]] = {}
    for prefix, transitions in legacy_transitions.items():
        index = _index_of_control_field(control_fields, prefix)
        if index is None and status_index is not None:
            status_values = control_fields[status_index].get("values") or []
            if any(str(value) == prefix for value in status_values):
                index = status_index
        if index is None:
            index = _control_field_owning_state(control_fields, prefix)
        if index is None:
            logger.warning(
                "Ignoring legacy transitions for '%s': neither a control field nor a value of one.",
                prefix,
            )
            continue
        if control_fields[index].get("transitions"):
            continue
        values = control_fields[index].get("values") or []
        collected.setdefault(index, []).extend(
            _split_legacy_transition(raw, prefix, values) for raw in transitions
        )

    for index, split_transitions in collected.items():
        control_fields[index]["transitions"] = split_transitions


def _parse_legacy_udfs(data: dict[str, Any]) -> list[dict[str, Any]]:
    indices: set[int] = set()
    udf_count = data.get("udf.attr.number")
    if udf_count not in (None, ""):
        with suppress(ValueError):
            indices.update(range(1, int(str(udf_count)) + 1))

    for key in data:
        match = re.fullmatch(r"udf\.attr(\d+)\..+", key)
        if match:
            indices.add(int(match.group(1)))

    result: list[dict[str, Any]] = []
    for idx in sorted(indices):
        prefix = f"udf.attr{idx}"
        name = data.get(f"{prefix}.name")
        column = data.get(f"{prefix}.column")
        if name in (None, "") or column in (None, ""):
            continue
        result.append(
            {
                "name": name,
                "column": column,
                "type": data.get(f"{prefix}.type", ValueType.STRING),
                "required": data.get(f"{prefix}.required", False),
                "value": data.get(f"{prefix}.value"),
                "trueValue": data.get(f"{prefix}.trueValue"),
                "falseValue": data.get(f"{prefix}.falseValue") or data.get(f"{prefix}.falsevalue"),
            }
        )
    return result


def is_sync_hook_key(key: str) -> bool:
    """Whether *key* configures a sync hook, as `commands` or as a legacy `presync.*` key."""
    return key == "commands" or key.lower().startswith(("presync.", "postsync."))


def _parse_legacy_commands(data: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Collect `presync.<type>.command` / `postsync.<type>.command` into a `commands` table.

    The value stays the command line the connector ran, arguments and `%1` included;
    `execute_sync_hook` is what splits it and fills in the defect file.
    """
    commands: dict[str, dict[str, str]] = {}
    for key, value in data.items():
        match = _LEGACY_COMMAND_KEY.fullmatch(str(key))
        if not match or value in (None, ""):
            continue
        command = str(value).strip()
        if command:
            commands.setdefault(match.group(1), {})[match.group(2)] = command
    return commands


def _normalize_legacy_excel_config(data: dict[str, Any]) -> dict[str, Any]:
    """Fold legacy `.properties` *structures* into their modern shape.

    Only the composite keys need work here - the ones where several flat properties become one
    nested model (control fields, transitions, UDFs, sync commands). Legacy *scalar* keys are
    handled by the `validation_alias=AliasChoices(<modern>, <legacy>)` on each field, on both
    `ExcelDefectClientConfig` and `ProjectConfig`, so they need no remapping. `TestLegacyScalarKeys`
    pins every documented scalar key against those aliases.
    """
    normalized = dict(data)

    if "control_fields" not in normalized:
        control_fields = _parse_legacy_control_fields(data)
        if control_fields:
            normalized["control_fields"] = control_fields

    legacy_transitions = _parse_legacy_transitions(data)
    if legacy_transitions:
        if "transitions" in normalized:
            logger.warning(
                "Ignoring legacy transitions for %s: a top-level 'transitions' list is present.",
                ", ".join(sorted(legacy_transitions)),
            )
        else:
            status_field_name = data.get(_LEGACY_STATUS_FIELD_KEY)
            _attach_legacy_transitions(
                normalized,
                legacy_transitions,
                str(status_field_name).strip() if status_field_name else None,
            )

    if "udfs" not in normalized:
        udfs = _parse_legacy_udfs(data)
        if udfs:
            normalized["udfs"] = udfs

    if "commands" not in normalized:
        commands = _parse_legacy_commands(data)
        if commands:
            normalized["commands"] = commands

    return normalized


class LegacyExcelConfigMixin:
    """Fold the legacy composite `.properties` keys before either model validates.

    Both the global config and a project block can arrive in the old flat spelling - a project
    reads its own `<Project>.properties` file, which is precisely where that spelling survives.
    Leaving this off `ProjectConfig` meant `extra="ignore"` swallowed `controlFields`,
    `*.transitionN` and `udf.attrN.*`, and the project silently kept the global values.
    """

    @model_validator(mode="before")
    @classmethod
    def normalize_legacy_properties(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        return _normalize_legacy_excel_config(data)


#: Shared by the global config and the per-project override.
_ESCAPE_FORMULAS_DESCRIPTION = (
    "Prefix a value written to a CSV/TSV/TXT file with ' when it starts with = + - @, a tab or "
    "a carriage return, so Excel does not run it as a formula when it opens the file. The "
    "prefix is removed again when the file is read. .xlsx files are always safe: their text "
    "cells are written as text."
)


DeleteMode = Literal["clear", "remove"]
_DELETE_MODE_DESCRIPTION = (
    "How a delete changes an .xlsx workbook. 'clear' empties the defect's row and leaves it in "
    "place, so formulas, merged cells and references to the rows below keep pointing at the "
    "right rows. 'remove' takes the row out and moves the rows below it up, which openpyxl "
    "does without adjusting any of those. CSV, TSV and TXT files always lose the row."
)


class Transition(BaseModel):
    from_state: str
    to_state: str


class ControlFields(BaseModel):
    name: str = Field(description="Control field name (e.g. 'status', 'severity')")
    column_number: int = Field(description="Column number in the Excel file for this field")
    values: list[str] = Field(
        default_factory=list, description="Allowed values for this control field (comma-separated)"
    )
    transitions: list[Transition] = Field(
        default_factory=list,
        description="Allowed state transitions for this control field",
        json_schema_extra={
            "item_label": "State Transition",
            "item_summary": "{from_state} → {to_state}",
            # With values configured, the wizard ticks the allowed changes per value.
            "wizard_state_matrix": {"states_field": "values"},
            "add_prompt": "Would you like to add a state transition for this control field?",
            "add_another_prompt": "Add another state transition for this control field?",
        },
    )

    @field_validator("name", mode="before")
    @classmethod
    def normalize_name(cls, value: Any) -> str:
        return _normalize_control_field_name(str(value))

    @model_validator(mode="after")
    def check_transitions_against_values(self) -> "ControlFields":
        if not self.values:
            return self
        for transition in self.transitions:
            for role, state in (
                ("from_state", transition.from_state),
                ("to_state", transition.to_state),
            ):
                if state not in self.values:
                    raise ValueError(
                        f"control field '{self.name}': transition {role} '{state}' is not "
                        f"one of its values ({', '.join(self.values)})"
                    )
        return self


class UserDefinedAttributeConfig(BaseModel):
    name: str = Field(description="Name of the user-defined attribute")
    column: int = Field(description="Column number in the Excel file for this attribute")
    type: ValueType = Field(description="Value type of this attribute")
    required: bool = Field(default=False, description="Whether this attribute is mandatory")
    value: str | None = Field(
        default=None,
        description="Fixed default value for this attribute",
        json_schema_extra={
            "skip_if_wizard": True,
        },
    )
    trueValue: str | None = Field(
        default=None,
        description="Cell content that represents 'true'",
        json_schema_extra={"depends_on": {"type": ValueType.BOOLEAN.value}},
    )
    falseValue: str | None = Field(
        default=None,
        validation_alias=AliasChoices("falseValue", "falsevalue"),
        description="Cell content that represents 'false'",
        json_schema_extra={"depends_on": {"type": ValueType.BOOLEAN.value}},
    )

    @field_validator("type", mode="before")
    @classmethod
    def normalize_type(cls, value: Any) -> ValueType | Any:
        if value in (ValueType.STRING, "STRING", "string", 0, "0"):
            return ValueType.STRING
        if value in (ValueType.BOOLEAN, "BOOLEAN", "boolean", 2, "2"):
            return ValueType.BOOLEAN
        return value


@dataclass(frozen=True)
class _SettingSpec:
    aliases: tuple[str, ...]
    description: str | None
    extra: dict[str, Any] | None = None


#: Alias spellings and descriptions of every setting a project can override. The global config
#: and `ProjectConfig` take them from here, so a legacy spelling added for one reaches the other.
_SETTINGS: dict[str, _SettingSpec] = {
    "readonly": _SettingSpec(("readOnly",), "Whether TestBench may not write to the defect file."),
    "worksheet_name": _SettingSpec(
        ("worksheetName",), "Name of the worksheet in the Excel file that holds the defects."
    ),
    "file_type": _SettingSpec(
        ("fileType",),
        "Type of the defect file: '.xlsx', '.xls', '.csv', '.tsv' or '.txt'. "
        "'.xls' can only be read and needs readonly = true.",
    ),
    "simple_date_format": _SettingSpec(
        ("simpleDateFormat",),
        "Java SimpleDateFormat pattern of the dates in the file (e.g., 'yyyy-MM-dd').",
    ),
    "defects_data_header_line": _SettingSpec(
        ("defects.header.line",),
        "Line number in the Excel file where the table header is located.",
    ),
    "defects_data_starting_line": _SettingSpec(
        ("defects.data.startingLine",),
        "Line number in the Excel file where the defect data starts.",
    ),
    "separator": _SettingSpec(
        (), "Character used to separate values in the file (e.g., ',', ';', '\\t')."
    ),
    "escape_formulas": _SettingSpec(
        ("escapeFormulas",), _ESCAPE_FORMULAS_DESCRIPTION, {"skip_if_wizard": True}
    ),
    "delete_mode": _SettingSpec(
        ("deleteMode",), _DELETE_MODE_DESCRIPTION, {"skip_if_wizard": True}
    ),
    "control_fields": _SettingSpec((), "List of control fields.", {"item_label": "Control Field"}),
    "id_column_no": _SettingSpec(
        ("defect.id.columnNo",), "Column number in the Excel file that contains the defect ID."
    ),
    "title_column_no": _SettingSpec(
        ("defect.title.columnNo",),
        "Column number in the Excel file that contains the defect title.",
    ),
    "references_column_no": _SettingSpec(
        ("defect.references.columnNo",),
        "Column number in the Excel file that contains the defect references.",
    ),
    "discoverer_column_no": _SettingSpec(
        ("defect.discoverer.columnNo",),
        "Column number in the Excel file that contains the defect discoverer.",
    ),
    "lastedit_column_no": _SettingSpec(
        # The second spelling shipped in the DMProxy connector's own `.properties` files.
        ("defect.lastedit.columnNo", "defect.lastedited.columnNo"),
        "Column number in the Excel file that contains the defect last edit.",
    ),
    "description_column_no": _SettingSpec(
        ("defect.description.columnNo",),
        "Column number in the Excel file that contains the defect description.",
    ),
    "references_separator": _SettingSpec(
        ("defect.references.separator",),
        "Character used to separate multiple references in the references column.",
    ),
    "attributes": _SettingSpec((), "Fields from Excel to display in the extended defect view."),
    "id_prefix": _SettingSpec(("defect.id.prefix",), "Prefix used for defect IDs."),
    "defect_id_starting_value": _SettingSpec(
        ("defect.id.startingValue",), "Starting value for defect IDs."
    ),
    "defect_id_digit_numbers": _SettingSpec(
        ("defect.id.digitNumber",), "Number of digits for defect IDs."
    ),
    "transitions": _SettingSpec(
        (),
        "Deprecated state transitions, kept for legacy configurations. "
        "Configure transitions on the 'status' control field instead.",
        {"skip_if_wizard": True},
    ),
    "udfs": _SettingSpec(
        (),
        "List of user-defined attributes for defects.",
        {"item_label": "User-Defined Attribute"},
    ),
    "commands": _SettingSpec((), "Sync hook scripts (run before and after a sync)"),
    "buffer_cleanup_interval_minutes": _SettingSpec(
        ("bufferCleanupIntervalMinutes",), "Interval in minutes for cleaning up the buffer."
    ),
    "buffer_max_age_minutes": _SettingSpec(
        ("bufferMaxAgeMinutes",), "Maximum age in minutes of a buffered file."
    ),
    "buffer_max_size_mib": _SettingSpec(
        ("bufferMaxSizeMiB",), "Maximum size in MiB of the buffer."
    ),
}


def _setting(name: str, default: Any = None, **kwargs: Any) -> Any:
    """The `Field` of setting *name*, with the aliases and description from `_SETTINGS`."""
    spec = _SETTINGS[name]
    if spec.aliases:
        kwargs["validation_alias"] = AliasChoices(name, *spec.aliases)
    if spec.extra:
        kwargs["json_schema_extra"] = spec.extra
    if "default_factory" not in kwargs:
        kwargs["default"] = default
    return Field(description=spec.description, **kwargs)


def _transition_pairs(transitions: list[Any], values: list[str]) -> list[dict[str, str]]:
    """*transitions* as dicts, keeping those between *values* (all, without values)."""
    pairs = []
    for transition in transitions:
        item = transition.model_dump() if isinstance(transition, BaseModel) else transition
        if not isinstance(item, dict):
            continue
        from_state, to_state = item.get("from_state"), item.get("to_state")
        if not from_state or not to_state:
            continue
        if values and (from_state not in values or to_state not in values):
            continue
        pairs.append({"from_state": from_state, "to_state": to_state})
    return pairs


def _with_status_transitions(control_fields: Any, transitions: list[Any]) -> Any:
    """*control_fields* with *transitions* given to a 'status' field that has none.

    Only transitions between values of that field are given: the field would refuse others.
    """
    if not isinstance(control_fields, list) or not transitions:
        return control_fields
    return [
        {**field, "transitions": _transition_pairs(transitions, field.get("values") or [])}
        if isinstance(field, dict)
        and field.get("name") == "status"
        and not field.get("transitions")
        else field
        for field in control_fields
    ]


class _ExcelSettings(BaseModel, LegacyExcelConfigMixin):
    """What the global config and a project override share: parsing and checks."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    @field_validator("file_type", mode="before", check_fields=False)
    @classmethod
    def _normalize_file_type_field(cls, value: Any) -> str | None:
        return normalize_file_type(value)

    @field_validator("simple_date_format", check_fields=False)
    @classmethod
    def _check_simple_date_format(cls, value: str | None) -> str | None:
        return check_date_format(value)


class ProjectConfig(_ExcelSettings):
    """Overrides for one project. Every field defaults to None: a key left unset falls through
    to the global config (see `ExcelDefectClient._get_effective_config`)."""

    readonly: bool | None = _setting("readonly")
    worksheet_name: str | None = _setting("worksheet_name")
    file_type: FileType | None = _setting("file_type")
    simple_date_format: str | None = _setting("simple_date_format")
    defects_data_header_line: int | None = _setting("defects_data_header_line")
    defects_data_starting_line: int | None = _setting("defects_data_starting_line")
    separator: str | None = _setting("separator")
    escape_formulas: bool | None = _setting("escape_formulas")
    delete_mode: DeleteMode | None = _setting("delete_mode")
    control_fields: list[ControlFields] | None = _setting("control_fields")
    id_column_no: int | None = _setting("id_column_no")
    title_column_no: int | None = _setting("title_column_no")
    references_column_no: int | None = _setting("references_column_no")
    discoverer_column_no: int | None = _setting("discoverer_column_no")
    lastedit_column_no: int | None = _setting("lastedit_column_no")
    description_column_no: int | None = _setting("description_column_no")
    references_separator: str | None = _setting("references_separator")
    attributes: list[str] | None = _setting("attributes")
    id_prefix: str | None = _setting("id_prefix")
    defect_id_starting_value: str | None = _setting("defect_id_starting_value")
    defect_id_digit_numbers: int | None = _setting("defect_id_digit_numbers")
    transitions: list[Transition] | None = _setting("transitions")
    udfs: list[UserDefinedAttributeConfig] | None = _setting("udfs")
    commands: PhaseCommands | None = _setting("commands")
    buffer_cleanup_interval_minutes: float | None = _setting("buffer_cleanup_interval_minutes")
    buffer_max_age_minutes: float | None = _setting("buffer_max_age_minutes")
    buffer_max_size_mib: float | None = _setting("buffer_max_size_mib")


class ExcelDefectClientConfig(_ExcelSettings):
    system_name: str = Field(
        default="DefectService",
        validation_alias=AliasChoices("system_name", "systemName"),
        description="Name of the defect management system.",
    )
    system_version: str | None = Field(
        default=None,
        validation_alias=AliasChoices("system_version", "systemVersion"),
        description="Version of the defect management system, shown after its name.",
        json_schema_extra={"skip_if_wizard": True},
    )
    readonly: bool = _setting("readonly", False)
    excel_file_path: Path = Field(
        validation_alias=AliasChoices("excel_file_path", "excelFilePath"),
        description="Path to the Excel file containing defect data.",
        json_schema_extra={"path_type": "file"},
    )
    worksheet_name: str | None = _setting("worksheet_name")
    file_type: FileType | None = _setting("file_type")
    simple_date_format: str | None = _setting("simple_date_format")
    defects_data_header_line: int = _setting("defects_data_header_line", 1)
    defects_data_starting_line: int = _setting("defects_data_starting_line", 2)
    separator: str | None = _setting("separator")
    escape_formulas: bool = _setting("escape_formulas", True)
    delete_mode: DeleteMode = _setting("delete_mode", "clear")
    control_fields: list[ControlFields] = _setting("control_fields", default_factory=list)
    id_column_no: int = _setting("id_column_no", 1)
    title_column_no: int = _setting("title_column_no", 2)
    references_column_no: int = _setting("references_column_no", 3)
    discoverer_column_no: int = _setting("discoverer_column_no", 4)
    lastedit_column_no: int = _setting("lastedit_column_no", 5)
    description_column_no: int = _setting("description_column_no", 6)
    references_separator: str = _setting("references_separator", ",")
    id_prefix: str = _setting("id_prefix", "BUG")
    defect_id_starting_value: str = _setting("defect_id_starting_value", "1")
    defect_id_digit_numbers: int = _setting("defect_id_digit_numbers", 4)
    attributes: list[str] = _setting("attributes", default_factory=lambda: ["title", "status"])
    transitions: list[Transition] = _setting("transitions", default_factory=list)
    udfs: list[UserDefinedAttributeConfig] = _setting("udfs", default_factory=list)
    commands: PhaseCommands | None = _setting("commands")
    projects: dict[str, ProjectConfig] = Field(
        default_factory=dict,
        description="Dictionary of project configurations, keyed by project name.",
        json_schema_extra={"item_label": "Project", "key_label": "Project name"},
    )
    buffer_cleanup_interval_minutes: float = _setting("buffer_cleanup_interval_minutes", 1.0)
    buffer_max_age_minutes: float = _setting("buffer_max_age_minutes", 1440.0)
    buffer_max_size_mib: float = _setting("buffer_max_size_mib", 1024.0)

    @classmethod
    def prepare_wizard_config(cls, existing: dict[str, Any]) -> dict[str, Any]:
        """*existing* with deprecated transitions shown on the 'status' control field.

        A status field without transitions of its own is checked against the deprecated
        `transitions` list instead - the project's own, else the global one. The wizard only
        prompts transitions on control fields, so without this it would offer none selected
        although that list applies. The list itself is left in place: a project that brings
        its own control fields can still be relying on the global one.
        """
        prepared = dict(existing)
        global_transitions = prepared.get("transitions") or []
        prepared["control_fields"] = _with_status_transitions(
            prepared.get("control_fields"), global_transitions
        )
        projects = prepared.get("projects")
        if isinstance(projects, dict):
            prepared["projects"] = {
                name: (
                    {
                        **project,
                        "control_fields": _with_status_transitions(
                            project.get("control_fields"),
                            project.get("transitions") or global_transitions,
                        ),
                    }
                    if isinstance(project, dict) and project.get("control_fields")
                    else project
                )
                for name, project in projects.items()
            }
        return prepared

    @classmethod
    def wizard_field_problem(
        cls, field_name: str, answers: dict[str, Any]
    ) -> tuple[str, dict[str, Any]] | None:
        """Catch `.xls` with readonly = false in the wizard as soon as the file type is chosen.

        `_require_an_xls_decision` only runs once every field is answered. The wizard asks
        `readonly` before `file_type`, so the combination is known here; see
        `utils.wizard.WIZARD_FIELD_CHECK`.
        """
        if field_name != "file_type" or "readonly" not in answers:
            return None
        problem = xls_access_problem(
            normalize_file_type(answers.get("file_type")), answers["readonly"], "file_type"
        )
        return (problem, {"readonly": True}) if problem else None

    @property
    def explicit_readonly(self) -> bool | None:
        """`readonly` as configured, or None when only the default applies."""
        return self.readonly if "readonly" in self.model_fields_set else None

    @model_validator(mode="after")
    def _require_an_xls_decision(self, info: ValidationInfo) -> "ExcelDefectClientConfig":
        """Refuse `.xls` unless `readonly = true` was set for it - globally or per project.

        A project block inherits what it leaves unset: its file type and `readonly` come from
        the global config then, so each is judged on the values that will apply to it. A
        project's own `<Project>.properties` file is only read at request time; the client
        checks that layer itself and validates the merged result with `EFFECTIVE_CONFIG`,
        which skips this check - in a merged config every key looks explicitly set.
        """
        if info.context and info.context.get(EFFECTIVE_CONFIG):
            return self
        problems = []
        global_readonly = self.explicit_readonly
        problem = xls_access_problem(self.file_type, global_readonly, "client_config")
        if problem:
            problems.append(problem)
        for name, project in self.projects.items():
            readonly = project.readonly if project.readonly is not None else global_readonly
            file_type = project.file_type or self.file_type
            problem = xls_access_problem(file_type, readonly, f"project '{name}'")
            if problem:
                problems.append(problem)
        if problems:
            raise ValueError("\n".join(problems))
        return self

    @model_validator(mode="after")
    def _keep_change_timestamps_client_wide(
        self, info: ValidationInfo
    ) -> "ExcelDefectClientConfig":
        """Refuse a project block that switches change timestamps on or off.

        See `change_timestamps_problem`. `<Project>.properties` files are checked by the
        client when it reads them; a merged config is skipped, as for `.xls`.
        """
        if info.context and info.context.get(EFFECTIVE_CONFIG):
            return self
        problems = [
            problem
            for name, project in self.projects.items()
            if (
                problem := change_timestamps_problem(
                    self.lastedit_column_no, project.lastedit_column_no, f"project '{name}'"
                )
            )
        ]
        if problems:
            raise ValueError("\n".join(problems))
        return self
