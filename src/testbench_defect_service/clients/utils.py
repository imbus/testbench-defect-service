import contextlib
import locale
import logging
import os
import shlex
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

from pydantic import BaseModel

from testbench_defect_service.models.defects import DefectWithID, Protocol, ProtocolCode

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib
try:  # noqa: SIM105
    import javaproperties
except ImportError:
    pass

from testbench_defect_service.clients.abstract_client import AbstractDefectClient
from testbench_defect_service.exceptions import SyncHookError
from testbench_defect_service.log import logger
from testbench_defect_service.models.config import DEFAULT_HOOK_TIMEOUT_SECONDS
from testbench_defect_service.utils.import_utils import (
    get_project_root,
    import_class_from_file_path,
    import_class_from_module_str,
)


def load_toml_config_from_path(config_path: Path) -> dict[str, Any]:
    """
    Load client config from a .toml file.

    Args:
        config_path: Path to the .toml config file.

    Returns:
        dict[str, Any]: Parsed TOML content.

    Raises:
        ImportError: If the file can't be read or parsing fails.
    """
    try:
        with config_path.open("rb") as config_file:
            return tomllib.load(config_file)
    except Exception as e:
        raise ImportError(f"Importing client config from '{config_path}' failed.") from e


def load_properties_config_from_path(config_path: Path) -> dict[str, str]:
    """
    Load client config from a .properties file.

    Args:
        config_path: Path to the .properties config file.

    Returns:
        dict[str, str]: Mapping of property names to string values.

    Raises:
        ImportError: If the file can't be read or parsing fails.
    """
    try:
        with config_path.open("r") as config_file:
            return javaproperties.load(config_file)
    except Exception as e:
        raise ImportError(f"Importing client config from '{config_path}' failed.") from e


def load_client_config_from_path(
    config_path: Path, config_class: type[BaseModel], config_prefix: str | None = None
) -> BaseModel:
    """
    Load client config from a file path into an instance of config_class.

    Args:
        config_path: Path to the config file (.toml or .properties).
        config_class: Pydantic model class to instantiate with loaded config.
        config_prefix: Optional key in config dict whose value dict is the config to load.

    Returns:
        An instance of config_class populated with the config data.

    Raises:
        FileNotFoundError: If the config file doesn't exist.
        ValueError: If file format unsupported, prefix missing, or validation fails.
    """
    if not config_path.exists():
        raise FileNotFoundError(f"Client config file not found at: '{config_path.resolve()}'")

    suffix = config_path.suffix.lower()
    if suffix == ".toml":
        config_dict = load_toml_config_from_path(config_path)
    elif suffix == ".properties":
        config_dict = load_properties_config_from_path(config_path)
    else:
        raise ValueError(
            f"Unsupported config file format: '{suffix}'. Supported formats: .toml and .properties"
        )

    if config_prefix is None:
        config_section = config_dict
    else:
        if config_prefix not in config_dict:
            raise ValueError(f"TOML section [{config_prefix}] not found in client config file.")
        config_section = config_dict[config_prefix]

    try:
        return config_class.model_validate(config_section)
    except Exception as e:
        raise ValueError(f"Invalid client config: {e}") from e


def get_client_class_from_file_path(file_path: Path) -> type[AbstractDefectClient]:
    return import_class_from_file_path(file_path, subclass_of=AbstractDefectClient)  # type: ignore


def get_client_class_from_module_str(
    client_name: str, default_package: str = "testbench_defect_service.clients"
) -> type[AbstractDefectClient]:
    if "." in client_name:
        return import_class_from_module_str(  # type: ignore
            client_name, subclass_of=AbstractDefectClient
        )
    return import_class_from_module_str(  # type: ignore
        default_package,
        class_name=client_name,
        subclass_of=AbstractDefectClient,
    )


def get_defect_client_from_client_class_str(client_class: str) -> type[AbstractDefectClient]:
    try:
        client_path = Path(client_class)
        if client_path.is_file():
            return get_client_class_from_file_path(client_path)
        local_file = Path(__file__).resolve().parent / client_path
        if local_file.is_file():
            return get_client_class_from_file_path(local_file)
        if not local_file.suffix and local_file.with_suffix(".py").is_file():
            return get_client_class_from_file_path(local_file.with_suffix(".py"))
        relative_from_root = get_project_root() / client_path
        if relative_from_root.is_file():
            return get_client_class_from_file_path(relative_from_root)
        if not relative_from_root.suffix and relative_from_root.with_suffix(".py").is_file():
            return get_client_class_from_file_path(relative_from_root.with_suffix(".py"))
        return get_client_class_from_module_str(client_class)
    except ImportError as e:
        raise ImportError(f"Failed to import DefectClient class from '{client_class}': {e}") from e


def get_client_config_class(
    client_class: str | type[AbstractDefectClient],
) -> type[BaseModel] | None:
    """Resolve the CONFIG_CLASS for a client class path or type."""

    client_cls: type[AbstractDefectClient]
    if isinstance(client_class, str):
        client_cls = get_defect_client_from_client_class_str(client_class)
    else:
        client_cls = client_class

    config_class = getattr(client_cls, "CONFIG_CLASS", None)
    if config_class is None:
        return None

    if not isinstance(config_class, type) or not issubclass(config_class, BaseModel):
        raise TypeError(
            f"CONFIG_CLASS on {client_cls.__name__} must inherit from pydantic.BaseModel"
        )

    return config_class


def extract_static_attributes(defect: DefectWithID, attribute_fields: list[str]) -> dict[str, str]:
    """Return a dict of attribute values from *defect* for the given *attribute_fields*."""
    attributes: dict[str, str] = {}
    for attr in attribute_fields:
        value = getattr(defect, attr, None)
        if value is not None:
            attributes[attr] = str(value)
            continue
        for uda in getattr(defect, "userDefinedFields", None) or []:
            if uda.name == attr:
                attributes[attr] = str(uda.value)
                break
    return attributes


def get_defect_client(app) -> AbstractDefectClient:
    """Get or create the defect client instance for the app.
    1. Gets the client class from app.config.CLIENT_CLASS
    2. Gets the validated client config from app.config.CLIENT_CONFIG
    3. Instantiates the client with the validated config
    """
    if not getattr(app.ctx, "defect_client", None):
        defect_client_class = get_defect_client_from_client_class_str(app.config.CLIENT_CLASS)
        app.ctx.defect_client = defect_client_class(app.config.CLIENT_CONFIG)  # type: ignore
    return app.ctx.defect_client  # type: ignore


HOOK_EXTENSIONS = frozenset({".bat", ".sh", ".exe"})

#: Placeholder the legacy DMProxy connectors replaced with the path of the project's defect
#: file, as in `presync.manual.command="C:\hooks\export.bat" "%1"`.
DEFECT_FILE_PLACEHOLDER = "%1"


def split_hook_command(command: str) -> list[str]:
    """Split a configured hook into the script and the arguments written after it.

    A hook is either the bare path of a script - which may contain spaces and needs no
    quoting - or a command line as the legacy connectors took it: the script followed by
    arguments, each quoted where it contains a space.

    Raises:
        ValueError: When a quote is opened but not closed.
    """
    command = command.strip()
    if '"' not in command and Path(command).suffix.lower() in HOOK_EXTENSIONS:
        return [command]

    # Non-POSIX rules: a backslash is part of a Windows path, not an escape character.
    parts = shlex.split(command, posix=False)
    return [
        part[1:-1] if len(part) > 1 and part[0] == part[-1] and part[0] in "\"'" else part
        for part in parts
    ]


def execute_sync_hook(
    project: str,
    sync_type: str,
    hook_type: str,
    commands: Any,
    find_defect_file: Callable[[], Path | None] | None = None,
) -> Protocol:
    """Execute a pre-sync or post-sync hook command.

    A hook configured as a bare script path is called with the project name and the sync
    type. One configured with its own arguments is called with exactly those, every `%1` in
    them standing for the project's defect file - which is how the legacy connectors ran their
    hooks. *find_defect_file* is only called when an argument asks for the file, so a hook
    that does not need it never depends on the project folder being readable.

    Returns:
        The protocol of a hook that ran successfully, or of a sync without a hook.

    Raises:
        SyncHookError: When a configured hook cannot be run, fails or times out. The sync
            must not go on then: a pre-sync hook typically checks out or refreshes the file
            the sync is about to read.
    """
    protocol = _run_sync_hook(project, sync_type, hook_type, commands, find_defect_file)
    if protocol.generalErrors:
        message = " ".join(error.message for error in protocol.generalErrors if error.message)
        raise SyncHookError(message or f"{hook_type.capitalize()} hook failed.", protocol)
    return protocol


def _run_sync_hook(  # noqa: PLR0911
    project: str,
    sync_type: str,
    hook_type: str,
    commands: Any,
    find_defect_file: Callable[[], Path | None] | None,
) -> Protocol:
    logger.debug(
        "Executing %s hook for project '%s' with sync type: %s", hook_type, project, sync_type
    )
    protocol = Protocol()
    label = hook_type.capitalize()

    hook_commands = getattr(commands, hook_type, None)
    command_str = getattr(hook_commands, sync_type, None) if hook_commands else None

    if not command_str or not command_str.strip():
        logger.debug("No %s command configured for project '%s'", hook_type, project)
        protocol.add_success(
            key=str(project),
            protocol_code=ProtocolCode.PUBLISH_SUCCESS,
            message=f"{label} hook acknowledged; no command configured.",
        )
        return protocol

    try:
        command_parts = split_hook_command(command_str)
    except ValueError as exc:
        logger.warning("%s hook command could not be parsed: %s (%s)", hook_type, command_str, exc)
        protocol.add_general_error(
            protocol_code=ProtocolCode.PUBLISH_ERROR,
            message=f"{label} hook command could not be parsed: {exc}.",
        )
        return protocol

    command_path = Path(command_parts[0])
    arguments = command_parts[1:] or [project, sync_type]
    if command_parts[1:] and any(DEFECT_FILE_PLACEHOLDER in argument for argument in arguments):
        defect_file = find_defect_file() if find_defect_file else None
        if defect_file is None:
            logger.warning(
                "%s hook '%s' expects the defect file (%s), but project '%s' has none",
                hook_type,
                command_path.name,
                DEFECT_FILE_PLACEHOLDER,
                project,
            )
            protocol.add_general_error(
                protocol_code=ProtocolCode.PUBLISH_ERROR,
                message=(
                    f"{label} hook '{command_path.name}' expects the defect file "
                    f"({DEFECT_FILE_PLACEHOLDER}), but none was found for project '{project}'."
                ),
            )
            return protocol
        arguments = [
            argument.replace(DEFECT_FILE_PLACEHOLDER, str(defect_file)) for argument in arguments
        ]

    if command_path.suffix.lower() not in HOOK_EXTENSIONS:
        logger.warning("%s hook '%s' has unsupported file extension", hook_type, command_path.name)
        protocol.add_general_error(
            protocol_code=ProtocolCode.PUBLISH_ERROR,
            message=(
                f"{label} hook '{command_path.name}' has an unsupported "
                f"file extension '{command_path.suffix}'; expected .bat, .sh or .exe."
            ),
        )
        return protocol

    if not command_path.exists():
        logger.warning("%s hook command file does not exist: %s", hook_type, command_path)
        protocol.add_general_error(
            protocol_code=ProtocolCode.PUBLISH_ERROR,
            message=f"{label} hook command not found: {command_path}.",
        )
        return protocol

    timeout = getattr(commands, "timeout_seconds", DEFAULT_HOOK_TIMEOUT_SECONDS)
    logger.info("Executing %s hook command: %s", hook_type, command_path)
    try:
        result = _run_hook_process([str(command_path), *arguments], timeout)
    except OSError as exc:
        logger.error("%s hook '%s' could not be executed: %s", hook_type, command_path.name, exc)
        protocol.add_general_error(
            protocol_code=ProtocolCode.PUBLISH_ERROR,
            message=f"{label} hook '{command_path.name}' could not be executed: {exc}.",
        )
        return protocol

    if result.timed_out:
        _log_hook_output(logging.ERROR, hook_type, command_path.name, result)
        logger.error(
            "%s hook '%s' did not finish within %s seconds", hook_type, command_path.name, timeout
        )
        protocol.add_general_error(
            protocol_code=ProtocolCode.PUBLISH_ERROR,
            message=(
                f"{label} hook '{command_path.name}' did not finish within {timeout:g} seconds "
                "and was stopped."
            ),
        )
    elif result.returncode != 0:
        _log_hook_output(logging.ERROR, hook_type, command_path.name, result)
        logger.error(
            "%s hook '%s' failed with return code %s",
            hook_type,
            command_path.name,
            result.returncode,
        )
        protocol.add_general_error(
            protocol_code=ProtocolCode.PUBLISH_ERROR,
            message=(
                f"{label} hook '{command_path.name}' failed with return code {result.returncode}."
            ),
        )
    else:
        _log_hook_output(logging.INFO, hook_type, command_path.name, result)
        logger.info("%s hook '%s' executed successfully", hook_type, command_path.name)
        protocol.add_success(
            key=str(project),
            protocol_code=ProtocolCode.PUBLISH_SUCCESS,
            message=f"{label} hook '{command_path.name}' executed successfully.",
        )

    return protocol


@dataclass(frozen=True)
class HookResult:
    returncode: int | None
    stdout: str
    stderr: str
    timed_out: bool = False


def _run_hook_process(command: list[str], timeout: float) -> HookResult:
    """Run *command*, stopping it together with everything it started after *timeout*.

    Output goes to temporary files, not pipes: a process the hook leaves behind would keep a
    pipe open, and reading it to the end would then wait for that process instead of the hook.

    Raises:
        OSError: When the command cannot be started.
    """
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=stdout,
            stderr=stderr,
            start_new_session=sys.platform != "win32",
        )
        timed_out = False
        try:
            returncode: int | None = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_process_tree(process)
            returncode = process.wait()
        return HookResult(
            returncode=returncode,
            stdout=_read_hook_output(stdout),
            stderr=_read_hook_output(stderr),
            timed_out=timed_out,
        )


def _kill_process_tree(process: subprocess.Popen[bytes]) -> None:
    if sys.platform == "win32":
        # `/T` takes the children along: killing the shell of a .bat leaves them running.
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        with contextlib.suppress(OSError):
            os.killpg(process.pid, signal.SIGKILL)
    with contextlib.suppress(OSError):
        process.kill()


def _read_hook_output(stream: IO[bytes]) -> str:
    stream.seek(0)
    return stream.read().decode(locale.getpreferredencoding(False), errors="replace")


#: Characters of a hook's stdout and of its stderr that make it into the log.
_HOOK_OUTPUT_LOG_LIMIT = 4000


def _log_hook_output(level: int, hook_type: str, script_name: str, result: HookResult) -> None:
    """Log what a hook printed, so a failed or tampered hook can be traced afterwards."""
    for stream, output in (("stdout", result.stdout), ("stderr", result.stderr)):
        text = output.strip()
        if not text:
            continue
        if len(text) > _HOOK_OUTPUT_LOG_LIMIT:
            text = text[:_HOOK_OUTPUT_LOG_LIMIT] + " ... (truncated)"
        logger.log(level, "%s hook '%s' %s:\n%s", hook_type, script_name, stream, text)
