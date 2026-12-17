import os
from collections.abc import Callable
from enum import Enum
from pathlib import Path
from typing import Any, Literal, TypedDict, cast, get_args, get_origin

import click
import questionary
from prompt_toolkit.key_binding import KeyBindings, merge_key_bindings
from pydantic import BaseModel, ValidationError
from pydantic.fields import FieldInfo
from pydantic_core import PydanticUndefined
from questionary import Choice

from testbench_defect_service.utils.credentials import (
    DPAPI_SUFFIX,
    FILE_SUFFIX,
    is_credential_field,
    with_file_sourced_placeholders,
)

_MISSING = object()


class _Back:
    """The answer of a prompt left with the back key: go to the previous question."""

    def __repr__(self) -> str:
        return "BACK"


#: Answer of a prompt asked through `ask` when the user pressed `BACK_KEY`.
BACK: Any = _Back()
#: prompt_toolkit key that goes back one question, and how the wizard names it.
BACK_KEY = "c-b"
BACK_KEY_LABEL = "Ctrl+B"
#: Shown when the wizard starts, so the key is known before the first question.
BACK_KEY_HINT = (
    f"Press {BACK_KEY_LABEL} to go back to the previous question of the current section; "
    "your answer is kept as its default. Press Ctrl+C to cancel."
)


def ask(question: Any) -> Any:
    """Ask *question* (a questionary prompt), answering `BACK` when `BACK_KEY` is pressed.

    Only callers that handle `BACK` ask through here; every other prompt keeps the key's
    usual meaning (in a text field Ctrl+B moves the cursor left).
    """
    application = getattr(question, "application", None)
    if application is not None:
        back_bindings = KeyBindings()

        @back_bindings.add(BACK_KEY, eager=True)
        def _go_back(event: Any) -> None:
            event.app.exit(result=BACK)

        application.key_bindings = merge_key_bindings(
            [application.key_bindings or KeyBindings(), back_bindings]
        )
    return question.unsafe_ask()


# Constants for json_schema_extra keys
SCHEMA_KEYS = {
    "ENV_VAR": "env_var",
    "DEPENDS_ON": "depends_on",
    "SENSITIVE": "sensitive",
    "SKIP_IF_WIZARD": "skip_if_wizard",
    "ITEM_LABEL": "item_label",
    "KEY_LABEL": "key_label",
    "LABEL": "label",
    "REQUIRED": "required",
    "PATH_TYPE": "path_type",  # "file" or "directory" (default: "directory")
    "WIZARD_CHOICES": "wizard_choices",  # subset of Literal values shown in the wizard
    # list of from/to models picked per state from a sibling field (see prompt_state_transitions)
    "STATE_MATRIX": "wizard_state_matrix",
}


#: Name of an optional classmethod on a config class that checks a field's answer against the
#: answers given before it: ``(field_name, answers) -> (message, fix) | None``. Model
#: validators only report a combination once the whole model is filled in; this hook lets
#: the wizard catch it right after the field is asked. *fix* maps earlier fields to values
#: that resolve the problem, which the wizard offers to apply, or is empty.
WIZARD_FIELD_CHECK = "wizard_field_problem"


class FieldPromptOptions(TypedDict, total=False):
    label: str
    default: Any
    skip: bool
    validate: Callable[[Any], tuple[bool, str | None]]
    required: bool


def get_field_extra(field_info: FieldInfo) -> dict[str, Any]:
    """Extract json_schema_extra dict from field info."""
    extra = field_info.json_schema_extra
    return extra if isinstance(extra, dict) else {}


def is_basemodel_subclass(cls: Any) -> bool:
    """Check if a type is a Pydantic BaseModel subclass."""
    try:
        return isinstance(cls, type) and issubclass(cls, BaseModel)
    except TypeError:
        return False


def normalize_to_dict(item: dict | BaseModel) -> dict:
    """Convert a Pydantic model or dict to a plain dict.

    Args:
        item: Either a dictionary or Pydantic BaseModel instance

    Returns:
        Plain dictionary representation
    """
    if isinstance(item, BaseModel):
        return item.model_dump()
    return item


def normalize_answer(answer: Any) -> Any:
    """Convert blank string answers to None for optional fields."""
    if isinstance(answer, str) and not answer.strip():
        return None
    return answer


def dependency_matches(
    field_info: FieldInfo,
    provided_values: dict[str, Any] | None,
    fallback_values: dict[str, Any] | None = None,
) -> bool:
    """Check if a field's dependency condition is met based on provided values.

    depends_on format: {"field_name": expected_value, ...}
    Example: {"auth_type": "basic"} or {"type": "BOOLEAN"}
    """
    extra = get_field_extra(field_info)
    dependency = extra.get(SCHEMA_KEYS["DEPENDS_ON"])
    if not dependency or not isinstance(dependency, dict):
        return True

    for field, expected in dependency.items():
        provided = provided_values or {}
        actual = provided.get(field, _MISSING)
        if actual is _MISSING and fallback_values is not None:
            actual = fallback_values.get(field, _MISSING)
        if actual is _MISSING:
            actual = None
        if isinstance(actual, Enum):
            # Values collected by the wizard are plain member values; values loaded from an
            # existing config may still be enum members. Compare on the member value.
            actual = actual.value
        if isinstance(expected, (list, tuple, set)):
            if actual not in expected:
                return False
        elif actual != expected:
            return False

    return True


def parse_value_from_input(value_str: str, field_type: type) -> Any:  # noqa: C901, PLR0911, PLR0912
    """Parse user input string to the appropriate Python type."""
    if not value_str:
        return None

    origin = get_origin(field_type)

    if field_type is Path:
        return Path(value_str)

    if origin is list:
        value_str = value_str.strip()
        if value_str.startswith("[") and value_str.endswith("]"):
            value_str = value_str[1:-1].strip()

        args = get_args(field_type)
        if args and args[0] is str:
            # Comma-separated string list
            return [item.strip() for item in value_str.split(",") if item.strip()]
        if args and args[0] is int:
            # Comma-separated int list
            try:
                return [int(item.strip()) for item in value_str.split(",") if item.strip()]
            except ValueError as e:
                raise ValueError(f"List must contain only integers, got: {value_str}") from e
        if args and args[0] is float:
            # Comma-separated float list
            try:
                return [float(item.strip()) for item in value_str.split(",") if item.strip()]
            except ValueError as e:
                raise ValueError(f"List must contain only numbers, got: {value_str}") from e

    if field_type is bool:
        return value_str.lower() in ("true", "yes", "1", "y")

    if field_type is int:
        try:
            return int(value_str)
        except ValueError as e:
            raise ValueError(f"Expected an integer, got: '{value_str}'") from e

    if field_type is float:
        try:
            return float(value_str)
        except ValueError as e:
            raise ValueError(f"Expected a number, got: '{value_str}'") from e

    return value_str


def get_field_type(field_info: FieldInfo) -> type:
    """Extract the actual field type from Optional/Union types."""
    field_type = field_info.annotation
    if field_type is None:
        return type(None)

    args = get_args(field_type)
    if args and type(None) in args:
        # Extract the non-None type
        non_none_types = [arg for arg in args if arg is not type(None)]
        if non_none_types:
            return non_none_types[0]  # type: ignore[no-any-return]
    return cast(type, field_type)


def prompt_with_validation(
    prompt_text: str,
    default: str,
    field_type: type,
    is_required: bool,
    max_retries: int = 3,
) -> Any:
    """Prompt for input with validation and retry logic, returning the parsed value or None."""

    for attempt in range(max_retries):
        answer = ask(questionary.text(prompt_text, default=default))

        if answer is None or answer is BACK:
            return answer

        if not answer and not is_required:
            return answer

        if not answer and is_required:
            click.echo("❌ This field is required")
            continue

        try:
            return parse_value_from_input(answer, field_type)
        except (ValueError, TypeError) as e:
            remaining = max_retries - attempt - 1
            if remaining > 0:
                click.echo(f"❌ Invalid value: {e}. {remaining} attempt(s) remaining.")
            else:
                click.echo(f"❌ Invalid value: {e}. Maximum retries reached.")

    return None


def is_sensitive_field(field_name: str, field_info: FieldInfo) -> bool:
    """Check if a field contains sensitive data like passwords or tokens."""
    sensitive_keywords = {"password", "token", "secret", "api_token"}
    if any(keyword in field_name.lower() for keyword in sensitive_keywords):
        return True
    schema_extra = get_field_extra(field_info)
    return bool(schema_extra.get(SCHEMA_KEYS["SENSITIVE"], False))


def get_field_default(field_info: FieldInfo) -> Any:
    """Get the schema-defined default value for a field."""
    if field_info.default is not None and field_info.default is not PydanticUndefined:
        return field_info.default
    if field_info.default_factory is not None and callable(field_info.default_factory):
        factory_result = field_info.default_factory()  # type: ignore[call-arg]
        if isinstance(factory_result, (list, dict)) and not factory_result:
            return None
        return factory_result
    return None


def should_skip_field(  # noqa: PLR0913
    field_name: str,
    field_info: FieldInfo,
    config_dict: dict[str, Any],
    existing: dict[str, Any],
    allowed_fields: set[str] | None,
    skip_fields: set[str],
    field_overrides: dict[str, FieldPromptOptions],
) -> bool:
    """Check if a field should be skipped in the wizard."""
    if field_info.annotation is None:
        return True
    if allowed_fields and field_name not in allowed_fields:
        return True
    if field_name in skip_fields:
        return True

    overrides = field_overrides.get(field_name, {})
    schema_extra = get_field_extra(field_info)

    if overrides.get("skip") or schema_extra.get(SCHEMA_KEYS["SKIP_IF_WIZARD"]):
        return True

    return not dependency_matches(field_info, config_dict, existing)


def get_carried_over_value(
    field_name: str,
    field_info: FieldInfo,
    existing: dict[str, Any],
    allowed_fields: set[str] | None,
    skip_fields: set[str],
) -> Any:
    """Return the existing value of a field the wizard deliberately does not prompt for.

    Fields marked ``skip_if_wizard`` are hidden from the user, but hiding them must not
    silently reset an already configured value: without carrying it over, the value is
    dropped from the collected config and later replaced by the model default when the
    file is written. Returns ``_MISSING`` when there is nothing to carry over.
    """
    if allowed_fields and field_name not in allowed_fields:
        return _MISSING
    if field_name in skip_fields:
        return _MISSING
    if not get_field_extra(field_info).get(SCHEMA_KEYS["SKIP_IF_WIZARD"]):
        return _MISSING

    value = get_field_value(field_name, field_info, existing)
    return _MISSING if value is None else value


def get_field_description(
    field_name: str, field_info: FieldInfo, field_overrides: dict[str, FieldPromptOptions]
) -> str:
    """Get the display description for a field."""
    overrides = field_overrides.get(field_name, {})
    schema_extra = get_field_extra(field_info)

    return (
        overrides.get("label")
        or schema_extra.get(SCHEMA_KEYS["LABEL"])
        or field_info.description
        or field_name.replace("_", " ").title()
    )


def get_field_value(field_name: str, field_info: FieldInfo, existing: dict[str, Any]) -> Any:
    """Get existing value for a field, checking both field name and alias."""
    field_value = existing.get(field_name)
    if field_value is None and field_info.alias:
        field_value = existing.get(field_info.alias)
    return field_value


def get_env_value(field_info: FieldInfo) -> tuple[str | None, Any]:
    """Get environment variable name and value if configured."""
    schema_extra = get_field_extra(field_info)
    env_var = schema_extra.get(SCHEMA_KEYS["ENV_VAR"])
    if env_var:
        env_value = os.getenv(env_var) or None
        if env_value is None and is_credential_field(field_info):
            for suffix in (FILE_SUFFIX, DPAPI_SUFFIX):
                source_value = os.getenv(env_var + suffix) or None
                if source_value is not None:
                    return env_var + suffix, source_value
        return env_var, env_value
    return None, None


def get_env_sourced_field_names(config_class: type[BaseModel]) -> set[str]:
    """Return field names whose values come from environment variables that are currently set."""
    env_sourced: set[str] = set()
    for field_name, field_info in config_class.model_fields.items():
        _, env_value = get_env_value(field_info)
        if env_value is not None:
            env_sourced.add(field_name)
    return env_sourced


def resolve_field_default(
    field_name: str,
    field_info: FieldInfo,
    field_value: Any,
    env_value: Any,
    field_overrides: dict[str, FieldPromptOptions],
) -> Any:
    """Resolve a field's default value using precedence rules.

    Priority (highest to lowest):
    1. Existing field value
    2. Environment variable value
    3. Field override default
    4. Schema-defined default
    """
    if field_value is not None:
        return field_value
    if env_value is not None:
        return env_value
    override = field_overrides.get(field_name)
    if override and "default" in override:
        return override["default"]
    return get_field_default(field_info)


def format_default_value(default_value: Any) -> str:
    """Format default value for display in prompts."""
    if default_value is None or default_value is PydanticUndefined:
        return ""
    if isinstance(default_value, Path):
        return str(default_value)
    if isinstance(default_value, list):
        return ",".join(str(x) for x in default_value)
    if isinstance(default_value, bool):
        return str(default_value).lower()
    return str(default_value)


def is_field_required(
    field_name: str, field_info: FieldInfo, field_overrides: dict[str, FieldPromptOptions]
) -> bool:
    overrides = field_overrides.get(field_name, {})
    schema_extra = get_field_extra(field_info)

    if "required" in overrides:
        return bool(overrides["required"])
    if SCHEMA_KEYS["REQUIRED"] in schema_extra:
        return bool(schema_extra[SCHEMA_KEYS["REQUIRED"]])
    return field_info.is_required()


def prompt_for_existing_items_action(item_label: str, allow_back: bool = False) -> Any:
    """Prompt user for action on existing items.

    Args:
        item_label: Display label for items
        allow_back: Whether the back key answers `BACK`

    Returns:
        Action string ('keep_all', 'edit', 'remove', 'remove_all'), `BACK` (only with
        *allow_back*), or None if cancelled
    """
    question = questionary.select(
        f"What would you like to do with existing {item_label}s?",
        choices=[
            Choice("✓ Keep all as-is", "keep_all"),
            Choice("✏️  Edit specific items", "edit"),
            Choice("🗑️  Remove specific items", "remove"),
            Choice("🗑️  Remove all and start fresh", "remove_all"),
        ],
    )
    return ask(question) if allow_back else question.unsafe_ask()


def select_items_for_action(
    items_info: list[tuple[Any, str]],
    action: str,
    item_label: str,
) -> list[Any] | None:
    """Display checkbox to select items for editing or removing.

    Args:
        items_info: List of (index/key, display_name) tuples
        action: 'edit' or 'remove'
        item_label: Display label for items

    Returns:
        List of selected indices/keys, or None if cancelled
    """
    verb = "edit" if action == "edit" else "remove"

    choices = [
        Choice(title=display_name, value=identifier) for identifier, display_name in items_info
    ]

    click.echo(f"\n📌 Instructions: Select items you want to {verb}, then press Enter")
    click.echo("   Items not selected will be kept as-is\n")

    selected: list[Any] | None = questionary.checkbox(
        f"Select {item_label}(s) to {verb}:",
        choices=choices,
    ).unsafe_ask()

    if selected is None:
        return None

    if not selected:
        click.echo(f"\nℹ️  No items selected. All {item_label}s will be kept as-is.")  # noqa: RUF001

    return selected


def describe_list_item(
    item: dict[str, Any], item_label: str, position: int, item_summary: str | None = None
) -> str:
    """Name a list item so it can be told apart from its siblings.

    An item with a `name` is shown by it. Otherwise it is numbered, followed by what it holds:
    *item_summary* filled with the item's fields when the list defines one (for example
    `"{from_state} → {to_state}"`), else its plain values. Without that, a long list of
    `State Transition 1`, `State Transition 2`, ... gave no clue which one was faulty.

    Args:
        item: The item's fields
        item_label: Display label for items
        position: The item's 1-based position in the list
        item_summary: Optional `str.format` template over the item's fields
    """
    if item.get("name"):
        return str(item["name"])
    label = f"{item_label} {position}"
    summary = ""
    if item_summary:
        try:
            summary = item_summary.format(**item)
        except (KeyError, IndexError, ValueError):
            summary = ""
    if not summary:
        summary = ", ".join(
            str(value)
            for value in item.values()
            if value not in (None, "") and not isinstance(value, dict | list)
        )
    return f"{label} ({summary})" if summary else label


def handle_existing_list_of_models(
    existing: list[dict | BaseModel],
    item_class: type[BaseModel],
    item_label: str,
    item_summary: str | None = None,
) -> list[dict] | None:
    """Handle existing list of models for editing/removal.

    Returns:
        List of configured items, or None if user cancelled
    """

    result: list[dict] = []

    existing_dicts = [normalize_to_dict(item) for item in existing]
    descriptions = [
        describe_list_item(item, item_label, i, item_summary)
        for i, item in enumerate(existing_dicts, 1)
    ]

    click.echo(f"\n📋 Found {len(existing_dicts)} existing {item_label}(s)\n")
    for i, description in enumerate(descriptions, 1):
        click.echo(f"  {i}. {description}")

    click.echo()
    action = prompt_for_existing_items_action(item_label, allow_back=True)
    if action is None or action is BACK:
        return action

    if action == "remove_all":
        return result

    if action == "keep_all":
        return existing_dicts.copy()

    items_info = [(i - 1, f"{i}. {description}") for i, description in enumerate(descriptions, 1)]
    selected_indices = select_items_for_action(items_info, action, item_label)
    if selected_indices is None:
        return None

    for i, existing_item in enumerate(existing_dicts):
        if i not in selected_indices:
            result.append(existing_item)
            continue
        if action == "remove":
            continue

        click.echo(f"\n--- Editing: {descriptions[i]} ---")
        edited_item = prompt_model_fields(
            item_class, existing_config=existing_item, section_label=None
        )
        if edited_item is None:
            click.echo("\n⚠️  Edit cancelled. Keeping original item.")
            result.append(existing_item)
        else:
            result.append(edited_item)

    return result


def _add_items(
    items: list[Any],
    ask_item: Callable[[Any], Any],
    add_prompt: str,
    add_another_prompt: str,
) -> Any:
    """Ask whether to add an item until the user says no, appending each new item to *items*.

    *ask_item* asks for one item: given None it asks for a new one, given an item it asks
    for that item again with its answers as defaults; it answers None when cancelled.

    Returns:
        *items*; `BACK` when the user went back from the first of these questions; None
        when cancelled. Going back from a later question asks the last new item again.
    """
    kept = len(items)
    while True:
        click.echo()
        prompt_text = add_another_prompt if items else add_prompt
        should_add = ask(questionary.confirm(prompt_text, default=False))
        if should_add is None:
            return None
        if should_add is BACK:
            if len(items) == kept:
                return BACK
            previous = items.pop()
        elif should_add:
            previous = None
        else:
            return items

        item = ask_item(previous)
        if item is None:
            return None
        items.append(item)


def prompt_list_of_models(
    item_class: type[BaseModel],
    item_label: str,
    existing: list[dict | BaseModel] | None = None,
    schema_extra: dict[str, Any] | None = None,
) -> list[dict] | None:
    """Prompt user to configure a list of BaseModel items interactively.

    Args:
        item_class: BaseModel class for list items
        item_label: Display label for items (e.g., "User Defined Attribute")
        existing: Existing list of items from config
        schema_extra: json_schema_extra metadata for custom prompts

    Returns:
        List of dictionaries representing configured items, or None if cancelled
    """
    schema_extra = schema_extra or {}
    add_prompt = schema_extra.get("add_prompt", f"Would you like to add a {item_label}?")
    add_another_prompt = schema_extra.get("add_another_prompt", f"Add another {item_label}?")

    while True:
        result: list[dict] = []
        if existing:
            existing_result = handle_existing_list_of_models(
                existing, item_class, item_label, schema_extra.get("item_summary")
            )
            if existing_result is None or existing_result is BACK:
                return existing_result
            result = existing_result

        def _ask_item(previous: dict | None, result: list[dict] = result) -> dict | None:
            heading = "New" if previous is None else "Back to"
            click.echo(f"\n--- {heading} {item_label} {len(result) + 1} ---")
            return prompt_model_fields(item_class, existing_config=previous, section_label=None)

        added = _add_items(result, _ask_item, add_prompt, add_another_prompt)
        # Back from the first add question after existing items asks about those again.
        if added is BACK and existing:
            continue
        return cast("list[dict] | None", added)


def handle_existing_dict_of_models(
    existing: dict[str, dict | BaseModel], item_class: type[BaseModel], item_label: str
) -> dict[str, dict] | None:
    """Handle existing dict of models for editing/removal.

    Returns:
        Dictionary of configured items, `BACK` if the user went back, or None if cancelled
    """

    result: dict[str, dict] = {}

    existing_dicts = {key: normalize_to_dict(value) for key, value in existing.items()}

    click.echo(f"\n📋 Found {len(existing_dicts)} existing {item_label}(s)\n")
    for key in existing_dicts:
        click.echo(f"  {key}")

    click.echo()
    action = prompt_for_existing_items_action(item_label, allow_back=True)
    if action is None or action is BACK:
        return action

    if action == "remove_all":
        return result

    if action == "keep_all":
        return existing_dicts.copy()

    items_info = [(key, key) for key in existing_dicts]

    selected_keys = select_items_for_action(items_info, action, item_label)
    if selected_keys is None:
        return None

    for key, value in existing_dicts.items():
        if key not in selected_keys:
            result[key] = value
            continue
        if action == "remove":
            continue

        click.echo(f"\n--- Editing: {key} ---")
        edited_value = prompt_model_fields(item_class, existing_config=value)
        if edited_value is None:
            click.echo("\n⚠️  Edit cancelled. Keeping original item.")
            result[key] = value
        else:
            result[key] = edited_value

    return result


def prompt_for_new_unique_key(key_label: str, existing: dict[str, Any]) -> str | None:
    """Prompt user for a unique key for the new item."""

    key = None

    while key is None:
        key_input = questionary.text(f"{key_label}:").unsafe_ask()
        if key_input is None:
            return None

        key_stripped = (key_input or "").strip()
        if not key_stripped:
            click.echo("❌ Key cannot be empty, please try again")
            continue

        if key_stripped in existing:
            click.echo(f"❌ Key '{key_stripped}' already exists, please enter a different key")
            continue

        key = key_stripped

    return key


def prompt_dict_of_models(
    item_class: type[BaseModel],
    item_label: str,
    key_label: str = "Key",
    existing: dict[str, dict | BaseModel] | None = None,
    schema_extra: dict[str, Any] | None = None,
) -> dict[str, dict] | None:
    """Prompt user to configure a dictionary of BaseModel items interactively.

    Args:
        item_class: BaseModel class for dict values
        item_label: Display label for items (e.g., "Project Configuration")
        key_label: Display label for keys (e.g., "Project Key")
        existing: Existing dictionary from config
        schema_extra: json_schema_extra metadata for custom prompts

    Returns:
        Dictionary mapping keys to configured items, or None if cancelled
    """
    schema_extra = schema_extra or {}
    add_prompt = schema_extra.get("add_prompt", f"Would you like to add a {item_label}?")
    add_another_prompt = schema_extra.get("add_another_prompt", f"Add another {item_label}?")

    while True:
        result: dict[str, dict] = {}
        if existing:
            existing_result = handle_existing_dict_of_models(existing, item_class, item_label)
            if existing_result is None or existing_result is BACK:
                return existing_result
            result = existing_result

        def _ask_item(
            previous: tuple[str, dict] | None, result: dict[str, dict] = result
        ) -> tuple[str, dict] | None:
            if previous is None:
                key = prompt_for_new_unique_key(key_label, result)
                if key is None:
                    return None
            else:
                key = previous[0]
            click.echo(f"--- Configure {item_label} for '{key}' ---")
            item_config = prompt_model_fields(
                item_class, existing_config=None if previous is None else previous[1]
            )
            return None if item_config is None else (key, item_config)

        items = list(result.items())
        added = _add_items(items, _ask_item, add_prompt, add_another_prompt)
        if added is BACK and existing:
            continue
        return added if added is None or added is BACK else dict(added)


def prompt_plain_dict_value(
    key: str,
    value_type: type,
    value_hint: str,
    existing_value: Any,
) -> Any | None:
    """Prompt for the value of a single key in a plain dict field, retrying on empty/invalid input.

    Returns:
        The parsed value, or None if the user cancelled (Ctrl+C)
    """
    default = format_default_value(existing_value) if existing_value is not None else ""
    while True:
        raw = questionary.text(f"Value for '{key}' ({value_hint}):", default=default).unsafe_ask()
        if raw is None:
            return None
        if not raw and existing_value is not None:
            return existing_value
        if not raw:
            click.echo("\u274c Value cannot be empty")
            continue
        try:
            return parse_value_from_input(raw, value_type)
        except (ValueError, TypeError) as e:
            click.echo(f"\u274c Invalid value: {e}")


def handle_existing_plain_dict(
    existing: dict[str, Any],
    value_type: type,
    value_hint: str,
    item_label: str,
) -> dict[str, Any] | None:
    """Handle existing plain dict entries for editing/removal.

    Returns:
        Updated dict, `BACK` if the user went back, or None if cancelled
    """
    result: dict[str, Any] = {}

    entry_word = "entry" if len(existing) == 1 else "entries"
    click.echo(f"\n\U0001f4cb Found {len(existing)} existing {item_label} {entry_word}\n")
    for key, value in existing.items():
        click.echo(f"  {key}: {value}")

    click.echo()
    action = prompt_for_existing_items_action(item_label, allow_back=True)
    if action is None or action is BACK:
        return action

    if action == "remove_all":
        return result

    if action == "keep_all":
        return dict(existing)

    items_info = [(key, f"{key}: {value}") for key, value in existing.items()]
    selected_keys = select_items_for_action(items_info, action, item_label)
    if selected_keys is None:
        return None

    for key, value in existing.items():
        if key not in selected_keys:
            result[key] = value
            continue
        if action == "remove":
            continue

        click.echo(f"\n--- Editing: {key} ---")
        new_value = prompt_plain_dict_value(key, value_type, value_hint, value)
        if new_value is None:
            click.echo("\n\u26a0\ufe0f  Edit cancelled. Keeping original value.")
            result[key] = value
        else:
            result[key] = new_value

    return result


def prompt_key_value_dict(
    value_type: type,
    item_label: str,
    key_label: str = "Key",
    existing: dict[str, Any] | None = None,
    schema_extra: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Prompt user to configure a dict[str, X] field interactively.

    Args:
        value_type: The type of each dict value (e.g., list[str], str, int)
        item_label: Display label for the dict entries (e.g., "Control Field")
        key_label: Display label for keys (e.g., "Field Name")
        existing: Existing dict from config
        schema_extra: json_schema_extra metadata for custom prompts

    Returns:
        Dictionary of configured entries, or None if cancelled
    """
    schema_extra = schema_extra or {}
    value_origin = get_origin(value_type)
    value_args = get_args(value_type)

    if value_origin is list and value_args:
        inner_name = getattr(value_args[0], "__name__", str(value_args[0]))
        value_hint = f"comma-separated {inner_name}s"
    else:
        value_hint = getattr(value_type, "__name__", str(value_type))

    add_prompt = schema_extra.get("add_prompt", f"Would you like to add a {item_label} entry?")
    add_another_prompt = schema_extra.get("add_another_prompt", f"Add another {item_label} entry?")

    while True:
        result: dict[str, Any] = {}
        if existing:
            existing_result = handle_existing_plain_dict(
                existing, value_type, value_hint, item_label
            )
            if existing_result is None or existing_result is BACK:
                return existing_result
            result = existing_result

        def _ask_item(
            previous: tuple[str, Any] | None, result: dict[str, Any] = result
        ) -> tuple[str, Any] | None:
            if previous is None:
                key = prompt_for_new_unique_key(key_label, result)
                if key is None:
                    return None
            else:
                key = previous[0]
            value = prompt_plain_dict_value(
                key, value_type, value_hint, None if previous is None else previous[1]
            )
            return None if value is None else (key, value)

        items = list(result.items())
        added = _add_items(items, _ask_item, add_prompt, add_another_prompt)
        if added is BACK and existing:
            continue
        return added if added is None or added is BACK else dict(added)


def is_list_of_models(field_info: FieldInfo) -> bool:
    """Check if field is a list[BaseModel] (auto-detected by type)."""
    field_type = get_field_type(field_info)
    if get_origin(field_type) is not list:
        return False
    args = get_args(field_type)
    return len(args) > 0 and is_basemodel_subclass(args[0])


def is_dict_of_models(field_info: FieldInfo) -> bool:
    """Check if field is a dict[str, BaseModel] (auto-detected by type)."""
    field_type = get_field_type(field_info)
    if get_origin(field_type) is not dict:
        return False
    args = get_args(field_type)
    # Dict requires exactly 2 type arguments: dict[key_type, value_type]
    return len(args) == 2 and args[0] is str and is_basemodel_subclass(args[1])  # noqa: PLR2004


def is_nested_model(field_info: FieldInfo) -> bool:
    """Check if field is a direct BaseModel subclass (not wrapped in list or dict)."""
    field_type = get_field_type(field_info)
    if get_origin(field_type) is not None:
        return False  # It's a generic (list, dict, Union, etc.)
    return is_basemodel_subclass(field_type)


def _states_of(value: Any) -> list[str]:
    """The distinct, non-empty states in *value* (a list or a comma-separated string)."""
    raw = value.split(",") if isinstance(value, str) else (value or [])
    states: list[str] = []
    for item in raw:
        state = str(item).strip()
        if state and state not in states:
            states.append(state)
    return states


def _echo_configured_transitions(
    states: list[str], pairs: list[tuple[str, str]], owner_label: str
) -> None:
    """List *pairs* grouped by the state they leave, so an edit starts from what is set."""
    if not pairs:
        return
    click.echo(f"\n📋 Configured '{owner_label}' transitions (they start selected):")
    for from_state in states:
        targets = [to_state for leaves, to_state in pairs if leaves == from_state]
        if targets:
            click.echo(f"  {from_state} → {', '.join(targets)}")


def _pick_targets_per_state(states: list[str], chosen: dict[str, list[str]]) -> Any:
    """Tick, for each of *states* in turn, the states it may change to; updates *chosen*.

    The back key returns to the previous state, its ticks kept.

    Returns:
        True when every state was answered, `BACK` when the user went back from the first
        one, None when cancelled.
    """
    position = 0
    while position < len(states):
        from_state = states[position]
        selected = ask(
            questionary.checkbox(
                f"'{from_state}' may change to:",
                choices=[
                    Choice(title=to_state, value=to_state, checked=to_state in chosen[from_state])
                    for to_state in states
                    if to_state != from_state
                ],
            )
        )
        if selected is None:
            return None
        if selected is BACK:
            if position == 0:
                return BACK
            position -= 1
            continue
        chosen[from_state] = list(selected)
        position += 1
    return True


def prompt_state_transitions(
    states: list[str],
    existing: list[dict | BaseModel] | None,
    owner_label: str,
    from_field: str = "from_state",
    to_field: str = "to_state",
) -> list[dict] | None:
    """Pick the allowed transitions by ticking, for every state, the states it may change to.

    Typing each transition as a from/to pair meant spelling every state again and gave no
    overview. Here each state of *states* gets a checkbox of the other states; existing
    transitions are listed first and start ticked. Staying in the same state is always
    allowed, so it is not offered. A transition whose states are no longer in *states* is
    dropped: the config would refuse it.

    Args:
        states: The values the field can take, in the order they were configured
        existing: The transitions configured so far
        owner_label: Names the field in the prompts (e.g. the control field's name)
        from_field: The item field that holds the state a transition leaves
        to_field: The item field that holds the state a transition leads to

    Returns:
        The transitions as dicts, ordered by *states*; an empty list leaves the field
        unrestricted. None if the user cancelled.
    """
    existing_pairs: list[tuple[str, str]] = []
    dropped: list[str] = []
    for item in existing or []:
        item_dict = normalize_to_dict(item)
        pair = (str(item_dict.get(from_field, "")), str(item_dict.get(to_field, "")))
        if pair[0] in states and pair[1] in states:
            existing_pairs.append(pair)
        else:
            dropped.append(f"{pair[0]} → {pair[1]}")

    if dropped:
        click.echo(
            f"\n⚠️  Dropping transitions with states that are not values of '{owner_label}': "
            + ", ".join(dropped)
        )

    _echo_configured_transitions(states, existing_pairs, owner_label)

    # The targets ticked per state: the configured ones first, then the latest answers, so
    # going back to a state shows what was picked for it.
    chosen = {state: [to for frm, to in existing_pairs if frm == state] for state in states}
    while True:
        click.echo()
        restrict = ask(
            questionary.confirm(
                f"Restrict which state changes are allowed for '{owner_label}'?",
                default=bool(existing_pairs),
            )
        )
        if restrict is None or restrict is BACK:
            return restrict
        if not restrict:
            return []

        click.echo(
            f"\n📌 For each '{owner_label}' value, select the values it may change to:"
            "\n   ↑/↓ move, Space selects, Enter confirms, "
            f"{BACK_KEY_LABEL} goes back to the previous value."
            "\n   Keeping the same value is always allowed.\n"
        )
        picked = _pick_targets_per_state(states, chosen)
        if picked is None:
            return None
        if picked is not BACK:
            break
        # Back from the first value: ask again whether to restrict at all.

    result: list[dict] = [
        {from_field: from_state, to_field: to_state}
        for from_state in states
        for to_state in states
        if to_state in chosen[from_state]
    ]

    if not result:
        click.echo(
            f"\nℹ️  No transition selected: '{owner_label}' may change to any value."  # noqa: RUF001
        )
    return result


def handle_list_of_models(
    field_info: FieldInfo,
    field_value: Any,
    config_dict: dict[str, Any] | None = None,
) -> list[dict] | None:
    """Handle list[BaseModel] fields (auto-detected by type).

    A list marked with `wizard_state_matrix` is picked per state instead (see
    `prompt_state_transitions`) once the field named there holds at least two states;
    *config_dict* holds the answers of the enclosing model, where that field is looked up.

    Returns:
        The configured list, or None if cancelled
    """
    schema_extra = get_field_extra(field_info)
    field_type = get_field_type(field_info)
    args = get_args(field_type)
    item_class = args[0]
    item_label = schema_extra.get(SCHEMA_KEYS["ITEM_LABEL"], item_class.__name__)

    matrix = schema_extra.get(SCHEMA_KEYS["STATE_MATRIX"])
    if isinstance(matrix, dict) and config_dict is not None:
        states = _states_of(config_dict.get(matrix.get("states_field", "values")))
        if len(states) >= 2:  # noqa: PLR2004 - one state has nothing to change to
            return prompt_state_transitions(
                states,
                field_value,
                str(config_dict.get("name") or item_label),
                matrix.get("from_field", "from_state"),
                matrix.get("to_field", "to_state"),
            )

    return prompt_list_of_models(item_class, item_label, field_value, schema_extra)


def handle_dict_of_models(
    field_info: FieldInfo,
    field_value: Any,
) -> dict[str, dict] | None:
    """Handle dict[str, BaseModel] fields (auto-detected by type).

    Returns:
        The configured dict, or None if cancelled
    """
    schema_extra = get_field_extra(field_info)
    field_type = get_field_type(field_info)
    args = get_args(field_type)
    value_class = args[1]
    item_label = schema_extra.get(SCHEMA_KEYS["ITEM_LABEL"], value_class.__name__)
    key_label = schema_extra.get(SCHEMA_KEYS["KEY_LABEL"], "Key")
    return prompt_dict_of_models(value_class, item_label, key_label, field_value, schema_extra)


def handle_nested_model(
    field_name: str,
    field_info: FieldInfo,
    field_value: Any,
) -> dict[str, Any] | None:
    """Handle a direct BaseModel field by recursing into prompt_model_fields.

    For optional fields, asks the user whether to configure the nested section.
    Returns the configured dict, an empty sentinel (skip), `BACK` if the user went back
    from that question, or None if cancelled.
    """
    field_type = get_field_type(field_info)
    is_optional = not field_info.is_required()
    description = field_info.description or field_name.replace("_", " ").title()

    if is_optional:
        click.echo()
        configure_it = ask(
            questionary.confirm(
                f"Configure '{description}'? (optional — press N to skip)", default=False
            )
        )
        if configure_it is None or configure_it is BACK:
            return configure_it
        if not configure_it:
            return {}  # sentinel: field will not be added to config_dict

    click.echo(f"\n--- {description} ---")
    return prompt_model_fields(field_type, existing_config=field_value or {})


def is_plain_dict(field_info: FieldInfo) -> bool:
    """Check if field is a dict[str, X] where X is not a BaseModel subclass."""
    field_type = get_field_type(field_info)
    if get_origin(field_type) is not dict:
        return False
    args = get_args(field_type)
    if len(args) != 2 or args[0] is not str:  # noqa: PLR2004
        return False
    return not is_basemodel_subclass(args[1])


def handle_plain_dict(
    field_info: FieldInfo,
    field_value: Any,
) -> dict[str, Any] | None:
    """Handle dict[str, X] fields interactively where X is not a BaseModel.

    Returns:
        The configured dict, or None if cancelled
    """
    field_type = get_field_type(field_info)
    args = get_args(field_type)
    value_type = args[1]
    schema_extra = get_field_extra(field_info)
    item_label = schema_extra.get(SCHEMA_KEYS["ITEM_LABEL"]) or field_info.description or "Entry"
    key_label = schema_extra.get(SCHEMA_KEYS["KEY_LABEL"], "Key")
    return prompt_key_value_dict(value_type, item_label, key_label, field_value, schema_extra)


def prompt_literal_field(
    field_type: type, description: str, default: Any, choices: list[Any] | None = None
) -> Any:
    choices = list(choices) if choices else list(get_args(field_type))
    if default in choices:
        default_val = default
    else:
        # A stored value may be a short alias of a displayed choice
        # (e.g. "oauth2 2LO" vs "oauth2 2LO (service account)").
        default_val = next(
            (c for c in choices if isinstance(c, str) and c.startswith(str(default))),
            choices[0],
        )
    return ask(questionary.select(f"{description}:", choices=choices, default=default_val))


def is_enum_field(field_type: Any) -> bool:
    """Check if a field type is an Enum subclass."""
    return isinstance(field_type, type) and issubclass(field_type, Enum)


def prompt_enum_field(field_type: type[Enum], description: str, default: Any) -> Any:
    """Prompt for an Enum-typed field as a selection of its member values."""
    choices = [str(member.value) for member in field_type]
    default_value = default.value if isinstance(default, Enum) else default
    default_val = str(default_value) if str(default_value) in choices else choices[0]
    return ask(questionary.select(f"{description}:", choices=choices, default=default_val))


def prompt_bool_field(description: str, default: Any) -> Any:
    default_bool = bool(default) if default is not None else False
    return ask(questionary.confirm(f"{description}:", default=default_bool))


def prompt_path_field(description: str, default: Any, only_directories: bool = True) -> Any:
    return ask(
        questionary.path(f"{description}:", default=default, only_directories=only_directories)
    )


def prompt_password_field(description: str, default: Any) -> Any:
    """Prompt for a masked value without ever pre-filling or printing the existing one.

    With an existing value, an empty answer keeps it and typed text replaces it.
    ``None`` (cancelled) is returned unchanged.
    """
    has_default = isinstance(default, str) and bool(default)
    label = (
        f"{description} (press Enter to keep the current value):"
        if has_default
        else f"{description}:"
    )
    answer = ask(questionary.password(label, default=""))
    if has_default and answer == "":
        return default
    return answer


def prompt_single_field(  # noqa: C901, PLR0912, PLR0913
    field_name: str,
    field_info: FieldInfo,
    field_value: Any,
    field_overrides: dict[str, FieldPromptOptions],
    config_class: type[BaseModel],
    config_dict: dict[str, Any],
) -> Any | None:
    """Prompt for a single field value with validation.

    Returns:
        The validated field value (str, int, bool, Path, list, etc.) or None if:
        - User cancelled the prompt
        - Field is optional and user provided no value
        - An error occurred during processing
    """

    field_type = get_field_type(field_info)
    origin = get_origin(field_type)
    description = get_field_description(field_name, field_info, field_overrides)
    default_value = resolve_field_default(
        field_name, field_info, field_value, None, field_overrides=field_overrides
    )
    default_display = format_default_value(default_value)
    is_required = is_field_required(field_name, field_info, field_overrides)
    custom_validator = field_overrides.get(field_name, {}).get("validate")

    while True:
        try:
            raw_answer: Any = None

            if origin is Literal:
                wizard_choices = get_field_extra(field_info).get(SCHEMA_KEYS["WIZARD_CHOICES"])
                raw_answer = prompt_literal_field(
                    field_type, description, default_value, wizard_choices
                )
            elif is_enum_field(field_type):
                raw_answer = prompt_enum_field(field_type, description, default_value)
            elif field_type is bool:
                raw_answer = prompt_bool_field(description, default_value)
            elif field_type is Path:
                schema_extra = get_field_extra(field_info)
                only_dirs = schema_extra.get(SCHEMA_KEYS["PATH_TYPE"], "directory") != "file"
                raw_answer = prompt_path_field(description, default_display, only_dirs)
            elif is_sensitive_field(field_name, field_info):
                raw_answer = prompt_password_field(description, default_display)
            else:
                prompt_text = f"{description}:"
                if not is_required:
                    prompt_text += " (optional)"
                raw_answer = prompt_with_validation(
                    prompt_text, default_display, field_type, is_required
                )

            if raw_answer is None or raw_answer is BACK:
                return raw_answer

            answer = normalize_answer(raw_answer)

            if answer is None:
                if is_required:
                    click.echo("❌ This field is required")
                    continue
                return None

            if custom_validator:
                is_valid, error_message = custom_validator(answer)
                if not is_valid:
                    click.echo(f"❌ {error_message}" if error_message else "❌ Invalid value")
                    continue

            is_valid, error_message = validate_field_value(
                config_class, field_name, answer, config_dict
            )
            if not is_valid:
                click.echo(f"❌ {error_message}" if error_message else "❌ Invalid value")
            elif resolve_field_problem(config_class, field_name, answer, config_dict):
                return answer

        except (ValueError, TypeError) as e:
            if is_sensitive_field(field_name, field_info):
                click.echo(
                    f"❌ Error processing sensitive field '{field_name}': Invalid value provided"
                )
            else:
                click.echo(f"❌ Error processing field '{field_name}': {e}")
            return None


def _format_fix_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return repr(value) if isinstance(value, str) else str(value)


def resolve_field_problem(
    config_class: type[BaseModel],
    field_name: str,
    answer: Any,
    config_dict: dict[str, Any],
) -> bool:
    """Check *answer* against the earlier answers with the class's `WIZARD_FIELD_CHECK` hook.

    Returns True when the answer can be kept: there is no problem, or the user accepted the
    offered fix, which is then applied to *config_dict*. False means ask the field again.
    """
    check = getattr(config_class, WIZARD_FIELD_CHECK, None)
    if check is None:
        return True
    problem = check(field_name, {**config_dict, field_name: answer})
    if problem is None:
        return True
    message, fix = problem
    click.echo(f"❌ {message}")
    if fix:
        assignments = ", ".join(
            f"{name} = {_format_fix_value(value)}" for name, value in fix.items()
        )
        # Going back from the offer asks the field again, as declining it does.
        if ask(questionary.confirm(f"Set {assignments} instead?", default=True)) is True:
            config_dict.update(fix)
            click.echo(f"✓ Set {assignments}")
            return True
    click.echo(f"Choose another value for {field_name}.")
    return False


def validate_field_value(
    config_class: type[BaseModel],
    field_name: str,
    field_value: Any,
    partial_config: dict[str, Any],
) -> tuple[bool, str | None]:
    """Validate a single field value using Pydantic's field validators.

    Args:
        config_class: The Pydantic model class
        field_name: Name of the field to validate
        field_value: Value to validate
        partial_config: Dictionary of previously validated fields (using field names, not aliases)

    Returns:
        Tuple of (is_valid, error_message)
    """
    try:
        config_class.model_validate(
            with_file_sourced_placeholders(
                config_class, {**partial_config, field_name: field_value}
            )
        )
        return True, None
    except ValidationError as e:
        for error in e.errors():
            error_loc = error.get("loc", ())
            error_msg = error.get("msg", "Invalid value")
            if error_loc and error_loc[0] == field_name:
                return False, error_msg
        return True, None


def _prompt_one_field(  # noqa: PLR0911, PLR0913
    field_name: str,
    field_info: FieldInfo,
    field_value: Any,
    field_overrides: dict[str, FieldPromptOptions],
    config_class: type[BaseModel],
    config_dict: dict[str, Any],
) -> Any:
    """Ask for one field of *config_class*, whatever its kind.

    Returns:
        The value; `_MISSING` when the field gets none (an optional field left empty);
        `BACK` when the user went back; None when the configuration was cancelled.
    """
    if is_list_of_models(field_info):
        return handle_list_of_models(field_info, field_value, config_dict)

    if is_dict_of_models(field_info):
        return handle_dict_of_models(field_info, field_value)

    if is_plain_dict(field_info):
        return handle_plain_dict(field_info, field_value)

    if is_nested_model(field_info):
        nested_result = handle_nested_model(field_name, field_info, field_value)
        if nested_result is None or nested_result is BACK:
            return nested_result
        # An empty dict means the user skipped the optional nested model.
        return nested_result if nested_result else _MISSING

    answer = prompt_single_field(
        field_name, field_info, field_value, field_overrides, config_class, config_dict
    )
    if answer is not None:
        return answer
    if is_field_required(field_name, field_info, field_overrides):
        field_description = get_field_description(field_name, field_info, field_overrides)
        click.echo(
            f"\n⚠️  Required field '{field_description}' was not provided. Configuration cancelled."
        )
        return None
    return _MISSING


def prompt_model_fields(  # noqa: C901, PLR0912, PLR0913, PLR0915
    config_class: type[BaseModel],
    *,
    existing_config: dict[str, Any] | None = None,
    section_label: str | None = None,
    skip_fields: set[str] | None = None,
    field_overrides: dict[str, FieldPromptOptions] | None = None,
    allowed_fields: set[str] | None = None,
) -> dict[str, Any] | None:
    """Interactively collect configuration values based on a Pydantic model."""

    existing = existing_config or {}
    skip_fields = skip_fields or set()
    field_overrides = field_overrides or {}

    if section_label:
        click.echo(f"📋 {section_label}")
        click.echo(f"Configure fields for {config_class.__name__}\n")

    config_dict: dict[str, Any] = {}
    fields = list(config_class.model_fields.items())

    while True:
        #: Indices of the fields that were asked, so BACK knows where to return to.
        asked: list[int] = []
        index = 0
        while index < len(fields):
            field_name, field_info = fields[index]
            if should_skip_field(
                field_name,
                field_info,
                config_dict,
                existing,
                allowed_fields,
                skip_fields,
                field_overrides,
            ):
                carried = get_carried_over_value(
                    field_name, field_info, existing, allowed_fields, skip_fields
                )
                if carried is not _MISSING:
                    config_dict[field_name] = carried
                index += 1
                continue

            field_value = get_field_value(field_name, field_info, existing)
            env_var, env_value = get_env_value(field_info)
            if env_value is not None:
                click.echo(f"✓ Using {env_var} from environment for {field_name}")
                index += 1
                continue

            answer = _prompt_one_field(
                field_name, field_info, field_value, field_overrides, config_class, config_dict
            )
            if answer is None:
                return None
            if answer is BACK:
                if not asked:
                    click.echo("\n↩️  This is the first question of this section.")
                    continue
                index = asked.pop()
                # Answers from here on become defaults, so going forward again keeps them.
                later = [name for name, _ in fields[index:]]
                existing = {
                    **existing,
                    **{name: config_dict[name] for name in later if name in config_dict},
                }
                for name in later:
                    config_dict.pop(name, None)
                click.echo("\n↩️  Back to the previous question.")
                continue

            asked.append(index)
            if answer is not _MISSING:
                config_dict[field_name] = answer
            index += 1

        try:
            config_class.model_validate(with_file_sourced_placeholders(config_class, config_dict))
            return config_dict
        except ValidationError as e:
            click.echo("\n❌ Configuration validation failed:")
            for error in e.errors():
                error_loc = error.get("loc", ())
                error_msg = error.get("msg", "Invalid value")
                if error_loc:
                    click.echo(f"  • {error_loc[0]}: {error_msg}")
                else:
                    click.echo(f"  • {error_msg}")
            click.echo("\n🔄 Re-running configuration wizard...\n")
            existing = {**existing, **config_dict}
            config_dict = {}
