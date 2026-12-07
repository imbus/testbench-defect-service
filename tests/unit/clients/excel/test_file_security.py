import contextlib
import os
import stat
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest

from testbench_defect_service.clients.excel import file_security
from testbench_defect_service.clients.excel.config import ExcelDefectClientConfig
from testbench_defect_service.clients.excel.file_utils import write_defect_row
from testbench_defect_service.models.defects import SyncContext

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows ACLs")
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits")

#: The well-known SID of "Everyone"; a name would differ with the Windows language.
_EVERYONE = "*S-1-1-0"


@pytest.fixture(autouse=True)
def _fresh_warnings() -> Iterator[None]:
    file_security._warned.clear()
    yield
    file_security._warned.clear()


@pytest.fixture
def config(tmp_path: Path) -> ExcelDefectClientConfig:
    return ExcelDefectClientConfig(
        system_name="Excel",
        excel_file_path=tmp_path,
        file_type=".csv",
        defects_data_header_line=1,
        defects_data_starting_line=2,
        separator=",",
        id_column_no=1,
        title_column_no=2,
        references_column_no=0,
        discoverer_column_no=0,
        lastedit_column_no=0,
        description_column_no=0,
        id_prefix="D-",
        defect_id_starting_value="1",
        defect_id_digit_numbers=4,
        control_fields=[],
    )


def _defect_file(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "defects.csv"
    path.write_text("id,title\nD-1,Bug\n", encoding="utf-8")
    return path


def _update_title(path: Path, config: ExcelDefectClientConfig, title: str = "Changed") -> None:
    write_defect_row(SyncContext(), path, config, 0, {"title": title})


def _saved_acl(path: Path, tmp_path: Path) -> str:
    """The file's DACL in SDDL form, as `icacls /save` writes it."""
    acl_file = tmp_path / f"acl-{path.name}-{len(list(tmp_path.glob('acl-*')))}.txt"
    subprocess.run(
        ["icacls", str(path), "/save", str(acl_file), "/Q"], check=True, capture_output=True
    )
    # UTF-16 little endian without a byte order mark.
    lines = acl_file.read_text(encoding="utf-16-le").splitlines()
    return lines[1]


@contextlib.contextmanager
def _opened_without_sharing(path: Path) -> Iterator[None]:
    """Hold *path* open for reading with share mode 0, so no one else may touch it."""
    import ctypes  # noqa: PLC0415 - Windows only
    from ctypes import wintypes  # noqa: PLC0415

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    generic_read, open_existing = 0x80000000, 3
    handle = kernel32.CreateFileW(str(path), generic_read, 0, None, open_existing, 0, None)
    assert handle != wintypes.HANDLE(-1).value, ctypes.get_last_error()  # type: ignore[attr-defined]
    try:
        yield
    finally:
        kernel32.CloseHandle(wintypes.HANDLE(handle))


@pytest.mark.unit
class TestReplaceKeepingSecurity:
    @windows_only
    def test_an_explicit_acl_survives_a_write(
        self, tmp_path: Path, config: ExcelDefectClientConfig
    ) -> None:
        defect_path = _defect_file(tmp_path / "data")
        subprocess.run(
            ["icacls", str(defect_path), "/grant", f"{_EVERYONE}:(R)"],
            check=True,
            capture_output=True,
        )
        before = _saved_acl(defect_path, tmp_path)

        _update_title(defect_path, config)

        assert _saved_acl(defect_path, tmp_path) == before
        assert defect_path.read_text(encoding="utf-8").splitlines()[1] == "D-1,Changed"

    @windows_only
    def test_a_failing_replace_file_is_warned_about_and_the_write_goes_ahead(
        self,
        tmp_path: Path,
        config: ExcelDefectClientConfig,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        defect_path = _defect_file(tmp_path / "data")
        unable_to_move = 1176

        with (
            patch.object(file_security, "_replace_file_windows", return_value=unable_to_move),
            caplog.at_level("WARNING"),
        ):
            _update_title(defect_path, config, "First")
            _update_title(defect_path, config, "Second")

        assert defect_path.read_text(encoding="utf-8").splitlines()[1] == "D-1,Second"
        warnings = [r for r in caplog.records if "Could not keep the permissions" in r.message]
        assert len(warnings) == 1, "one warning per file, not one per defect"

    @windows_only
    def test_a_file_open_without_sharing_is_refused_and_left_as_it_was(
        self, tmp_path: Path, config: ExcelDefectClientConfig
    ) -> None:
        """What Excel does while it shows the workbook: the write fails as a whole."""
        defect_path = _defect_file(tmp_path / "data")
        original = defect_path.read_bytes()

        with _opened_without_sharing(defect_path), pytest.raises(PermissionError):
            _update_title(defect_path, config)

        assert defect_path.read_bytes() == original
        assert [entry.name for entry in defect_path.parent.iterdir()] == ["defects.csv"]

    @posix_only
    def test_the_mode_bits_survive_a_write(
        self, tmp_path: Path, config: ExcelDefectClientConfig
    ) -> None:
        defect_path = _defect_file(tmp_path / "data")
        defect_path.chmod(0o640)

        _update_title(defect_path, config)

        assert stat.S_IMODE(defect_path.stat().st_mode) == 0o640

    def test_a_symlink_keeps_pointing_at_the_updated_file(
        self, tmp_path: Path, config: ExcelDefectClientConfig
    ) -> None:
        real_file = _defect_file(tmp_path / "storage")
        link_dir = tmp_path / "data"
        link_dir.mkdir()
        link = link_dir / "defects.csv"
        try:
            link.symlink_to(real_file)
        except OSError as exc:  # Windows without the symlink privilege
            pytest.skip(f"cannot create a symlink here: {exc}")

        _update_title(link, config)

        assert link.is_symlink()
        assert real_file.read_text(encoding="utf-8").splitlines()[1] == "D-1,Changed"
        assert not list(link_dir.glob("*.tmp"))
        assert not list(real_file.parent.glob("*.tmp"))

    def test_a_hard_link_is_warned_about(
        self,
        tmp_path: Path,
        config: ExcelDefectClientConfig,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        defect_path = _defect_file(tmp_path / "data")
        try:
            os.link(defect_path, tmp_path / "other-name.csv")
        except OSError as exc:
            pytest.skip(f"cannot create a hard link here: {exc}")

        with caplog.at_level("WARNING"):
            _update_title(defect_path, config)

        assert "other hard links" in caplog.text
