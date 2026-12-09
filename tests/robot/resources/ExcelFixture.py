# noqa: N999 - Robot Framework names a library after its module.
"""Defect files and client configurations for the Excel suites, built in a fresh folder.

Each suite gets its own copy, so a write in one suite never shows up in another, and the
files in the repository stay as they are.
"""

import csv
import hashlib
import json
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

import openpyxl  # type: ignore[import-untyped]
from robot.api.deco import keyword, library

_REPO = Path(__file__).resolve().parents[3]
_LEGACY_WORKBOOK = _REPO / "examples" / "excel" / "project_1" / "car_config.xls"
_UNIT_DATA = _REPO / "tests" / "unit" / "clients" / "excel" / "data"
_LEGACY_PROPERTIES = _UNIT_DATA / "ExcelWrapper.properties"

_HEADER = [
    *["id", "title", "discoverer", "status", "priority", "class"],
    *["lastupdate", "description", "references", "attributes", "isOpen"],
]
# A workbook cell holds no time zone, so the value written is a naive one.
_EDITED = datetime(2024, 3, 4, 10, 20)  # noqa: DTZ001


def _toml_value(value: Any) -> str:
    """A TOML value; JSON string escapes are valid TOML basic strings."""
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{k} = {_toml_value(v)}" for k, v in value.items()) + " }"
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    return json.dumps(value)


def _toml(settings: dict[str, Any]) -> str:
    """A flat TOML document, lists of tables written as `[[key]]` after the plain keys."""
    lines = []
    tables = []
    for key, value in settings.items():
        if isinstance(value, list) and value and isinstance(value[0], dict):
            for item in value:
                tables.append(f"\n[[{key}]]")
                tables.extend(f"{k} = {_toml_value(v)}" for k, v in item.items())
        else:
            lines.append(f"{key} = {_toml_value(value)}")
    return "\n".join(lines + tables) + "\n"


def _car_config_settings(root: Path, file_type: str) -> dict[str, Any]:
    return {
        "system_name": "Excel",
        "system_version": "1.0",
        "excel_file_path": str(root),
        "file_type": file_type,
        "worksheet_name": "defect",
        "simple_date_format": "dd.MM.yyyy HH:mm",
        "id_column_no": 1,
        "title_column_no": 2,
        "discoverer_column_no": 3,
        "lastedit_column_no": 7,
        "description_column_no": 8,
        "references_column_no": 9,
        "references_separator": ";",
        "id_prefix": "Bug ",
        "defect_id_starting_value": "112",
        "defect_id_digit_numbers": 3,
        "attributes": ["title", "status", "attributes"],
        "control_fields": [
            {
                "name": "status",
                "column_number": 4,
                "values": ["New", "InProgress", "Done"],
                "transitions": [
                    {"from_state": "New", "to_state": "InProgress"},
                    {"from_state": "InProgress", "to_state": "Done"},
                ],
            },
            {"name": "priority", "column_number": 5, "values": ["MustHave", "NiceToHave"]},
            {"name": "class", "column_number": 6, "values": ["Crash", "Error"]},
        ],
        "udfs": [
            {"name": "attributes", "column": 10, "type": "STRING"},
            {
                "name": "isOpen",
                "column": 11,
                "type": "BOOLEAN",
                "trueValue": "1-yes",
                "falseValue": "2-no",
            },
        ],
    }


@library(scope="GLOBAL")
class ExcelFixture:
    def __init__(self) -> None:
        self._roots: list[Path] = []

    @keyword
    def prepare_excel_project(self, kind: str) -> str:
        """Build the data folder and client configuration for *kind*; return the config path.

        - ``xlsx``: project ``car_config`` with three defects, configured in TOML.
        - ``xls``: the legacy sample workbook with the legacy ``ExcelWrapper.properties``,
          plus ``readonly=true``.
        - ``csv``: project ``csv_project`` whose data starts after a blank line.
        """
        root = Path(tempfile.mkdtemp(prefix=f"excel_{kind}_"))
        self._roots.append(root)
        return str(getattr(self, f"_prepare_{kind}")(root))

    def _prepare_xlsx(self, root: Path) -> Path:
        project = root / "car_config"
        project.mkdir()
        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.title = "defect"
        sheet.append(_HEADER)
        sheet.append(
            [
                "Bug 112",
                "Discount wrong",
                "tt-admin",
                "New",
                "MustHave",
                "Crash",
                _EDITED,
                "Third add-on gets no discount",
                "C:/tmp/1.txt",
                "efficient",
                "1-yes",
            ]
        )
        sheet.append(
            [
                "Bug 113",
                "Price is zero",
                "tt-admin",
                "InProgress",
                "NiceToHave",
                "Error",
                _EDITED,
                "Last car has no price",
                "",
                "usable",
                "2-no",
            ]
        )
        sheet.append(
            [
                "Bug 114",
                "Crash on 0",
                "tt-admin",
                "Done",
                "MustHave",
                "Crash",
                _EDITED,
                "Price 0 crashes",
                "",
                "reliable",
                "2-no",
            ]
        )
        workbook.save(project / "car_config.xlsx")
        config = root / "excel_client.toml"
        config.write_text(_toml(_car_config_settings(root, ".xlsx")), encoding="utf-8")
        return config

    def _prepare_xls(self, root: Path) -> Path:
        project = root / "car_config"
        project.mkdir()
        shutil.copy(_LEGACY_WORKBOOK, project / "car_config.xls")
        config = root / "ExcelWrapper.properties"
        legacy = _LEGACY_PROPERTIES.read_bytes().decode("iso-8859-1")
        lines = [line for line in legacy.splitlines() if not line.startswith("excelFilePath=")]
        path = root.as_posix()
        lines += [f"excelFilePath={path}", "readonly=true"]
        config.write_bytes("\n".join(lines).encode("iso-8859-1"))
        return config

    def _prepare_csv(self, root: Path) -> Path:
        project = root / "csv_project"
        project.mkdir()
        (project / "defects.csv").write_text(
            "id,title,status,lastEdited\n\nB1,First,Open,2024-01-01\nB2,Second,Open,2024-01-02\n",
            encoding="utf-8",
            newline="",
        )
        settings = {
            "system_name": "Excel",
            "excel_file_path": str(root),
            "file_type": ".csv",
            "separator": ",",
            "simple_date_format": "yyyy-MM-dd",
            "defects_data_header_line": 1,
            "defects_data_starting_line": 3,
            "id_column_no": 1,
            "title_column_no": 2,
            "lastedit_column_no": 4,
            "references_column_no": 0,
            "discoverer_column_no": 0,
            "description_column_no": 0,
            "id_prefix": "B",
            "defect_id_digit_numbers": 0,
            "control_fields": [
                {"name": "status", "column_number": 3, "values": ["Open", "Closed"]}
            ],
        }
        config = root / "excel_client.toml"
        config.write_text(_toml(settings), encoding="utf-8")
        return config

    @keyword
    def excel_defect_file(self, config_path: str) -> str:
        """The one defect file of the project the configuration at *config_path* serves."""
        root = Path(config_path).parent
        files = [
            p
            for p in root.rglob("*")
            if p.is_file() and p.parent != root and p.suffix in {".xlsx", ".xls", ".csv"}
        ]
        if len(files) != 1:
            raise AssertionError(f"Expected one defect file under {root}, found {files}")
        return str(files[0])

    @keyword
    def workbook_row(self, defect_file: str, row: int) -> list[Any]:
        """The cell values of *row* (1-based) of the first sheet of an ``.xlsx`` file."""
        workbook = openpyxl.load_workbook(defect_file)
        try:
            sheet = workbook.worksheets[0]
            return [cell.value for cell in sheet[int(row)]]
        finally:
            workbook.close()

    @keyword
    def workbook_row_count(self, defect_file: str) -> int:
        workbook = openpyxl.load_workbook(defect_file)
        try:
            return int(workbook.worksheets[0].max_row)
        finally:
            workbook.close()

    @keyword
    def delimited_lines(self, defect_file: str) -> list[list[str]]:
        """The rows of a delimited file as written, a blank line as an empty list."""
        with Path(defect_file).open(encoding="utf-8", newline="") as handle:
            return list(csv.reader(handle))

    @keyword
    def file_digest(self, path: str) -> str:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()

    @keyword
    def remove_excel_projects(self) -> None:
        for root in self._roots:
            shutil.rmtree(root, ignore_errors=True)
        self._roots.clear()
