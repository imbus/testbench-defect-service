"""Finish moving an Excel client from legacy `.xls` workbooks to `.xlsx`.

Converting the workbooks (`clients.excel.xls_converter`) is only half of it: the client
picks its defect file by `file_type`, so it keeps reading the `.xls` until the configuration
says `.xlsx`, and an `.xls` left beside its `.xlsx` copy leaves people guessing which one is
current. This module does the rest - switching `file_type` in the configuration files and
setting the old workbooks aside - and says what is left to do by hand.

`file_type` is switched by editing that one line in place rather than by loading and
re-writing the file: a configuration file carries comments and an order its author chose,
and re-serialising it would throw both away.
"""

import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from testbench_defect_service.clients.excel.xls_converter import (
    ConversionResult,
    ConversionStatus,
)

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

#: Appended to a converted `.xls` workbook. The client looks for files by suffix, so a
#: `.xls.bak` is never mistaken for a defect file, and it is still plainly the old workbook.
SET_ASIDE_SUFFIX = ".bak"

# `file_type = ".xls"` (TOML) or `fileType=.xls` (`.properties`), keeping everything around it.
_XLS_FILE_TYPE_LINE = re.compile(
    r"""^(?P<head>[ \t]*(?:file_type|fileType)[ \t]*[=:][ \t]*)"""
    r"""(?P<quote>["']?)\.?xls(?P=quote)(?P<tail>[ \t]*(?:#.*)?)$""",
    re.MULTILINE | re.IGNORECASE,
)
_READONLY_TRUE_LINE = re.compile(
    r"""^[ \t]*(?:readonly|readOnly)[ \t]*[=:][ \t]*["']?true["']?[ \t]*(?:#.*)?$""",
    re.MULTILINE | re.IGNORECASE,
)


@dataclass
class WorkbookMigration:
    """What finishing the move from `.xls` to `.xlsx` changed, and what it could not do."""

    set_aside: list[Path] = field(default_factory=list)
    not_set_aside: list[tuple[Path, str]] = field(default_factory=list)
    switched: list[Path] = field(default_factory=list)
    still_readonly: list[Path] = field(default_factory=list)


def switch_file_type_to_xlsx(config_file: Path) -> bool:
    """Rewrite every `file_type` of `.xls` in *config_file* to `.xlsx`.

    Returns whether anything changed. A TOML file is parsed again afterwards, so an edit
    that would leave it unreadable is refused rather than written.
    """
    text = config_file.read_text(encoding="utf-8")
    switched, count = _XLS_FILE_TYPE_LINE.subn(r"\g<head>\g<quote>.xlsx\g<quote>\g<tail>", text)
    if not count:
        return False
    if config_file.suffix.lower() == ".toml":
        tomllib.loads(switched)
    config_file.write_text(switched, encoding="utf-8")
    return True


def sets_readonly(config_file: Path) -> bool:
    """Whether *config_file* sets `readonly = true` anywhere."""
    return bool(_READONLY_TRUE_LINE.search(config_file.read_text(encoding="utf-8")))


def set_aside(source: Path) -> Path:
    """Rename a converted workbook to `<name>.xls.bak`.

    Raises:
        FileExistsError: When that name is taken; the workbook is left where it is.
    """
    target = source.with_name(source.name + SET_ASIDE_SUFFIX)
    if target.exists():
        raise FileExistsError(f"'{target.name}' already exists")
    source.rename(target)
    return target


def project_properties_files(results: Iterable[ConversionResult]) -> list[Path]:
    """The `<Project>.properties` files beside the converted workbooks.

    Such a file can set `fileType` for its project on its own, so it has to be switched
    together with the main configuration.
    """
    found = {result.source.parent / f"{result.source.parent.name}.properties" for result in results}
    return sorted(path for path in found if path.is_file())


def finish_migration(
    results: list[ConversionResult], config_files: Iterable[Path]
) -> WorkbookMigration:
    """Switch *config_files* and the project files to `.xlsx`, then set the workbooks aside.

    Only call this when no workbook failed: a configuration switched to `.xlsx` with one
    project still on `.xls` would leave that project without a defect file.
    """
    migration = WorkbookMigration()
    for config_file in [*config_files, *project_properties_files(results)]:
        if switch_file_type_to_xlsx(config_file):
            migration.switched.append(config_file)
        if sets_readonly(config_file):
            migration.still_readonly.append(config_file)

    for result in results:
        if result.status is not ConversionStatus.CONVERTED:
            continue
        try:
            migration.set_aside.append(set_aside(result.source))
        except OSError as error:
            migration.not_set_aside.append((result.source, str(error)))
    return migration
