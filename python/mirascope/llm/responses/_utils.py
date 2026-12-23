"""Utilities for response classes."""

import json
from types import NoneType, UnionType
from typing import Union, cast, get_args, get_origin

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


class _PartialUnavailable:
    """Sentinel distinguishing "not parsed yet" from an explicit null value."""


PARTIAL_UNAVAILABLE = _PartialUnavailable()


def parse_partial_json(
    json_text: str, formattable: type[FormattableT]
) -> FormattableT | Partial[FormattableT] | None:
    result = parse_partial_json_or_unavailable(json_text, formattable)
    if isinstance(result, _PartialUnavailable):
        return None
    return result


def parse_partial_json_or_unavailable(
    json_text: str, formattable: type[FormattableT]
) -> FormattableT | Partial[FormattableT] | None | _PartialUnavailable:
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
    # Strip preamble text before JSON
    stripped = _strip_json_preamble(json_text)
    if stripped is None:
        return PARTIAL_UNAVAILABLE

    try:
        parsed = jiter.from_json(stripped.encode(), partial_mode="trailing-strings")
    except Exception:
        return PARTIAL_UNAVAILABLE

    if is_primitive_type(formattable):
        if not isinstance(parsed, dict) or "output" not in parsed:
            return PARTIAL_UNAVAILABLE
        if parsed["output"] is None:
            # Partial makes every field optional, so check nullability against
            # the original type: only a nullable format may yield explicit null.
            nullable = formattable is NoneType or (
                get_origin(formattable) in (Union, UnionType)
                and NoneType in get_args(formattable)
            )
            if not nullable:
                return PARTIAL_UNAVAILABLE

    target_model = formattable
    if is_primitive_type(target_model):
        target_model = cast(BaseModel, create_wrapper_model(target_model))

    try:
        instance = cast(BaseModel, Partial[target_model]).model_validate(parsed)
    except Exception:
        return PARTIAL_UNAVAILABLE

    if is_primitive_type(formattable):
        return cast(PrimitiveWrapperModel, instance).output

    return cast(Partial[FormattableT], instance)
