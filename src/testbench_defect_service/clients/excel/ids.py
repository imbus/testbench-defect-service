"""Defect IDs: their format, the next free number, and IDs several rows share."""

import re

import pandas as pd

from testbench_defect_service.clients.excel.config import (
    ExcelDefectClientConfig,
)
from testbench_defect_service.log import logger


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


def defect_id_pattern(config: ExcelDefectClientConfig) -> re.Pattern[str]:
    """A valid defect id, as the legacy connector checked it: prefix, spaces, exact digit count.

    The number is the first group.
    """
    digits = config.defect_id_digit_numbers
    number = rf"\d{{{digits}}}" if digits > 0 else r"\d+"
    return re.compile(rf"{re.escape(config.id_prefix)}\s*({number})")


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
