from pathlib import Path
from typing import ClassVar

import pytest
from pydantic import ValidationError

from testbench_defect_service.clients.excel.config import (
    ControlFields,
    ExcelDefectClientConfig,
    ProjectConfig,
    Transition,
    _normalize_legacy_excel_config,
    control_field_names_match,
)


@pytest.mark.unit
class TestControlFieldTransitions:
    def test_defaults_to_no_transitions(self) -> None:
        control_field = ControlFields(name="status", column_number=4, values=["New", "Done"])

        assert control_field.transitions == []

    def test_accepts_transitions_between_declared_values(self) -> None:
        control_field = ControlFields(
            name="status",
            column_number=4,
            values=["New", "Done"],
            transitions=[Transition(from_state="New", to_state="Done")],
        )

        assert control_field.transitions == [Transition(from_state="New", to_state="Done")]

    def test_rejects_to_state_outside_values(self) -> None:
        with pytest.raises(ValidationError) as excinfo:
            ControlFields(
                name="status",
                column_number=4,
                values=["New", "Done"],
                transitions=[Transition(from_state="New", to_state="Don")],
            )

        message = str(excinfo.value)
        assert "status" in message
        assert "to_state 'Don'" in message
        assert "New, Done" in message

    def test_rejects_from_state_outside_values(self) -> None:
        with pytest.raises(ValidationError) as excinfo:
            ControlFields(
                name="status",
                column_number=4,
                values=["New", "Done"],
                transitions=[Transition(from_state="Nwe", to_state="Done")],
            )

        assert "from_state 'Nwe'" in str(excinfo.value)

    def test_skips_validation_when_values_is_empty(self) -> None:
        control_field = ControlFields(
            name="status",
            column_number=4,
            transitions=[Transition(from_state="New", to_state="Done")],
        )

        assert len(control_field.transitions) == 1

    def test_class_name_is_kept_as_configured(self) -> None:
        """TestBench sends the control field name back as the sync attribute. A project set up
        against the legacy connector sends `class`, so the name must not be rewritten."""
        control_field = ControlFields(
            name=" class ",
            column_number=6,
            values=["Crash", "Other"],
            transitions=[Transition(from_state="Crash", to_state="Other")],
        )

        assert control_field.name == "class"

    @pytest.mark.parametrize(
        ("attribute", "field_name", "expected"),
        [
            ("status", "status", True),
            ("class", "class", True),
            ("class", "classification", True),
            ("classification", "class", True),
            ("status", "classification", False),
            (None, "class", False),
        ],
    )
    def test_class_and_classification_address_the_same_control_field(
        self, attribute: str | None, field_name: str, expected: bool
    ) -> None:
        assert control_field_names_match(attribute, field_name) is expected


@pytest.mark.unit
class TestLegacyTransitionNormalization:
    def _legacy_data(self, **overrides: str) -> dict[str, str]:
        data = {
            "controlFields": "status,priority",
            "status.columnNo": "4",
            "status.value": "New,InProgress,Done",
            "priority.columnNo": "5",
            "priority.value": "Low,High",
            "status.transition.number": "2",
            "status.transition1": "New-InProgress",
            "status.transition2": "InProgress-Done",
        }
        data.update(overrides)
        return data

    def test_status_transitions_land_on_the_status_control_field(self) -> None:
        normalized = _normalize_legacy_excel_config(self._legacy_data())

        by_name = {field["name"]: field for field in normalized["control_fields"]}
        assert by_name["status"]["transitions"] == [
            {"from_state": "New", "to_state": "InProgress"},
            {"from_state": "InProgress", "to_state": "Done"},
        ]
        assert "transitions" not in by_name["priority"]

    def test_priority_transitions_land_on_the_priority_control_field(self) -> None:
        normalized = _normalize_legacy_excel_config(
            self._legacy_data(**{"priority.transition1": "Low-High"})
        )

        by_name = {field["name"]: field for field in normalized["control_fields"]}
        assert by_name["priority"]["transitions"] == [{"from_state": "Low", "to_state": "High"}]
        assert len(by_name["status"]["transitions"]) == 2

    def test_class_prefix_stays_class(self) -> None:
        data = {
            "controlFields": "class",
            "class.columnNo": "6",
            "class.value": "Crash,Other",
            "class.transition1": "Crash-Other",
        }

        normalized = _normalize_legacy_excel_config(data)

        by_name = {field["name"]: field for field in normalized["control_fields"]}
        assert by_name["class"]["transitions"] == [{"from_state": "Crash", "to_state": "Other"}]

    def test_class_transitions_reach_a_field_named_classification(self) -> None:
        data = {
            "control_fields": [
                {"name": "classification", "column_number": 6, "values": ["Crash", "Other"]}
            ],
            "class.transition1": "Crash-Other",
        }

        normalized = _normalize_legacy_excel_config(data)

        assert normalized["control_fields"][0]["transitions"] == [
            {"from_state": "Crash", "to_state": "Other"}
        ]

    def test_state_keyed_transitions_go_to_the_field_status_controlfield_name_names(self) -> None:
        """`Open` is a value of both fields; the connector read `<state>.transitionN` only
        for the field `status.controlfield.name` names, wherever it sits in the list."""
        data = {
            "controlFields": "phase,state",
            "phase.columnNo": "4",
            "phase.value": "Open,Closed",
            "state.columnNo": "5",
            "state.value": "Open,Closed",
            "status.controlfield.name": "state",
            "Open.transition.number": "1",
            "Open.transition1": "Open-Closed",
        }

        normalized = _normalize_legacy_excel_config(data)

        by_name = {field["name"]: field for field in normalized["control_fields"]}
        assert by_name["state"]["transitions"] == [{"from_state": "Open", "to_state": "Closed"}]
        assert "transitions" not in by_name["phase"]

    def test_transition_number_key_is_not_parsed_as_a_transition(self) -> None:
        normalized = _normalize_legacy_excel_config(self._legacy_data())

        by_name = {field["name"]: field for field in normalized["control_fields"]}
        assert len(by_name["status"]["transitions"]) == 2

    def test_orphan_prefix_is_dropped_and_the_rest_still_loads(self) -> None:
        normalized = _normalize_legacy_excel_config(
            self._legacy_data(**{"severity.transition1": "Low-High"})
        )

        by_name = {field["name"]: field for field in normalized["control_fields"]}
        assert set(by_name) == {"status", "priority"}
        assert len(by_name["status"]["transitions"]) == 2

    def test_explicit_control_fields_are_left_alone(self) -> None:
        data = {
            "control_fields": [{"name": "status", "column_number": 4, "values": ["New", "Done"]}],
            "status.transition1": "New-Done",
        }

        normalized = _normalize_legacy_excel_config(data)

        assert normalized["control_fields"][0]["transitions"] == [
            {"from_state": "New", "to_state": "Done"}
        ]

    def test_explicit_top_level_transitions_beat_a_legacy_key(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        data = {
            "control_fields": [{"name": "status", "column_number": 4, "values": ["New", "Done"]}],
            "transitions": [{"from_state": "New", "to_state": "Done"}],
            "status.transition1": "New-InProgress",
        }

        with caplog.at_level("WARNING", logger="testbench_defect_service"):
            normalized = _normalize_legacy_excel_config(data)

        assert normalized["transitions"] == [{"from_state": "New", "to_state": "Done"}]
        assert "transitions" not in normalized["control_fields"][0]
        assert any(
            "status" in record.message and "top-level" in record.message
            for record in caplog.records
        )

    def test_state_prefixed_transitions_land_on_the_field_owning_the_state(self) -> None:
        """The DMProxy connector keys transitions by *state*: `New.transition1=New-InProgress`."""
        normalized = _normalize_legacy_excel_config(
            self._legacy_data(
                **{
                    "New.transition.number": "2",
                    "New.transition1": "New-InProgress",
                    "New.transition2": "New-Done",
                    "InProgress.transition1": "InProgress-Done",
                }
            )
        )

        by_name = {field["name"]: field for field in normalized["control_fields"]}
        # Groups arrive in sorted-prefix order: InProgress, New, status.
        assert by_name["status"]["transitions"] == [
            {"from_state": "InProgress", "to_state": "Done"},
            {"from_state": "New", "to_state": "InProgress"},
            {"from_state": "New", "to_state": "Done"},
            {"from_state": "New", "to_state": "InProgress"},
            {"from_state": "InProgress", "to_state": "Done"},
        ]
        assert "transitions" not in by_name["priority"]

    def test_state_prefixed_transitions_do_not_leak_into_another_field(self) -> None:
        normalized = _normalize_legacy_excel_config(
            {
                "controlFields": "status,priority",
                "status.columnNo": "4",
                "status.value": "New,Done",
                "priority.columnNo": "5",
                "priority.value": "Low,High",
                "Low.transition1": "Low-High",
            }
        )

        by_name = {field["name"]: field for field in normalized["control_fields"]}
        assert by_name["priority"]["transitions"] == [{"from_state": "Low", "to_state": "High"}]
        assert "transitions" not in by_name["status"]

    def test_explicit_control_field_named_class_receives_its_transitions(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        data = {
            "control_fields": [{"name": "class", "column_number": 6, "values": ["Crash", "Other"]}],
            "class.transition1": "Crash-Other",
        }

        with caplog.at_level("WARNING", logger="testbench_defect_service"):
            normalized = _normalize_legacy_excel_config(data)

        assert normalized["control_fields"][0]["transitions"] == [
            {"from_state": "Crash", "to_state": "Other"}
        ]
        assert caplog.records == []


@pytest.mark.unit
class TestLegacyScalarKeys:
    """Every legacy `.properties` scalar key must reach its field.

    The keys here are the ones `docs/clients/excel-client.md` documents, so this pins the
    published contract rather than whatever the loader happens to accept.
    """

    LEGACY_DATA: ClassVar[dict[str, str]] = {
        "systemName": "Legacy Excel",
        "excelFilePath": r"C:\defects\excel",
        "worksheetName": "Defects",
        "fileType": ".xlsx",
        "simpleDateFormat": "yyyy-MM-dd",
        "defects.header.line": "1",
        "defects.data.startingLine": "2",
        "separator": ";",
        "defect.id.columnNo": "1",
        "defect.title.columnNo": "2",
        "defect.references.columnNo": "3",
        "defect.discoverer.columnNo": "4",
        "defect.lastedit.columnNo": "5",
        "defect.description.columnNo": "6",
        "defect.references.separator": ",",
        "defect.id.prefix": "BUG",
        "defect.id.startingValue": "1",
        "defect.id.digitNumber": "4",
        "bufferCleanupIntervalMinutes": "2",
        "bufferMaxAgeMinutes": "30",
        "bufferMaxSizeMiB": "512",
    }

    EXPECTED: ClassVar[dict[str, object]] = {
        "system_name": "Legacy Excel",
        "worksheet_name": "Defects",
        "file_type": ".xlsx",
        "simple_date_format": "yyyy-MM-dd",
        "defects_data_header_line": 1,
        "defects_data_starting_line": 2,
        "separator": ";",
        "id_column_no": 1,
        "title_column_no": 2,
        "references_column_no": 3,
        "discoverer_column_no": 4,
        "lastedit_column_no": 5,
        "description_column_no": 6,
        "references_separator": ",",
        "id_prefix": "BUG",
        "defect_id_starting_value": "1",
        "defect_id_digit_numbers": 4,
        "buffer_cleanup_interval_minutes": 2.0,
        "buffer_max_age_minutes": 30.0,
        "buffer_max_size_mib": 512.0,
    }

    @pytest.mark.parametrize("field_name", sorted(EXPECTED))
    def test_client_config_reads_every_documented_legacy_key(self, field_name: str) -> None:
        config = ExcelDefectClientConfig.model_validate(self.LEGACY_DATA)

        assert getattr(config, field_name) == self.EXPECTED[field_name]

    def test_client_config_reads_the_legacy_file_path(self) -> None:
        config = ExcelDefectClientConfig.model_validate(self.LEGACY_DATA)

        assert config.excel_file_path == Path(r"C:\defects\excel")

    @pytest.mark.parametrize(
        "field_name",
        sorted(set(EXPECTED) - {"system_name"}),
    )
    def test_project_config_reads_every_documented_legacy_key(self, field_name: str) -> None:
        """`ProjectConfig` carries the same aliases so a project block can be legacy too."""
        project_config = ProjectConfig.model_validate(self.LEGACY_DATA)

        assert getattr(project_config, field_name) == self.EXPECTED[field_name]

    @pytest.mark.parametrize("config_class", [ExcelDefectClientConfig, ProjectConfig])
    def test_the_dmproxy_lastedited_spelling_reaches_lastedit_column_no(
        self, config_class: type[ExcelDefectClientConfig] | type[ProjectConfig]
    ) -> None:
        """Shipped DMProxy `.properties` files spell this key `defect.lastedited.columnNo`."""
        data = {
            key: value
            for key, value in self.LEGACY_DATA.items()
            if key != "defect.lastedit.columnNo"
        }

        config = config_class.model_validate({**data, "defect.lastedited.columnNo": "7"})

        assert config.lastedit_column_no == 7

    def test_snake_case_keys_win_over_a_legacy_key_for_the_same_field(self) -> None:
        """Both spellings present is ambiguous; the modern one has always taken precedence."""
        config = ExcelDefectClientConfig.model_validate(
            {**self.LEGACY_DATA, "id_column_no": 9, "lastedit_column_no": 8}
        )

        assert config.id_column_no == 9
        assert config.lastedit_column_no == 8


@pytest.mark.unit
class TestLegacyCompositeKeysOnProjectConfig:
    """A project block must fold the legacy *composite* keys too, not just the scalar ones.

    A per-project `<Project>.properties` file is exactly where the old flat spelling of control
    fields, transitions and UDFs still lives, so `ProjectConfig` has to run the same
    `mode="before"` normalization as `ExcelDefectClientConfig`. Without it those keys were
    dropped by `extra="ignore"` and the project silently kept the global values.
    """

    def test_legacy_control_fields_become_control_field_models(self) -> None:
        project_config = ProjectConfig.model_validate(
            {
                "controlFields": "status",
                "status.columnNo": "7",
                "status.value": "Open,Blocked",
            }
        )

        assert project_config.control_fields == [
            ControlFields(name="status", column_number=7, values=["Open", "Blocked"])
        ]

    def test_legacy_transitions_land_on_their_control_field(self) -> None:
        project_config = ProjectConfig.model_validate(
            {
                "controlFields": "status",
                "status.columnNo": "7",
                "status.value": "Open,Blocked",
                "status.transition.number": "1",
                "status.transition1": "Open-Blocked",
            }
        )

        assert project_config.control_fields is not None
        assert project_config.control_fields[0].transitions == [
            Transition(from_state="Open", to_state="Blocked")
        ]

    def test_legacy_udf_attributes_become_udf_models(self) -> None:
        project_config = ProjectConfig.model_validate(
            {
                "udf.attr.number": "1",
                "udf.attr1.name": "Reviewed",
                "udf.attr1.column": "9",
                "udf.attr1.type": "2",
                "udf.attr1.trueValue": "yes",
                "udf.attr1.falsevalue": "no",
            }
        )

        assert project_config.udfs is not None
        udf = project_config.udfs[0]
        assert (udf.name, udf.column, udf.trueValue, udf.falseValue) == ("Reviewed", 9, "yes", "no")

    def test_a_project_without_legacy_keys_leaves_the_fields_unset(self) -> None:
        """Normalization must not invent values - unset is what makes the merge fall back."""
        project_config = ProjectConfig.model_validate({"fileType": "csv"})

        assert project_config.control_fields is None
        assert project_config.udfs is None


@pytest.mark.unit
class TestLegacyCommandNormalization:
    """`presync.<type>.command` / `postsync.<type>.command`, as the DMProxy connector had them."""

    def test_command_keys_become_the_commands_table(self) -> None:
        data = {
            "presync.manual.command": r'"C:\hooks\export.bat" "%1"',
            "postsync.scheduled.command": r"C:\hooks\notify.bat",
            "presync.partial.command": "",
        }

        normalized = _normalize_legacy_excel_config(data)

        assert normalized["commands"] == {
            "presync": {"manual": r'"C:\hooks\export.bat" "%1"'},
            "postsync": {"scheduled": r"C:\hooks\notify.bat"},
        }

    def test_an_explicit_commands_table_wins(self) -> None:
        data = {
            "commands": {"presync": {"manual": "new.bat"}},
            "presync.manual.command": "old.bat",
        }

        normalized = _normalize_legacy_excel_config(data)

        assert normalized["commands"] == {"presync": {"manual": "new.bat"}}

    def test_commands_reach_the_global_and_the_project_model(self, tmp_path: Path) -> None:
        data = {"excelFilePath": str(tmp_path), "postsync.partial.command": "notify.bat"}

        config = ExcelDefectClientConfig.model_validate(data)
        project = ProjectConfig.model_validate({"postsync.partial.command": "notify.bat"})

        assert config.commands is not None
        assert config.commands.postsync is not None
        assert config.commands.postsync.partial == "notify.bat"
        assert project.commands is not None
        assert project.commands.postsync is not None
        assert project.commands.postsync.partial == "notify.bat"

    def test_no_command_keys_leave_commands_unset(self, tmp_path: Path) -> None:
        config = ExcelDefectClientConfig.model_validate({"excelFilePath": str(tmp_path)})

        assert config.commands is None


_XLS_DECISION_CASES = [
    # file type, readonly as configured (missing = not set), accepted?
    (".xls", {}, False),
    (".xls", {"readonly": False}, False),
    (".xls", {"readonly": True}, True),
    (".xlsx", {}, True),
    (".xlsx", {"readonly": False}, True),
    (".csv", {}, True),
    (".tsv", {"readonly": True}, True),
]


@pytest.mark.unit
class TestXlsNeedsAnExplicitReadonly:
    """.xls can only be read. That is fine, but only as a decision somebody made."""

    @pytest.mark.parametrize(("file_type", "readonly", "accepted"), _XLS_DECISION_CASES)
    def test_global_config(self, file_type: str, readonly: dict, accepted: bool) -> None:
        def build() -> ExcelDefectClientConfig:
            return ExcelDefectClientConfig.model_validate(
                {"excel_file_path": "defects", "file_type": file_type, **readonly}
            )

        if accepted:
            build()
        else:
            with pytest.raises(ValidationError, match="client_config"):
                build()

    @pytest.mark.parametrize(("file_type", "readonly", "accepted"), _XLS_DECISION_CASES)
    def test_project_block(self, file_type: str, readonly: dict, accepted: bool) -> None:
        def build() -> ExcelDefectClientConfig:
            return ExcelDefectClientConfig(
                excel_file_path=Path("defects"),
                file_type=".xlsx",
                projects={
                    "legacy": ProjectConfig.model_validate({"file_type": file_type, **readonly})
                },
            )

        if accepted:
            build()
        else:
            with pytest.raises(ValidationError, match="project 'legacy'"):
                build()

    def test_a_project_inherits_the_global_readonly(self) -> None:
        ExcelDefectClientConfig(
            excel_file_path=Path("defects"),
            readonly=True,
            projects={"legacy": ProjectConfig(file_type=".xls")},
        )

    def test_a_project_inherits_the_global_file_type(self) -> None:
        with pytest.raises(ValidationError, match=r"project 'writer'.*cannot be written"):
            ExcelDefectClientConfig(
                excel_file_path=Path("defects"),
                file_type=".xls",
                readonly=True,
                projects={"writer": ProjectConfig(readonly=False)},
            )

    def test_the_legacy_spelling_counts_as_a_decision(self) -> None:
        config = ExcelDefectClientConfig.model_validate(
            {"excelFilePath": "defects", "fileType": "xls", "readOnly": "true"}
        )

        assert config.file_type == ".xls"
        assert config.explicit_readonly is True

    def test_the_message_names_both_ways_out(self) -> None:
        with pytest.raises(ValidationError) as excinfo:
            ExcelDefectClientConfig(excel_file_path=Path("defects"), file_type=".xls")

        message = str(excinfo.value)
        assert "readonly = true" in message
        assert "migrate workbook" in message

    def test_an_unknown_file_type_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="file_type"):
            ExcelDefectClientConfig.model_validate(
                {"excel_file_path": "defects", "file_type": ".ods"}
            )

    def test_a_project_file_spells_readonly_as_the_legacy_connector_did(self) -> None:
        assert ProjectConfig.model_validate({"readOnly": "true"}).readonly is True


def _legacy_config(**properties: str) -> ExcelDefectClientConfig:
    return ExcelDefectClientConfig.model_validate({"excelFilePath": "defects", **properties})


@pytest.mark.unit
class TestAProjectCannotSwitchChangeTimestamps:
    """TestBench asks once, for the whole client, whether defects carry change timestamps."""

    @pytest.mark.parametrize(
        ("global_column", "project_column", "accepted"),
        [(5, 0, False), (0, 5, False), (5, 7, True), (0, 0, True), (5, None, True)],
    )
    def test_project_block(
        self, global_column: int, project_column: int | None, accepted: bool
    ) -> None:
        def build() -> ExcelDefectClientConfig:
            return ExcelDefectClientConfig(
                excel_file_path=Path("defects"),
                lastedit_column_no=global_column,
                projects={"other": ProjectConfig(lastedit_column_no=project_column)},
            )

        if accepted:
            build()
        else:
            with pytest.raises(ValidationError, match=r"project 'other'.*lastedit_column_no"):
                build()


@pytest.mark.unit
def test_default_attributes_name_only_fields_the_client_produces() -> None:
    config = ExcelDefectClientConfig(excel_file_path=Path("defects"))

    assert config.attributes == ["title", "status"]


@pytest.mark.unit
class TestLegacyControlFieldsAsTheConnectorReadThem:
    def test_a_listed_field_without_a_column_is_an_error_naming_it(self) -> None:
        """The connector refused to start; dropping `priority` lost it without a word."""
        with pytest.raises(ValidationError, match=r"'priority\.columnNo' is not set"):
            _legacy_config(
                controlFields="status,priority",
                **{"status.columnNo": "4", "status.value": "New,Done"},
            )

    def test_lists_are_split_at_the_configured_separator(self) -> None:
        config = _legacy_config(
            separator=";",
            controlFields="status;priority",
            **{
                "status.columnNo": "4",
                "status.value": "New;In Progress, really;Done",
                "priority.columnNo": "5",
                "priority.value": "High;Low",
            },
        )

        assert [(field.name, field.values) for field in config.control_fields] == [
            ("status", ["New", "In Progress, really", "Done"]),
            ("priority", ["High", "Low"]),
        ]

    def test_a_comma_list_under_another_separator_says_why_it_fails(self) -> None:
        with pytest.raises(ValidationError, match="split at the separator ';'"):
            _legacy_config(
                separator=";",
                controlFields="status,priority",
                **{"status.columnNo": "4", "priority.columnNo": "5"},
            )

    def test_without_a_separator_lists_are_split_at_commas(self) -> None:
        config = _legacy_config(
            controlFields="status", **{"status.columnNo": "4", "status.value": "New,Done"}
        )

        assert config.control_fields[0].values == ["New", "Done"]


_HYPHENATED_STATES = {
    "controlFields": "status",
    "status.columnNo": "4",
    "status.value": "New,In-Progress,Re-Opened,Done",
}


@pytest.mark.unit
class TestLegacyTransitionsBetweenHyphenatedStates:
    @staticmethod
    def _transitions(**keys: str) -> list[tuple[str, str]]:
        config = _legacy_config(**_HYPHENATED_STATES, **keys)
        return [(t.from_state, t.to_state) for t in config.control_fields[0].transitions]

    def test_a_state_keyed_transition_leaves_the_state_the_key_names(self) -> None:
        assert self._transitions(
            **{
                "In-Progress.transition.number": "1",
                "In-Progress.transition1": "In-Progress-Re-Opened",
            }
        ) == [("In-Progress", "Re-Opened")]

    def test_a_field_keyed_transition_splits_where_both_sides_are_states(self) -> None:
        assert self._transitions(**{"status.transition1": "In-Progress-Done"}) == [
            ("In-Progress", "Done")
        ]

    def test_a_transition_that_fits_no_two_states_is_an_error(self) -> None:
        with pytest.raises(ValidationError, match="'New-Closed'"):
            self._transitions(**{"status.transition1": "New-Closed"})

    def test_a_transition_without_a_hyphen_is_an_error(self) -> None:
        with pytest.raises(ValidationError, match="'<from>-<to>'"):
            self._transitions(**{"New.transition1": "Done"})

    def test_a_transition_that_splits_two_ways_is_an_error(self) -> None:
        with pytest.raises(ValidationError, match="more than one"):
            _legacy_config(
                controlFields="status",
                **{
                    "status.columnNo": "4",
                    "status.value": "A,A-B,B-C,C",
                    "status.transition1": "A-B-C",
                },
            )


@pytest.mark.unit
class TestSettingsSharedByGlobalAndProject:
    """A project overrides the same settings as the global config, under the same spellings
    and with the same checks - both take them from one table."""

    @pytest.mark.parametrize(
        ("key", "value", "field", "expected"),
        [
            ("defect.id.prefix", "BUG-", "id_prefix", "BUG-"),
            ("defect.lastedited.columnNo", "7", "lastedit_column_no", 7),
            ("deleteMode", "remove", "delete_mode", "remove"),
            ("readOnly", "true", "readonly", True),
            ("bufferMaxSizeMiB", "5", "buffer_max_size_mib", 5.0),
        ],
    )
    def test_a_legacy_spelling_works_in_both(
        self, key: str, value: str, field: str, expected: object
    ) -> None:
        project = ProjectConfig.model_validate({key: value})
        global_config = ExcelDefectClientConfig.model_validate(
            {"excel_file_path": ".", "file_type": ".csv", key: value}
        )

        assert getattr(project, field) == expected
        assert getattr(global_config, field) == expected

    def test_a_project_normalizes_its_file_type(self) -> None:
        assert ProjectConfig.model_validate({"fileType": "TSV"}).file_type == ".tsv"

    def test_a_project_refuses_a_date_format_it_cannot_translate(self) -> None:
        with pytest.raises(ValidationError, match="not supported"):
            ProjectConfig.model_validate({"simpleDateFormat": "yyyy-MM-dd Z"})

    def test_a_project_leaves_every_setting_unset_by_default(self) -> None:
        """Unset keys fall through to the global config only while they stay None."""
        assert ProjectConfig().model_dump(exclude_none=True) == {}

    def test_both_describe_a_setting_the_same_way(self) -> None:
        global_fields = ExcelDefectClientConfig.model_fields
        for name, field in ProjectConfig.model_fields.items():
            assert field.description, name
            assert field.description == global_fields[name].description, name
