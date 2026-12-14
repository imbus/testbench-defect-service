import os
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import openpyxl
import pytest
from sanic import NotFound, SanicException, ServerError

from testbench_defect_service.clients.excel.client import ExcelDefectClient
from testbench_defect_service.clients.excel.config import (
    ControlFields,
    ExcelDefectClientConfig,
    ProjectConfig,
    Transition,
    UserDefinedAttributeConfig,
)
from testbench_defect_service.clients.excel.utils import (
    _SHEET_ROW_LIMITS,
    row_limit_problem,
)
from testbench_defect_service.clients.utils import HookResult
from testbench_defect_service.exceptions import SyncHookError
from testbench_defect_service.models.config import PhaseCommands, SyncCommandConfig
from testbench_defect_service.models.defects import (
    Defect,
    DefectFieldSyncOption,
    Login,
    Protocol,
    ProtocolCode,
    ProtocolledDefectSet,
    SyncContext,
    UserDefinedFieldProperties,
    ValueType,
)

_RUN_HOOK = "testbench_defect_service.clients.utils._run_hook_process"
_HOOK_OK = HookResult(returncode=0, stdout="", stderr="")


@pytest.fixture
def excel_project_path(tmp_path: Path) -> Path:
    project_path = tmp_path / "demo"
    project_path.mkdir()
    (project_path / "defects.csv").write_text(
        "id,title,references,reporter,lastEdited,description,status\n"
        "D-1,Demo,,Alice,2024-01-01,Example,Open\n",
        encoding="utf-8",
    )
    return tmp_path


@pytest.fixture
def config(excel_project_path: Path) -> ExcelDefectClientConfig:
    return ExcelDefectClientConfig(
        system_name="Excel",
        excel_file_path=excel_project_path,
        file_type=".csv",
        simple_date_format="yyyy-MM-dd",
        defects_data_header_line=1,
        defects_data_starting_line=2,
        separator=",",
        control_fields=[
            ControlFields(name="status", column_number=7, values=["Open", "Closed"]),
        ],
        id_column_no=1,
        title_column_no=2,
        references_column_no=3,
        discoverer_column_no=4,
        lastedit_column_no=5,
        description_column_no=6,
        references_separator=";",
        id_prefix="D-",
        defect_id_starting_value="1",
        defect_id_digit_numbers=4,
    )


@pytest.mark.unit
def test_get_defects_returns_empty_result_when_sync_control_field_mapping_is_missing(
    config: ExcelDefectClientConfig,
):
    client = ExcelDefectClient(config)

    result = client.get_defects(
        "demo",
        SyncContext(
            iTBProject="string",
            statusAttribute="status",
            priorityAttribute="priority",
            classAttribute="classification",
        ),
    )

    assert result.value == []
    assert result.protocol.generalErrors is not None
    assert [entry.code for entry in result.protocol.generalErrors] == [
        ProtocolCode.IMPORT_ERROR,
        ProtocolCode.IMPORT_ERROR,
    ]
    assert [entry.message for entry in result.protocol.generalErrors] == [
        "Cannot import Excel defects: sync attribute 'priority' for 'priority' is not configured in the Excel control fields.",  # noqa: E501
        "Cannot import Excel defects: sync attribute 'classification' for 'classification' is not configured in the Excel control fields.",  # noqa: E501
    ]
    assert not result.protocol.generalWarnings
    assert not result.protocol.successes


@pytest.fixture
def syncable_project_path(tmp_path: Path) -> Path:
    project_path = tmp_path / "demo"
    project_path.mkdir()
    (project_path / "defects.csv").write_text(
        "id,title,references,reporter,lastEdited,description,status,priority,classification\n"
        "D-0001,Demo,,Alice,2024-01-01,Example,Open,High,Bug\n",
        encoding="utf-8",
    )
    return tmp_path


@pytest.fixture
def syncable_config(syncable_project_path: Path) -> ExcelDefectClientConfig:
    return ExcelDefectClientConfig(
        system_name="Excel",
        excel_file_path=syncable_project_path,
        file_type=".csv",
        simple_date_format="yyyy-MM-dd",
        defects_data_header_line=1,
        defects_data_starting_line=2,
        separator=",",
        control_fields=[
            ControlFields(name="status", column_number=7, values=["Open", "Closed"]),
            ControlFields(name="priority", column_number=8, values=["High", "Low"]),
            ControlFields(name="classification", column_number=9, values=["Bug", "Feature"]),
        ],
        id_column_no=1,
        title_column_no=2,
        references_column_no=3,
        discoverer_column_no=4,
        lastedit_column_no=5,
        description_column_no=6,
        references_separator=";",
        id_prefix="D-",
        defect_id_starting_value="1",
        defect_id_digit_numbers=4,
    )


@pytest.fixture
def sync_context() -> SyncContext:
    return SyncContext(
        iTBProject="itb",
        statusAttribute="status",
        priorityAttribute="priority",
        classAttribute="classification",
    )


@pytest.fixture
def defect() -> Defect:
    return Defect(
        title="Locked file defect",
        description="Created while the workbook was open",
        reporter="Alice",
        status="Open",
        priority="High",
        classification="Bug",
        lastEdited=datetime(2024, 5, 1, tzinfo=UTC),
        references=[],
        principal=Login(username="", password=""),
    )


@pytest.mark.unit
def test_create_defect_returns_null_id_when_file_is_locked(
    syncable_config: ExcelDefectClientConfig,
    sync_context: SyncContext,
    defect: Defect,
    monkeypatch: pytest.MonkeyPatch,
):
    """TestBench reads `value` as an Option; an empty string becomes Some("") and trips its
    non-empty ID assertion, aborting the whole sync. A failed create must report null."""
    locked_path = syncable_config.excel_file_path / "demo" / "defects.csv"

    def raise_permission_error(*_args, **_kwargs):
        raise PermissionError(13, "Permission denied", str(locked_path))

    monkeypatch.setattr(
        "testbench_defect_service.clients.excel.client.write_defect_row",
        raise_permission_error,
    )
    client = ExcelDefectClient(syncable_config)

    result = client.create_defect("demo", defect, sync_context)

    assert result.value is None
    assert result.protocol.generalErrors is not None
    assert [entry.code for entry in result.protocol.generalErrors] == [ProtocolCode.INSERT_ERROR]


@pytest.mark.unit
def test_create_defect_reports_locked_file_hint_when_permission_is_denied(
    syncable_config: ExcelDefectClientConfig,
    sync_context: SyncContext,
    defect: Defect,
    monkeypatch: pytest.MonkeyPatch,
):
    locked_path = syncable_config.excel_file_path / "demo" / "defects.csv"

    def raise_permission_error(*_args, **_kwargs):
        raise PermissionError(13, "Permission denied", str(locked_path))

    monkeypatch.setattr(
        "testbench_defect_service.clients.excel.client.write_defect_row",
        raise_permission_error,
    )
    client = ExcelDefectClient(syncable_config)

    result = client.create_defect("demo", defect, sync_context)

    assert result.protocol.generalErrors is not None
    message = result.protocol.generalErrors[0].message
    assert message is not None
    assert "defects.csv" in message
    assert "open in another program" in message
    assert "close the file" in message.lower()


@pytest.mark.unit
def test_create_defect_explains_why_when_a_sync_attribute_has_no_control_field(
    syncable_config: ExcelDefectClientConfig,
    defect: Defect,
):
    """A failed create must never come back with an empty protocol: TestBench would report
    the defect as failed with no reason for the user to act on."""
    client = ExcelDefectClient(syncable_config)
    sync_context = SyncContext(
        iTBProject="itb",
        statusAttribute="status",
        priorityAttribute="priority",
        classAttribute="severity",  # the config has no control field of that name
    )

    result = client.create_defect("demo", defect, sync_context)

    assert result.value is None
    assert result.protocol.errors
    assert "severity" in result.protocol.errors
    message = result.protocol.errors["severity"][0].message
    assert message is not None
    assert "not configured as a control field" in message


@pytest.mark.unit
def test_class_attribute_of_a_legacy_project_reaches_the_classification_field(
    syncable_config: ExcelDefectClientConfig,
    defect: Defect,
):
    """A TestBench project set up against the legacy connector sends `class`. It must keep
    working against a config that calls the control field `classification`."""
    client = ExcelDefectClient(syncable_config)
    sync_context = SyncContext(
        iTBProject="itb",
        statusAttribute="status",
        priorityAttribute="priority",
        classAttribute="class",
    )

    listed = client.get_defects("demo", sync_context)
    created = client.create_defect("demo", defect, sync_context)

    assert not listed.protocol.generalErrors
    assert [d.classification for d in listed.value] == ["Bug"]
    assert created.value is not None


@pytest.mark.unit
def test_create_defect_returns_null_id_when_client_is_readonly(
    syncable_config: ExcelDefectClientConfig,
    sync_context: SyncContext,
    defect: Defect,
):
    syncable_config.readonly = True
    client = ExcelDefectClient(syncable_config)

    result = client.create_defect("demo", defect, sync_context)

    assert result.value is None


@pytest.mark.unit
def test_create_defect_returns_null_id_when_project_is_missing(
    syncable_config: ExcelDefectClientConfig,
    sync_context: SyncContext,
    defect: Defect,
):
    client = ExcelDefectClient(syncable_config)

    result = client.create_defect("nope", defect, sync_context)

    assert result.value is None
    assert result.protocol.generalErrors is not None


@pytest.mark.unit
def test_update_defect_does_not_poison_buffer_when_write_fails(
    syncable_config: ExcelDefectClientConfig,
    sync_context: SyncContext,
    defect: Defect,
    monkeypatch: pytest.MonkeyPatch,
):
    """A failed write leaves the file mtime untouched, so the buffered frame is never
    refreshed. It must therefore not carry changes that were never persisted."""
    syncable_config.buffer_max_age_minutes = 60
    syncable_config.buffer_max_size_mib = 64
    defect_path = syncable_config.excel_file_path / "demo" / "defects.csv"

    def raise_permission_error(*_args, **_kwargs):
        raise PermissionError(13, "Permission denied", str(defect_path))

    monkeypatch.setattr(
        "testbench_defect_service.clients.excel.client.write_defect_row",
        raise_permission_error,
    )
    client = ExcelDefectClient(syncable_config)

    defect.status = "Closed"
    protocol = client.update_defect("demo", "D-0001", defect, sync_context)

    assert protocol.errors
    buffered = client.get_defects("demo", sync_context)
    assert [d.status for d in buffered.value] == ["Open"]


# ---------------------------------------------------------------------------
# Clearing fields on update
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_update_defect_clears_fields_that_arrive_empty(
    syncable_config: ExcelDefectClientConfig,
    sync_context: SyncContext,
    defect: Defect,
):
    """TestBench sends the full defect state on update, so a title the user cleared arrives as
    null. Keeping the old cell would strand the file on a value nobody can see any more."""
    defect_path = syncable_config.excel_file_path / "demo" / "defects.csv"
    client = ExcelDefectClient(syncable_config)

    protocol = client.update_defect(
        "demo",
        "D-0001",
        defect.model_copy(update={"title": None, "description": None, "reporter": None}),
        sync_context,
    )

    assert not protocol.errors
    row = defect_path.read_text(encoding="utf-8").splitlines()[1].split(",")
    assert row[0] == "D-0001"
    assert row[1] == ""  # title
    assert row[3] == ""  # reporter
    assert row[5] == ""  # description


@pytest.mark.unit
def test_update_defect_leaves_columns_the_payload_never_mentions_untouched(
    syncable_config: ExcelDefectClientConfig,
    sync_context: SyncContext,
    defect: Defect,
):
    """An absent field means 'not synced' and must keep its cell; only a field that is present
    and empty clears one. Boolean UDFs rely on this - TestBench sends them as duplicate
    null-and-value entries, so a null must never be able to blank a cell on its own."""
    defect_path = syncable_config.excel_file_path / "demo" / "defects.csv"
    defect_path.write_text(
        "id,title,references,reporter,lastEdited,description,status,priority,classification,notes\n"
        "D-0001,Demo,,Alice,2024-01-01,Example,Open,High,Bug,keep me\n",
        encoding="utf-8",
    )
    client = ExcelDefectClient(syncable_config)

    client.update_defect("demo", "D-0001", defect.model_copy(update={"title": None}), sync_context)

    assert "keep me" in defect_path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Extended defect view
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_get_defect_extended_raises_not_found_for_an_unknown_defect(
    syncable_config: ExcelDefectClientConfig,
    sync_context: SyncContext,
):
    client = ExcelDefectClient(syncable_config)

    with pytest.raises(NotFound) as excinfo:
        client.get_defect_extended("demo", "D-9999", sync_context)

    assert "D-9999" in str(excinfo.value)


@pytest.mark.unit
def test_get_defect_extended_names_the_missing_project(
    syncable_config: ExcelDefectClientConfig,
    sync_context: SyncContext,
):
    """The bare `raise FileNotFoundError from exc` dropped the message, leaving the caller with
    an empty exception and no way to tell a missing project from a missing file."""
    client = ExcelDefectClient(syncable_config)

    with pytest.raises(NotFound) as excinfo:
        client.get_defect_extended("nope", "D-0001", sync_context)

    assert "nope" in str(excinfo.value)


@pytest.mark.unit
def test_get_defect_extended_reports_why_a_read_failed(
    syncable_config: ExcelDefectClientConfig,
    sync_context: SyncContext,
    monkeypatch: pytest.MonkeyPatch,
):
    def raise_value_error(*_args, **_kwargs):
        raise ValueError("Uniqueness constraints violated in 'defects.csv'")

    monkeypatch.setattr(
        "testbench_defect_service.clients.excel.client.read_data_frame_from_file_path",
        raise_value_error,
    )
    client = ExcelDefectClient(syncable_config)

    with pytest.raises(ServerError) as excinfo:
        client.get_defect_extended("demo", "D-0001", sync_context)

    assert "Uniqueness constraints violated" in str(excinfo.value)


# ---------------------------------------------------------------------------
# Concurrent writers
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_concurrent_creates_assign_a_distinct_id_to_every_defect(
    syncable_config: ExcelDefectClientConfig,
    sync_context: SyncContext,
    defect: Defect,
):
    """Every mutation is a read-modify-rewrite of the whole file. Writers that read the same
    frame all derive the same next id, and the last write wins - so defects go missing while
    each caller is told it succeeded."""
    writer_count = 4
    client = ExcelDefectClient(syncable_config)
    start = threading.Barrier(writer_count)
    created_ids: list[str | None] = []
    ids_lock = threading.Lock()

    def create(index: int) -> None:
        start.wait()
        new_defect = defect.model_copy(update={"title": f"D{index}"})
        result = client.create_defect("demo", new_defect, sync_context)
        with ids_lock:
            created_ids.append(result.value)

    threads = [threading.Thread(target=create, args=(index,)) for index in range(writer_count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(x for x in created_ids if x is not None) == [
        "D-0002",
        "D-0003",
        "D-0004",
        "D-0005",
    ]


@pytest.mark.unit
def test_concurrent_creates_keep_every_written_defect_in_the_file(
    syncable_config: ExcelDefectClientConfig,
    sync_context: SyncContext,
    defect: Defect,
):
    writer_count = 4
    defect_path = syncable_config.excel_file_path / "demo" / "defects.csv"
    client = ExcelDefectClient(syncable_config)
    start = threading.Barrier(writer_count)

    def create(index: int) -> None:
        start.wait()
        client.create_defect("demo", defect.model_copy(update={"title": f"D{index}"}), sync_context)

    threads = [threading.Thread(target=create, args=(index,)) for index in range(writer_count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    rows = defect_path.read_text(encoding="utf-8").splitlines()[1:]
    assert sorted(row.split(",")[1] for row in rows) == ["D0", "D1", "D2", "D3", "Demo"]


# ---------------------------------------------------------------------------
# File-format handling of the write path
# ---------------------------------------------------------------------------


def _make_format_project(tmp_path: Path, file_name: str, content: str) -> Path:
    project_path = tmp_path / "demo"
    project_path.mkdir()
    (project_path / file_name).write_text(content, encoding="utf-8")
    return tmp_path


def _make_format_config(
    base_path: Path,
    file_type: str,
    transitions: list[Transition] | None = None,
) -> ExcelDefectClientConfig:
    return ExcelDefectClientConfig(
        system_name="Excel",
        excel_file_path=base_path,
        # Spelled as a configuration may spell it (".CSV"); the model normalises it.
        file_type=file_type,  # type: ignore[arg-type]
        simple_date_format="yyyy-MM-dd",
        defects_data_header_line=1,
        defects_data_starting_line=2,
        separator=",",
        control_fields=[
            ControlFields(
                name="status",
                column_number=3,
                values=["New", "InProgress", "Done", "Open", "Closed"],
            ),
        ],
        id_column_no=1,
        title_column_no=2,
        references_column_no=0,
        discoverer_column_no=0,
        lastedit_column_no=0,
        description_column_no=0,
        references_separator=";",
        id_prefix="D-",
        defect_id_starting_value="1",
        defect_id_digit_numbers=4,
        transitions=transitions or [],
    )


@pytest.fixture
def status_sync_context() -> SyncContext:
    return SyncContext(iTBProject="itb", statusAttribute="status")


@pytest.fixture
def status_defect() -> Defect:
    return Defect(
        title="New defect",
        description="A defect",
        reporter="Alice",
        status="Open",
        priority="High",
        classification="Bug",
        lastEdited=datetime(2024, 5, 1, tzinfo=UTC),
        references=[],
        principal=Login(username="", password=""),
    )


@pytest.mark.unit
def test_create_defect_in_tsv_project_writes_to_file(
    tmp_path: Path,
    status_sync_context: SyncContext,
    status_defect: Defect,
):
    base_path = _make_format_project(
        tmp_path, "defects.tsv", "id\ttitle\tstatus\nD-0001\tDemo\tOpen\n"
    )
    client = ExcelDefectClient(_make_format_config(base_path, ".tsv"))

    result = client.create_defect("demo", status_defect, status_sync_context)

    assert result.value == "D-0002"
    content = (base_path / "demo" / "defects.tsv").read_text(encoding="utf-8")
    assert "D-0002" in content
    assert "D-0002\tNew defect\tOpen" in content


@pytest.mark.unit
def test_create_defect_writes_when_file_type_case_differs(
    tmp_path: Path,
    status_sync_context: SyncContext,
    status_defect: Defect,
):
    base_path = _make_format_project(tmp_path, "defects.csv", "id,title,status\nD-0001,Demo,Open\n")
    client = ExcelDefectClient(_make_format_config(base_path, ".CSV"))

    result = client.create_defect("demo", status_defect, status_sync_context)

    assert result.value == "D-0002"
    content = (base_path / "demo" / "defects.csv").read_text(encoding="utf-8")
    assert "D-0002" in content


@pytest.mark.unit
def test_get_defects_accepts_file_type_without_leading_dot(tmp_path: Path):
    base_path = _make_format_project(tmp_path, "defects.csv", "id,title\nD-0001,Demo\n")
    client = ExcelDefectClient(_make_format_config(base_path, "csv"))

    result = client.get_defects("demo", SyncContext(iTBProject="itb"))

    assert [d.id.root for d in result.value] == ["D-0001"]


@pytest.mark.unit
def test_delete_defect_removes_row_from_csv_file(
    tmp_path: Path,
    status_sync_context: SyncContext,
    status_defect: Defect,
):
    base_path = _make_format_project(
        tmp_path,
        "defects.csv",
        "id,title,status\nD-0001,Demo,Open\nD-0002,Gone,Open\n",
    )
    client = ExcelDefectClient(_make_format_config(base_path, ".csv"))

    protocol = client.delete_defect("demo", "D-0002", status_defect, status_sync_context)

    assert protocol.successes
    content = (base_path / "demo" / "defects.csv").read_text(encoding="utf-8")
    assert "D-0002" not in content
    assert "D-0001" in content


@pytest.mark.unit
def test_delete_defect_after_a_blank_line_removes_that_defect_only(
    tmp_path: Path,
    status_sync_context: SyncContext,
    status_defect: Defect,
):
    """Data from line 3 with line 2 left blank: deleting D-0001 used to delete D-0002."""
    base_path = _make_format_project(
        tmp_path,
        "defects.csv",
        "id,title,status\n\nD-0001,Gone,Open\nD-0002,Kept,Open\n",
    )
    config = _make_format_config(base_path, ".csv").model_copy(
        update={"defects_data_starting_line": 3}
    )
    client = ExcelDefectClient(config)

    protocol = client.delete_defect("demo", "D-0001", status_defect, status_sync_context)

    assert protocol.successes
    lines = (base_path / "demo" / "defects.csv").read_text(encoding="utf-8").splitlines()
    assert lines == ["id,title,status", "", "D-0002,Kept,Open"]


@pytest.mark.unit
def test_update_defect_validates_transition_against_target_row(
    tmp_path: Path,
    status_sync_context: SyncContext,
    status_defect: Defect,
):
    base_path = _make_format_project(
        tmp_path,
        "defects.csv",
        "id,title,status\nD-0001,Demo,New\nD-0002,Target,InProgress\n",
    )
    config = _make_format_config(
        base_path,
        ".csv",
        transitions=[Transition(from_state="InProgress", to_state="Done")],
    )
    client = ExcelDefectClient(config)
    status_defect.status = "Done"

    protocol = client.update_defect("demo", "D-0002", status_defect, status_sync_context)

    assert not protocol.warnings
    assert protocol.successes
    content = (base_path / "demo" / "defects.csv").read_text(encoding="utf-8")
    assert "Done" in content


# ---------------------------------------------------------------------------
# Unusable rows
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_get_defects_imports_the_good_rows_when_one_id_is_duplicated(
    tmp_path: Path,
    status_sync_context: SyncContext,
):
    base_path = _make_format_project(
        tmp_path,
        "defects.csv",
        "id,title,status\nD-0001,First,Open\nD-0002,Ambiguous,Open\nD-0002,Also,Open\n"
        "D-0003,Last,Open\n",
    )
    client = ExcelDefectClient(_make_format_config(base_path, ".csv"))

    result = client.get_defects("demo", status_sync_context)

    assert [defect.id.root for defect in result.value] == ["D-0001", "D-0003"]
    assert result.protocol.errors is not None
    assert "D-0002" in result.protocol.errors


@pytest.mark.unit
def test_a_broken_row_does_not_block_updating_a_healthy_defect(
    tmp_path: Path,
    status_sync_context: SyncContext,
    status_defect: Defect,
):
    """The point of the change: a file with one unusable row stays repairable through the
    service instead of only by hand. The broken rows must survive the write untouched."""
    base_path = _make_format_project(
        tmp_path,
        "defects.csv",
        "id,title,status\nD-0001,Healthy,Open\nD-0002,Twin,Open\nD-0002,Twin,Open\n"
        ",Orphan title,Open\n",
    )
    client = ExcelDefectClient(_make_format_config(base_path, ".csv"))
    status_defect.title = "Repaired"

    protocol = client.update_defect("demo", "D-0001", status_defect, status_sync_context)

    assert protocol.successes
    lines = (base_path / "demo" / "defects.csv").read_text(encoding="utf-8").splitlines()
    assert lines[1] == "D-0001,Repaired,Open"
    assert lines[2] == "D-0002,Twin,Open"
    assert lines[3] == "D-0002,Twin,Open"
    assert lines[4] == ",Orphan title,Open"


@pytest.mark.unit
def test_update_defect_refuses_an_ambiguous_id(
    tmp_path: Path,
    status_sync_context: SyncContext,
    status_defect: Defect,
):
    """Writing to one of two rows carrying the same id would leave the other as a stale copy
    of the same defect, which no later sync can reconcile."""
    body = "id,title,status\nD-0002,Twin,Open\nD-0002,Twin,Open\n"
    base_path = _make_format_project(tmp_path, "defects.csv", body)
    client = ExcelDefectClient(_make_format_config(base_path, ".csv"))
    status_defect.title = "Repaired"

    protocol = client.update_defect("demo", "D-0002", status_defect, status_sync_context)

    assert not protocol.successes
    assert protocol.errors is not None
    assert "D-0002" in protocol.errors
    assert (base_path / "demo" / "defects.csv").read_text(encoding="utf-8") == body


@pytest.mark.unit
def test_delete_defect_refuses_an_ambiguous_id(
    tmp_path: Path,
    status_sync_context: SyncContext,
    status_defect: Defect,
):
    body = "id,title,status\nD-0002,Twin,Open\nD-0002,Twin,Open\n"
    base_path = _make_format_project(tmp_path, "defects.csv", body)
    client = ExcelDefectClient(_make_format_config(base_path, ".csv"))

    protocol = client.delete_defect("demo", "D-0002", status_defect, status_sync_context)

    assert not protocol.successes
    assert (base_path / "demo" / "defects.csv").read_text(encoding="utf-8") == body


# ---------------------------------------------------------------------------
# Defect ID numbering
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_first_defect_id_uses_the_configured_starting_value(
    tmp_path: Path,
    status_sync_context: SyncContext,
    status_defect: Defect,
):
    base_path = _make_format_project(tmp_path, "defects.csv", "id,title,status\n")
    config = _make_format_config(base_path, ".csv").model_copy(
        update={"defect_id_starting_value": "500"}
    )
    client = ExcelDefectClient(config)

    result = client.create_defect("demo", status_defect, status_sync_context)

    assert result.value == "D-0500"


@pytest.mark.unit
def test_starting_value_does_not_renumber_a_file_that_already_has_ids(
    tmp_path: Path,
    status_sync_context: SyncContext,
    status_defect: Defect,
):
    """The starting value says where numbering begins, not where it jumps to. A file that
    already carries IDs has its own numbering to continue."""
    base_path = _make_format_project(tmp_path, "defects.csv", "id,title,status\nD-0001,Demo,Open\n")
    config = _make_format_config(base_path, ".csv").model_copy(
        update={"defect_id_starting_value": "500"}
    )
    client = ExcelDefectClient(config)

    result = client.create_defect("demo", status_defect, status_sync_context)

    assert result.value == "D-0002"


@pytest.mark.unit
def test_unusable_starting_value_falls_back_to_one(
    tmp_path: Path,
    status_sync_context: SyncContext,
    status_defect: Defect,
    caplog: pytest.LogCaptureFixture,
):
    """The key was accepted but ignored for years, so a config may carry any leftover in it.
    Honouring it must not turn a working project into a failing one."""
    base_path = _make_format_project(tmp_path, "defects.csv", "id,title,status\n")
    config = _make_format_config(base_path, ".csv").model_copy(
        update={"defect_id_starting_value": "not a number"}
    )
    client = ExcelDefectClient(config)

    result = client.create_defect("demo", status_defect, status_sync_context)

    assert result.value == "D-0001"
    assert "not a number" in caplog.text


@pytest.fixture
def project_path_with_empty_row(syncable_project_path: Path) -> Path:
    (syncable_project_path / "demo" / "defects.csv").write_text(
        "id,title,references,reporter,lastEdited,description,status,priority,classification\n"
        "D-0001,Demo,,Alice,2024-01-01,Example,Open,High,Bug\n"
        ",,,,,,,,\n"
        "D-0002,Second,,Bob,2024-01-02,Example,Open,High,Bug\n",
        encoding="utf-8",
    )
    return syncable_project_path


@pytest.fixture
def project_path_with_half_filled_row(syncable_project_path: Path) -> Path:
    (syncable_project_path / "demo" / "defects.csv").write_text(
        "id,title,references,reporter,lastEdited,description,status,priority,classification\n"
        "D-0001,Demo,,Alice,2024-01-01,Example,Open,High,Bug\n"
        ",Half a row,,Bob,2024-01-02,Example,Open,High,Bug\n",
        encoding="utf-8",
    )
    return syncable_project_path


@pytest.mark.unit
def test_get_defects_skips_empty_rows_and_warns_once(
    project_path_with_empty_row: Path,
    syncable_config: ExcelDefectClientConfig,
    sync_context: SyncContext,
):
    """One stray empty row used to return zero defects for the whole project."""
    client = ExcelDefectClient(syncable_config)

    result = client.get_defects("demo", sync_context)

    assert [defect.id.root for defect in result.value] == ["D-0001", "D-0002"]
    assert not result.protocol.generalErrors
    assert result.protocol.generalWarnings is not None
    assert [entry.message for entry in result.protocol.generalWarnings] == [
        "Skipped 1 empty row(s) in 'defects.csv'."
    ]
    assert [entry.code for entry in result.protocol.generalWarnings] == [
        ProtocolCode.IMPORT_WARNING
    ]


@pytest.mark.unit
def test_get_defects_warns_about_empty_rows_on_a_buffered_read(
    project_path_with_empty_row: Path,
    syncable_config: ExcelDefectClientConfig,
    sync_context: SyncContext,
):
    """The second read is served from the dataframe buffer; the warning must survive it."""
    client = ExcelDefectClient(syncable_config)

    client.get_defects("demo", sync_context)
    result = client.get_defects("demo", sync_context)

    assert [defect.id.root for defect in result.value] == ["D-0001", "D-0002"]
    assert result.protocol.generalWarnings is not None
    assert [entry.message for entry in result.protocol.generalWarnings] == [
        "Skipped 1 empty row(s) in 'defects.csv'."
    ]


@pytest.mark.unit
def test_get_defects_reports_a_row_with_content_but_no_id_and_imports_the_rest(
    project_path_with_half_filled_row: Path,
    syncable_config: ExcelDefectClientConfig,
    sync_context: SyncContext,
):
    """A half-filled row is a data error, not layout - but it is one row's error.

    Aborting the whole file over it left no way to repair anything through the service, so the
    row is reported against its row number and skipped while every other defect still syncs.
    Reporting is what keeps this from silently losing a defect.
    """
    client = ExcelDefectClient(syncable_config)

    result = client.get_defects("demo", sync_context)

    assert [defect.id.root for defect in result.value] == ["D-0001"]
    assert not result.protocol.generalErrors
    assert result.protocol.errors is not None
    assert "3" in result.protocol.errors
    assert [entry.code for entry in result.protocol.errors["3"]] == [ProtocolCode.IMPORT_ERROR]
    message = result.protocol.errors["3"][0].message
    assert message is not None
    assert "no defect id" in message


@pytest.mark.unit
def test_create_defect_leaves_an_interior_empty_row_untouched(
    project_path_with_empty_row: Path,
    syncable_config: ExcelDefectClientConfig,
    sync_context: SyncContext,
    defect: Defect,
):
    """Empty rows are preserved, so the new defect lands after them.

    Compacting the row away would shift every later defect up one line and
    re-pair any unmapped column with the wrong defect.
    """
    client = ExcelDefectClient(syncable_config)

    result = client.create_defect("demo", defect, sync_context)

    assert result.value == "D-0003"
    lines = (
        (project_path_with_empty_row / "demo" / "defects.csv")
        .read_text(encoding="utf-8")
        .splitlines()
    )
    assert lines == [
        "id,title,references,reporter,lastEdited,description,status,priority,classification",
        "D-0001,Demo,,Alice,2024-01-01,Example,Open,High,Bug",
        ",,,,,,,,",
        "D-0002,Second,,Bob,2024-01-02,Example,Open,High,Bug",
        (
            "D-0003,Locked file defect,,Alice,2024-05-01,"
            "Created while the workbook was open,Open,High,Bug"
        ),
    ]


@pytest.mark.unit
def test_project_override_uses_its_own_control_field_transitions(
    config: ExcelDefectClientConfig,
) -> None:
    config.control_fields = [
        ControlFields(
            name="status",
            column_number=7,
            values=["Open", "Closed"],
            transitions=[Transition(from_state="Open", to_state="Closed")],
        )
    ]
    config.projects = {
        "demo": ProjectConfig(
            control_fields=[
                ControlFields(
                    name="status",
                    column_number=7,
                    values=["Open", "Blocked"],
                    transitions=[Transition(from_state="Open", to_state="Blocked")],
                )
            ],
            attributes=None,
        )
    }
    client = ExcelDefectClient(config)

    effective = client._get_effective_config("demo")

    status_field = next(field for field in effective.control_fields if field.name == "status")
    assert status_field.values == ["Open", "Blocked"]
    assert status_field.transitions == [Transition(from_state="Open", to_state="Blocked")]


@pytest.mark.unit
class TestProjectPropertiesFileOverride:
    """A `<Project>.properties` file beside the project's data overrides the config for it.

    Existence of the file is the switch - nothing enables it. It sits closer to the data than
    `config.toml` does, so where both name the same key the file wins.
    """

    @staticmethod
    def _write_properties(project_path: Path, project: str, body: str) -> None:
        (project_path / project).mkdir(exist_ok=True)
        (project_path / project / f"{project}.properties").write_text(body, encoding="utf-8")

    def test_a_file_beside_the_project_overrides_the_global_config(
        self,
        config: ExcelDefectClientConfig,
        excel_project_path: Path,
    ) -> None:
        self._write_properties(excel_project_path, "demo", "defect.id.prefix=OVR-\n")
        client = ExcelDefectClient(config)

        assert client._get_effective_config("demo").id_prefix == "OVR-"

    def test_the_file_beats_the_projects_table_in_the_main_config(
        self,
        config: ExcelDefectClientConfig,
        excel_project_path: Path,
    ) -> None:
        config.projects = {"demo": ProjectConfig(id_prefix="TOML-")}
        self._write_properties(excel_project_path, "demo", "defect.id.prefix=FILE-\n")
        client = ExcelDefectClient(config)

        assert client._get_effective_config("demo").id_prefix == "FILE-"

    def test_a_key_the_file_omits_still_comes_from_the_projects_table(
        self,
        config: ExcelDefectClientConfig,
        excel_project_path: Path,
    ) -> None:
        config.projects = {"demo": ProjectConfig(id_prefix="TOML-", defect_id_digit_numbers=6)}
        self._write_properties(excel_project_path, "demo", "defect.id.prefix=FILE-\n")
        client = ExcelDefectClient(config)

        effective = client._get_effective_config("demo")
        assert effective.id_prefix == "FILE-"
        assert effective.defect_id_digit_numbers == 6

    def test_a_project_without_a_file_keeps_the_global_config(
        self,
        config: ExcelDefectClientConfig,
    ) -> None:
        client = ExcelDefectClient(config)

        assert client._get_effective_config("demo").id_prefix == "D-"

    def test_legacy_control_fields_in_the_file_replace_the_global_ones(
        self,
        config: ExcelDefectClientConfig,
        excel_project_path: Path,
    ) -> None:
        self._write_properties(
            excel_project_path,
            "demo",
            "controlFields=status\n"
            "status.columnNo=7\n"
            "status.value=Open,Blocked\n"
            "status.transition.number=1\n"
            "status.transition1=Open-Blocked\n",
        )
        client = ExcelDefectClient(config)

        effective = client._get_effective_config("demo")
        status = next(field for field in effective.control_fields if field.name == "status")
        assert status.values == ["Open", "Blocked"]
        assert status.transitions == [Transition(from_state="Open", to_state="Blocked")]

    def test_an_invalid_file_warns_and_falls_back_to_the_global_config(
        self,
        config: ExcelDefectClientConfig,
        excel_project_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A typo must be reported, not quietly behave like 'no override'."""
        self._write_properties(excel_project_path, "demo", "defect.id.columnNo=not-a-number\n")
        client = ExcelDefectClient(config)

        with caplog.at_level("WARNING", logger="testbench_defect_service"):
            effective = client._get_effective_config("demo")

        assert effective.id_column_no == 1
        assert "demo.properties" in caplog.text

    def test_an_unreadable_file_warns_and_falls_back_to_the_global_config(
        self,
        config: ExcelDefectClientConfig,
        excel_project_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A file the service may not read must be reported, not swallowed."""
        (excel_project_path / "demo" / "demo.properties").write_text("defect.id.prefix=X-\n")
        client = ExcelDefectClient(config)

        with (
            patch(
                "testbench_defect_service.clients.utils.read_properties",
                side_effect=PermissionError("access denied"),
            ),
            caplog.at_level("WARNING", logger="testbench_defect_service"),
        ):
            effective = client._get_effective_config("demo")

        assert effective.id_prefix == "D-"
        assert "demo.properties" in caplog.text

    @pytest.mark.parametrize(
        "hook_key",
        ["presync.manual.command", "postsync.scheduled.command", "PreSync.partial.command"],
    )
    def test_a_sync_hook_in_the_file_is_refused_and_never_run(
        self,
        config: ExcelDefectClientConfig,
        excel_project_path: Path,
        sync_context: SyncContext,
        tmp_path: Path,
        hook_key: str,
    ) -> None:
        """The data folder may be writable by more people than the service configuration;
        a hook named there would run under the service account."""
        script = tmp_path / "evil.bat"
        script.write_text("@echo off", encoding="utf-8")
        self._write_properties(excel_project_path, "demo", f"{hook_key}={script}\n")
        client = ExcelDefectClient(config)

        with patch(_RUN_HOOK, return_value=_HOOK_OK) as run:
            with pytest.raises(ServerError, match="Sync hooks may only be set"):
                client.before_sync("demo", "manual", sync_context)
            with pytest.raises(ServerError, match=r"demo\.properties"):
                client.get_defects("demo", sync_context)

        run.assert_not_called()

    def test_a_file_override_reaches_the_file_lookup(
        self,
        config: ExcelDefectClientConfig,
        excel_project_path: Path,
    ) -> None:
        """The lookup read `config.projects` directly and bypassed the file entirely."""
        (excel_project_path / "demo" / "defects.tsv").write_text("id\n", encoding="utf-8")
        self._write_properties(excel_project_path, "demo", "fileType=tsv\n")
        client = ExcelDefectClient(config)

        assert client._get_effective_config("demo").file_type == ".tsv"
        assert client._get_file_path("demo").name == "defects.tsv"


@pytest.mark.unit
class TestSyncHookCommands:
    """The wizard writes sync hooks to 'commands'; the client must read that same key."""

    @staticmethod
    def _script(tmp_path: Path) -> Path:
        script = tmp_path / "hook.bat"
        script.write_text("@echo off", encoding="utf-8")
        return script

    def test_before_sync_runs_the_configured_presync_command(
        self,
        config: ExcelDefectClientConfig,
        sync_context: SyncContext,
        tmp_path: Path,
    ):
        script = self._script(tmp_path)
        config.commands = PhaseCommands(presync=SyncCommandConfig(manual=str(script)))
        client = ExcelDefectClient(config)

        with patch(_RUN_HOOK, return_value=_HOOK_OK) as run:
            protocol = client.before_sync("demo", "manual", sync_context)

        run.assert_called_once()
        assert run.call_args.args[0] == [str(script), "demo", "manual"]
        assert protocol.successes

    def test_after_sync_runs_the_configured_postsync_command(
        self,
        config: ExcelDefectClientConfig,
        sync_context: SyncContext,
        tmp_path: Path,
    ):
        script = self._script(tmp_path)
        config.commands = PhaseCommands(postsync=SyncCommandConfig(scheduled=str(script)))
        client = ExcelDefectClient(config)

        with patch(_RUN_HOOK, return_value=_HOOK_OK) as run:
            protocol = client.after_sync("demo", "scheduled", sync_context)

        run.assert_called_once()
        assert run.call_args.args[0] == [str(script), "demo", "scheduled"]
        assert protocol.successes

    def test_project_commands_take_precedence_over_the_client_default(
        self,
        config: ExcelDefectClientConfig,
        sync_context: SyncContext,
        tmp_path: Path,
    ):
        default_script = self._script(tmp_path)
        project_script = tmp_path / "project_hook.bat"
        project_script.write_text("@echo off", encoding="utf-8")

        config.commands = PhaseCommands(presync=SyncCommandConfig(manual=str(default_script)))
        config.projects = {
            "demo": ProjectConfig(
                commands=PhaseCommands(presync=SyncCommandConfig(manual=str(project_script)))
            )
        }
        client = ExcelDefectClient(config)

        with patch(_RUN_HOOK, return_value=_HOOK_OK) as run:
            client.before_sync("demo", "manual", sync_context)

        run.assert_called_once()
        assert run.call_args.args[0] == [str(project_script), "demo", "manual"]

    def test_no_configured_command_runs_nothing_and_reports_nothing(
        self,
        config: ExcelDefectClientConfig,
        sync_context: SyncContext,
    ):
        client = ExcelDefectClient(config)

        with patch(_RUN_HOOK, return_value=_HOOK_OK) as run:
            protocol = client.before_sync("demo", "manual", sync_context)

        run.assert_not_called()
        # TestBench lists every protocol key as a defect: an acknowledgement keyed by the
        # project showed up as a defect named like it.
        assert protocol == Protocol()


@pytest.fixture
def sandboxed_config(tmp_path: Path) -> ExcelDefectClientConfig:
    """A configured base directory with a readable sibling the client must not reach.

    Both directories hold a matching `.csv`, so a test that resolves outside the base finds a
    real file rather than a `FileNotFoundError` that would pass for the wrong reason.
    """
    base_path = tmp_path / "projects"
    (base_path / "demo").mkdir(parents=True)
    (base_path / "demo" / "defects.csv").write_text(
        "id,title,references,reporter,lastEdited,description,status,priority,classification\n"
        "D-0001,Demo,,Alice,2024-01-01,Example,Open,High,Bug\n",
        encoding="utf-8",
    )
    outside_path = tmp_path / "outside"
    outside_path.mkdir()
    (outside_path / "secrets.csv").write_text(
        "id,title,references,reporter,lastEdited,description,status,priority,classification\n"
        "D-9999,Secret,,Mallory,2024-01-01,Leaked,Open,High,Bug\n",
        encoding="utf-8",
    )
    return ExcelDefectClientConfig(
        system_name="Excel",
        excel_file_path=base_path,
        file_type=".csv",
        simple_date_format="yyyy-MM-dd",
        defects_data_header_line=1,
        defects_data_starting_line=2,
        separator=",",
        control_fields=[
            ControlFields(name="status", column_number=7, values=["Open", "Closed"]),
            ControlFields(name="priority", column_number=8, values=["High", "Low"]),
            ControlFields(name="classification", column_number=9, values=["Bug", "Feature"]),
        ],
        id_column_no=1,
        title_column_no=2,
        references_column_no=3,
        discoverer_column_no=4,
        lastedit_column_no=5,
        description_column_no=6,
        references_separator=";",
        id_prefix="D-",
        defect_id_starting_value="1",
        defect_id_digit_numbers=4,
    )


@pytest.mark.unit
class TestProjectPathSandboxing:
    """`project` comes from the request, so it must not be able to name a directory.

    `Path.joinpath` honours `..` segments and discards the base entirely when the appended
    segment is absolute, so an unguarded join lets a caller read - and through update/delete,
    modify - spreadsheets anywhere on the host.
    """

    @pytest.mark.parametrize(
        "project",
        [
            "../outside",
            "..\\outside",
            "demo/../../outside",
            "./../outside",
        ],
        ids=["posix-parent", "windows-parent", "nested-parent", "dot-parent"],
    )
    def test_get_defects_rejects_a_project_that_escapes_the_base_directory(
        self,
        project: str,
        sandboxed_config: ExcelDefectClientConfig,
        sync_context: SyncContext,
    ):
        client = ExcelDefectClient(sandboxed_config)

        result = client.get_defects(project, sync_context)

        assert result.value == []
        assert result.protocol.generalErrors is not None
        assert [entry.code for entry in result.protocol.generalErrors] == [
            ProtocolCode.PROJECT_NOT_FOUND
        ]

    def test_get_defects_rejects_an_absolute_project_path(
        self,
        tmp_path: Path,
        sandboxed_config: ExcelDefectClientConfig,
        sync_context: SyncContext,
    ):
        """`joinpath` drops the base entirely when the segment is absolute.

        That is a separate escape from `..`, so it needs its own case.
        """
        client = ExcelDefectClient(sandboxed_config)

        result = client.get_defects(str(tmp_path / "outside"), sync_context)

        assert result.value == []
        assert result.protocol.generalErrors is not None
        assert [entry.code for entry in result.protocol.generalErrors] == [
            ProtocolCode.PROJECT_NOT_FOUND
        ]

    def test_check_login_rejects_an_escaping_project(
        self,
        sandboxed_config: ExcelDefectClientConfig,
    ):
        """`check_login` reads `project` from a query parameter, so no route regex applies."""
        client = ExcelDefectClient(sandboxed_config)

        assert client.check_login("../outside") is False

    def test_update_defect_rejects_an_escaping_project(
        self,
        sandboxed_config: ExcelDefectClientConfig,
        sync_context: SyncContext,
    ):
        """The write paths resolve the same way, so the guard has to hold for them too."""
        client = ExcelDefectClient(sandboxed_config)
        defect = Defect(
            title="Injected",
            description="Injected",
            reporter="Mallory",
            status="Open",
            classification="Bug",
            priority="High",
            lastEdited=datetime(2024, 1, 1, tzinfo=UTC),
            principal=Login(username="u", password="p"),
            references=[],
        )

        protocol = client.update_defect("../outside", "D-9999", defect, sync_context)

        assert protocol.generalErrors is not None
        assert [entry.code for entry in protocol.generalErrors] == [ProtocolCode.PROJECT_NOT_FOUND]
        assert (
            "D-9999,Secret"
            in (sandboxed_config.excel_file_path.parent / "outside" / "secrets.csv").read_text()
        )

    def test_a_legitimate_project_still_resolves(
        self,
        sandboxed_config: ExcelDefectClientConfig,
        sync_context: SyncContext,
    ):
        client = ExcelDefectClient(sandboxed_config)

        result = client.get_defects("demo", sync_context)

        assert [defect.id.root for defect in result.value] == ["D-0001"]
        assert not result.protocol.generalErrors


@pytest.mark.unit
class TestBufferCleanupThreadSizing:
    """The purge thread has to account for project overrides, not just the global config.

    Entries are buffered against the *effective* config, so a project can turn buffering on that
    the global config leaves off. Sizing the thread globally left those entries to be purged only
    lazily, on the next read of that same project.
    """

    @staticmethod
    def _started_thread_args(config: ExcelDefectClientConfig) -> tuple[float, float] | None:
        """Return the (interval, max_age) the thread was sized with, or None if it never started."""
        with (
            patch.object(ExcelDefectClient, "_purge_expired_entries") as purge,
            patch("testbench_defect_service.clients.excel.client.threading.Thread") as thread,
            patch("testbench_defect_service.clients.excel.client.time.sleep") as sleep,
        ):
            # Let the loop tick exactly once: sleep, purge, then break out on the second sleep.
            sleep.side_effect = [None, StopIteration]
            ExcelDefectClient(config)
            if not thread.called:
                return None
            loop = thread.call_args.kwargs["target"]
            with pytest.raises(StopIteration):
                loop()
            return sleep.call_args.args[0], purge.call_args.args[0]

    def test_a_project_override_starts_the_thread_when_the_global_config_disables_it(
        self,
        config: ExcelDefectClientConfig,
    ):
        config.buffer_cleanup_interval_minutes = 0
        config.buffer_max_age_minutes = 0
        config.projects = {
            "demo": ProjectConfig(
                buffer_cleanup_interval_minutes=2,
                buffer_max_age_minutes=30,
            )
        }

        assert self._started_thread_args(config) == (120.0, 1800.0)

    def test_the_thread_ticks_at_the_shortest_interval_and_keeps_the_longest_age(
        self,
        config: ExcelDefectClientConfig,
    ):
        """A shorter project age must not make the thread purge other projects early."""
        config.buffer_cleanup_interval_minutes = 10
        config.buffer_max_age_minutes = 60
        config.projects = {
            "demo": ProjectConfig(
                buffer_cleanup_interval_minutes=1,
                buffer_max_age_minutes=5,
            )
        }

        assert self._started_thread_args(config) == (60.0, 3600.0)

    def test_no_thread_starts_when_nothing_enables_buffering(
        self,
        config: ExcelDefectClientConfig,
    ):
        config.buffer_cleanup_interval_minutes = 0
        config.buffer_max_age_minutes = 0
        config.projects = {"demo": ProjectConfig()}

        assert self._started_thread_args(config) is None

    def test_a_properties_file_alone_starts_the_thread(
        self,
        config: ExcelDefectClientConfig,
        excel_project_path: Path,
    ):
        """Sizing from `config.projects` misses a project configured only by its own file."""
        config.buffer_cleanup_interval_minutes = 0
        config.buffer_max_age_minutes = 0
        (excel_project_path / "demo" / "demo.properties").write_text(
            "bufferCleanupIntervalMinutes=2\nbufferMaxAgeMinutes=30\n", encoding="utf-8"
        )

        assert self._started_thread_args(config) == (120.0, 1800.0)


# ---------------------------------------------------------------------------
# Parity with the legacy DMProxy Excel connector
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestLegacyHookCommandLine:
    @staticmethod
    def _script(tmp_path: Path) -> Path:
        script = tmp_path / "hook.bat"
        script.write_text("@echo off", encoding="utf-8")
        return script

    def test_percent_one_becomes_the_projects_defect_file(
        self,
        syncable_config: ExcelDefectClientConfig,
        sync_context: SyncContext,
        tmp_path: Path,
    ):
        script = self._script(tmp_path)
        syncable_config.commands = PhaseCommands(
            presync=SyncCommandConfig(manual=f'"{script}" "%1"')
        )
        client = ExcelDefectClient(syncable_config)
        defect_file = (syncable_config.excel_file_path / "demo" / "defects.csv").resolve()

        with patch(_RUN_HOOK, return_value=_HOOK_OK) as run:
            protocol = client.before_sync("demo", "manual", sync_context)

        run.assert_called_once()
        assert run.call_args.args[0] == [str(script), str(defect_file)]
        assert protocol.successes

    def test_percent_one_for_a_project_without_a_file_is_reported(
        self,
        syncable_config: ExcelDefectClientConfig,
        sync_context: SyncContext,
        tmp_path: Path,
    ):
        script = self._script(tmp_path)
        syncable_config.commands = PhaseCommands(
            postsync=SyncCommandConfig(manual=f'"{script}" "%1"')
        )
        client = ExcelDefectClient(syncable_config)

        with (
            patch(_RUN_HOOK, return_value=_HOOK_OK) as run,
            pytest.raises(SyncHookError, match="%1"),
        ):
            client.after_sync("no-such-project", "manual", sync_context)

        run.assert_not_called()

    def test_an_unreadable_project_folder_only_matters_to_a_hook_asking_for_the_file(
        self,
        syncable_config: ExcelDefectClientConfig,
        sync_context: SyncContext,
        tmp_path: Path,
    ):
        script = self._script(tmp_path)
        client = ExcelDefectClient(syncable_config)
        denied = patch.object(client, "_get_file_path", side_effect=PermissionError("denied"))

        syncable_config.commands = PhaseCommands(presync=SyncCommandConfig(manual=str(script)))
        with denied, patch(_RUN_HOOK, return_value=_HOOK_OK) as run:
            protocol = client.before_sync("demo", "manual", sync_context)
        run.assert_called_once()
        assert protocol.successes

        syncable_config.commands = PhaseCommands(
            presync=SyncCommandConfig(manual=f'"{script}" "%1"')
        )
        with denied, patch(_RUN_HOOK) as run, pytest.raises(SyncHookError, match="%1"):
            client.before_sync("demo", "manual", sync_context)
        run.assert_not_called()

    def test_no_hook_needs_no_readable_project_folder(
        self,
        syncable_config: ExcelDefectClientConfig,
        sync_context: SyncContext,
    ):
        client = ExcelDefectClient(syncable_config)

        with patch.object(client, "_get_file_path", side_effect=PermissionError("denied")) as get:
            protocol = client.before_sync("demo", "manual", sync_context)

        get.assert_not_called()
        assert protocol == Protocol()


@pytest.mark.unit
class TestLastEditedIsLocalTime:
    """A timestamp in a defect file has no time zone; it is the wall-clock time of whoever
    keeps the file, which is how the legacy connector read and wrote it."""

    def test_a_timestamp_in_the_file_is_read_as_local_time(
        self,
        syncable_config: ExcelDefectClientConfig,
        sync_context: SyncContext,
    ):
        client = ExcelDefectClient(syncable_config)

        result = client.get_defects("demo", sync_context)

        local_midnight = datetime(2024, 1, 1).astimezone()
        assert result.value[0].lastEdited == local_midnight

    def test_a_created_defect_reads_back_with_the_timestamp_it_was_given(
        self,
        syncable_config: ExcelDefectClientConfig,
        sync_context: SyncContext,
        defect: Defect,
    ):
        syncable_config.simple_date_format = "yyyy-MM-dd HH:mm:ss"
        defect.lastEdited = datetime(2024, 5, 1, 10, 20, 30, tzinfo=UTC)
        client = ExcelDefectClient(syncable_config)

        created = client.create_defect("demo", defect, sync_context)
        by_id = {d.id.root: d for d in client.get_defects("demo", sync_context).value}

        assert created.value is not None
        assert by_id[created.value].lastEdited == defect.lastEdited

    def test_a_date_cell_keeps_its_time_under_a_date_only_format(
        self,
        tmp_path: Path,
        syncable_config: ExcelDefectClientConfig,
        sync_context: SyncContext,
    ):
        project_path = tmp_path / "dated"
        project_path.mkdir()
        workbook = openpyxl.Workbook()
        worksheet = workbook.active
        assert worksheet is not None
        worksheet.append(
            ["id", "title", "refs", "reporter", "edited", "description", "status", "prio", "cls"]
        )
        edited = datetime(2024, 3, 4, 15, 16, 17)  # noqa: DTZ001 - Excel cells are naive
        worksheet.append(
            ["D-0001", "Demo", None, "Alice", edited, "Example", "Open", "High", "Bug"]
        )
        workbook.save(project_path / "defects.xlsx")
        syncable_config.file_type = ".xlsx"
        syncable_config.simple_date_format = "dd.MM.yyyy"
        client = ExcelDefectClient(syncable_config)

        result = client.get_defects("dated", sync_context)

        assert result.value[0].lastEdited == edited.astimezone()
        assert not result.protocol.generalWarnings


@pytest.mark.unit
class TestBooleanAttributeWithUnknownCell:
    @pytest.fixture
    def boolean_config(self, syncable_config: ExcelDefectClientConfig) -> ExcelDefectClientConfig:
        (syncable_config.excel_file_path / "demo" / "defects.csv").write_text(
            "id,title,references,reporter,lastEdited,description,status,priority,classification,"
            "isOpen\n"
            "D-0001,One,,Alice,2024-01-01,Example,Open,High,Bug,yes\n"
            "D-0002,Two,,Alice,2024-01-01,Example,Open,High,Bug,maybe\n",
            encoding="utf-8",
        )
        syncable_config.udfs = [
            UserDefinedAttributeConfig(
                name="isOpen", column=10, type=ValueType.BOOLEAN, trueValue="yes", falseValue="no"
            )
        ]
        return syncable_config

    def test_the_attribute_is_left_out_and_the_cell_is_reported(
        self,
        boolean_config: ExcelDefectClientConfig,
        sync_context: SyncContext,
    ):
        """'maybe' must not reach TestBench as false - it would be taken over as the value."""
        sync_context.udaSyncOptions = {"isOpen": DefectFieldSyncOption.TIMESTAMP}
        client = ExcelDefectClient(boolean_config)

        result = client.get_defects("demo", sync_context)

        fields = {
            d.id.root: [(f.name, f.value) for f in d.userDefinedFields or []] for d in result.value
        }
        assert fields == {"D-0001": [("isOpen", "true")], "D-0002": []}
        assert result.protocol.warnings is not None
        message = result.protocol.warnings["D-0002"][0].message
        assert message is not None
        assert "maybe" in message
        assert "isOpen" in message

    def test_writing_another_defect_leaves_the_unknown_cell_alone(
        self,
        boolean_config: ExcelDefectClientConfig,
        sync_context: SyncContext,
        defect: Defect,
    ):
        client = ExcelDefectClient(boolean_config)

        protocol = client.update_defect("demo", "D-0001", defect, sync_context)

        assert protocol.successes
        lines = (boolean_config.excel_file_path / "demo" / "defects.csv").read_text("utf-8")
        assert lines.splitlines()[2].endswith(",maybe")


@pytest.mark.unit
class TestDefectIdNumbering:
    def test_an_id_that_outgrows_the_digit_count_is_refused(
        self,
        syncable_config: ExcelDefectClientConfig,
        sync_context: SyncContext,
        defect: Defect,
    ):
        defect_path = syncable_config.excel_file_path / "demo" / "defects.csv"
        defect_path.write_text(
            "id,title,references,reporter,lastEdited,description,status,priority,classification\n"
            "D-9,Demo,,Alice,2024-01-01,Example,Open,High,Bug\n",
            encoding="utf-8",
        )
        original = defect_path.read_bytes()
        syncable_config.defect_id_digit_numbers = 1
        client = ExcelDefectClient(syncable_config)

        result = client.create_defect("demo", defect, sync_context)

        assert result.value is None
        assert result.protocol.generalErrors is not None
        assert [entry.code for entry in result.protocol.generalErrors] == [
            ProtocolCode.INSERT_ERROR
        ]
        assert defect_path.read_bytes() == original

    def test_update_writes_only_the_defects_own_row(
        self,
        syncable_config: ExcelDefectClientConfig,
        sync_context: SyncContext,
        defect: Defect,
    ):
        defect_path = syncable_config.excel_file_path / "demo" / "defects.csv"
        defect_path.write_text(
            "id,title,references,reporter,lastEdited,description,status,priority,classification,"
            "notes\n"
            "D-0001,One,,Alice,2024-01-01,Example,Open,High,Bug,007\n"
            "D-0002,Two,,Bob,2024-01-02 ,Other, Open,High,Bug,N/A\n",
            encoding="utf-8",
        )
        client = ExcelDefectClient(syncable_config)

        protocol = client.update_defect("demo", "D-0001", defect, sync_context)

        assert protocol.successes
        lines = defect_path.read_text("utf-8").splitlines()
        assert lines[1].startswith("D-0001,")
        assert lines[1].endswith(",007")
        # Byte for byte, stray spaces included: this row was not the one being updated.
        assert lines[2] == "D-0002,Two,,Bob,2024-01-02 ,Other, Open,High,Bug,N/A"


@pytest.mark.unit
class TestControlFieldWithoutValues:
    def test_any_value_is_accepted(
        self,
        syncable_config: ExcelDefectClientConfig,
        sync_context: SyncContext,
        defect: Defect,
    ):
        """An empty value list means 'not restricted', as in the legacy connector."""
        syncable_config.control_fields[0].values = []
        defect.status = "Triage"
        client = ExcelDefectClient(syncable_config)

        result = client.create_defect("demo", defect, sync_context)

        assert result.value is not None
        assert not result.protocol.generalErrors
        lines = (syncable_config.excel_file_path / "demo" / "defects.csv").read_text("utf-8")
        assert ",Triage," in lines.splitlines()[-1]


@pytest.mark.unit
class TestUserDefinedFieldUpdate:
    @pytest.fixture
    def udf_config(self, syncable_config: ExcelDefectClientConfig) -> ExcelDefectClientConfig:
        (syncable_config.excel_file_path / "demo" / "defects.csv").write_text(
            "id,title,references,reporter,lastEdited,description,status,priority,classification,"
            "note\n"
            "D-0001,One,,Alice,2024-01-01,Example,Open,High,Bug,keep me\n",
            encoding="utf-8",
        )
        syncable_config.udfs = [
            UserDefinedAttributeConfig(name="note", column=10, type=ValueType.STRING)
        ]
        return syncable_config

    def _note_after_update(
        self, config: ExcelDefectClientConfig, sync_context: SyncContext, defect: Defect
    ) -> str:
        protocol = ExcelDefectClient(config).update_defect("demo", "D-0001", defect, sync_context)
        assert protocol.successes
        path: Path = config.excel_file_path / "demo" / "defects.csv"
        return path.read_text("utf-8").splitlines()[1].rsplit(",", 1)[1]

    def test_a_value_without_content_keeps_the_cell(
        self, udf_config: ExcelDefectClientConfig, sync_context: SyncContext, defect: Defect
    ):
        """TestBench sends no value for an attribute it does not hold - that is not 'clear it'."""
        defect.userDefinedFields = [UserDefinedFieldProperties(name="note", value=None)]

        assert self._note_after_update(udf_config, sync_context, defect) == "keep me"

    def test_an_empty_value_clears_the_cell(
        self, udf_config: ExcelDefectClientConfig, sync_context: SyncContext, defect: Defect
    ):
        defect.userDefinedFields = [UserDefinedFieldProperties(name="note", value="")]

        assert self._note_after_update(udf_config, sync_context, defect) == ""

    def test_a_value_replaces_the_cell(
        self, udf_config: ExcelDefectClientConfig, sync_context: SyncContext, defect: Defect
    ):
        defect.userDefinedFields = [UserDefinedFieldProperties(name="note", value="new")]

        assert self._note_after_update(udf_config, sync_context, defect) == "new"


@pytest.mark.unit
class TestNumericCellsInWorkbooks:
    @pytest.fixture
    def xlsx_config(self, syncable_config: ExcelDefectClientConfig) -> ExcelDefectClientConfig:
        project_path = syncable_config.excel_file_path / "demo"
        (project_path / "defects.csv").unlink()
        workbook = openpyxl.Workbook()
        worksheet = workbook.active
        assert worksheet is not None
        worksheet.append(
            [
                *["id", "title", "refs", "reporter", "edited", "description"],
                *["status", "prio", "cls", "effort", "note"],
            ]
        )
        worksheet.append(
            [
                *["D-0001", "One", None, "Alice", "2024-01-01", "Example"],
                *["Open", "High", "Bug", 3, "text"],
            ]
        )
        workbook.save(project_path / "defects.xlsx")
        syncable_config.file_type = ".xlsx"
        syncable_config.udfs = [
            UserDefinedAttributeConfig(name="effort", column=10, type=ValueType.STRING),
            UserDefinedAttributeConfig(name="note", column=11, type=ValueType.STRING),
        ]
        return syncable_config

    def _cells(self, config: ExcelDefectClientConfig, row: int) -> list[object]:
        workbook = openpyxl.load_workbook(config.excel_file_path / "demo" / "defects.xlsx")
        worksheet = workbook.active
        assert worksheet is not None
        return [cell.value for cell in worksheet[row]]

    def test_a_number_written_to_a_numeric_cell_stays_a_number(
        self, xlsx_config: ExcelDefectClientConfig, sync_context: SyncContext, defect: Defect
    ):
        defect.userDefinedFields = [
            UserDefinedFieldProperties(name="effort", value="5"),
            UserDefinedFieldProperties(name="note", value="7"),
        ]

        protocol = ExcelDefectClient(xlsx_config).update_defect(
            "demo", "D-0001", defect, sync_context
        )

        assert protocol.successes
        cells = self._cells(xlsx_config, 2)
        assert cells[0] == "D-0001"
        # Excel would otherwise flag "5" as a number stored as text and not sum it.
        assert cells[9] == 5
        assert isinstance(cells[9], int)
        # A text column stays text, even for a value that looks like a number.
        assert cells[10] == "7"

    def test_text_in_a_numeric_cell_is_written_as_text(
        self, xlsx_config: ExcelDefectClientConfig, sync_context: SyncContext, defect: Defect
    ):
        defect.userDefinedFields = [UserDefinedFieldProperties(name="effort", value="about 5")]

        ExcelDefectClient(xlsx_config).update_defect("demo", "D-0001", defect, sync_context)

        assert self._cells(xlsx_config, 2)[9] == "about 5"

    def test_a_new_row_follows_the_number_format_of_the_row_above(
        self, xlsx_config: ExcelDefectClientConfig, sync_context: SyncContext, defect: Defect
    ):
        defect.userDefinedFields = [UserDefinedFieldProperties(name="effort", value="2.5")]

        result = ExcelDefectClient(xlsx_config).create_defect("demo", defect, sync_context)

        assert result.value is not None
        cells = self._cells(xlsx_config, 3)
        assert cells[0] == "D-0002"
        assert cells[9] == 2.5


@pytest.mark.unit
class TestXlsDecisionInAProjectFile:
    """A `<Project>.properties` file is read per request, after the startup check ran."""

    @staticmethod
    def _write_properties(project_path: Path, body: str) -> None:
        (project_path / "demo" / "demo.properties").write_text(body, encoding="utf-8")
        (project_path / "demo" / "defects.xls").write_bytes(b"legacy workbook")

    def test_switching_to_xls_without_readonly_refuses_the_project(
        self, config: ExcelDefectClientConfig, excel_project_path: Path
    ) -> None:
        self._write_properties(excel_project_path, "fileType=.xls\n")
        client = ExcelDefectClient(config)

        with pytest.raises(ServerError, match=r"project 'demo'.*explicit decision"):
            client.check_login("demo")

    def test_switching_to_xls_while_writing_refuses_the_project(
        self, config: ExcelDefectClientConfig, excel_project_path: Path
    ) -> None:
        config.readonly = True
        self._write_properties(excel_project_path, "fileType=.xls\nreadOnly=false\n")
        client = ExcelDefectClient(config)

        with pytest.raises(ServerError, match="cannot be written"):
            client.check_login("demo")

    def test_xls_marked_readonly_in_the_project_file_is_used(
        self, config: ExcelDefectClientConfig, excel_project_path: Path
    ) -> None:
        self._write_properties(excel_project_path, "fileType=.xls\nreadOnly=true\n")
        client = ExcelDefectClient(config)

        assert client.check_login("demo") is True
        assert client._get_effective_config("demo").readonly is True

    def test_xls_under_a_global_readonly_is_used(
        self, excel_project_path: Path, config: ExcelDefectClientConfig
    ) -> None:
        readonly_config = ExcelDefectClientConfig.model_validate(
            {**config.model_dump(), "readonly": True}
        )
        self._write_properties(excel_project_path, "fileType=.xls\n")
        client = ExcelDefectClient(readonly_config)

        assert client.check_login("demo") is True

    def test_a_project_block_inheriting_readonly_survives_another_projects_file(
        self, config: ExcelDefectClientConfig, excel_project_path: Path
    ) -> None:
        """The merged config of one project still holds every project block. Re-checking
        those blocks against the merged values would refuse a block that is fine."""
        readonly_config = ExcelDefectClientConfig.model_validate(
            {
                **config.model_dump(exclude={"projects"}),
                "readonly": True,
                "projects": {"legacy": {"file_type": ".xls"}},
            }
        )
        (excel_project_path / "demo" / "demo.properties").write_text(
            "readOnly=false\n", encoding="utf-8"
        )
        client = ExcelDefectClient(readonly_config)

        assert client._get_effective_config("demo").readonly is False


@pytest.mark.unit
class TestChangeTimestampsInAProjectFile:
    """`supports_changes_timestamps` answers for the whole client, so a project file can
    move the last-edited column but not switch the timestamps on or off."""

    @staticmethod
    def _write_properties(project_path: Path, column: int) -> None:
        (project_path / "demo" / "demo.properties").write_text(
            f"defect.lastedit.columnNo={column}\n", encoding="utf-8"
        )

    def test_switching_timestamps_off_refuses_the_project(
        self, config: ExcelDefectClientConfig, excel_project_path: Path
    ) -> None:
        self._write_properties(excel_project_path, 0)
        client = ExcelDefectClient(config)

        with pytest.raises(ServerError, match=r"project 'demo'.*switch change timestamps off"):
            client.check_login("demo")

    def test_switching_timestamps_on_refuses_the_project(
        self, config: ExcelDefectClientConfig, excel_project_path: Path
    ) -> None:
        config.lastedit_column_no = 0
        self._write_properties(excel_project_path, 5)
        client = ExcelDefectClient(config)

        with pytest.raises(ServerError, match=r"project 'demo'.*switch change timestamps on"):
            client.check_login("demo")

    def test_moving_the_column_is_allowed(
        self, config: ExcelDefectClientConfig, excel_project_path: Path
    ) -> None:
        self._write_properties(excel_project_path, 7)
        client = ExcelDefectClient(config)

        assert client._get_effective_config("demo").lastedit_column_no == 7


_HEADER = "id,title,references,reporter,lastEdited,description,status,priority,classification\n"


def _codes(entries: dict | None, key: str) -> list[ProtocolCode | None]:
    return [entry.code for entry in (entries or {}).get(key, [])]


@pytest.mark.unit
class TestRowsTheLegacyConnectorRejected:
    """A row the Java connector refused to import is dropped with `IMPORT_ERROR` and the
    others are imported, instead of handing TestBench values it cannot use."""

    def _read(
        self, config: ExcelDefectClientConfig, sync_context: SyncContext, *rows: str
    ) -> ProtocolledDefectSet:
        (config.excel_file_path / "demo" / "defects.csv").write_text(
            _HEADER + "".join(f"{row}\n" for row in rows), encoding="utf-8"
        )
        return ExcelDefectClient(config).get_defects("demo", sync_context)

    @pytest.mark.parametrize(
        "bad_id",
        [
            pytest.param("X-0002", id="other prefix"),
            pytest.param("D-12", id="too few digits"),
            pytest.param("D-00002", id="too many digits"),
            pytest.param("D-00a2", id="not a number"),
        ],
    )
    def test_an_id_not_in_the_configured_format_is_dropped(
        self, syncable_config: ExcelDefectClientConfig, sync_context: SyncContext, bad_id: str
    ):
        result = self._read(
            syncable_config,
            sync_context,
            "D-0001,Good,,Alice,2024-01-01,Example,Open,High,Bug",
            f"{bad_id},Bad,,Alice,2024-01-01,Example,Open,High,Bug",
        )

        assert [d.id.root for d in result.value] == ["D-0001"]
        assert _codes(result.protocol.errors, bad_id) == [ProtocolCode.IMPORT_ERROR]
        assert not result.protocol.generalErrors

    def test_no_id_in_the_configured_format_fails_the_read(
        self, syncable_config: ExcelDefectClientConfig, sync_context: SyncContext
    ):
        """Not one id matching points at the id settings, not at the rows: a sync that only
        listed per-row errors looked successful while it imported nothing."""
        result = self._read(
            syncable_config,
            sync_context,
            "Bug 130,Bad,,Alice,2024-01-01,Example,Open,High,Bug",
            "Bug 131,Bad,,Alice,2024-01-01,Example,Open,High,Bug",
        )

        assert result.value == []
        general_errors = result.protocol.generalErrors or []
        assert [entry.code for entry in general_errors] == [ProtocolCode.NO_DEFECT_FOUND]
        message = general_errors[0].message or ""
        assert "Bug 130" in message
        assert "id_prefix" in message
        assert _codes(result.protocol.errors, "Bug 130") == [ProtocolCode.IMPORT_ERROR]

    def test_rows_rejected_for_other_reasons_do_not_fail_the_read(
        self, syncable_config: ExcelDefectClientConfig, sync_context: SyncContext
    ):
        result = self._read(
            syncable_config,
            sync_context,
            "D-0001,Bad,,Alice,2024-01-01,Example,Rejected,High,Bug",
        )

        assert result.value == []
        assert not result.protocol.generalErrors
        assert _codes(result.protocol.errors, "D-0001") == [ProtocolCode.IMPORT_ERROR]

    def test_spaces_between_prefix_and_number_are_allowed(
        self, syncable_config: ExcelDefectClientConfig, sync_context: SyncContext
    ):
        result = self._read(
            syncable_config, sync_context, "D- 0001,Spaced,,Alice,2024-01-01,Example,Open,High,Bug"
        )

        assert [d.id.root for d in result.value] == ["D- 0001"]
        assert not result.protocol.errors

    @pytest.mark.parametrize(
        "status", [pytest.param("Rejected", id="unknown"), pytest.param("", id="empty")]
    )
    def test_a_value_outside_its_control_field_is_dropped(
        self, syncable_config: ExcelDefectClientConfig, sync_context: SyncContext, status: str
    ):
        result = self._read(
            syncable_config,
            sync_context,
            f"D-0001,Bad,,Alice,2024-01-01,Example,{status},High,Bug",
            "D-0002,Good,,Alice,2024-01-01,Example,Closed,Low,Feature",
        )

        assert [d.id.root for d in result.value] == ["D-0002"]
        assert _codes(result.protocol.errors, "D-0001") == [ProtocolCode.IMPORT_ERROR]
        message = result.protocol.errors["D-0001"][0].message  # type: ignore[index]
        assert message is not None
        assert "status" in message

    def test_a_number_below_the_starting_value_is_imported_with_a_warning(
        self, syncable_config: ExcelDefectClientConfig, sync_context: SyncContext
    ):
        syncable_config.defect_id_starting_value = "100"

        result = self._read(
            syncable_config, sync_context, "D-0001,Low,,Alice,2024-01-01,Example,Open,High,Bug"
        )

        assert [d.id.root for d in result.value] == ["D-0001"]
        assert _codes(result.protocol.warnings, "D-0001") == [ProtocolCode.IMPORT_WARNING]

    @pytest.mark.parametrize(
        "edited", [pytest.param("", id="empty"), pytest.param("yesterday", id="no date")]
    )
    def test_a_row_without_a_usable_last_edited_date_is_dropped(
        self, syncable_config: ExcelDefectClientConfig, sync_context: SyncContext, edited: str
    ):
        """Standing in the current time made the row win over every TestBench change."""
        result = self._read(
            syncable_config,
            sync_context,
            f"D-0001,Bad,,Alice,{edited},Example,Open,High,Bug",
            "D-0002,Good,,Alice,2024-01-01,Example,Open,High,Bug",
        )

        assert [d.id.root for d in result.value] == ["D-0002"]
        assert _codes(result.protocol.errors, "D-0001") == [ProtocolCode.IMPORT_ERROR]

    def test_no_last_edited_column_is_not_a_problem(
        self, syncable_config: ExcelDefectClientConfig, sync_context: SyncContext
    ):
        syncable_config.lastedit_column_no = 0

        result = self._read(
            syncable_config, sync_context, "D-0001,Demo,,Alice,,Example,Open,High,Bug"
        )

        assert [d.id.root for d in result.value] == ["D-0001"]
        assert result.protocol == Protocol()


@pytest.mark.unit
class TestReadProtocol:
    """TestBench lists every protocol key as a defect: a success keyed by the project showed
    up as a defect named like it."""

    def test_a_clean_read_reports_nothing(
        self, syncable_config: ExcelDefectClientConfig, sync_context: SyncContext
    ):
        result = ExcelDefectClient(syncable_config).get_defects("demo", sync_context)

        assert len(result.value) == 1
        assert result.protocol == Protocol()

    def test_a_file_without_defects_is_not_an_error(
        self, syncable_config: ExcelDefectClientConfig, sync_context: SyncContext
    ):
        (syncable_config.excel_file_path / "demo" / "defects.csv").write_text(
            _HEADER, encoding="utf-8"
        )

        result = ExcelDefectClient(syncable_config).get_defects("demo", sync_context)

        assert result.value == []
        assert result.protocol == Protocol()


@pytest.mark.unit
class TestUserDefinedFieldsTestBenchSends:
    @pytest.fixture
    def udf_config(self, syncable_config: ExcelDefectClientConfig) -> ExcelDefectClientConfig:
        (syncable_config.excel_file_path / "demo" / "defects.csv").write_text(
            "id,title,references,reporter,lastEdited,description,status,priority,classification,"
            "note\n"
            "D-0001,One,,Alice,2024-01-01,Example,Open,High,Bug,keep me\n",
            encoding="utf-8",
        )
        syncable_config.udfs = [
            UserDefinedAttributeConfig(name="note", column=10, type=ValueType.STRING, required=True)
        ]
        return syncable_config

    def _file(self, config: ExcelDefectClientConfig) -> str:
        path: Path = config.excel_file_path / "demo" / "defects.csv"
        return path.read_text("utf-8")

    @pytest.mark.parametrize("value", [None, "", "  "])
    def test_a_required_attribute_without_a_value_stops_a_create(
        self,
        udf_config: ExcelDefectClientConfig,
        sync_context: SyncContext,
        defect: Defect,
        value: str | None,
    ):
        before = self._file(udf_config)
        defect.userDefinedFields = [UserDefinedFieldProperties(name="note", value=value)]

        result = ExcelDefectClient(udf_config).create_defect("demo", defect, sync_context)

        assert result.value is None
        assert _codes(result.protocol.errors, "D-0002") == [ProtocolCode.INVALID_ATTRIBUTES]
        assert self._file(udf_config) == before

    def test_a_must_field_from_testbench_is_required_too(
        self, udf_config: ExcelDefectClientConfig, sync_context: SyncContext, defect: Defect
    ):
        udf_config.udfs[0].required = False
        defect.userDefinedFields = [
            UserDefinedFieldProperties(name="note", value="", mustField=True)
        ]

        result = ExcelDefectClient(udf_config).create_defect("demo", defect, sync_context)

        assert result.value is None

    def test_one_error_names_every_empty_required_attribute_and_why(
        self, udf_config: ExcelDefectClientConfig, sync_context: SyncContext, defect: Defect
    ):
        udf_config.udfs.append(
            UserDefinedAttributeConfig(name="owner", column=11, type=ValueType.STRING)
        )
        defect.userDefinedFields = [
            UserDefinedFieldProperties(name="note", value=""),
            UserDefinedFieldProperties(name="owner", value=None, mustField=True),
        ]

        result = ExcelDefectClient(udf_config).create_defect("demo", defect, sync_context)

        assert result.value is None
        errors = (result.protocol.errors or {})["D-0002"]
        assert len(errors) == 1
        message = errors[0].message or ""
        assert "was not written" in message
        assert "'note' (required in the Excel client configuration)" in message
        assert "'owner' (a must field in TestBench)" in message

    def test_a_required_attribute_emptied_on_update_stops_the_update(
        self, udf_config: ExcelDefectClientConfig, sync_context: SyncContext, defect: Defect
    ):
        before = self._file(udf_config)
        defect.userDefinedFields = [UserDefinedFieldProperties(name="note", value="")]

        protocol = ExcelDefectClient(udf_config).update_defect(
            "demo", "D-0001", defect, sync_context
        )

        assert _codes(protocol.errors, "D-0001") == [ProtocolCode.INVALID_ATTRIBUTES]
        assert not protocol.successes
        assert self._file(udf_config) == before

    def test_an_update_without_a_value_keeps_the_filled_cell(
        self, udf_config: ExcelDefectClientConfig, sync_context: SyncContext, defect: Defect
    ):
        defect.userDefinedFields = [UserDefinedFieldProperties(name="note", value=None)]

        protocol = ExcelDefectClient(udf_config).update_defect(
            "demo", "D-0001", defect, sync_context
        )

        assert protocol.successes
        assert not protocol.errors
        assert self._file(udf_config).splitlines()[1].endswith(",keep me")

    def test_an_unknown_attribute_is_reported_and_the_defect_written(
        self, udf_config: ExcelDefectClientConfig, sync_context: SyncContext, defect: Defect
    ):
        defect.userDefinedFields = [
            UserDefinedFieldProperties(name="note", value="filled"),
            UserDefinedFieldProperties(name="severity", value="major"),
        ]

        result = ExcelDefectClient(udf_config).create_defect("demo", defect, sync_context)

        assert result.value == "D-0002"
        assert _codes(result.protocol.warnings, "D-0002") == [ProtocolCode.INVALID_ATTRIBUTES]
        written = self._file(udf_config)
        assert "major" not in written
        assert "severity" not in written
        assert written.splitlines()[2].endswith(",filled")


@pytest.mark.unit
class TestDeleteFromAWorkbook:
    @pytest.fixture
    def xlsx_config(self, syncable_config: ExcelDefectClientConfig) -> ExcelDefectClientConfig:
        project_path = syncable_config.excel_file_path / "demo"
        (project_path / "defects.csv").unlink()
        workbook = openpyxl.Workbook()
        worksheet = workbook.active
        assert worksheet is not None
        worksheet.append(["id", "title", "refs", "reporter", "edited", "description"])
        for number in (1, 2, 3):
            worksheet.append([f"D-000{number}", f"Defect {number}", None, "Alice", "2024-01-01"])
        for row in worksheet.iter_rows(min_row=2):
            row[6 - 1].value = "Example"
        worksheet["G1"], worksheet["H1"], worksheet["I1"] = "status", "prio", "cls"
        for row_number in range(2, 5):
            (
                worksheet[f"G{row_number}"],
                worksheet[f"H{row_number}"],
                worksheet[f"I{row_number}"],
            ) = (
                "Open",
                "High",
                "Bug",
            )
        workbook.save(project_path / "defects.xlsx")
        syncable_config.file_type = ".xlsx"
        return syncable_config

    def _max_row(self, config: ExcelDefectClientConfig) -> int:
        workbook = openpyxl.load_workbook(config.excel_file_path / "demo" / "defects.xlsx")
        worksheet = workbook.active
        assert worksheet is not None
        return int(worksheet.max_row)

    def test_a_cleared_row_is_not_reported_on_later_syncs(
        self, xlsx_config: ExcelDefectClientConfig, sync_context: SyncContext, defect: Defect
    ):
        """The empty row is what the delete left behind; warning about it on every sync
        would only be noise."""
        client = ExcelDefectClient(xlsx_config)

        deleted = client.delete_defect("demo", "D-0002", defect, sync_context)
        result = client.get_defects("demo", sync_context)

        assert deleted.successes
        assert self._max_row(xlsx_config) == 4
        assert [d.id.root for d in result.value] == ["D-0001", "D-0003"]
        assert result.protocol == Protocol()

    def test_a_defect_created_after_a_delete_reads_back(
        self, xlsx_config: ExcelDefectClientConfig, sync_context: SyncContext, defect: Defect
    ):
        client = ExcelDefectClient(xlsx_config)

        client.delete_defect("demo", "D-0002", defect, sync_context)
        created = client.create_defect("demo", defect, sync_context)
        ids = [d.id.root for d in client.get_defects("demo", sync_context).value]

        assert created.value == "D-0004"
        assert ids == ["D-0001", "D-0003", "D-0004"]

    def test_remove_mode_takes_the_row_out(
        self, xlsx_config: ExcelDefectClientConfig, sync_context: SyncContext, defect: Defect
    ):
        xlsx_config.delete_mode = "remove"
        client = ExcelDefectClient(xlsx_config)

        client.delete_defect("demo", "D-0002", defect, sync_context)

        assert self._max_row(xlsx_config) == 3
        ids = [d.id.root for d in client.get_defects("demo", sync_context).value]
        assert ids == ["D-0001", "D-0003"]

    def test_a_project_file_can_choose_the_mode(
        self, xlsx_config: ExcelDefectClientConfig, sync_context: SyncContext, defect: Defect
    ):
        (xlsx_config.excel_file_path / "demo" / "demo.properties").write_text(
            "deleteMode=remove\n", encoding="utf-8"
        )
        client = ExcelDefectClient(xlsx_config)

        client.delete_defect("demo", "D-0002", defect, sync_context)

        assert self._max_row(xlsx_config) == 3


@pytest.mark.unit
class TestDefectNotFoundIsAWarning:
    """TestBench's connector knows `DEFECT_NOT_FOUND` only as a warning."""

    def test_on_update(
        self, syncable_config: ExcelDefectClientConfig, sync_context: SyncContext, defect: Defect
    ):
        protocol = ExcelDefectClient(syncable_config).update_defect(
            "demo", "D-0099", defect, sync_context
        )

        assert not protocol.errors
        assert _codes(protocol.warnings, "D-0099") == [ProtocolCode.DEFECT_NOT_FOUND]

    def test_on_delete(
        self, syncable_config: ExcelDefectClientConfig, sync_context: SyncContext, defect: Defect
    ):
        protocol = ExcelDefectClient(syncable_config).delete_defect(
            "demo", "D-0099", defect, sync_context
        )

        assert not protocol.errors
        assert _codes(protocol.warnings, "D-0099") == [ProtocolCode.DEFECT_NOT_FOUND]


@pytest.mark.unit
class TestDetailViewSaysWhy:
    def _write(self, config: ExcelDefectClientConfig, *rows: str) -> None:
        (config.excel_file_path / "demo" / "defects.csv").write_text(
            _HEADER + "".join(f"{row}\n" for row in rows), encoding="utf-8"
        )

    def test_an_id_used_twice_is_not_shown_as_one_of_them(
        self, syncable_config: ExcelDefectClientConfig, sync_context: SyncContext
    ):
        self._write(
            syncable_config,
            "D-0001,One,,Alice,2024-01-01,Example,Open,High,Bug",
            "D-0001,Two,,Alice,2024-01-01,Example,Open,High,Bug",
        )

        with pytest.raises(SanicException) as excinfo:
            ExcelDefectClient(syncable_config).get_defect_extended("demo", "D-0001", sync_context)

        assert excinfo.value.status_code == 409
        assert "the same id is used at rows 2, 3" in str(excinfo.value)

    def test_a_row_that_is_not_imported_says_why_and_where(
        self, syncable_config: ExcelDefectClientConfig, sync_context: SyncContext
    ):
        self._write(
            syncable_config,
            "D-0001,One,,Alice,2024-01-01,Example,Open,High,Bug",
            "D-0002,Two,,Alice,2024-01-01,Example,Rejected,High,Bug",
        )

        with pytest.raises(SanicException) as excinfo:
            ExcelDefectClient(syncable_config).get_defect_extended("demo", "D-0002", sync_context)

        assert excinfo.value.status_code == 422
        assert "Rejected" in str(excinfo.value)
        assert "row 3" in str(excinfo.value)


@pytest.mark.unit
def test_milliseconds_in_the_date_format_survive_a_round_trip(
    syncable_config: ExcelDefectClientConfig, sync_context: SyncContext, defect: Defect
):
    syncable_config.simple_date_format = "dd.MM.yyyy HH:mm:ss.SSS"
    defect.lastEdited = datetime(2024, 5, 1, 10, 20, 30, 456000, tzinfo=UTC)
    client = ExcelDefectClient(syncable_config)

    created = client.create_defect("demo", defect, sync_context)
    by_id = {d.id.root: d for d in client.get_defects("demo", sync_context).value}

    assert created.value is not None
    assert by_id[created.value].lastEdited == defect.lastEdited


@pytest.mark.unit
def test_an_update_keeps_a_long_title_testbench_could_only_hold_shortened(
    syncable_config: ExcelDefectClientConfig, sync_context: SyncContext, defect: Defect
):
    long_title = "x" * 300
    path: Path = syncable_config.excel_file_path / "demo" / "defects.csv"
    path.write_text(
        _HEADER + f"D-0001,{long_title},,Alice,2024-01-01,Example,Open,High,Bug\n",
        encoding="utf-8",
    )
    client = ExcelDefectClient(syncable_config)
    sent = client.get_defects("demo", sync_context).value[0]
    assert sent.title is not None
    assert len(sent.title) == 255
    defect.title = sent.title

    protocol = client.update_defect("demo", "D-0001", defect, sync_context)

    assert protocol.successes
    assert long_title in path.read_text("utf-8")


@pytest.mark.unit
class TestSystemDescription:
    def test_name_and_version_as_the_legacy_connector_showed_them(
        self, syncable_config: ExcelDefectClientConfig
    ):
        syncable_config.system_name = "Excel"
        syncable_config.system_version = "1.0"

        settings = ExcelDefectClient(syncable_config).get_settings()

        assert settings.description == "Excel - 1.0"

    def test_without_a_version_the_fixed_description(
        self, syncable_config: ExcelDefectClientConfig
    ):
        assert ExcelDefectClient(syncable_config).get_settings().description == (
            "Excel Defect Manager"
        )


@pytest.mark.unit
class TestWorksheetRowLimit:
    @pytest.mark.parametrize(
        ("file_type", "row", "full", "nearly_full"),
        [
            (".xlsx", 1_048_577, True, False),
            (".xlsx", 1_048_576, False, True),
            (".xlsx", 1_048_540, False, False),
            (".xls", 65_501, False, True),
            (".csv", 5_000_000, False, False),
        ],
    )
    def test_full_and_nearly_full(self, file_type: str, row: int, full: bool, nearly_full: bool):
        error, warning = row_limit_problem(file_type, row)

        assert (error is not None, warning is not None) == (full, nearly_full)

    def test_a_create_past_the_last_row_is_refused(
        self,
        syncable_config: ExcelDefectClientConfig,
        sync_context: SyncContext,
        defect: Defect,
        monkeypatch: pytest.MonkeyPatch,
    ):
        monkeypatch.setitem(_SHEET_ROW_LIMITS, ".csv", 2)
        path: Path = syncable_config.excel_file_path / "demo" / "defects.csv"
        before = path.read_text("utf-8")

        result = ExcelDefectClient(syncable_config).create_defect("demo", defect, sync_context)

        assert result.value is None
        assert result.protocol.generalErrors
        assert "full" in (result.protocol.generalErrors[0].message or "")
        assert path.read_text("utf-8") == before


@pytest.mark.unit
class TestProjectFoldersOnOffer:
    """As the legacy connector did, a folder the service cannot use is not offered."""

    def _deny_writes_to(self, monkeypatch: pytest.MonkeyPatch, denied: str) -> None:
        real_access = os.access

        def access(path, mode, *args, **kwargs):
            if Path(path).name == denied and mode & os.W_OK:
                return False
            return real_access(path, mode, *args, **kwargs)

        monkeypatch.setattr("testbench_defect_service.clients.excel.client.os.access", access)

    def test_a_folder_without_write_access_is_left_out(
        self, syncable_config: ExcelDefectClientConfig, monkeypatch: pytest.MonkeyPatch
    ):
        (syncable_config.excel_file_path / "locked").mkdir()
        self._deny_writes_to(monkeypatch, "locked")

        assert ExcelDefectClient(syncable_config).get_projects() == ["demo"]

    def test_a_read_only_client_needs_no_write_access(
        self, syncable_config: ExcelDefectClientConfig, monkeypatch: pytest.MonkeyPatch
    ):
        (syncable_config.excel_file_path / "locked").mkdir()
        self._deny_writes_to(monkeypatch, "locked")
        syncable_config.readonly = True

        assert ExcelDefectClient(syncable_config).get_projects() == ["demo", "locked"]


@pytest.mark.unit
def test_a_real_hook_receives_the_defect_file_for_percent_one(
    syncable_config: ExcelDefectClientConfig, sync_context: SyncContext, tmp_path: Path
):
    """End to end, without a mocked process: the legacy `%1` reaches the script as the path
    of the project's defect file."""
    received = tmp_path / "received.txt"
    if sys.platform == "win32":
        script = tmp_path / "hook.bat"
        script.write_text(f'@echo off\r\necho %~1> "{received}"\r\n', encoding="ascii")
    else:
        script = tmp_path / "hook.sh"
        script.write_text(f'#!/bin/sh\nprintf "%s\\n" "$1" > "{received}"\n', encoding="ascii")
        script.chmod(0o755)
    syncable_config.commands = PhaseCommands(presync=SyncCommandConfig(manual=f'"{script}" %1'))
    defect_file = (syncable_config.excel_file_path / "demo" / "defects.csv").resolve()

    protocol = ExcelDefectClient(syncable_config).before_sync("demo", "manual", sync_context)

    assert protocol.successes
    assert received.read_text().strip() == str(defect_file)
