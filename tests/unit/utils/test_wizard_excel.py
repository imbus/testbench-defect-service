"""Wizard behaviour for the Excel client configuration.

The wizard drives ``questionary`` interactively, so these tests swap it for a scripted
stand-in that answers prompts by matching on the question text and records everything
that was asked.
"""

from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
import questionary
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from pydantic import BaseModel, Field

from testbench_defect_service.cli import print_wizard_banner
from testbench_defect_service.clients.excel.config import (
    ControlFields,
    ExcelDefectClientConfig,
    ProjectConfig,
    Transition,
    UserDefinedAttributeConfig,
)
from testbench_defect_service.models.config import PhaseCommands
from testbench_defect_service.utils import wizard

EXCEL_PATH_RULE = ("path to the excel file", "defects.xlsx")


class WizardStuckError(AssertionError):
    """Raised when the wizard keeps asking questions the script does not resolve."""


class WizardScript:
    """Answers wizard prompts from substring rules and records what was asked.

    Each rule is a ``(substring, answer)`` pair. For every prompt the first rule whose
    substring occurs in the question text is consumed and its answer returned, so listing
    the same substring twice answers two successive occurrences differently. Unmatched
    prompts fall back to the question's own default (``False`` for confirmations).

    A prompt answers `wizard.BACK` only when it was asked through `wizard.ask`, as in a
    real terminal, where the back key does nothing at a prompt that does not bind it.
    """

    def __init__(self, rules: list[tuple[str, Any]] | None = None, max_prompts: int = 200):
        self._rules = list(rules or [])
        self._max_prompts = max_prompts
        self.prompts: list[tuple[str, str]] = []

    def _answer(self, kind: str, message: str, fallback: Any) -> Any:
        self.prompts.append((kind, message))
        if len(self.prompts) > self._max_prompts:
            raise WizardStuckError(
                f"wizard asked more than {self._max_prompts} questions; "
                f"last question was {message!r}"
            )
        for index, (needle, answer) in enumerate(self._rules):
            if needle.lower() in message.lower():
                del self._rules[index]
                return answer
        return fallback

    def messages(self) -> list[str]:
        return [message for _, message in self.prompts]

    def matching(self, needle: str) -> list[str]:
        return [message for message in self.messages() if needle.lower() in message.lower()]

    def kinds_for(self, needle: str) -> list[str]:
        return [kind for kind, message in self.prompts if needle.lower() in message.lower()]

    def install(self, monkeypatch: pytest.MonkeyPatch) -> "WizardScript":
        script = self

        class _Answer:
            def __init__(self, message: str, value: Any):
                self._message = message
                self._value = value
                # `wizard.ask` binds the back key here.
                self.application = SimpleNamespace(key_bindings=None)

            def unsafe_ask(self) -> Any:
                if self._value is wizard.BACK and self.application.key_bindings is None:
                    raise AssertionError(f"the back key is not bound at {self._message!r}")
                return self._value

        def _make(kind: str, fallback: Any):
            def _prompt(message: str, *_args: Any, **kwargs: Any) -> _Answer:
                default = kwargs.get("default", fallback)
                return _Answer(message, script._answer(kind, message, default))

            return _prompt

        for module in (questionary, wizard):
            monkeypatch.setattr(module, "text", _make("text", ""), raising=False)
            monkeypatch.setattr(module, "path", _make("path", ""), raising=False)
            monkeypatch.setattr(module, "password", _make("password", ""), raising=False)
            monkeypatch.setattr(module, "confirm", _make("confirm", False), raising=False)
            monkeypatch.setattr(module, "select", _make("select", None), raising=False)
            monkeypatch.setattr(module, "checkbox", _make("checkbox", []), raising=False)
        return self


class TestTransitionsAreControlFieldOnly:
    def test_top_level_transitions_are_not_prompted(self, monkeypatch):
        script = WizardScript([EXCEL_PATH_RULE]).install(monkeypatch)
        result = wizard.prompt_model_fields(ExcelDefectClientConfig)

        assert script.matching("transition") == []
        assert result is not None
        assert "transitions" not in result

    def test_project_level_transitions_are_not_prompted(self, monkeypatch):
        script = WizardScript().install(monkeypatch)
        result = wizard.prompt_model_fields(ProjectConfig)

        assert script.matching("transition") == []
        assert result is not None
        assert "transitions" not in result

    def test_control_field_still_prompts_for_its_transitions(self, monkeypatch):
        script = WizardScript(
            [
                EXCEL_PATH_RULE,
                ("add a Control Field", True),
                ("Control field name", "status"),
                ("Column number in the Excel file for this field", "7"),
                ("Allowed values", "Open,Closed"),
                ("Restrict which state changes", True),
                ("'Open' may change to", ["Closed"]),
                ("'Closed' may change to", []),
            ]
        ).install(monkeypatch)
        result = wizard.prompt_model_fields(ExcelDefectClientConfig)

        assert result is not None
        assert result["control_fields"] == [
            {
                "name": "status",
                "column_number": 7,
                "values": ["Open", "Closed"],
                "transitions": [{"from_state": "Open", "to_state": "Closed"}],
            }
        ]
        assert "transitions" not in result

        assert script.matching("may change to") == [
            "'Open' may change to:",
            "'Closed' may change to:",
        ]

    def test_existing_legacy_transitions_are_preserved(self, monkeypatch):
        """Hiding a field from the wizard must not silently discard its configured value."""
        existing = {
            "excel_file_path": "defects.xlsx",
            "transitions": [{"from_state": "Open", "to_state": "Closed"}],
        }
        WizardScript([EXCEL_PATH_RULE]).install(monkeypatch)
        result = wizard.prompt_model_fields(ExcelDefectClientConfig, existing_config=existing)

        assert result is not None
        assert result["transitions"] == [{"from_state": "Open", "to_state": "Closed"}]

    def test_a_skipped_field_without_an_existing_value_stays_absent(self, monkeypatch):
        WizardScript([EXCEL_PATH_RULE]).install(monkeypatch)
        result = wizard.prompt_model_fields(
            ExcelDefectClientConfig, existing_config={"excel_file_path": "defects.xlsx"}
        )

        assert result is not None
        assert "transitions" not in result


class TestCommandsPrompt:
    def test_commands_are_offered_once_at_client_level(self, monkeypatch):
        script = WizardScript([EXCEL_PATH_RULE]).install(monkeypatch)
        wizard.prompt_model_fields(ExcelDefectClientConfig)

        command_prompts = script.matching("sync hook")
        assert len(command_prompts) == 1
        assert command_prompts[0].startswith("Configure")

    def test_phase_commands_collect_both_phases(self, monkeypatch):
        script = WizardScript(
            [
                ("Configure 'Pre-sync hook scripts", True),
                ("scheduled sync", "presync_scheduled.bat"),
                ("manual sync", "presync_manual.bat"),
                ("partial sync", "presync_partial.bat"),
                ("Configure 'Post-sync hook scripts", True),
                ("scheduled sync", "postsync_scheduled.bat"),
            ]
        ).install(monkeypatch)
        result = wizard.prompt_model_fields(PhaseCommands)

        assert result == {
            "presync": {
                "scheduled": "presync_scheduled.bat",
                "manual": "presync_manual.bat",
                "partial": "presync_partial.bat",
            },
            "postsync": {"scheduled": "postsync_scheduled.bat"},
        }
        PhaseCommands.model_validate(result)
        assert all(".bat" in message for message in script.matching("sync (path to"))

    def test_command_prompts_state_that_a_script_path_is_expected(self, monkeypatch):
        script = WizardScript([("Configure 'Pre-sync hook scripts", True)]).install(monkeypatch)
        wizard.prompt_model_fields(PhaseCommands)

        hints = script.matching(".bat, .sh or .exe")
        assert len(hints) == 3, "scheduled, manual and partial should each name the expected file"

    def test_declining_a_phase_leaves_it_unset(self, monkeypatch):
        script = WizardScript().install(monkeypatch)
        result = wizard.prompt_model_fields(PhaseCommands)

        assert result == {}
        assert PhaseCommands.model_validate(result).presync is None
        assert len(script.matching("Pre-sync hook scripts")) == 1
        assert len(script.matching("Post-sync hook scripts")) == 1


class TestUserDefinedAttributePrompt:
    def test_value_type_is_offered_as_a_selection(self, monkeypatch):
        script = WizardScript(
            [
                ("Name of the user-defined attribute", "isBlocker"),
                ("Column number in the Excel file for this attribute", "9"),
                ("Value type", "BOOLEAN"),
                ("represents 'true'", "yes"),
                ("represents 'false'", "no"),
            ]
        ).install(monkeypatch)
        result = wizard.prompt_model_fields(UserDefinedAttributeConfig)

        assert script.kinds_for("Value type") == ["select"]
        assert result is not None
        assert result["type"] == "BOOLEAN"
        UserDefinedAttributeConfig.model_validate(result)

    def test_boolean_only_fields_are_skipped_for_string_attributes(self, monkeypatch):
        script = WizardScript(
            [
                ("Name of the user-defined attribute", "title"),
                ("Column number in the Excel file for this attribute", "2"),
                ("Value type", "STRING"),
            ]
        ).install(monkeypatch)
        result = wizard.prompt_model_fields(UserDefinedAttributeConfig)

        assert result is not None
        assert "trueValue" not in result
        assert "falseValue" not in result
        assert script.matching("represents") == []

    def test_boolean_attributes_are_asked_for_their_cell_values(self, monkeypatch):
        script = WizardScript(
            [
                ("Name of the user-defined attribute", "isBlocker"),
                ("Column number in the Excel file for this attribute", "9"),
                ("Value type", "BOOLEAN"),
                ("represents 'true'", "yes"),
                ("represents 'false'", "no"),
            ]
        ).install(monkeypatch)
        result = wizard.prompt_model_fields(UserDefinedAttributeConfig)

        assert result is not None
        assert result["trueValue"] == "yes"
        assert result["falseValue"] == "no"
        assert len(script.matching("represents")) == 2


class TestExistingTransitionsShowTheirStates:
    """Picking the faulty transition out of a long list needs its states, not just a number."""

    EXISTING = (
        {"from_state": "NEW", "to_state": "Done"},
        {"from_state": "New", "to_state": "Test"},
    )

    def test_edit_choices_and_header_show_from_and_to_state(self, monkeypatch, capsys):
        script = WizardScript(
            [
                ("What would you like to do", "edit"),
                ("Select State Transition(s) to edit", [0]),
                ("From State", "New"),
                ("To State", "Done"),
            ]
        ).install(monkeypatch)
        offered: list[str] = []
        record_checkbox = wizard.questionary.checkbox

        def _checkbox(message: str, *args: Any, **kwargs: Any):
            offered.extend(str(choice.title) for choice in kwargs["choices"])
            return record_checkbox(message, *args, **kwargs)

        monkeypatch.setattr(wizard.questionary, "checkbox", _checkbox)

        result = wizard.prompt_list_of_models(
            Transition,
            "State Transition",
            [dict(item) for item in self.EXISTING],
            {"item_summary": "{from_state} → {to_state}"},
        )

        assert offered == [
            "1. State Transition 1 (NEW → Done)",
            "2. State Transition 2 (New → Test)",
        ]
        output = capsys.readouterr().out
        assert "  1. State Transition 1 (NEW → Done)" in output
        assert "--- Editing: State Transition 1 (NEW → Done) ---" in output
        assert result == [
            {"from_state": "New", "to_state": "Done"},
            {"from_state": "New", "to_state": "Test"},
        ]
        assert script.matching("From State")

    def test_control_field_declares_the_transition_summary(self):
        extra = ControlFields.model_fields["transitions"].json_schema_extra
        assert isinstance(extra, dict)
        assert extra["item_summary"] == "{from_state} → {to_state}"


class TestDescribeListItem:
    def test_named_item_is_shown_by_name(self):
        assert wizard.describe_list_item({"name": "status", "column_number": 4}, "X", 1) == (
            "status"
        )

    def test_unnamed_item_without_template_lists_its_scalar_values(self):
        item = {"from_state": "New", "to_state": "Done", "extra": ["a"], "empty": None}
        assert wizard.describe_list_item(item, "State Transition", 3) == (
            "State Transition 3 (New, Done)"
        )

    def test_template_with_unknown_field_falls_back_to_values(self):
        item = {"from_state": "New", "to_state": "Done"}
        assert wizard.describe_list_item(item, "T", 1, "{missing}") == "T 1 (New, Done)"

    def test_item_without_values_keeps_plain_label(self):
        assert wizard.describe_list_item({}, "T", 2) == "T 2"


class TestTransitionsArePickedPerState:
    """With values configured, each value gets a checkbox of the values it may change to."""

    STATES = ("New", "In Progress", "Done")

    @staticmethod
    def _record_checkboxes(monkeypatch) -> dict[str, list[tuple[str, bool]]]:
        """Record, per checkbox question, its choices and whether each started ticked."""
        offered: dict[str, list[tuple[str, bool]]] = {}
        scripted = wizard.questionary.checkbox

        def _checkbox(message: str, *args: Any, **kwargs: Any):
            offered[message] = [(str(c.title), bool(c.checked)) for c in kwargs["choices"]]
            return scripted(message, *args, **kwargs)

        monkeypatch.setattr(wizard.questionary, "checkbox", _checkbox)
        return offered

    def test_every_state_offers_the_other_states(self, monkeypatch):
        WizardScript(
            [
                ("Restrict which state changes", True),
                ("'New' may change to", ["In Progress"]),
                ("'In Progress' may change to", ["New", "Done"]),
                ("'Done' may change to", []),
            ]
        ).install(monkeypatch)
        offered = self._record_checkboxes(monkeypatch)

        result = wizard.prompt_state_transitions(list(self.STATES), None, "status")

        assert offered == {
            "'New' may change to:": [("In Progress", False), ("Done", False)],
            "'In Progress' may change to:": [("New", False), ("Done", False)],
            "'Done' may change to:": [("New", False), ("In Progress", False)],
        }
        assert result == [
            {"from_state": "New", "to_state": "In Progress"},
            {"from_state": "In Progress", "to_state": "New"},
            {"from_state": "In Progress", "to_state": "Done"},
        ]

    def test_existing_transitions_start_ticked_and_stale_ones_are_dropped(
        self, monkeypatch, capsys
    ):
        script = WizardScript().install(monkeypatch)
        offered = self._record_checkboxes(monkeypatch)
        existing = [
            {"from_state": "New", "to_state": "Done"},
            Transition(from_state="Old", to_state="Done"),
        ]

        wizard.prompt_state_transitions(list(self.STATES), existing, "status")

        assert ("Done", True) in offered["'New' may change to:"]
        assert ("In Progress", False) in offered["'New' may change to:"]
        output = capsys.readouterr().out
        assert "Old → Done" in output
        assert "Configured 'status' transitions" in output
        assert "  New → Done\n" in output
        # Configured transitions make "restrict" the answer Enter keeps.
        assert script.kinds_for("Restrict which state changes") == ["confirm"]

    def test_declining_leaves_the_field_unrestricted(self, monkeypatch):
        script = WizardScript([("Restrict which state changes", False)]).install(monkeypatch)

        result = wizard.prompt_state_transitions(
            list(self.STATES), [{"from_state": "New", "to_state": "Done"}], "status"
        )

        assert result == []
        assert script.matching("may change to") == []

    def test_cancelling_a_checkbox_cancels(self, monkeypatch):
        WizardScript(
            [("Restrict which state changes", True), ("'New' may change to", None)]
        ).install(monkeypatch)

        assert wizard.prompt_state_transitions(list(self.STATES), None, "status") is None

    def test_existing_control_field_is_edited_per_state(self, monkeypatch, capsys):
        script = WizardScript(
            [
                ("'New' may change to", ["Done"]),
                ("'In Progress' may change to", []),
                ("'Done' may change to", ["New"]),
            ]
        ).install(monkeypatch)
        existing = {
            "name": "status",
            "column_number": 7,
            "values": list(self.STATES),
            "transitions": [
                {"from_state": "New", "to_state": "In Progress"},
                {"from_state": "New", "to_state": "Done"},
            ],
        }
        offered = self._record_checkboxes(monkeypatch)

        result = wizard.prompt_model_fields(ControlFields, existing_config=existing)

        # The configured transitions are listed before anything is asked, and start ticked.
        output = capsys.readouterr().out
        assert "  New → In Progress, Done\n" in output
        assert output.index("New → In Progress, Done") < output.index("For each 'status' value")
        assert offered["'New' may change to:"] == [("In Progress", True), ("Done", True)]
        assert offered["'Done' may change to:"] == [("New", False), ("In Progress", False)]
        assert script.kinds_for("Restrict which state changes") == ["confirm"]

        assert result is not None
        assert result["transitions"] == [
            {"from_state": "New", "to_state": "Done"},
            {"from_state": "Done", "to_state": "New"},
        ]

    def test_a_single_value_falls_back_to_typed_transitions(self, monkeypatch):
        script = WizardScript(
            [
                ("Control field name", "status"),
                ("Column number", "7"),
                ("Allowed values", "Open"),
            ]
        ).install(monkeypatch)

        result = wizard.prompt_model_fields(ControlFields)

        assert result is not None
        assert script.matching("may change to") == []
        assert script.matching("add a state transition")


class TestDeprecatedTransitionsStartSelected:
    """Transitions still in the deprecated top-level list apply to 'status', so show them."""

    STATUS: ClassVar[dict[str, Any]] = {
        "name": "status",
        "column_number": 4,
        "values": ["New", "InProgress", "Done"],
        "transitions": [],
    }
    LEGACY = (
        {"from_state": "New", "to_state": "InProgress"},
        {"from_state": "InProgress", "to_state": "Done"},
    )

    def test_status_field_gets_the_global_list_and_the_list_stays(self):
        existing = {"transitions": list(self.LEGACY), "control_fields": [dict(self.STATUS)]}

        prepared = ExcelDefectClientConfig.prepare_wizard_config(existing)

        assert prepared["control_fields"][0]["transitions"] == list(self.LEGACY)
        assert prepared["transitions"] == list(self.LEGACY)
        assert existing["control_fields"][0]["transitions"] == []

    def test_own_transitions_and_other_fields_are_left_alone(self):
        own = [{"from_state": "Done", "to_state": "New"}]
        priority = {"name": "priority", "column_number": 5, "values": ["New"], "transitions": []}
        existing = {
            "transitions": list(self.LEGACY),
            "control_fields": [{**self.STATUS, "transitions": own}, priority],
        }

        prepared = ExcelDefectClientConfig.prepare_wizard_config(existing)

        assert prepared["control_fields"][0]["transitions"] == own
        assert prepared["control_fields"][1]["transitions"] == []

    def test_states_that_are_not_values_are_left_out(self):
        existing = {
            "transitions": [*self.LEGACY, {"from_state": "New", "to_state": "Gone"}],
            "control_fields": [dict(self.STATUS)],
        }

        prepared = ExcelDefectClientConfig.prepare_wizard_config(existing)

        assert prepared["control_fields"][0]["transitions"] == list(self.LEGACY)

    def test_a_project_falls_back_to_the_global_list(self):
        existing = {
            "transitions": list(self.LEGACY),
            "projects": {
                "own": {"control_fields": [dict(self.STATUS)], "transitions": None},
                "inherits": {"worksheet_name": "Defects"},
            },
        }

        prepared = ExcelDefectClientConfig.prepare_wizard_config(existing)

        assert prepared["projects"]["own"]["control_fields"][0]["transitions"] == list(self.LEGACY)
        assert prepared["projects"]["inherits"] == {"worksheet_name": "Defects"}

    def test_the_wizard_shows_them_selected(self, monkeypatch):
        WizardScript(
            [
                ("'New' may change to", ["InProgress"]),
                ("'InProgress' may change to", ["Done"]),
                ("'Done' may change to", []),
            ]
        ).install(monkeypatch)
        offered = TestTransitionsArePickedPerState._record_checkboxes(monkeypatch)
        prepared = ExcelDefectClientConfig.prepare_wizard_config(
            {"transitions": list(self.LEGACY), "control_fields": [dict(self.STATUS)]}
        )

        result = wizard.prompt_model_fields(
            ControlFields, existing_config=prepared["control_fields"][0]
        )

        assert offered["'New' may change to:"] == [("InProgress", True), ("Done", False)]
        assert offered["'InProgress' may change to:"] == [("New", False), ("Done", True)]
        assert result is not None
        assert result["transitions"] == list(self.LEGACY)


class _Mirror(BaseModel):
    url: str = Field(description="Mirror URL")


class _Server(BaseModel):
    """A model with every kind of field that asks a yes/no question to start."""

    host: str = Field(description="Host name")
    proxy: _Mirror | None = Field(default=None, description="Proxy settings")
    mirrors: list[_Mirror] = Field(
        default_factory=list, description="Mirrors", json_schema_extra={"item_label": "Mirror"}
    )
    projects: dict[str, _Mirror] = Field(
        default_factory=dict,
        description="Projects",
        json_schema_extra={"item_label": "Project", "key_label": "Project key"},
    )
    labels: dict[str, str] = Field(
        default_factory=dict, description="Labels", json_schema_extra={"item_label": "Label"}
    )


class TestBackKey:
    """Ctrl+B answers BACK, and the wizard returns to the previous question."""

    @staticmethod
    def _record_text_defaults(monkeypatch) -> list[tuple[str, Any]]:
        """Record every text question with the default it was offered."""
        asked: list[tuple[str, Any]] = []
        scripted = wizard.questionary.text

        def _text(message: str, *args: Any, **kwargs: Any):
            asked.append((message, kwargs.get("default")))
            return scripted(message, *args, **kwargs)

        monkeypatch.setattr(wizard.questionary, "text", _text)
        return asked

    def test_the_key_answers_back_in_a_real_prompt(self):

        with create_pipe_input() as pipe:
            question = questionary.text("Name:", input=pipe, output=DummyOutput())
            pipe.send_text("\x02")  # Ctrl+B
            assert wizard.ask(question) is wizard.BACK

        with create_pipe_input() as pipe:
            question = questionary.text("Name:", input=pipe, output=DummyOutput())
            pipe.send_text("status\r")
            assert wizard.ask(question) == "status"

    def test_back_returns_to_the_previous_field_with_its_answer(self, monkeypatch):
        WizardScript(
            [
                ("Control field name", "status"),
                ("Column number", "7"),
                ("Allowed values", wizard.BACK),
                ("Column number", wizard.BACK),
                ("Control field name", "priority"),
                ("Column number", "8"),
                ("Allowed values", "High,Low"),
            ]
        ).install(monkeypatch)
        asked = self._record_text_defaults(monkeypatch)

        result = wizard.prompt_model_fields(ControlFields)

        assert result is not None
        assert result["name"] == "priority"
        assert result["column_number"] == 8
        assert result["values"] == ["High", "Low"]
        names = [default for message, default in asked if "Control field name" in message]
        columns = [default for message, default in asked if "Column number" in message]
        # Going back offers the earlier answers as defaults.
        assert names[-1] == "status"
        assert columns[1] == "7"

    def test_back_at_the_first_question_asks_it_again(self, monkeypatch, capsys):
        script = WizardScript(
            [
                ("Control field name", wizard.BACK),
                ("Control field name", "status"),
                ("Column number", "7"),
            ]
        ).install(monkeypatch)

        result = wizard.prompt_model_fields(ControlFields)

        assert result is not None
        assert result["name"] == "status"
        assert len(script.matching("Control field name")) == 2
        assert "first question of this section" in capsys.readouterr().out

    def test_back_in_the_transitions_returns_to_the_previous_value(self, monkeypatch):
        WizardScript(
            [
                ("Restrict which state changes", True),
                ("'New' may change to", ["Done"]),
                ("'In Progress' may change to", wizard.BACK),
                ("'New' may change to", ["In Progress"]),
                ("'In Progress' may change to", ["Done"]),
                ("'Done' may change to", []),
            ]
        ).install(monkeypatch)
        offered = TestTransitionsArePickedPerState._record_checkboxes(monkeypatch)

        result = wizard.prompt_state_transitions(["New", "In Progress", "Done"], None, "status")

        # The second visit to 'New' shows what was ticked on the first.
        assert offered["'New' may change to:"] == [("In Progress", False), ("Done", True)]
        assert result == [
            {"from_state": "New", "to_state": "In Progress"},
            {"from_state": "In Progress", "to_state": "Done"},
        ]

    def test_back_from_the_first_value_asks_whether_to_restrict_again(self, monkeypatch):
        script = WizardScript(
            [
                ("Restrict which state changes", True),
                ("'New' may change to", wizard.BACK),
                ("Restrict which state changes", False),
            ]
        ).install(monkeypatch)

        result = wizard.prompt_state_transitions(["New", "Done"], None, "status")

        assert result == []
        assert len(script.matching("Restrict which state changes")) == 2

    def test_back_from_the_transitions_returns_to_the_values(self, monkeypatch):
        script = WizardScript(
            [
                ("Control field name", "status"),
                ("Column number", "7"),
                ("Allowed values", "Open,Closed"),
                ("Restrict which state changes", wizard.BACK),
                ("Allowed values", "Open,Closed,Done"),
                ("Restrict which state changes", False),
            ]
        ).install(monkeypatch)

        result = wizard.prompt_model_fields(ControlFields)

        assert result is not None
        assert result["values"] == ["Open", "Closed", "Done"]
        assert len(script.matching("Allowed values")) == 2

    def test_back_from_the_first_list_question_returns_to_the_field_before(self, monkeypatch):
        script = WizardScript(
            [
                ("Control field name", "status"),
                ("Column number", "7"),
                ("Allowed values", "Open"),
                ("add a state transition", wizard.BACK),
                ("Allowed values", "Open"),
                ("add a state transition", False),
            ]
        ).install(monkeypatch)

        result = wizard.prompt_model_fields(ControlFields)

        assert result is not None
        assert result["transitions"] == []
        assert len(script.matching("Allowed values")) == 2

    def test_the_key_answers_back_in_a_real_yes_no_prompt(self):

        with create_pipe_input() as pipe:
            question = questionary.confirm("Add?", input=pipe, output=DummyOutput())
            pipe.send_text("\x02")  # Ctrl+B
            assert wizard.ask(question) is wizard.BACK

    def test_back_from_an_optional_section_returns_to_the_field_before(self, monkeypatch):
        script = WizardScript(
            [
                ("Host name", "a"),
                ("Configure 'Proxy settings'", wizard.BACK),
                ("Host name", "b"),
            ]
        ).install(monkeypatch)

        result = wizard.prompt_model_fields(_Server)

        assert result == {"host": "b", "mirrors": [], "projects": {}, "labels": {}}
        assert len(script.matching("Host name")) == 2

    @pytest.mark.parametrize(
        ("question", "before"),
        [
            ("add a Mirror", "Configure 'Proxy settings'"),
            ("add a Project", "add a Mirror"),
            ("add a Label entry", "add a Project"),
        ],
    )
    def test_back_from_the_first_add_question_returns_to_the_field_before(
        self, monkeypatch, question, before
    ):
        script = WizardScript([("Host name", "a"), (question, wizard.BACK)]).install(monkeypatch)

        result = wizard.prompt_model_fields(_Server)

        assert result is not None
        assert len(script.matching(before)) == 2
        assert len(script.matching(question)) == 2

    def test_back_from_add_another_asks_the_last_list_item_again(self, monkeypatch):
        script = WizardScript(
            [
                ("add a Mirror", True),
                ("Mirror URL", "u1"),
                ("Add another Mirror", wizard.BACK),
                ("Mirror URL", "u2"),
            ]
        ).install(monkeypatch)
        asked = self._record_text_defaults(monkeypatch)

        result = wizard.prompt_list_of_models(_Mirror, "Mirror")

        assert result == [{"url": "u2"}]
        assert [default for message, default in asked if "Mirror URL" in message][1] == "u1"
        assert len(script.matching("Add another Mirror")) == 2

    def test_back_from_add_another_asks_the_last_dict_item_again(self, monkeypatch):
        script = WizardScript(
            [
                ("add a Project", True),
                ("Project key", "P1"),
                ("Mirror URL", "u1"),
                ("Add another Project", wizard.BACK),
                ("Mirror URL", "u2"),
            ]
        ).install(monkeypatch)

        result = wizard.prompt_dict_of_models(_Mirror, "Project", "Project key")

        assert result == {"P1": {"url": "u2"}}
        assert len(script.matching("Project key")) == 1

    def test_back_from_add_another_asks_the_last_entry_value_again(self, monkeypatch):
        WizardScript(
            [
                ("add a Label entry", True),
                ("Key", "team"),
                ("Value for 'team'", "red"),
                ("Add another Label entry", wizard.BACK),
                ("Value for 'team'", "blue"),
            ]
        ).install(monkeypatch)
        asked = self._record_text_defaults(monkeypatch)

        result = wizard.prompt_key_value_dict(str, "Label")

        assert result == {"team": "blue"}
        assert [default for message, default in asked if "Value for" in message][1] == "red"

    @pytest.mark.parametrize(
        ("prompt", "question"),
        [
            (lambda: wizard.prompt_list_of_models(_Mirror, "Mirror", [{"url": "u"}]), "Mirror"),
            (
                lambda: wizard.prompt_dict_of_models(
                    _Mirror, "Project", existing={"P": {"url": "u"}}
                ),
                "Project",
            ),
            (lambda: wizard.prompt_key_value_dict(str, "Label", existing={"k": "v"}), "Label"),
        ],
    )
    def test_back_after_existing_items_asks_about_them_again(self, monkeypatch, prompt, question):
        script = WizardScript(
            [
                (f"existing {question}s", "keep_all"),
                (f"Add another {question}", wizard.BACK),
                (f"existing {question}s", "remove_all"),
            ]
        ).install(monkeypatch)

        assert not prompt()
        assert len(script.matching(f"existing {question}s")) == 2

    def test_back_from_the_offered_fix_asks_the_field_again(self, monkeypatch):
        script = WizardScript(
            [
                EXCEL_PATH_RULE,
                TestXlsNeedsReadonlyRightAway.WRITABLE,
                TestXlsNeedsReadonlyRightAway.XLS,
                ("Set readonly = true", wizard.BACK),
                ("Type of the defect file", ".xlsx"),
            ]
        ).install(monkeypatch)

        result = wizard.prompt_model_fields(ExcelDefectClientConfig)

        assert result is not None
        assert result["file_type"] == ".xlsx"
        assert len(script.matching("Type of the defect file")) == 2

    def test_the_wizard_banner_names_the_key(self, capsys):

        print_wizard_banner()

        output = capsys.readouterr().out
        assert "Ctrl+B" in output
        assert "previous question" in output


class TestXlsNeedsReadonlyRightAway:
    """`.xls` with readonly = false is caught at the file type, not after the last field."""

    WRITABLE = ("may not write to the defect file", False)
    XLS = ("Type of the defect file", ".xls")

    def test_accepting_the_fix_keeps_xls_and_sets_readonly(self, monkeypatch, capsys):
        script = WizardScript(
            [EXCEL_PATH_RULE, self.WRITABLE, self.XLS, ("Set readonly = true", True)]
        ).install(monkeypatch)
        result = wizard.prompt_model_fields(ExcelDefectClientConfig)

        assert result is not None
        assert result["file_type"] == ".xls"
        assert result["readonly"] is True
        assert len(script.matching("Type of the defect file")) == 1
        assert "Re-running" not in capsys.readouterr().out

    def test_declining_the_fix_asks_the_file_type_again(self, monkeypatch, capsys):
        script = WizardScript(
            [
                EXCEL_PATH_RULE,
                self.WRITABLE,
                self.XLS,
                ("Set readonly = true", False),
                ("Type of the defect file", ".xlsx"),
            ]
        ).install(monkeypatch)
        result = wizard.prompt_model_fields(ExcelDefectClientConfig)

        assert result is not None
        assert result["file_type"] == ".xlsx"
        assert result["readonly"] is False
        assert len(script.matching("Type of the defect file")) == 2
        output = capsys.readouterr().out
        assert "cannot be written" in output
        assert "Re-running" not in output

    @pytest.mark.parametrize(
        ("readonly", "file_type"), [(True, ".xls"), (False, ".xlsx"), (False, ".csv")]
    )
    def test_valid_combinations_are_not_questioned(self, monkeypatch, readonly, file_type):
        script = WizardScript(
            [
                EXCEL_PATH_RULE,
                ("may not write to the defect file", readonly),
                ("Type of the defect file", file_type),
            ]
        ).install(monkeypatch)
        result = wizard.prompt_model_fields(ExcelDefectClientConfig)

        assert result is not None
        assert result["file_type"] == file_type
        assert script.matching("Set readonly") == []

    def test_check_ignores_other_fields_and_an_unanswered_readonly(self):
        check = ExcelDefectClientConfig.wizard_field_problem
        assert check("worksheet_name", {"readonly": False, "file_type": ".xls"}) is None
        assert check("file_type", {"file_type": ".xls"}) is None
        assert check("file_type", {"readonly": False, "file_type": "XLS"}) is not None
