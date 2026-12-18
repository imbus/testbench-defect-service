import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any, Literal, NamedTuple

import click
import questionary
import tomli_w
from pydantic import AliasChoices, BaseModel, TypeAdapter, ValidationError

from testbench_defect_service.clients.excel.config import (
    LEGACY_COMPOSITE_KEY_PATTERNS,
    LEGACY_XLS,
    ExcelDefectClientConfig,
    normalize_file_type,
)
from testbench_defect_service.clients.jira.config import AUTH_OAUTH2_3LO, JiraDefectClientConfig
from testbench_defect_service.clients.jira.jira_oauth import (
    has_cached_refresh_token,
    seed_oauth2_refresh_token,
)
from testbench_defect_service.models.config import DefectServiceConfig
from testbench_defect_service.utils import config_wizard
from testbench_defect_service.utils.auth import create_credentials
from testbench_defect_service.utils.config import CONFIG_PREFIX
from testbench_defect_service.utils.config_wizard import (
    merge_with_defaults,
    run_jira_oauth_wizard,
    setup_authentication,
    store_credentials_in_env,
)
from testbench_defect_service.utils.dependencies import check_client_dependencies
from testbench_defect_service.utils.properties import read_properties_entries
from testbench_defect_service.utils.wizard import SCHEMA_KEYS, get_field_extra, prompt_model_fields

EXCEL_CLIENT_CLASS = "testbench_defect_service.clients.ExcelDefectClient"
JIRA_CLIENT_CLASS = "testbench_defect_service.clients.JiraDefectClient"

#: Which legacy wrapper format each file extension stands for.
LEGACY_SOURCE_TYPES: dict[str, str] = {".conf": "jira", ".properties": "excel"}

# The legacy Jira wrapper was configured per system by an administrator, so a `.conf` that
# says nothing about writing must not convert into a client that writes. The Excel connector
# always wrote; there the choice is asked for instead (`decide_excel_access`).
READONLY_ALIASES = ("readonly", "readOnly")
_FILE_TYPE_ALIASES = ("file_type", "fileType")

XlsMode = Literal["readonly", "convert"]
XLS_MODES: tuple[XlsMode, ...] = ("readonly", "convert")

_XLS_CONVERSION_WARNING = """\
Converting replaces each .xls workbook with an .xlsx copy that Microsoft Excel makes:
  - It needs Windows with Microsoft Excel and the convert extra
    (pip install testbench-defect-service[convert]).
  - Macros (VBA) are lost: an .xlsx workbook cannot hold them.
  - Each .xls file is renamed to .xls.bak. Scripts and sync hooks that open the .xls
    files have to be changed to the .xlsx files.
"""


class ConfConversionError(Exception):
    """Exception raised for errors in the configuration conversion process."""


AUTH_TYPE_FIELD = "auth_type"
SERVER_URL_FIELD = "server_url"

# Legacy .conf keys that map onto a `JiraDefectClientConfig` field. Everything not listed
# here is left to the model's own default, so this only has to cover what the .conf knows.
CONF_FIELD_KEYS: dict[str, tuple[str, ...]] = {
    "name": ("wrapper.name",),
    SERVER_URL_FIELD: ("jira.baseUri",),
    "defect_jql": ("jira.baseQuery",),
    "readonly": ("wrapper.readonly",),
    "timeout": ("wrapper.timeout_seconds",),
}

# Legacy .conf keys that can pre-fill a prompt default. They are only used when
# present, so an unknown legacy layout simply yields no default.
CONF_DEFAULT_KEYS: dict[str, tuple[str, ...]] = {
    SERVER_URL_FIELD: CONF_FIELD_KEYS[SERVER_URL_FIELD],
    "username": ("jira.username", "jira.user", "jira.login"),
}


#: Every legacy .conf key spelling the conversion reads, from either map above. Anything
#: else in a .conf file lands nowhere, which `report_unsupported_keys` reports.
CONF_KEYS_READ: frozenset[str] = frozenset(
    key for keys in (*CONF_FIELD_KEYS.values(), *CONF_DEFAULT_KEYS.values()) for key in keys
)

# `jira.projectQueries` is a block of named entries, each giving a TestBench project and the
# JQL it reads. The parser flattens it to `jira.projectQueries.<entry>.<field>` keys.
PROJECT_QUERIES_PREFIX = "jira.projectQueries."
PROJECT_QUERY_FIELDS = ("project", "query")
PROJECT_QUERY_KEY_PATTERN = re.compile(
    rf"{re.escape(PROJECT_QUERIES_PREFIX)}.+\.(?:{'|'.join(PROJECT_QUERY_FIELDS)})"
)


class _LegacyLineFormat(NamedTuple):
    """How one legacy wrapper format writes a flat `key<separator>value` line."""

    separator: str
    #: How an entry is spelled in this format, quoted back at the user in a parse error.
    line_example: str
    comment_prefixes: tuple[str, ...]
    strip_quotes: bool
    #: The separator, name and `--type` of the *other* format, so a file migrated as the
    #: wrong one can be told apart from a genuinely broken line.
    other_separator: str
    other_description: str
    other_source_type: str
    #: Whether `key: {` ... `}` blocks are read, flattened to dotted keys.
    nested_blocks: bool = False


_CONF_LINE_FORMAT = _LegacyLineFormat(
    separator=":",
    line_example="key: value",
    comment_prefixes=("#",),
    strip_quotes=True,
    other_separator="=",
    other_description="an Excel .properties file",
    other_source_type="excel",
    nested_blocks=True,
)

#: Key prefixes only the Jira wrapper's `.conf` uses. A `.properties` file is read with
#: Java's syntax, which accepts `key: value` too, so the separator does not give a `.conf`
#: away - its keys do.
_JIRA_KEY_PREFIXES = ("jira.", "wrapper.")


def _wrong_format_hint(line: str, line_format: _LegacyLineFormat) -> str:
    """Suggest the other `--type` when *line* is separated the other format's way.

    A wrapper file migrated as the wrong format fails on its very first entry, and the
    fix is a different `--type` rather than an edit to the file.
    """
    if line_format.other_separator not in line:
        return ""
    return (
        f" This line uses '{line_format.other_separator}' - is this "
        f"{line_format.other_description}? Migrate it with "
        f"--type {line_format.other_source_type}."
    )


def _track_block(line: str, blocks: list[str], location: str) -> bool:
    """Open or close a `key: {` ... `}` block on *line*, updating *blocks* in place.

    Returns whether *line* was a block delimiter and therefore carries no entry.

    Raises:
        ConfConversionError: When a `}` closes no open block.
    """
    if line == "}":
        if not blocks:
            raise ConfConversionError(f"{location}: '}}' closes no open block.")
        blocks.pop()
        return True
    if line.endswith("{"):
        block_key = line.removesuffix("{").rstrip().removesuffix(":").strip()
        blocks.append(block_key.removeprefix('"').removesuffix('"'))
        return True
    return False


def _split_entry(line: str, line_format: _LegacyLineFormat) -> tuple[str, str]:
    """Split a `key<separator>value` *line* into its stripped key and value."""
    raw_key, raw_value = line.split(line_format.separator, 1)
    key = raw_key.strip()
    value = raw_value.strip()
    if line_format.strip_quotes:
        key = key.removeprefix('"').removesuffix('"')
        value = value.removeprefix('"').removesuffix('"')
    return key, value


def _parse_legacy_file(file_path: Path, line_format: _LegacyLineFormat) -> dict[str, Any]:
    """Read a flat legacy configuration file into a dictionary of raw string values.

    Every rejection names the file and the line number, because a legacy file is edited by
    hand and the user has to be able to find the entry being complained about.

    Raises:
        ConfConversionError: When the file is missing or unreadable, when a line carries no
            separator, or when a key is set twice to different values.
    """
    if not file_path.exists():
        raise ConfConversionError(f"Configuration file not found: {file_path}")

    try:
        lines = file_path.read_text(encoding="utf-8").splitlines()
    except OSError as e:
        raise ConfConversionError(f"Failed to read {file_path.name}: {e}") from e

    config: dict[str, Any] = {}
    # The keys of the blocks enclosing the current line, outermost first.
    blocks: list[str] = []
    for number, raw_line in enumerate(lines, start=1):
        line = raw_line.strip()
        if not line or line.startswith(line_format.comment_prefixes):
            continue

        if line_format.nested_blocks:
            # Entries inside a block may be separated JSON-style.
            line = line.removesuffix(",").rstrip()
            if _track_block(line, blocks, f"{file_path.name} line {number}"):
                continue

        if line_format.separator not in line:
            raise ConfConversionError(
                f"{file_path.name} line {number}: expected "
                f"'{line_format.line_example}', got '{line}'."
                f"{_wrong_format_hint(line, line_format)}"
            )

        key, value = _split_entry(line, line_format)
        key = ".".join([*blocks, key])

        previous = config.get(key)
        if previous is not None and previous != value:
            raise ConfConversionError(
                f"{file_path.name} line {number}: '{key}' is set twice, to '{previous}' and "
                f"'{value}'. Remove one of them before migrating."
            )
        config[key] = value

    if blocks:
        raise ConfConversionError(
            f"{file_path.name}: the block '{'.'.join(blocks)}' is not closed with '}}'."
        )
    return config


def parse_conf_file(file_path: Path) -> dict[str, Any]:
    """
    Parses a legacy Jira `.conf` file and returns its contents as a dictionary.

    Args:
        file_path (Path): The path to the configuration file.
    """
    return _parse_legacy_file(file_path, _CONF_LINE_FORMAT)


def parse_properties_file(file_path: Path) -> dict[str, Any]:
    """
    Parses a legacy `.properties` file and returns its contents as a dictionary.

    Read exactly as the service reads a `<Project>.properties` - see `utils.properties` - so
    a migrated value is the one the legacy connector used: escaped backslashes in a Windows
    path, `\\uXXXX` escapes, continued lines and ISO-8859-1 umlauts all read as Java read them.

    Args:
        file_path (Path): The path to the .properties configuration file.

    Raises:
        ConfConversionError: When the file is missing or unreadable, when it looks like a
            Jira `.conf` file, or when a key is set twice to different values.
    """
    if not file_path.exists():
        raise ConfConversionError(f"Configuration file not found: {file_path}")
    try:
        entries = read_properties_entries(file_path)
    except OSError as e:
        raise ConfConversionError(f"Failed to read {file_path.name}: {e}") from e

    config: dict[str, Any] = {}
    for entry in entries:
        location = f"{file_path.name} line {entry.line}"
        if (
            entry.key.startswith(_JIRA_KEY_PREFIXES)
            or entry.key == "}"
            or entry.value.endswith("{")
        ):
            raise ConfConversionError(
                f"{location}: '{entry.key}' belongs to a Jira wrapper configuration, not to an "
                "Excel .properties file. Migrate it with --type jira."
            )
        previous = config.get(entry.key)
        if previous is not None and previous != entry.value:
            raise ConfConversionError(
                f"{location}: '{entry.key}' is set twice, to '{previous}' and "
                f"'{entry.value}'. Remove one of them before migrating."
            )
        config[entry.key] = entry.value
    return config


def auth_field_names() -> set[str]:
    """Return the server URL, ``auth_type`` and every field whose ``depends_on`` names it.

    Which of the dependent fields are actually asked for is decided by the wizard at
    runtime from the chosen ``auth_type``, so this only has to bound the prompts to the
    connection and authentication part of the model — SSL and timeout settings stay out.

    ``server_url`` belongs here even though the legacy .conf supplies it:
    ``prompt_model_fields`` validates its answers against the whole
    ``JiraDefectClientConfig``, in which it is the one required field. Leaving it out makes
    that validation fail with ``server_url: Field required``, and because the field can then
    never be filled in, the wizard's retry loop restarts forever.
    """
    names = {SERVER_URL_FIELD, AUTH_TYPE_FIELD}
    for field_name, field_info in JiraDefectClientConfig.model_fields.items():
        dependency = get_field_extra(field_info).get(SCHEMA_KEYS["DEPENDS_ON"])
        if isinstance(dependency, dict) and AUTH_TYPE_FIELD in dependency:
            names.add(field_name)
    return names


def fields_from_conf(
    conf_data: dict[str, Any], key_map: dict[str, tuple[str, ...]]
) -> dict[str, Any]:
    """Collect the legacy entries named by *key_map*, keyed by model field name.

    The first key present for a field wins, and absent or empty entries are skipped so
    the model's own default applies instead of an empty string.
    """
    fields: dict[str, Any] = {}
    for field_name, conf_keys in key_map.items():
        for conf_key in conf_keys:
            value = conf_data.get(conf_key)
            if value not in (None, ""):
                fields[field_name] = value
                break
    return fields


def itb_projects_from_conf(conf_data: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Translate the `jira.projectQueries` entries into `itb_projects` overrides.

    Each entry becomes the `defect_jql` of the TestBench project it names; the entry's own
    name only labelled it in the legacy file.

    Raises:
        ConfConversionError: When an entry lacks its project or query, or when two entries
            give the same TestBench project different queries.
    """
    entries: dict[str, dict[str, str]] = {}
    for key, value in conf_data.items():
        if not key.startswith(PROJECT_QUERIES_PREFIX):
            continue
        entry, _, field = key.removeprefix(PROJECT_QUERIES_PREFIX).rpartition(".")
        if entry and field in PROJECT_QUERY_FIELDS:
            entries.setdefault(entry, {})[field] = value

    itb_projects: dict[str, dict[str, str]] = {}
    sources: dict[str, str] = {}
    for entry, fields in entries.items():
        missing = [field for field in PROJECT_QUERY_FIELDS if not fields.get(field)]
        if missing:
            raise ConfConversionError(
                f"jira.projectQueries entry '{entry}' has no {' or '.join(missing)}."
            )
        project, query = fields["project"], fields["query"]
        previous = itb_projects.get(project)
        if previous is not None and previous["defect_jql"] != query:
            raise ConfConversionError(
                f"jira.projectQueries entries '{sources[project]}' and '{entry}' both set the "
                f"query of project '{project}'. Remove one of them before migrating."
            )
        itb_projects[project] = {"defect_jql": query}
        sources[project] = entry
    return itb_projects


def conf_defaults(conf_data: dict[str, Any]) -> dict[str, Any]:
    """Translate legacy .conf entries into prompt defaults keyed by model field name."""
    return fields_from_conf(conf_data, CONF_DEFAULT_KEYS)


def prompt_jira_auth_config(conf_data: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Ask how to authenticate against Jira and collect the credentials that implies.

    Delegates the prompting to the config wizard's ``prompt_model_fields`` restricted
    to the authentication fields of ``JiraDefectClientConfig``, so the auth types
    offered, the dependent credentials, masked input, environment-variable handling
    and validation all behave exactly as in ``testbench-defect-service configure``.
    The Jira server URL is part of the prompts because the credentials are validated
    against it; it is pre-filled from the legacy .conf.

    Args:
        conf_data (dict | None): Parsed legacy .conf data used for prompt defaults.

    Returns:
        The collected connection and auth fields, or ``None`` when the user aborts or
        the jira extra is not installed.
    """
    conf_data = conf_data or {}

    try:
        check_client_dependencies("jira", raise_on_missing=True)
    except ImportError as e:
        click.echo(f"\n{e}\n")
        return None

    auth_config = prompt_model_fields(
        JiraDefectClientConfig,
        existing_config=conf_defaults(conf_data),
        section_label="Jira Authentication",
        allowed_fields=auth_field_names(),
    )
    if auth_config is None:
        return None

    try:
        finalize_jira_oauth2(auth_config)
    except click.Abort:  # the storage prompt for the credentials was cancelled
        return None
    return auth_config


def finalize_jira_oauth2(auth_config: dict[str, Any]) -> None:
    """Apply the config wizard's post-prompt OAuth2 handling to *auth_config*.

    For the 3LO flow the refresh token is seeded into the token cache (obtaining one
    through the OAuth wizard when neither the prompt nor the cache provided it), and
    every Jira credential is moved into ``.env`` instead of the generated TOML - plain
    text or, on Windows, DPAPI-encrypted, as the wizard asks.
    Mutates *auth_config* in place.

    Raises:
        click.Abort: When the question how to store the credentials is cancelled.
    """
    if str(auth_config.get(AUTH_TYPE_FIELD) or "").startswith(AUTH_OAUTH2_3LO):
        # The model declares oauth2_refresh_token as exclude=True: it belongs in the
        # token cache, not in a config file.
        refresh_token = auth_config.pop("oauth2_refresh_token", None)
        if not (isinstance(refresh_token, str) and refresh_token) and (
            not has_cached_refresh_token()
        ):
            refresh_token = run_jira_oauth_wizard(auth_config)
        if isinstance(refresh_token, str) and refresh_token:
            seed_oauth2_refresh_token(refresh_token)

    # The path is looked up now, as the wizard does, not bound when the function was defined.
    store_credentials_in_env(
        auth_config, JiraDefectClientConfig, dotenv_path=config_wizard.DEFAULT_DOTENV_PATH
    )


def _describe_validation_errors(error: ValidationError) -> str:
    """Render a ValidationError as a single ``field: message`` line per problem."""
    return "; ".join(
        f"{'.'.join(str(part) for part in item['loc']) or '<config>'}: {item['msg']}"
        for item in error.errors()
    )


def recognized_legacy_keys(config_class: type[BaseModel]) -> set[str]:
    """Return every key spelling *config_class* reads: field names and validation aliases.

    The legacy key names live on the model itself, as the `AliasChoices` of each field, so
    asking the model is what keeps this from becoming a second list to maintain.
    """
    names: set[str] = set()
    for field_name, field_info in config_class.model_fields.items():
        names.add(field_name)
        alias = field_info.validation_alias
        if isinstance(alias, AliasChoices):
            names.update(str(choice) for choice in alias.choices)
        elif isinstance(alias, str):
            names.add(alias)
        if field_info.alias:
            names.add(field_info.alias)
    return names


def report_unsupported_keys(
    legacy_config: dict[str, Any],
    keys_read: set[str] | frozenset[str],
    composite_patterns: tuple[re.Pattern[str], ...] = (),
) -> list[str]:
    """Echo the legacy entries that nothing in the conversion reads, and return their keys.

    Both client models are `extra="ignore"`, so a legacy setting with no equivalent here is
    dropped without a word and the migration still reports success. Naming the keys is what
    lets the user tell a complete migration from a partial one - and the file being
    converted stays on disk, so a setting that mattered can be applied by hand.

    Which spellings count as read differs per format, so the caller says: a `.properties`
    file is handed to the model whole, and `recognized_legacy_keys` describes it, while a
    `.conf` file is read by this module's own key maps and the model never sees its keys -
    passing the model's fields for a `.conf` would silently accept a legacy `password`
    entry that nothing carries over.

    Args:
        legacy_config (dict): The legacy entries, in their own key spelling.
        keys_read (set): Every key spelling the conversion reads for this format.
        composite_patterns (tuple): Patterns for keys a `mode="before"` validator folds
            into a nested model, which no alias mentions.
    """
    recognized = set(keys_read)
    unsupported = sorted(
        key
        for key in legacy_config
        if key not in recognized
        and not any(pattern.fullmatch(key) for pattern in composite_patterns)
    )

    if unsupported:
        _echo_unsupported_report(unsupported)

    return unsupported


def _echo_unsupported_report(unsupported: list[str]) -> None:
    """Print *unsupported* as a framed block, one key per line.

    The migration ends in a wall of prompts and a success message, so a warning that is
    only two lines long is read as part of the noise. This is the one thing on screen the
    user has to act on, so it is framed like the wizard's own section headings, coloured,
    and listed one key per line - a comma-separated run of a dozen keys is skipped, not
    read.
    """
    rule = "═" * 60
    click.echo(f"\n{rule}")
    click.secho(
        f"⚠️  {len(unsupported)} legacy setting(s) were NOT carried over", fg="yellow", bold=True
    )
    click.echo(rule)
    for key in unsupported:
        click.secho(f"  • {key}", fg="yellow")
    click.echo("\nNothing in the new configuration reads them. The legacy file is unchanged,")
    click.echo("so anything that still matters can be applied to the new file by hand.")
    click.echo(f"{rule}\n")


def build_client_config(
    config_class: type[BaseModel], legacy_config: dict[str, Any], source: str
) -> dict[str, Any]:
    """Validate *legacy_config* against *config_class* and return it as a TOML-ready dict.

    The client config models read the legacy key names themselves - through the
    ``AliasChoices`` on each field and, for Excel, the ``mode="before"`` normalization that
    reassembles control fields, transitions and UDFs. Validating here is therefore the whole
    conversion: values arrive typed instead of as property strings, unset options fall back to
    the model's documented defaults via ``merge_with_defaults`` rather than to a second set of
    defaults kept in this module, and anything the client would reject at startup is reported
    now, while the .conf file being converted is still on screen.
    """
    if not any(alias in legacy_config for alias in READONLY_ALIASES):
        legacy_config = {**legacy_config, "readonly": True}
    try:
        return merge_with_defaults(legacy_config, config_class)
    except ValidationError as e:
        raise ConfConversionError(
            f"Cannot convert {source}: {_describe_validation_errors(e)}"
        ) from e


@dataclass(frozen=True)
class ExcelAccess:
    """How the converted Excel client may use its files."""

    readonly: bool
    #: Convert the `.xls` workbooks to `.xlsx` and configure `file_type = ".xlsx"`.
    convert_xls: bool = False


@dataclass(frozen=True)
class ConvertedConfig:
    """A converted configuration, and the workbook folder still to convert before it applies."""

    toml: str
    workbooks_to_convert: Path | None = None


def _can_prompt() -> bool:
    return sys.stdin.isatty()


def _legacy_value(properties: dict[str, Any], aliases: tuple[str, ...]) -> Any:
    return next((properties[alias] for alias in aliases if alias in properties), None)


def _legacy_readonly(properties: dict[str, Any]) -> bool | None:
    raw = _legacy_value(properties, READONLY_ALIASES)
    if raw is None:
        return None
    try:
        return TypeAdapter(bool).validate_python(raw)
    except ValidationError as e:
        raise ConfConversionError(f"readOnly must be true or false, not '{raw}'.") from e


def _ask_readonly() -> bool:
    if not _can_prompt():
        raise ConfConversionError(
            "The legacy file does not say whether TestBench may write to the defect files "
            "(readOnly). Pass --readonly true or --readonly false."
        )
    answer = questionary.select(
        "May TestBench write defects back to the files?",
        choices=[
            questionary.Choice("Read and write, as the legacy connector did", False),
            questionary.Choice("Read-only: TestBench never changes the files", True),
        ],
    ).unsafe_ask()
    if answer is None:
        raise ConfConversionError("Conversion cancelled")
    return bool(answer)


def _ask_xls_mode() -> XlsMode:
    if not _can_prompt():
        raise ConfConversionError(
            "The legacy configuration uses .xls workbooks, which this service can only read. "
            "Choose --xls-mode readonly to keep them (TestBench does not write back), or "
            "--xls-mode convert to convert them to .xlsx and sync both ways."
        )
    click.echo("\nThe legacy configuration uses .xls workbooks, which this service can only read.")
    click.echo(_XLS_CONVERSION_WARNING)
    answer: XlsMode | None = questionary.select(
        "How should the .xls workbooks be used?",
        choices=[
            questionary.Choice(
                "Keep them read-only: Excel leads, TestBench does not write back", "readonly"
            ),
            questionary.Choice("Convert them to .xlsx now and sync both ways", "convert"),
        ],
    ).unsafe_ask()
    if answer is None:
        raise ConfConversionError("Conversion cancelled")
    return answer


def decide_excel_access(
    properties: dict[str, Any],
    readonly: bool | None = None,
    xls_mode: XlsMode | None = None,
) -> ExcelAccess:
    """Decide whether the converted Excel client writes, and what becomes of `.xls` files.

    The legacy connector always wrote, `.xls` included; this service cannot write `.xls`.
    Neither may be decided silently, so the answer comes from the command line, then from
    the legacy file's own `readOnly`, and is asked for only when neither says. Without a
    terminal to ask on, the conversion stops and names the option to pass.

    Args:
        properties: The parsed legacy `.properties` file.
        readonly: `--readonly`, when given.
        xls_mode: `--xls-mode`, when given. Only consulted for `.xls` workbooks.

    Raises:
        ConfConversionError: When a needed answer is missing or cancelled, or when the
            answers contradict each other.
    """
    legacy_readonly = _legacy_readonly(properties)
    file_type = normalize_file_type(_legacy_value(properties, _FILE_TYPE_ALIASES))

    if file_type != LEGACY_XLS:
        for answer in (readonly, legacy_readonly):
            if answer is not None:
                return ExcelAccess(readonly=answer)
        return ExcelAccess(readonly=_ask_readonly())

    if xls_mode is None:
        if readonly is True or (readonly is None and legacy_readonly is True):
            xls_mode = "readonly"
        else:
            xls_mode = _ask_xls_mode()
    elif xls_mode == "convert":
        click.echo(_XLS_CONVERSION_WARNING)

    if xls_mode == "readonly":
        if readonly is False:
            raise ConfConversionError(
                "--readonly false does not go with --xls-mode readonly: .xls workbooks cannot "
                "be written. Use --xls-mode convert to sync both ways."
            )
        return ExcelAccess(readonly=True)

    converted_readonly = next(
        (answer for answer in (readonly, legacy_readonly) if answer is not None), False
    )
    return ExcelAccess(readonly=converted_readonly, convert_xls=True)


def _apply_excel_access(properties: dict[str, Any], access: ExcelAccess) -> dict[str, Any]:
    dropped = READONLY_ALIASES + (_FILE_TYPE_ALIASES if access.convert_xls else ())
    applied = {key: value for key, value in properties.items() if key not in dropped}
    applied["readonly"] = access.readonly
    if access.convert_xls:
        applied["file_type"] = ".xlsx"
    return applied


def prompt_service_credentials() -> tuple[str, str] | None:
    """Ask for the service login and derive a fresh password hash and salt from it.

    The legacy wrappers know nothing about these credentials - they protect the defect
    service's own HTTP API, not the defect tracker behind it - so there is nothing to carry
    over from the file being converted. Asking here is what makes the generated config
    usable as written: the hash and salt are renewed from the password entered now.

    Returns:
        The ``(password_hash, salt)`` pair to write, or ``None`` when the user aborts.
    """
    click.echo("\n🔐 Service Credentials\n")
    click.echo("These log in to the defect service itself, not to the defect tracker.\n")

    username, password = setup_authentication()
    if username is None or password is None:
        return None

    return create_credentials(username, password)


def build_service_toml(
    client_class: str, client_config: dict[str, Any], credentials: tuple[str, str]
) -> str:
    """Wrap a validated client config in a ``DefectServiceConfig`` and dump it as TOML.

    Host, port, logging and server settings come from the service model's defaults, so the
    generated file matches what ``testbench-defect-service configure`` would write. The
    service credentials are asked for unless a ``(password_hash, salt)`` pair is supplied.

    Raises:
        ConfConversionError: When the interactive credentials setup is cancelled.
    """

    password_hash, salt = credentials
    service_config = DefectServiceConfig(
        client_class=client_class,
        client_config=client_config,
        password_hash=password_hash,
        salt=salt,
    )
    return tomli_w.dumps({CONFIG_PREFIX: service_config.model_dump(mode="json", exclude_none=True)})


def generate_jira_base_toml(
    conf_data: dict[str, Any],
    auth_config: dict[str, Any] | None = None,
    credentials: tuple[str, str] | None = None,
) -> str:
    """
    Generates a TOML string for the Jira base configuration.

    Args:
        conf_data (dict): The configuration data.
        auth_config (dict | None): Authentication fields to write; a ``server_url``
            in it takes precedence over the one from the .conf. When omitted, the
            authentication type and the credentials it needs are asked for interactively.
        credentials (tuple | None): The service ``(password_hash, salt)`` to write. When
            omitted, the service login is asked for and the pair is generated from it.

    Raises:
        ConfConversionError: When the interactive authentication or credentials setup is
            cancelled, or when the result is not a valid ``JiraDefectClientConfig``.
    """
    # Read before asking for a login: an unconvertible file must say so without making the
    # user enter a password first.
    itb_projects = itb_projects_from_conf(conf_data)

    if credentials is None:
        credentials = prompt_service_credentials()
        if credentials is None:
            raise ConfConversionError("Service credentials setup was cancelled")

    if auth_config is None:
        auth_config = prompt_jira_auth_config(conf_data)
        if auth_config is None:
            raise ConfConversionError("Jira authentication setup was cancelled")

    legacy_fields = fields_from_conf(conf_data, CONF_FIELD_KEYS)
    if itb_projects:
        legacy_fields["itb_projects"] = itb_projects
    client_config = build_client_config(
        JiraDefectClientConfig,
        {**legacy_fields, **auth_config},
        "the Jira .conf file",
    )
    report_unsupported_keys(conf_data, CONF_KEYS_READ, (PROJECT_QUERY_KEY_PATTERN,))
    return build_service_toml(JIRA_CLIENT_CLASS, client_config, credentials)


def _absolute(path: str) -> str:
    """Return *path* as an absolute path, resolved against the current directory.

    A legacy wrapper may name its defect data relative to wherever it was started from.
    Carried over verbatim, that relative path would later be resolved against the service's
    working directory instead - a different directory whenever the service runs as a Windows
    service. Resolving it here pins it to the directory ``migrate`` was run in, which is the
    one the path was written for.

    A legacy configuration is a Windows configuration, so a Windows absolute path
    (``C:\\data``, ``\\\\server\\share``) is left as written on any OS. On Linux, ``Path``
    would read it as a relative name and put the current directory in front of it.
    """
    if Path(path).is_absolute() or PureWindowsPath(path).is_absolute():
        return path
    return str(Path(path).resolve())


def generate_excel_base_toml(
    properties: dict[str, Any],
    credentials: tuple[str, str] | None = None,
    access: ExcelAccess | None = None,
) -> str:
    """
    Generates a TOML string for the Excel base configuration.

    Args:
        properties (dict): The parsed legacy `.properties` data, in its own key spelling.
        credentials (tuple | None): The service ``(password_hash, salt)`` to write. When
            omitted, the service login is asked for and the pair is generated from it.
        access (ExcelAccess | None): Whether the client writes and whether `.xls` workbooks
            are converted. Decided by `decide_excel_access` when omitted.

    Raises:
        ConfConversionError: When an interactive step is cancelled, or when the result is not
            a valid ``ExcelDefectClientConfig``.
    """
    if access is None:
        access = decide_excel_access(properties)
    # Validate before asking for a login: an unconvertible file must say so without
    # making the user enter a password first.
    client_config = build_client_config(
        ExcelDefectClientConfig,
        _apply_excel_access(properties, access),
        "the Excel .properties file",
    )
    client_config["excel_file_path"] = _absolute(client_config["excel_file_path"])

    if credentials is None:
        credentials = prompt_service_credentials()
        if credentials is None:
            raise ConfConversionError("Service credentials setup was cancelled")

    # Reported after the last prompt, as in `generate_jira_base_toml`: printed before the
    # login it would scroll off behind the password entry, and it would describe a
    # configuration a cancelled login never writes.
    report_unsupported_keys(
        properties, recognized_legacy_keys(ExcelDefectClientConfig), LEGACY_COMPOSITE_KEY_PATTERNS
    )
    return build_service_toml(EXCEL_CLIENT_CLASS, client_config, credentials)


def detect_source_type(legacy_path: Path) -> str | None:
    """Return the legacy wrapper format implied by *legacy_path*'s extension, if any."""
    return LEGACY_SOURCE_TYPES.get(legacy_path.suffix.lower())


def convert_legacy_config(
    legacy_path: Path,
    source_type: str | None = None,
    readonly: bool | None = None,
    xls_mode: XlsMode | None = None,
) -> ConvertedConfig:
    """Convert a legacy wrapper configuration file into a service TOML document.

    Pairs each legacy format with the parser that reads its key spelling and the generator
    that validates it against the matching client model, so callers only supply the file.

    Args:
        legacy_path (Path): The legacy ``.conf`` or ``.properties`` file to convert.
        source_type (str | None): ``"jira"`` or ``"excel"``. Detected from the file
            extension when omitted.
        readonly (bool | None): Overrides what the legacy file says about writing.
        xls_mode (str | None): What becomes of `.xls` workbooks, see `decide_excel_access`.

    Returns:
        The TOML document, and - when the `.xls` workbooks are to be converted - the folder
        holding them. The document already says `.xlsx`; it only applies once they are.

    Raises:
        ConfConversionError: When the format cannot be detected, when the file cannot be
            parsed, when an interactive setup step is cancelled, or when the result is not
            a valid client configuration.
    """
    source_type = source_type or detect_source_type(legacy_path)

    if source_type == "jira":
        conf_data = parse_conf_file(legacy_path)
        if readonly is not None:
            conf_data["wrapper.readonly"] = str(readonly).lower()
        return ConvertedConfig(generate_jira_base_toml(conf_data))
    if source_type == "excel":
        properties = parse_properties_file(legacy_path)
        access = decide_excel_access(properties, readonly, xls_mode)
        toml_text = generate_excel_base_toml(properties, access=access)
        workbooks = None
        if access.convert_xls:
            client_config = tomllib.loads(toml_text)[CONFIG_PREFIX]["client_config"]
            workbooks = Path(client_config["excel_file_path"])
        return ConvertedConfig(toml_text, workbooks)

    known = ", ".join(sorted(set(LEGACY_SOURCE_TYPES.values())))
    raise ConfConversionError(
        f"Cannot tell the legacy format of '{legacy_path.name}' from its extension. "
        f"Name the source type explicitly ({known})."
    )
