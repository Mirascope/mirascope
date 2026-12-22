"""Utilities for response classes."""

import json
from typing import cast

import jiter
from pydantic import BaseModel

from ..formatting import (
    FormattableT,
    Partial,
    PrimitiveWrapperModel,
    create_wrapper_model,
    is_primitive_type,
)


def _strip_json_preamble(text: str) -> str | None:
    """Strip preamble text before JSON content.

    Handles cases where models output text before JSON like:
    "Sure thing! Here's the JSON:\n{..."

    Or cases where the model wraps the JSON in code blocks like:
    "```json\n{..."

    Args:
        text: The raw text that may contain a JSON object

    Returns:
        Text starting from the opening `{`, or None if no `{` found.
    """
    code_block_start_marker = "```json"
    code_block_start = text.find(code_block_start_marker)
    if code_block_start > -1:
        # Discard text prior to code block; it takes precedence over brackets that
        # may be found before it.
        text = text[code_block_start:]

    json_start = text.find("{")
    if json_start == -1:
        return None

    return text[json_start:]


def extract_serialized_json(text: str) -> str:
    """Extract the serialized JSON string from text that may contain extra content.

    Handles cases where models output text before JSON like:
    "Sure thing! Here's the JSON:\n{...}"

    Or cases where the model wraps the JSON in code blocks like:
    "```json\n{...}\n```"

    Args:
        text: The raw text that may contain a JSON object

    Raises:
        json.JSONDecodeError: If no valid JSON object could be extracted.

    Returns:
        The extracted serialized JSON string
    """
    stripped = _strip_json_preamble(text)
    if stripped is None:
        raise json.JSONDecodeError("No JSON object found: missing '{'", text, 0)

    # Find the matching closing brace
    brace_count = 0
    in_string = False
    escaped = False

    for i, char in enumerate(stripped):
        if escaped:
            escaped = False
            continue

        if char == "\\":
            escaped = True
            continue

        if char == '"' and not escaped:
            in_string = not in_string
            continue

        if not in_string:
            if char == "{":
                brace_count += 1
            elif char == "}":
                brace_count -= 1
                if brace_count == 0:
                    return stripped[: i + 1]

    raise json.JSONDecodeError("No JSON object found: missing '}'", text, len(text))


class _NoPartialValue:
    """Type of `NO_PARTIAL_VALUE`."""

    def __repr__(self) -> str:
        return "NO_PARTIAL_VALUE"


NO_PARTIAL_VALUE = _NoPartialValue()
"""Returned by `parse_partial_json_or_missing` while no value can be decoded yet.

Distinct from `None`, which is a real result when a nullable primitive decoded to an
explicit JSON null.
"""


def parse_partial_json_or_missing(
    json_text: str, formattable: type[FormattableT]
) -> FormattableT | Partial[FormattableT] | None | _NoPartialValue:
    """Parse incomplete JSON in a single pass, telling "no value yet" from a null.

    For a primitive format, an explicit `{"output": null}` that the format accepts
    gives `None`; a missing `output`, unparsable JSON, or a null the format rejects
    (e.g. `int`) gives `NO_PARTIAL_VALUE`.

    Args:
        json_text: The incomplete JSON string to parse
        formattable: The target format type (BaseModel or PrimitiveType)

    Returns:
        The parsed partial object, `None` for a decoded null, or `NO_PARTIAL_VALUE`.
    """
    # Strip preamble text before JSON
    stripped = _strip_json_preamble(json_text)
    if stripped is None:
        return NO_PARTIAL_VALUE

    try:
        parsed = jiter.from_json(stripped.encode(), partial_mode="trailing-strings")
    except Exception:
        return NO_PARTIAL_VALUE

    target_model = formattable
    if is_primitive_type(target_model):
        target_model = cast(BaseModel, create_wrapper_model(target_model))

    try:
        instance = cast(BaseModel, Partial[target_model]).model_validate(parsed)
    except Exception:
        return NO_PARTIAL_VALUE

    if not is_primitive_type(formattable):
        return cast(Partial[FormattableT], instance)

    output = cast(PrimitiveWrapperModel, instance).output
    if output is None and not _is_explicit_null_output(
        parsed, cast(type[BaseModel], target_model)
    ):
        return NO_PARTIAL_VALUE
    return output


def _is_explicit_null_output(parsed: object, wrapper_model: type[BaseModel]) -> bool:
    """Whether `parsed` has an explicit `output: null` that the wrapper accepts."""
    if not isinstance(parsed, dict):
        return False
    fields = cast(dict[str, object], parsed)
    if "output" not in fields or fields["output"] is not None:
        return False
    try:
        wrapper_model.model_validate({"output": None})
    except Exception:
        # Null is not valid for this format (e.g. `int`), so it is not a result.
        return False
    return True


def parse_partial_json(
    json_text: str, formattable: type[FormattableT]
) -> FormattableT | Partial[FormattableT] | None:
    """Parse incomplete JSON into a Partial model for structured streaming.

    Uses jiter's partial mode to handle incomplete JSON gracefully.
    Returns None if JSON cannot be parsed yet.

    Handles cases where models output text before JSON like:
    "Sure thing! Here's the JSON:\n{..."

    Args:
        json_text: The incomplete JSON string to parse
        formattable: The target format type (BaseModel or PrimitiveType)

    Returns:
        Parsed partial object, or None if unparsable

    Example:
        >>> from pydantic import BaseModel
        >>> class Book(BaseModel):
        ...     title: str
        ...     author: str
        >>> parse_partial_json('{"title": "The Name"', Book)
        PartialBook(title='The Name', author=None)
    """
    result = parse_partial_json_or_missing(json_text, formattable)
    return None if isinstance(result, _NoPartialValue) else result
