"""Google message encoding and request preparation."""

from __future__ import annotations

import base64
import json
from collections.abc import Sequence
from functools import lru_cache
from typing import TYPE_CHECKING, Any, TypedDict, cast
from typing_extensions import Required

from google.genai import types as genai_types

from ....content import ContentPart, Document
from ....exceptions import FeatureNotSupportedError
from ....formatting import (
    Format,
    FormatSpec,
    FormattableT,
    resolve_format,
)
from ....messages import AssistantMessage, Message, UserMessage
from ....tools import (
    FORMAT_TOOL_NAME,
    AnyToolSchema,
    BaseToolkit,
    ProviderTool,
    WebSearchTool,
)
from ...base import _utils as _base_utils
from ..model_id import GoogleModelId, model_name
from ..model_info import MODELS_WITHOUT_STRUCTURED_OUTPUT_AND_TOOLS_SUPPORT

if TYPE_CHECKING:
    from ....models import Params, ThinkingConfig, ThinkingLevel

UNKNOWN_TOOL_ID = "google_unknown_tool_id"

# Thinking level to a float multiplier % of max tokens (for 2.5 models using budget)
THINKING_LEVEL_TO_BUDGET_MULTIPLIER: dict[ThinkingLevel, float] = {
    "none": 0,
    "minimal": 0.1,
    "low": 0.2,
    "medium": 0.4,
    "high": 0.6,
    "max": 0.8,
}

# Gemini 3 Pro supports only LOW or HIGH
# https://ai.google.dev/gemini-api/docs/gemini-3#thinking_level
THINKING_LEVEL_FOR_GEMINI_3_PRO: dict[ThinkingLevel, genai_types.ThinkingLevel] = {
    "default": genai_types.ThinkingLevel.THINKING_LEVEL_UNSPECIFIED,
    "none": genai_types.ThinkingLevel.LOW,
    "minimal": genai_types.ThinkingLevel.LOW,
    "low": genai_types.ThinkingLevel.LOW,
    "medium": genai_types.ThinkingLevel.HIGH,
    "high": genai_types.ThinkingLevel.HIGH,
    "max": genai_types.ThinkingLevel.HIGH,
}

# Gemini 3 Flash supports MINIMAL, LOW, MEDIUM, HIGH
# https://ai.google.dev/gemini-api/docs/gemini-3#thinking_level
THINKING_LEVEL_FOR_GEMINI_3_FLASH: dict[ThinkingLevel, genai_types.ThinkingLevel] = {
    "default": genai_types.ThinkingLevel.THINKING_LEVEL_UNSPECIFIED,
    "none": genai_types.ThinkingLevel.MINIMAL,
    "minimal": genai_types.ThinkingLevel.MINIMAL,
    "low": genai_types.ThinkingLevel.LOW,
    "medium": genai_types.ThinkingLevel.MEDIUM,
    "high": genai_types.ThinkingLevel.HIGH,
    "max": genai_types.ThinkingLevel.HIGH,
}


def google_thinking_config(
    thinking_config: ThinkingConfig,
    max_tokens: int | None,
    model_id: GoogleModelId,
) -> genai_types.ThinkingConfigDict:
    """Compute Google thinking configuration based on model version.

    Args:
        thinking_config: The ThinkingConfig from params
        max_tokens: Max output tokens (used to compute budget for 2.5 models)
        model_id: The Google model ID to determine version

    Returns:
        ThinkingConfigDict with either thinking_level or thinking_budget set.

    Notes:
        - Gemini 2.5 models use thinking_budget (token count)
        - Gemini 3.0 Pro supports thinking_level "low" or "high"
        - Gemini 3.0 Flash supports thinking_level "minimal", "low", "medium", "high"

    See: https://ai.google.dev/gemini-api/docs/gemini-3#thinking_level
    """
    level: ThinkingLevel = thinking_config.get("level", "default")
    include_thoughts = thinking_config.get("include_thoughts")

    result = genai_types.ThinkingConfigDict()

    if "gemini-3-flash" in model_id:
        result["thinking_level"] = THINKING_LEVEL_FOR_GEMINI_3_FLASH.get(
            level, genai_types.ThinkingLevel.THINKING_LEVEL_UNSPECIFIED
        )
    elif "gemini-3-pro" in model_id:
        result["thinking_level"] = THINKING_LEVEL_FOR_GEMINI_3_PRO.get(
            level, genai_types.ThinkingLevel.THINKING_LEVEL_UNSPECIFIED
        )
    else:  # Fall back to 2.5-style budgets
        # 2.5 models use thinking_budget
        if level == "default":
            budget = -1  # Dynamic budget
        elif level == "none":
            budget = 0  # Disable thinking
        else:
            # Compute budget as percentage of max_tokens
            if max_tokens is None:
                max_tokens = 16000
            multiplier = THINKING_LEVEL_TO_BUDGET_MULTIPLIER.get(level, 0.4)
            budget = int(multiplier * max_tokens)

        result["thinking_budget"] = budget
    if include_thoughts is not None:
        result["include_thoughts"] = include_thoughts

    return result


class GoogleKwargs(TypedDict, total=False):
    """Kwargs for Google's generate_content method."""

    model: Required[str]
    contents: Required[genai_types.ContentListUnionDict]
    config: genai_types.GenerateContentConfigDict


class _RecursiveRefError(Exception):
    """Raised when a `$ref` points back at a definition that is being resolved."""


def _resolve_refs(
    schema: dict[str, Any],
    defs: dict[str, Any] | None = None,
    resolving: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Recursively resolve $ref references in a JSON Schema object.

    Raises:
        _RecursiveRefError: If a definition refers to itself, directly or indirectly.
    """
    if isinstance(schema, dict):
        if "$ref" in schema:
            ref_path = schema["$ref"]
            if ref_path.startswith("#/$defs/"):
                ref_name = ref_path.split("/")[-1]
                if ref_name in resolving:
                    raise _RecursiveRefError(ref_name)
                if defs and ref_name in defs:
                    # Keep keywords next to `$ref` (e.g. a field's description);
                    # they take precedence over those of the referenced schema.
                    siblings = {k: v for k, v in schema.items() if k != "$ref"}
                    return {
                        **_resolve_refs(defs[ref_name], defs, resolving | {ref_name}),
                        **_resolve_refs(siblings, defs, resolving),
                    }
            return schema  # pragma: no cover
        else:
            return {k: _resolve_refs(v, defs, resolving) for k, v in schema.items()}
    elif isinstance(schema, list):
        return [_resolve_refs(item, defs, resolving) for item in schema]
    else:
        return schema


def _encode_document(doc: Document) -> genai_types.PartDict:
    """Convert a Document content part to Google's Part format.

    Google requires inline data (base64), not URL references.

    Raises:
        FeatureNotSupportedError: If the document uses a URL source.
    """
    source = doc.source
    if source.type == "base64_document_source":
        return genai_types.PartDict(
            inline_data=genai_types.BlobDict(
                data=base64.b64decode(source.data),
                mime_type=source.media_type,
            )
        )
    elif source.type == "text_document_source":
        return genai_types.PartDict(
            inline_data=genai_types.BlobDict(
                data=source.data.encode("utf-8"),
                mime_type=source.media_type,
            )
        )
    else:  # url_document_source
        raise FeatureNotSupportedError(
            "url_document_source",
            "google",
            message="Google does not support URL-referenced documents. Use `Document.from_file(...)` or `Document.from_bytes(...)` instead.",
        )


def _encode_content(
    content: Sequence[ContentPart], encode_thoughts: bool
) -> list[genai_types.PartDict]:
    """Returns a list of google `PartDicts` converted from a sequence of Mirascope `ContentPart`s"""
    result: list[genai_types.PartDict] = []

    for part in content:
        if part.type == "text":
            result.append(genai_types.PartDict(text=part.text))
        elif part.type == "image":
            if part.source.type == "base64_image_source":
                result.append(
                    genai_types.PartDict(
                        inline_data=genai_types.BlobDict(
                            data=base64.b64decode(part.source.data),
                            mime_type=part.source.mime_type,
                        )
                    )
                )
            elif part.source.type == "url_image_source":
                raise FeatureNotSupportedError(
                    "url_image_source",
                    "google",
                    message="Google does not support URL-referenced images. Try `llm.Image.download(...) or `llm.Image.download_async(...)`",
                )
        elif part.type == "audio":
            if part.source.type == "base64_audio_source":
                result.append(
                    genai_types.PartDict(
                        inline_data=genai_types.BlobDict(
                            data=base64.b64decode(part.source.data),
                            mime_type=part.source.mime_type,
                        )
                    )
                )
        elif part.type == "document":
            result.append(_encode_document(part))
        elif part.type == "tool_call":
            result.append(
                genai_types.PartDict(
                    function_call=genai_types.FunctionCallDict(
                        name=part.name,
                        args=(
                            json.loads(part.args)
                            if part.args and part.args.strip()
                            else {}
                        ),
                        id=part.id if part.id != UNKNOWN_TOOL_ID else None,
                    )
                )
            )
        elif part.type == "tool_output":
            result.append(
                genai_types.PartDict(
                    function_response=genai_types.FunctionResponseDict(
                        id=part.id if part.id != UNKNOWN_TOOL_ID else None,
                        name=part.name,
                        response=_base_utils.encode_tool_output_response(part.result),
                    )
                )
            )
        elif part.type == "thought":
            if encode_thoughts:
                result.append(
                    genai_types.PartDict(text="**Thinking:** " + part.thought)
                )
        else:
            raise NotImplementedError(f"Unsupported content type: {part.type}")
    return result


def _raw_message_has_format_tool(raw_message: object) -> bool:
    """Check if a raw Google message contains a format tool call."""
    if not isinstance(raw_message, dict):
        return False
    parts = cast(dict[str, object], raw_message).get("parts")
    return isinstance(parts, list) and any(
        isinstance(fc := part.get("function_call"), dict)
        and isinstance(name := cast(dict[str, object], fc).get("name"), str)
        and name.startswith(FORMAT_TOOL_NAME)
        for part in cast(list[dict[str, object]], parts)
    )


def _encode_message(
    message: UserMessage | AssistantMessage,
    model_id: GoogleModelId,
    encode_thoughts: bool,
) -> genai_types.ContentDict:
    """Returns a Google `ContentDict` converted from a Mirascope `Message`"""
    if (
        message.role == "assistant"
        and message.provider_id == "google"
        and message.model_id == model_id
        and message.raw_message
        and not encode_thoughts
        and not _raw_message_has_format_tool(message.raw_message)
    ):
        return cast(genai_types.ContentDict, message.raw_message)
    return genai_types.ContentDict(
        role="model" if message.role == "assistant" else message.role,
        parts=_encode_content(message.content, encode_thoughts),
    )


def _encode_messages(
    messages: Sequence[UserMessage | AssistantMessage],
    model_id: GoogleModelId,
    encode_thoughts: bool,
) -> genai_types.ContentListUnionDict:
    """Returns a `ContentListUnionDict` converted from a sequence of user or assistant `Messages`s"""
    return [_encode_message(message, model_id, encode_thoughts) for message in messages]


def _has_schema_additional_properties(schema: object) -> bool:
    """Whether a JSON Schema has an `additionalProperties` schema, e.g. from a `dict` field."""
    if isinstance(schema, dict):
        schema = cast(dict[str, object], schema)
        if isinstance(schema.get("additionalProperties"), dict):
            return True
        return any(_has_schema_additional_properties(v) for v in schema.values())
    if isinstance(schema, list):
        return any(
            _has_schema_additional_properties(v) for v in cast(list[object], schema)
        )
    return False


def _replace_one_of(schema: object) -> object:
    """Copy a JSON Schema with each `oneOf` sent as `anyOf`.

    Pydantic uses `oneOf` with a `discriminator` for discriminated unions. Google's
    `Schema` has neither field, and its JSON Schema fields treat `oneOf` as `anyOf`.
    """
    if isinstance(schema, list):
        return [_replace_one_of(value) for value in cast(list[object], schema)]
    if not isinstance(schema, dict):
        return schema
    schema = cast(dict[str, object], schema)
    result = {key: _replace_one_of(value) for key, value in schema.items()}
    if _is_one_of(schema):
        result["anyOf"] = result.pop("oneOf")
        result.pop("discriminator", None)

    # An optional discriminated union is an `anyOf` of the union and null. Merge the
    # two levels, since google-genai drops a union that is nested next to null.
    members = schema.get("oneOf" if _is_one_of(schema) else "anyOf")
    if isinstance(members, list):
        merged: list[object] = []
        for member, value in zip(
            cast(list[object], members),
            cast(list[dict[str, object]], result["anyOf"]),
            strict=True,
        ):
            if _is_one_of(member):
                merged.extend(cast(list[object], value["anyOf"]))
                if "description" in value:
                    result.setdefault("description", value["description"])
            else:
                merged.append(value)
        result["anyOf"] = merged
    return result


def _is_one_of(schema: object) -> bool:
    """Whether a JSON Schema node is only a `oneOf` union, not e.g. an object with one."""
    node = cast(dict[str, object], schema) if isinstance(schema, dict) else {}
    return isinstance(node.get("oneOf"), list) and not (
        node.keys() & {"anyOf", "type", "properties", "items"}
    )


def _is_recursive_schema(schema: dict[str, Any]) -> bool:
    """Whether a JSON Schema has a `$defs` entry that refers to itself."""
    defs = schema.get("$defs")
    if not isinstance(defs, dict):
        return False
    body = {k: v for k, v in schema.items() if k != "$defs"}
    try:
        _resolve_refs(body, cast(dict[str, Any], defs))
    except _RecursiveRefError:
        return True
    return False


def _filter_schema(schema: dict[str, Any]) -> genai_types.SchemaDict:
    """Copy a JSON Schema node, keeping only fields the Google SDK accepts."""
    allowed = {
        field.alias or name for name, field in genai_types.Schema.model_fields.items()
    }
    result = {key: value for key, value in schema.items() if key in allowed}
    for key in ("properties", "defs"):
        if key in result:
            result[key] = {
                name: _filter_schema(value) for name, value in result[key].items()
            }
    if isinstance(result.get("items"), dict):
        result["items"] = _filter_schema(result["items"])
    if "anyOf" in result:
        result["anyOf"] = [_filter_schema(value) for value in result["anyOf"]]
    return cast(genai_types.SchemaDict, result)


@lru_cache(maxsize=128)
def _convert_tool_to_function_declaration(
    tool: AnyToolSchema | ProviderTool,
) -> genai_types.FunctionDeclarationDict:
    """Convert a single Mirascope tool to Google FunctionDeclaration format with caching."""
    if isinstance(tool, ProviderTool):
        raise FeatureNotSupportedError(
            f"Provider tool {tool.name}", provider_id="google"
        )
    schema_dict = cast(
        dict[str, Any],
        _replace_one_of(tool.parameters.model_dump(by_alias=True, exclude_none=True)),
    )
    schema_dict["type"] = "object"

    defs = schema_dict.get("$defs")
    properties = schema_dict.get("properties", {})
    # Google's `Schema` has no `additionalProperties` in the Gemini API, and a
    # self-referential model can't be inlined. Both work as plain JSON Schema,
    # which Google accepts as `parameters_json_schema`.
    use_json_schema = _has_schema_additional_properties(schema_dict)
    if defs and not use_json_schema:
        try:
            properties = _resolve_refs(properties, defs)
        except _RecursiveRefError:
            use_json_schema = True
    if use_json_schema:
        return genai_types.FunctionDeclarationDict(
            name=tool.name,
            description=tool.description,
            parameters_json_schema=schema_dict,
        )
    properties = {name: _filter_schema(value) for name, value in properties.items()}

    return genai_types.FunctionDeclarationDict(
        name=tool.name,
        description=tool.description,
        parameters=genai_types.SchemaDict(
            type=genai_types.Type.OBJECT,
            properties=properties,
            required=schema_dict.get("required", []),
        ),
    )


def encode_request(
    *,
    model_id: GoogleModelId,
    messages: Sequence[Message],
    tools: BaseToolkit[AnyToolSchema],
    format: FormatSpec[FormattableT] | None,
    params: Params,
) -> tuple[Sequence[Message], Format[FormattableT] | None, GoogleKwargs]:
    """Prepares a request for the genai `Client.models.generate_content` method."""
    if not model_id.startswith("google/"):  # pragma: no cover
        raise ValueError(f"Model ID must start with 'google/' prefix, got: {model_id}")

    google_config: genai_types.GenerateContentConfigDict = (
        genai_types.GenerateContentConfigDict()
    )
    encode_thoughts_as_text = False
    google_model_name = model_name(model_id)

    with _base_utils.ensure_all_params_accessed(
        params=params, provider_id="google"
    ) as param_accessor:
        if param_accessor.temperature is not None:
            google_config["temperature"] = param_accessor.temperature
        if param_accessor.max_tokens is not None:
            google_config["max_output_tokens"] = param_accessor.max_tokens
        if param_accessor.top_p is not None:
            google_config["top_p"] = param_accessor.top_p
        if param_accessor.top_k is not None:
            google_config["top_k"] = param_accessor.top_k
        if param_accessor.seed is not None:
            google_config["seed"] = param_accessor.seed
        if param_accessor.stop_sequences is not None:
            google_config["stop_sequences"] = param_accessor.stop_sequences
        if param_accessor.thinking is not None:
            thinking_config = param_accessor.thinking

            # Compute thinking config based on model version
            google_config["thinking_config"] = google_thinking_config(
                thinking_config, param_accessor.max_tokens, model_id
            )

            # Handle encode_thoughts_as_text from ThinkingConfig
            if thinking_config.get("encode_thoughts_as_text"):
                encode_thoughts_as_text = True

    if _base_utils.has_strict_tools(tools.tools):
        raise FeatureNotSupportedError(
            feature="strict tools",
            provider_id="google",
            model_id=model_id,
            message="Google does not support strict mode for tools. "
            "Set strict=False on your tools or omit the strict parameter.",
        )

    google_tools: list[genai_types.ToolDict] = []

    allows_strict_mode_with_tools = (
        google_model_name not in MODELS_WITHOUT_STRUCTURED_OUTPUT_AND_TOOLS_SUPPORT
    )
    # Older google models do not allow strict mode when using tools; if so, we use tool
    # mode when tools are present by default for compatibility. Otherwise, prefer strict mode.
    default_mode = (
        "tool" if tools.tools and not allows_strict_mode_with_tools else "strict"
    )
    format = resolve_format(format, default_mode=default_mode)
    if format is not None:
        if (
            format.mode in ("strict", "json")
            and tools.tools
            and not allows_strict_mode_with_tools
        ):
            raise FeatureNotSupportedError(
                feature=f"formatting_mode:{format.mode} with tools",
                provider_id="google",
                model_id=model_id,
            )

        if format.mode == "strict":
            google_config["response_mime_type"] = "application/json"
            # google-genai rewrites a dict schema in place (e.g. `anyOf` with null
            # becomes `nullable`), so send a copy and keep `format.schema` intact
            # for later requests that reuse this format.
            schema = cast(dict[str, Any], _replace_one_of(format.schema))
            if _has_schema_additional_properties(schema) or _is_recursive_schema(
                schema
            ):
                google_config["response_json_schema"] = schema
            else:
                google_config["response_schema"] = schema
        elif format.mode == "tool":
            format_tool_schema = format.create_tool_schema()
            format_tool = _convert_tool_to_function_declaration(format_tool_schema)
            google_tools.append(
                genai_types.ToolDict(function_declarations=[format_tool])
            )
            function_calling_config = genai_types.FunctionCallingConfigDict(
                mode=genai_types.FunctionCallingConfigMode.ANY
            )
            if not tools.tools:
                function_calling_config["allowed_function_names"] = [FORMAT_TOOL_NAME]

            google_config["tool_config"] = genai_types.ToolConfigDict(
                function_calling_config=function_calling_config
            )
        elif format.mode == "json":
            google_config["response_mime_type"] = "application/json"

        if format.formatting_instructions:
            messages = _base_utils.add_system_instructions(
                messages, format.formatting_instructions
            )

    if tools.tools:
        # Separate web search tools from function tools
        function_tools = [t for t in tools.tools if not isinstance(t, WebSearchTool)]
        has_web_search = any(isinstance(t, WebSearchTool) for t in tools.tools)

        if function_tools:
            function_declarations = [
                _convert_tool_to_function_declaration(tool) for tool in function_tools
            ]
            google_tools.append(
                genai_types.ToolDict(function_declarations=function_declarations)
            )

        if has_web_search:
            google_tools.append(
                genai_types.ToolDict(google_search=genai_types.GoogleSearchDict())
            )

    if google_tools:
        google_config["tools"] = cast(genai_types.ToolListUnionDict, google_tools)

    system_message_content, remaining_messages = _base_utils.extract_system_message(
        messages
    )

    if system_message_content:
        google_config["system_instruction"] = system_message_content

    kwargs = GoogleKwargs(
        model=model_name(model_id),
        contents=_encode_messages(
            remaining_messages, model_id, encode_thoughts_as_text
        ),
        config=google_config,
    )

    return messages, format, kwargs
