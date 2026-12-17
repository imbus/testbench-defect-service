"""`.properties` files are read once, the way `java.util.Properties` read them."""

from pathlib import Path

import pytest

from testbench_defect_service.clients.utils import load_properties_config_from_path
from testbench_defect_service.utils.conf_converter import ConfConversionError, parse_properties_file
from testbench_defect_service.utils.config import load_properties_config
from testbench_defect_service.utils.properties import parse_properties, read_properties

# Escaped backslashes, an ISO-8859-1 umlaut, a continued line, `:` as separator, a `\uXXXX`
# escape and a `!` comment - everything the legacy connector's Properties.load understood.
_LEGACY_BYTES = (
    b"! written by the legacy connector\n"
    b"presync.manual.command=C:\\\\scripts\\\\export.bat %1\n"
    + "status.value=Offen,Gepr\u00fcft\n".encode("iso-8859-1")
    + b"systemName = Excel \\\n"
    b"    Defects\n"
    b"worksheetName: defect \n"
    b"class.value=Gef\\u00e4hrlich\n"
    b"defect.id.prefix=Bug \n"
)

_EXPECTED = {
    "presync.manual.command": r"C:\scripts\export.bat %1",
    "status.value": "Offen,Gepr\u00fcft",
    "systemName": "Excel Defects",
    "worksheetName": "defect",
    "class.value": "Gef\u00e4hrlich",
    # The one value the connector did not trim: ids are prefix plus number.
    "defect.id.prefix": "Bug ",
}


@pytest.fixture
def legacy_file(tmp_path: Path) -> Path:
    path = tmp_path / "ExcelWrapper.properties"
    path.write_bytes(_LEGACY_BYTES)
    return path


@pytest.mark.unit
class TestOneReaderForMigrationAndRuntime:
    def test_the_shared_reader_reads_it_as_java_did(self, legacy_file: Path) -> None:
        assert read_properties(legacy_file) == _EXPECTED

    def test_migrate_reads_the_same_values(self, legacy_file: Path) -> None:
        assert parse_properties_file(legacy_file) == _EXPECTED

    def test_a_project_file_reads_the_same_values(self, legacy_file: Path) -> None:
        assert load_properties_config_from_path(legacy_file) == _EXPECTED

    def test_a_separate_client_config_file_reads_the_same_values(self, legacy_file: Path) -> None:
        assert load_properties_config(legacy_file) == _EXPECTED

    def test_a_utf8_file_keeps_its_umlauts(self, tmp_path: Path) -> None:
        """A file written for this service rather than for the connector may be UTF-8."""
        path = tmp_path / "project.properties"
        path.write_bytes("status.value=Gepr\u00fcft\n".encode())

        assert read_properties(path) == {"status.value": "Gepr\u00fcft"}

    def test_a_utf8_byte_order_mark_is_not_part_of_the_first_key(self, tmp_path: Path) -> None:
        path = tmp_path / "project.properties"
        path.write_bytes("systemName=Excel\n".encode("utf-8-sig"))

        assert read_properties(path) == {"systemName": "Excel"}


@pytest.mark.unit
class TestMigrateNamesTheLine:
    def test_entries_know_the_line_they_start_on(self) -> None:
        entries = parse_properties("# comment\na=1\nb=two \\\n  lines\n\nc=3\n")

        assert [(entry.line, entry.key) for entry in entries] == [(2, "a"), (3, "b"), (6, "c")]

    def test_a_key_set_twice_names_both_values_and_the_line(self, tmp_path: Path) -> None:
        path = tmp_path / "ExcelWrapper.properties"
        path.write_text("separator=,\n\nseparator=;\n", encoding="utf-8")

        with pytest.raises(ConfConversionError, match="line 3: 'separator' is set twice"):
            parse_properties_file(path)
