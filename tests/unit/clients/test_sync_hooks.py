import logging
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from testbench_defect_service.clients.utils import (
    HookResult,
    execute_sync_hook,
    split_hook_command,
)
from testbench_defect_service.exceptions import SyncHookError
from testbench_defect_service.models.config import PhaseCommands, SyncCommandConfig
from testbench_defect_service.models.defects import Protocol

_RUN = "testbench_defect_service.clients.utils._run_hook_process"
_OK = HookResult(returncode=0, stdout="", stderr="")


def _launched_command(run: MagicMock) -> list[str]:
    run.assert_called_once()
    command: list[str] = run.call_args.args[0]
    return command


@pytest.mark.unit
class TestSplitHookCommand:
    def test_a_bare_script_path_may_contain_spaces(self) -> None:
        command = r"C:\Program Files\hooks\export.bat"

        assert split_hook_command(command) == [command]

    def test_a_quoted_command_line_is_split_and_unquoted(self) -> None:
        command = r'"C:\Program Files\hooks\export.bat" "%1" "a b" plain'

        assert split_hook_command(command) == [
            r"C:\Program Files\hooks\export.bat",
            "%1",
            "a b",
            "plain",
        ]

    def test_backslashes_of_a_windows_path_are_kept(self) -> None:
        assert split_hook_command(r"C:\hooks\export.bat %1") == [r"C:\hooks\export.bat", "%1"]

    def test_an_unclosed_quote_is_an_error(self) -> None:
        with pytest.raises(ValueError, match="quotation"):
            split_hook_command('"C:\\hooks\\export.bat %1')


@pytest.mark.unit
class TestExecuteSyncHook:
    @staticmethod
    def _script(tmp_path: Path, name: str = "hook.bat") -> Path:
        script = tmp_path / name
        script.write_text("@echo off", encoding="utf-8")
        return script

    @staticmethod
    def _presync(command: str) -> PhaseCommands:
        return PhaseCommands(presync=SyncCommandConfig(manual=command))

    def test_a_bare_script_is_called_with_project_and_sync_type(self, tmp_path: Path) -> None:
        script = self._script(tmp_path)

        with patch(_RUN, return_value=_OK) as run:
            protocol = execute_sync_hook("demo", "manual", "presync", self._presync(str(script)))

        assert _launched_command(run) == [str(script), "demo", "manual"]
        assert protocol.successes
        assert not protocol.generalErrors

    def test_configured_arguments_replace_the_default_ones(self, tmp_path: Path) -> None:
        """The legacy connectors ran exactly the command line that was configured."""
        script = self._script(tmp_path)
        defect_file = tmp_path / "demo" / "defects.xlsx"

        with patch(_RUN, return_value=_OK) as run:
            protocol = execute_sync_hook(
                "demo",
                "manual",
                "presync",
                self._presync(f'"{script}" "%1" "a b"'),
                find_defect_file=lambda: defect_file,
            )

        assert _launched_command(run) == [str(script), str(defect_file), "a b"]
        assert protocol.successes

    def test_a_placeholder_inside_an_argument_is_replaced(self, tmp_path: Path) -> None:
        """The legacy connectors replaced `%1` wherever it stood, as in `--file=%1`."""
        script = self._script(tmp_path)
        defect_file = tmp_path / "demo" / "defects.xlsx"

        with patch(_RUN, return_value=_OK) as run:
            execute_sync_hook(
                "demo",
                "manual",
                "presync",
                self._presync(f'"{script}" --file=%1'),
                find_defect_file=lambda: defect_file,
            )

        assert _launched_command(run) == [str(script), f"--file={defect_file}"]

    def test_the_defect_file_is_only_looked_up_when_a_hook_asks_for_it(
        self, tmp_path: Path
    ) -> None:
        script = self._script(tmp_path)

        def unreadable() -> Path:
            raise AssertionError("looked up a defect file no argument asks for")

        with patch(_RUN, return_value=_OK):
            protocol = execute_sync_hook(
                "demo", "manual", "presync", self._presync(str(script)), find_defect_file=unreadable
            )

        assert protocol.successes

    def test_the_configured_timeout_is_passed_on(self, tmp_path: Path) -> None:
        script = self._script(tmp_path)
        commands = PhaseCommands(presync=SyncCommandConfig(manual=str(script)), timeout_seconds=5)

        with patch(_RUN, return_value=_OK) as run:
            execute_sync_hook("demo", "manual", "presync", commands)

        assert run.call_args.args[1] == 5

    def test_a_placeholder_without_a_defect_file_fails_and_nothing_runs(
        self, tmp_path: Path
    ) -> None:
        script = self._script(tmp_path)

        with patch(_RUN) as run, pytest.raises(SyncHookError) as raised:
            execute_sync_hook("demo", "manual", "presync", self._presync(f'"{script}" "%1"'))

        run.assert_not_called()
        assert "%1" in str(raised.value)
        assert raised.value.protocol.generalErrors

    def test_the_extension_of_the_script_is_checked_not_of_its_arguments(
        self, tmp_path: Path
    ) -> None:
        script = self._script(tmp_path, "hook.txt")

        with patch(_RUN) as run, pytest.raises(SyncHookError, match="unsupported"):
            execute_sync_hook("demo", "manual", "presync", self._presync(f'"{script}" other.bat'))

        run.assert_not_called()

    def test_a_missing_script_fails(self, tmp_path: Path) -> None:
        with patch(_RUN) as run, pytest.raises(SyncHookError, match="not found"):
            execute_sync_hook(
                "demo", "manual", "presync", self._presync(str(tmp_path / "missing.bat"))
            )

        run.assert_not_called()

    def test_an_unparsable_command_fails(self) -> None:
        with patch(_RUN) as run, pytest.raises(SyncHookError, match="could not be parsed"):
            execute_sync_hook("demo", "manual", "presync", self._presync('"C:\\hooks\\x.bat %1'))

        run.assert_not_called()

    def test_a_script_that_cannot_be_started_fails(self, tmp_path: Path) -> None:
        script = self._script(tmp_path)

        with (
            patch(_RUN, side_effect=PermissionError("access denied")),
            pytest.raises(SyncHookError, match="could not be executed"),
        ):
            execute_sync_hook("demo", "manual", "presync", self._presync(str(script)))

    def test_a_non_zero_exit_code_fails(self, tmp_path: Path) -> None:
        script = self._script(tmp_path)
        failed = HookResult(returncode=3, stdout="", stderr="")

        with patch(_RUN, return_value=failed), pytest.raises(SyncHookError, match="code 3"):
            execute_sync_hook("demo", "manual", "presync", self._presync(str(script)))

    def test_a_timeout_fails(self, tmp_path: Path) -> None:
        script = self._script(tmp_path)
        timed_out = HookResult(returncode=1, stdout="", stderr="", timed_out=True)

        with patch(_RUN, return_value=timed_out), pytest.raises(SyncHookError, match="stopped"):
            execute_sync_hook("demo", "manual", "presync", self._presync(str(script)))

    def test_a_failed_post_sync_hook_fails_too(self, tmp_path: Path) -> None:
        """A check-in that did not happen must not pass for a successful sync."""
        script = self._script(tmp_path)
        commands = PhaseCommands(postsync=SyncCommandConfig(manual=str(script)))
        failed = HookResult(returncode=1, stdout="", stderr="")

        with patch(_RUN, return_value=failed), pytest.raises(SyncHookError):
            execute_sync_hook("demo", "manual", "postsync", commands)

    def test_no_command_for_the_sync_type_reports_nothing(self, tmp_path: Path) -> None:
        script = self._script(tmp_path)

        with patch(_RUN) as run:
            protocol = execute_sync_hook("demo", "scheduled", "presync", self._presync(str(script)))

        run.assert_not_called()
        # TestBench lists every protocol key as a defect: an acknowledgement keyed by the
        # project showed up as a defect named like it.
        assert protocol == Protocol()

    def test_the_output_of_a_hook_is_logged_and_truncated(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        script = self._script(tmp_path)
        noisy = HookResult(returncode=2, stdout="checked out", stderr="x" * 10_000)

        with (
            caplog.at_level(logging.INFO),
            patch(_RUN, return_value=noisy),
            pytest.raises(SyncHookError),
        ):
            execute_sync_hook("demo", "manual", "presync", self._presync(str(script)))

        assert "checked out" in caplog.text
        assert "(truncated)" in caplog.text
        assert "x" * 10_000 not in caplog.text


def _real_script(tmp_path: Path, windows_body: str, posix_body: str) -> Path:
    if sys.platform == "win32":
        script = tmp_path / "hook.bat"
        script.write_text(f"@echo off\r\n{windows_body}\r\n", encoding="ascii")
    else:
        script = tmp_path / "hook.sh"
        script.write_text(f"#!/bin/sh\n{posix_body}\n", encoding="ascii")
        script.chmod(0o755)
    return script


@pytest.mark.unit
class TestRealHookProcess:
    """The hook really runs: only a real process shows how exit codes and hangs behave."""

    def test_a_script_exiting_with_one_fails(self, tmp_path: Path) -> None:
        script = _real_script(tmp_path, "echo failing & exit /b 1", "echo failing; exit 1")
        commands = PhaseCommands(presync=SyncCommandConfig(manual=str(script)))

        with pytest.raises(SyncHookError, match="code 1"):
            execute_sync_hook("demo", "manual", "presync", commands)

    def test_a_script_exiting_with_zero_succeeds(self, tmp_path: Path) -> None:
        script = _real_script(tmp_path, "exit /b 0", "exit 0")
        commands = PhaseCommands(presync=SyncCommandConfig(manual=str(script)))

        protocol = execute_sync_hook("demo", "manual", "presync", commands)

        assert protocol.successes

    def test_a_hanging_script_is_stopped_with_what_it_started(self, tmp_path: Path) -> None:
        """A child that outlives the killed shell must not keep the sync waiting."""
        script = _real_script(tmp_path, "ping -n 30 127.0.0.1 >nul", "sleep 30 & wait")
        commands = PhaseCommands(presync=SyncCommandConfig(manual=str(script)), timeout_seconds=1)

        started = time.monotonic()
        with pytest.raises(SyncHookError, match="did not finish within 1 seconds"):
            execute_sync_hook("demo", "manual", "presync", commands)

        assert time.monotonic() - started < 15
