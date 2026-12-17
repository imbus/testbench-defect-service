"""The legacy connector's own sample, read by this client: the workbook in `examples/` and the
`ExcelWrapper.properties` the Java connector shipped with it (`data/`, unchanged)."""

import shutil
from datetime import datetime
from pathlib import Path

import pytest

from testbench_defect_service.clients.excel.client import ExcelDefectClient
from testbench_defect_service.clients.excel.config import ExcelDefectClientConfig
from testbench_defect_service.clients.utils import load_properties_config_from_path
from testbench_defect_service.models.defects import (
    DefectFieldSyncOption,
    Protocol,
    SyncContext,
)

_REPO = Path(__file__).resolve().parents[4]
_WORKBOOK = _REPO / "examples" / "excel" / "project_1" / "car_config.xls"
_PROPERTIES = Path(__file__).parent / "data" / "ExcelWrapper.properties"


@pytest.fixture
def sample_config(tmp_path: Path) -> ExcelDefectClientConfig:
    project = tmp_path / "car_config"
    project.mkdir()
    shutil.copy(_WORKBOOK, project / "car_config.xls")
    settings = load_properties_config_from_path(_PROPERTIES)
    settings["excelFilePath"] = str(tmp_path)
    # `.xls` is read-only here, and that has to be said; `migrate` asks for it.
    settings["readonly"] = "true"
    return ExcelDefectClientConfig.model_validate(settings)


@pytest.fixture
def sync_context() -> SyncContext:
    return SyncContext(
        iTBProject="car_config",
        statusAttribute="status",
        priorityAttribute="priority",
        classAttribute="class",
        # TestBench names the attributes it synchronizes; only those are read.
        udaSyncOptions={
            "attributes": DefectFieldSyncOption.DMS,
            "isOpen": DefectFieldSyncOption.DMS,
        },
    )


@pytest.mark.unit
class TestTheLegacySample:
    def test_the_configuration_keeps_every_setting(self, sample_config: ExcelDefectClientConfig):
        fields = {field.name: field for field in sample_config.control_fields}

        assert list(fields) == ["status", "priority", "class"]
        assert fields["status"].values == ["New", "InProgress", "Test", "Flop", "Rejected", "Done"]
        assert len(fields["status"].transitions) == 16
        assert [udf.name for udf in sample_config.udfs] == ["attributes", "isOpen"]
        assert (sample_config.udfs[1].trueValue, sample_config.udfs[1].falseValue) == (
            "1-yes",
            "2-no",
        )
        assert sample_config.id_prefix == "Bug "
        assert sample_config.system_version == "1.0"

    def test_all_six_defects_are_read_without_a_complaint(
        self, sample_config: ExcelDefectClientConfig, sync_context: SyncContext
    ):
        result = ExcelDefectClient(sample_config).get_defects("car_config", sync_context)

        assert [d.id.root for d in result.value] == [f"Bug {n}" for n in range(112, 118)]
        assert [d.status for d in result.value] == [
            *["New", "InProgress", "Test", "Flop", "Rejected", "Done"]
        ]
        assert result.protocol == Protocol()

    def test_a_defect_carries_every_column(
        self, sample_config: ExcelDefectClientConfig, sync_context: SyncContext
    ):
        first = ExcelDefectClient(sample_config).get_defects("car_config", sync_context).value[0]

        assert first.title == "Rabattierung ab 3 Add-Ons falsch"
        assert first.reporter == "tt-admin"
        assert (first.priority, first.classification) == ("MustHave", "Crash")
        assert first.references == ["C:\\imbus\\tmp\\1.txt"]
        assert first.description is not None
        assert first.description.startswith("Bei Auswahl von 3 Add-On")
        # A real date cell: 2007-08-07 12:16:39 local time, as the legacy connector read it.
        assert first.lastEdited == datetime(2007, 8, 7, 12, 16, 39).astimezone()
        udfs = {udf.name: udf.value for udf in first.userDefinedFields or []}
        assert udfs == {"attributes": "effizient", "isOpen": "true"}

    def test_a_write_is_refused_because_xls_is_read_only(
        self, sample_config: ExcelDefectClientConfig, sync_context: SyncContext
    ):
        client = ExcelDefectClient(sample_config)
        defect = client.get_defects("car_config", sync_context).value[0]

        protocol = client.update_defect("car_config", "Bug 112", defect, sync_context)

        assert protocol.errors
        assert not protocol.successes
