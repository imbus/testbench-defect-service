"""Tests for the CLI commands that are not covered by the wizard tests."""

import io
import os
import sys
import tomllib
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from testbench_defect_service import cli as cli_module
from testbench_defect_service.clients.excel import xls_converter
from testbench_defect_service.utils import conf_converter, config_wizard

_AUTH_CONFIG = {"auth_type": "token", "token": "pat-123"}
_CREDENTIALS = ("password-hash", "password-salt")

_LEGACY_CONF_TEXT = """# legacy Jira wrapper configuration
wrapper.name: JiraWrapper
jira.baseUri: https://jira.example.com
jira.baseQuery: project = 'TB'
"""

_PREVIOUS_CONFIG = "# previous configuration\n"


@pytest.fixture
def legacy_conf(tmp_path):
    """A legacy Jira ``.conf`` file on disk, as the wrappers shipped it."""
    legacy_path = tmp_path / "jira.conf"
    legacy_path.write_text(_LEGACY_CONF_TEXT, encoding="utf-8")
    return legacy_path


@pytest.fixture
def answered_prompts():
    """Answer the two interactive steps of a Jira migration without a terminal."""
    with (
        patch.object(conf_converter, "prompt_service_credentials", return_value=_CREDENTIALS),
        patch.object(conf_converter, "prompt_jira_auth_config", return_value=_AUTH_CONFIG),
    ):
        yield


@pytest.fixture
def cancelled_auth():
    """The service login is given, but the Jira authentication setup is aborted."""
    with (
        patch.object(conf_converter, "prompt_service_credentials", return_value=_CREDENTIALS),
        patch.object(conf_converter, "prompt_jira_auth_config", return_value=None),
    ):
        yield


def answer_confirm(value: bool):
    """Patch the wizard's confirmation prompt to answer *value*."""
    return patch.object(
        config_wizard.questionary, "confirm", return_value=SimpleNamespace(unsafe_ask=lambda: value)
    )


def run_migrate(legacy_path, config_path, *extra_args):
    return CliRunner().invoke(
        cli_module.migrate,
        ["--from", str(legacy_path), "--path", str(config_path), *extra_args],
    )


@pytest.mark.unit
def test_migrate_writes_the_converted_configuration(legacy_conf, tmp_path, answered_prompts):
    """The whole point of the command: a legacy file becomes a usable config.toml."""
    config_path = tmp_path / "config.toml"

    result = run_migrate(legacy_conf, config_path)

    assert result.exit_code == 0, result.output
    written = config_path.read_text(encoding="utf-8")
    assert conf_converter.JIRA_CLIENT_CLASS in written
    assert 'server_url = "https://jira.example.com"' in written


@pytest.mark.unit
def test_migrate_backs_up_an_existing_configuration(legacy_conf, tmp_path, answered_prompts):
    """An existing config is never silently discarded - it is renamed out of the way first."""
    config_path = tmp_path / "config.toml"
    config_path.write_text(_PREVIOUS_CONFIG, encoding="utf-8")

    with answer_confirm(True):
        result = run_migrate(legacy_conf, config_path)

    assert result.exit_code == 0, result.output
    backups = list(tmp_path.glob("config.toml.backup*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == _PREVIOUS_CONFIG
    assert conf_converter.JIRA_CLIENT_CLASS in config_path.read_text(encoding="utf-8")


@pytest.mark.unit
def test_migrate_keeps_the_existing_configuration_when_declined(
    legacy_conf, tmp_path, answered_prompts
):
    """Declining the backup prompt must leave the existing configuration exactly as it was."""
    config_path = tmp_path / "config.toml"
    config_path.write_text(_PREVIOUS_CONFIG, encoding="utf-8")

    with answer_confirm(False):
        result = run_migrate(legacy_conf, config_path)

    assert result.exit_code == 0, result.output
    assert config_path.read_text(encoding="utf-8") == _PREVIOUS_CONFIG
    assert not list(tmp_path.glob("config.toml.backup*"))


@pytest.mark.unit
def test_migrate_reports_a_cancelled_conversion_without_a_traceback(
    legacy_conf, tmp_path, cancelled_auth
):
    """A cancelled prompt is a user decision, not a crash, so it must not spill a traceback."""
    config_path = tmp_path / "config.toml"

    result = run_migrate(legacy_conf, config_path)

    assert result.exit_code != 0
    assert "cancelled" in result.output.lower()
    assert "Traceback" not in result.output
    assert not config_path.exists()


@pytest.mark.unit
def test_migrate_leaves_an_existing_configuration_intact_when_cancelled(
    legacy_conf, tmp_path, cancelled_auth
):
    """A cancelled migration must be a no-op: the service still has to start afterwards."""
    config_path = tmp_path / "config.toml"
    config_path.write_text(_PREVIOUS_CONFIG, encoding="utf-8")

    result = run_migrate(legacy_conf, config_path)

    assert result.exit_code != 0
    assert config_path.read_text(encoding="utf-8") == _PREVIOUS_CONFIG
    assert not list(tmp_path.glob("config.toml.backup*"))


@pytest.mark.unit
def test_migrate_asks_for_the_source_type_when_the_extension_is_unknown(tmp_path):
    """Guessing the format would produce the wrong client, so the command asks for --type."""
    legacy_path = tmp_path / "wrapper.txt"
    legacy_path.write_text(_LEGACY_CONF_TEXT, encoding="utf-8")
    config_path = tmp_path / "config.toml"

    result = run_migrate(legacy_path, config_path)

    assert result.exit_code != 0
    assert "source type" in result.output
    assert not config_path.exists()


@pytest.mark.unit
def test_migrate_converts_an_unknown_extension_when_the_type_is_given(tmp_path, answered_prompts):
    """``--type`` is the escape hatch for wrapper files that were renamed."""
    legacy_path = tmp_path / "wrapper.txt"
    legacy_path.write_text(_LEGACY_CONF_TEXT, encoding="utf-8")
    config_path = tmp_path / "config.toml"

    result = run_migrate(legacy_path, config_path, "--type", "jira")

    assert result.exit_code == 0, result.output
    assert conf_converter.JIRA_CLIENT_CLASS in config_path.read_text(encoding="utf-8")


@pytest.mark.unit
def test_migrate_rejects_an_inconsistent_file_without_writing_anything(tmp_path, answered_prompts):
    """An inconsistent legacy file must abort with an explanation, not migrate halfway."""
    legacy_path = tmp_path / "jira.conf"
    legacy_path.write_text(
        "jira.baseUri: https://one.example.com\njira.baseUri: https://two.example.com\n",
        encoding="utf-8",
    )
    config_path = tmp_path / "config.toml"
    config_path.write_text(_PREVIOUS_CONFIG, encoding="utf-8")

    result = run_migrate(legacy_path, config_path)

    assert result.exit_code != 0
    assert "jira.baseUri" in result.output
    assert "Traceback" not in result.output
    assert config_path.read_text(encoding="utf-8") == _PREVIOUS_CONFIG
    assert not list(tmp_path.glob("config.toml.backup*"))


@pytest.mark.unit
def test_migrate_names_the_line_it_could_not_read(tmp_path, answered_prompts):
    """A file the parser chokes on has to say where, so the user can fix that line."""
    legacy_path = tmp_path / "jira.conf"
    legacy_path.write_text("wrapper.name: X\nthis line has no separator\n", encoding="utf-8")
    config_path = tmp_path / "config.toml"

    result = run_migrate(legacy_path, config_path)

    assert result.exit_code != 0
    assert "jira.conf line 2" in result.output
    assert not config_path.exists()


@pytest.mark.unit
def test_migrate_is_registered_on_the_cli():
    """A command that is not registered is unreachable, which is the bug being fixed."""
    assert "migrate" in cli_module.cli.commands


class _RecordingWorkbook:
    def __init__(self, source, journal):
        self.source = source
        self.journal = journal

    def SaveAs(self, path, FileFormat):  # noqa: N802, N803 - COM naming
        Path(path).write_bytes(b"converted")
        self.journal.append(Path(path).name)

    def Close(self, SaveChanges):  # noqa: N802, N803 - COM naming
        pass


class _RecordingExcel:
    """An Excel stand-in that really writes the .xlsx files it is asked to save."""

    def __init__(self, unopenable=()):
        self.journal: list[str] = []
        self.unopenable = set(unopenable)
        self.quit_calls = 0
        excel = self

        class _Workbooks:
            def Open(self, path):  # noqa: N802 - COM naming
                if Path(path).name in excel.unopenable:
                    raise RuntimeError("Excel could not open the file")
                return _RecordingWorkbook(path, excel.journal)

        self.Workbooks = _Workbooks()


def fake_excel(excel):
    """Patch the converter's Excel context manager to yield *excel*."""

    @contextmanager
    def _application():
        try:
            yield excel
        finally:
            excel.quit_calls += 1

    return patch.object(xls_converter, "excel_application", _application)


def run_migrate_workbook(path, *extra_args):
    return CliRunner().invoke(cli_module.migrate, ["workbook", str(path), *extra_args])


def make_legacy_workbook(directory, name):
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"legacy workbook")
    return path


@pytest.mark.unit
def test_migrate_workbook_is_registered_as_a_subcommand_of_migrate():
    assert "workbook" in cli_module.migrate.commands


@pytest.mark.unit
def test_migrate_still_converts_a_legacy_configuration_without_a_subcommand(
    legacy_conf, tmp_path, answered_prompts
):
    """Turning `migrate` into a group must not change how it was already invoked."""
    config_path = tmp_path / "config.toml"

    result = run_migrate(legacy_conf, config_path)

    assert result.exit_code == 0, result.output
    assert config_path.exists()


@pytest.mark.unit
def test_migrate_without_a_legacy_file_or_a_subcommand_asks_for_one():
    result = CliRunner().invoke(cli_module.migrate, [])

    assert result.exit_code != 0
    assert "--from" in result.output


@pytest.mark.unit
def test_migrate_workbook_converts_a_folder_of_legacy_workbooks(tmp_path):
    make_legacy_workbook(tmp_path, "baseline.xls")
    make_legacy_workbook(tmp_path / "nested", "inner.xls")
    excel = _RecordingExcel()

    with fake_excel(excel):
        result = run_migrate_workbook(tmp_path)

    assert result.exit_code == 0, result.output
    assert sorted(excel.journal) == ["baseline.xlsx", "inner.xlsx"]
    assert (tmp_path / "nested" / "inner.xlsx").exists()


@pytest.mark.unit
def test_migrate_workbook_quits_excel_even_when_a_workbook_fails(tmp_path):
    """A stranded Excel process would keep a file handle on the user's workbooks."""
    make_legacy_workbook(tmp_path, "broken.xls")
    excel = _RecordingExcel(unopenable={"broken.xls"})

    with fake_excel(excel):
        result = run_migrate_workbook(tmp_path)

    assert excel.quit_calls == 1
    assert result.exit_code != 0
    assert "broken.xls" in result.output


@pytest.mark.unit
def test_migrate_workbook_reports_a_workbook_it_skipped(tmp_path):
    make_legacy_workbook(tmp_path, "baseline.xls")
    (tmp_path / "baseline.xlsx").write_bytes(b"converted earlier")
    excel = _RecordingExcel()

    with fake_excel(excel):
        result = run_migrate_workbook(tmp_path)

    assert result.exit_code == 0, result.output
    assert "skipped" in result.output.lower()
    assert excel.journal == []


@pytest.mark.unit
def test_migrate_workbook_says_so_when_there_is_nothing_to_convert(tmp_path):
    excel = _RecordingExcel()

    with fake_excel(excel):
        result = run_migrate_workbook(tmp_path)

    assert result.exit_code == 0, result.output
    assert "No .xls" in result.output


@pytest.mark.unit
def test_migrate_workbook_explains_a_missing_excel_without_a_traceback(tmp_path):
    make_legacy_workbook(tmp_path, "baseline.xls")

    @contextmanager
    def _no_excel():
        raise xls_converter.XlsConversionError("Excel automation is not installed")
        yield  # pragma: no cover

    with patch.object(xls_converter, "excel_application", _no_excel):
        result = run_migrate_workbook(tmp_path)

    assert result.exit_code != 0
    assert "Excel automation is not installed" in result.output
    assert "Traceback" not in result.output


@pytest.mark.unit
def test_migrate_workbook_rejects_a_path_that_does_not_exist(tmp_path):
    result = run_migrate_workbook(tmp_path / "nope")

    assert result.exit_code != 0


@pytest.mark.unit
def test_migrate_workbook_report_survives_a_legacy_console_encoding(tmp_path):
    """Decoration Windows' cp1252 console cannot encode crashes the run after the

    workbooks were already converted, losing the report of what happened.
    """
    make_legacy_workbook(tmp_path, "converted.xls")
    make_legacy_workbook(tmp_path, "skipped.xls")
    (tmp_path / "skipped.xlsx").write_bytes(b"converted earlier")
    excel = _RecordingExcel()

    with fake_excel(excel):
        result = run_migrate_workbook(tmp_path)

    assert result.exit_code == 0, result.output
    result.output.encode("cp1252")


@pytest.mark.unit
def test_migrate_workbook_report_distinguishes_workbooks_sharing_a_name(tmp_path):
    """Real trees hold the same workbook name in several folders; bare names are useless."""
    make_legacy_workbook(tmp_path / "first", "current baseline.xls")
    make_legacy_workbook(tmp_path / "second", "current baseline.xls")
    excel = _RecordingExcel()

    with fake_excel(excel):
        result = run_migrate_workbook(tmp_path)

    assert result.exit_code == 0, result.output
    assert str(Path("first") / "current baseline.xls") in result.output
    assert str(Path("second") / "current baseline.xls") in result.output


@pytest.mark.unit
def test_migrate_workbook_names_the_workbook_when_given_a_single_file(tmp_path):
    """A single file is its own root, which must not report itself as '.'."""
    source = make_legacy_workbook(tmp_path, "baseline.xls")
    excel = _RecordingExcel()

    with fake_excel(excel):
        result = run_migrate_workbook(source)

    assert result.exit_code == 0, result.output
    assert "converted: baseline.xls -> baseline.xlsx" in result.output


# ---------------------------------------------------------------------------
# .xls is read-only: migrate makes that a decision, migrate workbook finishes the switch
# ---------------------------------------------------------------------------


@pytest.fixture
def legacy_xls_setup(tmp_path):
    """A legacy Excel connector configuration for a folder of .xls projects."""
    data = tmp_path / "defects"
    make_legacy_workbook(data / "alpha", "alpha.xls")
    (data / "alpha" / "alpha.properties").write_text(
        "# project file\nfileType=.xls\n", encoding="utf-8"
    )
    legacy_path = tmp_path / "genericexcel.properties"
    legacy_path.write_text(f"excelFilePath={data.as_posix()}\nfileType=.xls\n", encoding="utf-8")
    return SimpleNamespace(legacy=legacy_path, data=data, config=tmp_path / "config.toml")


@pytest.fixture
def service_login():
    with patch.object(conf_converter, "prompt_service_credentials", return_value=_CREDENTIALS):
        yield


def _client_config(config_path):
    return tomllib.loads(config_path.read_text("utf-8"))["testbench-defect-service"][
        "client_config"
    ]


@pytest.mark.unit
def test_migrate_of_xls_without_a_terminal_requires_the_xls_mode(legacy_xls_setup, service_login):
    result = run_migrate(legacy_xls_setup.legacy, legacy_xls_setup.config)

    assert result.exit_code != 0
    assert "--xls-mode" in result.output
    assert not legacy_xls_setup.config.exists()


@pytest.mark.unit
def test_migrate_of_xls_kept_readonly_writes_a_readonly_configuration(
    legacy_xls_setup, service_login
):
    result = run_migrate(legacy_xls_setup.legacy, legacy_xls_setup.config, "--xls-mode", "readonly")

    assert result.exit_code == 0, result.output
    client_config = _client_config(legacy_xls_setup.config)
    assert client_config["file_type"] == ".xls"
    assert client_config["readonly"] is True
    assert (legacy_xls_setup.data / "alpha" / "alpha.xls").exists()


@pytest.mark.unit
def test_migrate_of_xls_converted_switches_everything_to_xlsx(legacy_xls_setup, service_login):
    with fake_excel(_RecordingExcel()):
        result = run_migrate(
            legacy_xls_setup.legacy, legacy_xls_setup.config, "--xls-mode", "convert"
        )

    assert result.exit_code == 0, result.output
    client_config = _client_config(legacy_xls_setup.config)
    assert client_config["file_type"] == ".xlsx"
    assert client_config["readonly"] is False
    project = legacy_xls_setup.data / "alpha"
    assert (project / "alpha.xlsx").exists()
    assert not (project / "alpha.xls").exists()
    assert (project / "alpha.xls.bak").exists()
    # The project's own file would otherwise switch it back to the .xls it no longer has.
    assert (project / "alpha.properties").read_text("utf-8") == "# project file\nfileType=.xlsx\n"
    assert "Still to do" in result.output
    assert "sync hooks" in result.output


@pytest.mark.unit
def test_migrate_of_xls_writes_nothing_when_a_workbook_fails(legacy_xls_setup, service_login):
    legacy_xls_setup.config.write_text(_PREVIOUS_CONFIG, encoding="utf-8")

    with fake_excel(_RecordingExcel(unopenable={"alpha.xls"})):
        result = run_migrate(
            legacy_xls_setup.legacy, legacy_xls_setup.config, "--xls-mode", "convert"
        )

    assert result.exit_code != 0
    assert legacy_xls_setup.config.read_text("utf-8") == _PREVIOUS_CONFIG
    assert (legacy_xls_setup.data / "alpha" / "alpha.xls").exists()
    assert "fileType=.xls" in (legacy_xls_setup.data / "alpha" / "alpha.properties").read_text(
        "utf-8"
    )


@pytest.mark.unit
def test_migrate_takes_readonly_from_the_command_line(tmp_path, service_login):
    legacy_path = tmp_path / "genericexcel.properties"
    legacy_path.write_text(f"excelFilePath={tmp_path.as_posix()}\nfileType=.csv\n", "utf-8")
    config_path = tmp_path / "config.toml"

    result = run_migrate(legacy_path, config_path, "--readonly", "false")

    assert result.exit_code == 0, result.output
    assert _client_config(config_path)["readonly"] is False


@pytest.mark.unit
def test_migrate_of_a_file_that_does_not_say_requires_readonly(tmp_path, service_login):
    legacy_path = tmp_path / "genericexcel.properties"
    legacy_path.write_text(f"excelFilePath={tmp_path.as_posix()}\nfileType=.csv\n", "utf-8")

    result = run_migrate(legacy_path, tmp_path / "config.toml")

    assert result.exit_code != 0
    assert "--readonly true or --readonly false" in result.output


_SERVICE_CONFIG = """# service configuration
[testbench-defect-service.client_config]
excel_file_path = "defects"
file_type = ".xls"  # legacy workbooks
readonly = true

[testbench-defect-service.client_config.projects.beta]
file_type = '.xls'
"""


@pytest.mark.unit
def test_migrate_workbook_with_config_switches_the_file_type_in_place(tmp_path):
    data = tmp_path / "defects"
    make_legacy_workbook(data / "alpha", "alpha.xls")
    config_path = tmp_path / "config.toml"
    config_path.write_text(_SERVICE_CONFIG, encoding="utf-8")

    with fake_excel(_RecordingExcel()):
        result = run_migrate_workbook(data, "--config", str(config_path))

    assert result.exit_code == 0, result.output
    # Only the file_type lines change - comments and layout are the user's.
    assert config_path.read_text("utf-8") == _SERVICE_CONFIG.replace('".xls"', '".xlsx"').replace(
        "'.xls'", "'.xlsx'"
    )
    assert (data / "alpha" / "alpha.xls.bak").exists()
    assert not (data / "alpha" / "alpha.xls").exists()
    assert "still sets readonly = true" in result.output


@pytest.mark.unit
def test_migrate_workbook_without_config_leaves_the_workbooks_and_says_what_is_left(tmp_path):
    source = make_legacy_workbook(tmp_path, "alpha.xls")

    with fake_excel(_RecordingExcel()):
        result = run_migrate_workbook(tmp_path)

    assert result.exit_code == 0, result.output
    assert source.exists()
    assert 'file_type = ".xlsx"' in result.output
    assert "--config" in result.output


@pytest.mark.unit
def test_migrate_workbook_changes_no_config_when_a_workbook_fails(tmp_path):
    make_legacy_workbook(tmp_path / "defects", "good.xls")
    make_legacy_workbook(tmp_path / "defects", "broken.xls")
    config_path = tmp_path / "config.toml"
    config_path.write_text(_SERVICE_CONFIG, encoding="utf-8")

    with fake_excel(_RecordingExcel(unopenable={"broken.xls"})):
        result = run_migrate_workbook(tmp_path / "defects", "--config", str(config_path))

    assert result.exit_code != 0
    assert config_path.read_text("utf-8") == _SERVICE_CONFIG
    assert (tmp_path / "defects" / "good.xls").exists()
    assert "not switched" in result.output


@pytest.mark.unit
def test_migrate_workbook_reports_a_config_without_an_xls_file_type(tmp_path):
    make_legacy_workbook(tmp_path / "defects", "alpha.xls")
    config_path = tmp_path / "config.toml"
    config_path.write_text('file_type = ".csv"\n', encoding="utf-8")

    with fake_excel(_RecordingExcel()):
        result = run_migrate_workbook(tmp_path / "defects", "--config", str(config_path))

    assert result.exit_code == 0, result.output
    assert "sets no file_type of .xls" in result.output


@pytest.mark.unit
def test_cli_loads_dotenv_from_the_working_directory(tmp_path, monkeypatch):
    """The wizard writes ./.env, so the CLI must read ./.env, not one next to the package."""
    # setenv first so monkeypatch records the original state and restores it on teardown
    monkeypatch.setenv("PROBE_DOTENV_VAR", "")
    monkeypatch.delenv("PROBE_DOTENV_VAR")
    (tmp_path / ".env").write_text("PROBE_DOTENV_VAR=found\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    # The group callback runs before the subcommand's eager --help exits.
    result = CliRunner().invoke(cli_module.cli, ["init", "--help"])

    assert result.exit_code == 0
    assert os.environ["PROBE_DOTENV_VAR"] == "found"


@pytest.mark.unit
def test_cli_falls_back_to_package_dotenv_lookup_when_cwd_has_none(tmp_path, monkeypatch):
    """Without a .env in the working directory, the previous package-upward lookup is used."""
    # setenv first so monkeypatch records the original state and restores it on teardown
    monkeypatch.setenv("PROBE_DOTENV_VAR", "")
    monkeypatch.delenv("PROBE_DOTENV_VAR")
    workdir = tmp_path / "workdir"
    workdir.mkdir()
    fallback = tmp_path / "install" / ".env"
    fallback.parent.mkdir()
    fallback.write_text("PROBE_DOTENV_VAR=fallback\n", encoding="utf-8")
    monkeypatch.chdir(workdir)

    def fake_find_dotenv(*, usecwd: bool = False) -> str:
        return "" if usecwd else str(fallback)

    monkeypatch.setattr(cli_module, "find_dotenv", fake_find_dotenv)

    result = CliRunner().invoke(cli_module.cli, ["init", "--help"])

    assert result.exit_code == 0
    assert os.environ["PROBE_DOTENV_VAR"] == "fallback"


@pytest.mark.unit
def test_start_configures_logging_before_building_app_config(tmp_path):
    """Credential warnings logged while AppConfig is built must use the configured handlers."""
    calls = []
    logging_config = object()

    def build_app_config(**_kwargs):
        calls.append("app_config")
        raise SystemExit(1)  # stop before the server is started

    with (
        patch.object(cli_module, "resolve_config_file_path", return_value=tmp_path / "c.toml"),
        patch.object(
            cli_module, "load_service_config", return_value=SimpleNamespace(logging=logging_config)
        ),
        patch.object(
            cli_module, "setup_logging", side_effect=lambda *_a, **_kw: calls.append("logging")
        ) as setup_logging,
        patch.object(cli_module, "AppConfig", side_effect=build_app_config),
    ):
        CliRunner().invoke(cli_module.start, ["--dev"])

    assert calls == ["logging", "app_config"]
    setup_logging.assert_called_once_with(logging_config, debug=True)


@pytest.mark.unit
def test_ctrl_c_anywhere_in_the_wizard_ends_configure(tmp_path):
    """One Ctrl+C ends the whole wizard, not just the prompt it lands on."""
    with patch.object(cli_module, "configure_client_only", side_effect=KeyboardInterrupt):
        result = CliRunner().invoke(
            cli_module.configure, ["--path", str(tmp_path / "config.toml"), "--client-only"]
        )

    assert result.exit_code == 130
    assert "Configuration cancelled." in result.output


def test_output_in_an_encoding_without_emoji_does_not_fail(monkeypatch):
    """Redirected output on Windows is cp1252; the banners' emoji must not crash a command."""
    raw = io.BytesIO()
    narrow = io.TextIOWrapper(raw, encoding="cp1252", newline="\n")
    monkeypatch.setattr(sys, "stdout", narrow)

    cli_module.tolerate_narrow_output_encoding()
    print("\N{CLOSED LOCK WITH KEY} Step 2")  # noqa: T201
    narrow.flush()

    assert raw.getvalue() == b"? Step 2\n"
