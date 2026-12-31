"""Tests for OpenAICompletionsProvider"""

import copy
from typing import Any, Generic, TypeVar, cast

import pytest
from inline_snapshot import snapshot
from pydantic import BaseModel

from mirascope import llm
from mirascope.llm.content.document import (
    Base64DocumentSource,
    Document,
    TextDocumentSource,
)
from mirascope.llm.exceptions import FeatureNotSupportedError
from mirascope.llm.providers.openai.completions._utils import (
    CompletionsModelFeatureInfo,
    encode_request,
    feature_info_for_openai_model,
)
from mirascope.llm.providers.openai.completions._utils.encode import (
    _raw_message_has_format_tool,  # pyright: ignore[reportPrivateUsage]
)
from mirascope.llm.tools import Toolkit


def test_prepare_message_multiple_user_text_parts() -> None:
    """Test preparing an OpenAI request with multiple text parts in a user message.

    Included for code coverage.
    """

    messages = [
        llm.messages.user(["Hello there", "fellow humans"]),
    ]
    assert encode_request(
        model_id="openai/gpt-4o",
        messages=messages,
        format=None,
        tools=Toolkit(None),
        params={},
        feature_info=feature_info_for_openai_model("gpt-4o"),
        provider_id="openai:completions",
    ) == snapshot(
        (
            [
                llm.UserMessage(
                    content=[
                        llm.Text(text="Hello there"),
                        llm.Text(text="fellow humans"),
                    ]
                )
            ],
            None,
            {
                "model": "gpt-4o",
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"text": "Hello there", "type": "text"},
                            {"text": "fellow humans", "type": "text"},
                        ],
                    }
                ],
            },
        )
    )


def test_prepare_message_multiple_assistant_text_parts() -> None:
    """Test preparing an OpenAI request with multiple text parts in an assistant message.

    Included for code coverage.
    """

    messages = [
        llm.messages.user("Hello there"),
        llm.messages.assistant(
            ["General ", "Kenobi"],
            model_id="openai/gpt-4o",
            provider_id="openai",
        ),
    ]
    assert encode_request(
        model_id="openai/gpt-4o",
        messages=messages,
        format=None,
        tools=Toolkit(None),
        params={},
        feature_info=feature_info_for_openai_model("gpt-4o"),
        provider_id="openai:completions",
    ) == snapshot(
        (
            [
                llm.UserMessage(content=[llm.Text(text="Hello there")]),
                llm.AssistantMessage(
                    content=[llm.Text(text="General "), llm.Text(text="Kenobi")],
                    provider_id="openai",
                    model_id="openai/gpt-4o",
                    provider_model_name=None,
                    raw_message=None,
                ),
            ],
            None,
            {
                "model": "gpt-4o",
                "messages": [
                    {"role": "user", "content": "Hello there"},
                    {
                        "role": "assistant",
                        "content": [
                            {"text": "General ", "type": "text"},
                            {"text": "Kenobi", "type": "text"},
                        ],
                    },
                ],
            },
        )
    )


def test_strict_unsupported_legacy_model() -> None:
    """Test the error thrown on a legacy model that doesn't support strict mode formatting.

    Included for code coverage.
    """

    messages = [llm.messages.user("I have a bad feeling about this...")]

    class Book(BaseModel):
        pass

    format = llm.format(Book, mode="strict")

    with pytest.raises(llm.FeatureNotSupportedError):
        encode_request(
            model_id="openai/gpt-4",
            messages=messages,
            format=format,
            tools=Toolkit(None),
            params={},
            feature_info=feature_info_for_openai_model("gpt-4"),
            provider_id="openai:completions",
        )


def test_unknown_model_defaults_to_tool_mode() -> None:
    """Test that unknown models (empty feature_info) default to tool mode."""
    messages = [llm.messages.user("Extract book info")]

    class Book(BaseModel):
        title: str

    # With empty feature_info and no explicit mode, should default to tool mode
    _, format_result, kwargs = encode_request(
        model_id="unknown/model",
        messages=messages,
        format=Book,  # Will use default mode
        tools=Toolkit(None),
        params={},
        feature_info=CompletionsModelFeatureInfo(),  # All None
        provider_id="openrouter",
    )

    # Should have tools (tool mode), not response_format (strict mode)
    assert format_result is not None
    assert format_result.mode == "tool"
    assert "tools" in kwargs
    assert "response_format" not in kwargs


def test_unknown_model_allows_explicit_strict() -> None:
    """Test that unknown models allow explicit strict mode without error."""
    messages = [llm.messages.user("Extract book info")]

    class Book(BaseModel):
        title: str

    # Explicit strict mode with unknown model should work
    _, format_result, kwargs = encode_request(
        model_id="unknown/model",
        messages=messages,
        format=llm.format(Book, mode="strict"),
        tools=Toolkit(None),
        params={},
        feature_info=CompletionsModelFeatureInfo(),  # All None
        provider_id="openrouter",
    )

    # Should have response_format (strict mode worked)
    assert format_result is not None
    assert format_result.mode == "strict"
    assert "response_format" in kwargs
    response_format = kwargs["response_format"]
    assert not isinstance(response_format, type(NotImplemented))  # Not Omit
    assert response_format["type"] == "json_schema"  # pyright: ignore[reportIndexIssue]


def test_known_unsupported_model_rejects_strict() -> None:
    """Test that models with strict_support=False reject strict mode with correct provider_id."""
    messages = [llm.messages.user("Extract book info")]

    class Book(BaseModel):
        title: str

    # Explicit strict mode with known unsupported model should raise error
    with pytest.raises(llm.FeatureNotSupportedError) as exc_info:
        encode_request(
            model_id="openai/gpt-4",
            messages=messages,
            format=llm.format(Book, mode="strict"),
            tools=Toolkit(None),
            params={},
            feature_info=CompletionsModelFeatureInfo(strict_support=False),
            provider_id="custom-provider",
        )

    # Verify the provider_id in the error comes from the argument
    assert exc_info.value.provider_id == "custom-provider"
    assert exc_info.value.feature == "formatting_mode:strict"


def test_encode_base64_document() -> None:
    """Test encoding a base64 document source as file for OpenAI Completions."""
    doc = Document(
        source=Base64DocumentSource(
            type="base64_document_source",
            data="JVBERi0xLjQ=",
            media_type="application/pdf",
        )
    )
    messages = [llm.messages.user(["Read this", doc])]
    _, _, kwargs = encode_request(
        model_id="openai/gpt-4o",
        messages=messages,
        format=None,
        tools=Toolkit(None),
        params={},
        feature_info=feature_info_for_openai_model("gpt-4o"),
        provider_id="openai:completions",
    )
    assert kwargs == snapshot(
        {
            "model": "gpt-4o",
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"text": "Read this", "type": "text"},
                        {
                            "type": "file",
                            "file": {
                                "file_data": "data:application/pdf;base64,JVBERi0xLjQ=",
                                "filename": "document.pdf",
                            },
                        },
                    ],
                }
            ],
        }
    )


def test_encode_text_document() -> None:
    """Test that a text document is sent as text, since Completions only takes PDF files."""
    doc = Document(
        source=TextDocumentSource(
            type="text_document_source",
            data="Hello, world!",
            media_type="text/plain",
        )
    )
    messages = [llm.messages.user(["Read this", doc])]
    _, _, kwargs = encode_request(
        model_id="openai/gpt-4o",
        messages=messages,
        format=None,
        tools=Toolkit(None),
        params={},
        feature_info=feature_info_for_openai_model("gpt-4o"),
        provider_id="openai:completions",
    )
    assert kwargs == snapshot(
        {
            "model": "gpt-4o",
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"text": "Read this", "type": "text"},
                        {"type": "text", "text": "Hello, world!"},
                    ],
                }
            ],
        }
    )


def test_encode_url_document_throws() -> None:
    """Test that URL document source throws FeatureNotSupportedError for Completions."""
    doc = Document.from_url("https://example.com/doc.pdf")
    messages = [llm.messages.user(["Read this", doc])]

    with pytest.raises(FeatureNotSupportedError):
        encode_request(
            model_id="openai/gpt-4o",
            messages=messages,
            format=None,
            tools=Toolkit(None),
            params={},
            feature_info=feature_info_for_openai_model("gpt-4o"),
            provider_id="openai:completions",
        )


def test_raw_message_has_format_tool_non_dict() -> None:
    """Test that _raw_message_has_format_tool returns False for non-dict input."""
    assert _raw_message_has_format_tool(None) is False
    assert _raw_message_has_format_tool("not a dict") is False


def test_encode_assistant_message_with_empty_tool_call_args() -> None:
    """Test encoding an assistant message with empty/whitespace tool call args."""
    messages = [
        llm.messages.assistant(
            [
                llm.ToolCall(id="call_1", name="no_args_tool", args=""),
                llm.ToolCall(id="call_2", name="whitespace_args_tool", args="   "),
            ],
            model_id="openai/gpt-4o",
            provider_id="openai:completions",
        ),
    ]
    _, _, kwargs = encode_request(
        model_id="openai/gpt-4o",
        messages=messages,
        format=None,
        tools=Toolkit(None),
        params={},
        feature_info=feature_info_for_openai_model("gpt-4o"),
        provider_id="openai:completions",
    )
    assert kwargs.get("messages") == snapshot(
        [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "no_args_tool",
                            "arguments": "{}",
                        },
                    },
                    {
                        "id": "call_2",
                        "type": "function",
                        "function": {
                            "name": "whitespace_args_tool",
                            "arguments": "{}",
                        },
                    },
                ],
            }
        ]
    )


def test_encode_tool_output_json_serialization() -> None:
    """Test that tool output results (dict, list, string) are serialized properly for completions."""
    messages = [
        llm.UserMessage(
            content=[
                llm.ToolOutput(
                    id="call_dict",
                    name="search",
                    result={"hits": [1, 2], "ok": True, "q": "東京"},
                ),
                llm.ToolOutput(
                    id="call_list",
                    name="list_items",
                    result=["alpha", "beta"],
                ),
                llm.ToolOutput(
                    id="call_str",
                    name="get_name",
                    result="Alice",
                ),
                llm.ToolOutput(
                    id="call_int",
                    name="count",
                    result=42,
                ),
            ]
        )
    ]
    _, _, kwargs = encode_request(
        model_id="openai/gpt-4o",
        messages=messages,
        format=None,
        tools=Toolkit(None),
        params={},
        feature_info=feature_info_for_openai_model("gpt-4o"),
        provider_id="openai:completions",
    )
    encoded_messages = kwargs.get("messages")
    assert encoded_messages == [
        {
            "role": "tool",
            "content": '{"hits": [1, 2], "ok": true, "q": "\\u6771\\u4eac"}',
            "tool_call_id": "call_dict",
        },
        {
            "role": "tool",
            "content": '["alpha", "beta"]',
            "tool_call_id": "call_list",
        },
        {
            "role": "tool",
            "content": "Alice",
            "tool_call_id": "call_str",
        },
        {
            "role": "tool",
            "content": "42",
            "tool_call_id": "call_int",
        },
    ]


def test_strict_format_requires_every_property() -> None:
    """OpenAI strict mode rejects schemas whose `required` omits a property."""

    class Book(BaseModel):
        title: str
        rating: int = 5
        note: str | None = None

    format = llm.format(Book, mode="strict")
    assert format is not None
    schema_before = copy.deepcopy(format.schema)

    _, _, kwargs = encode_request(
        model_id="openai/gpt-4o",
        messages=[llm.messages.user("Recommend a book")],
        format=format,
        tools=Toolkit(None),
        params={},
        feature_info=feature_info_for_openai_model("gpt-4o"),
        provider_id="openai:completions",
    )

    json_schema = cast(dict[str, Any], kwargs.get("response_format"))["json_schema"]
    assert json_schema["strict"] is True
    assert json_schema["schema"]["required"] == ["title", "rating", "note"]
    # The sent schema still has additionalProperties: false; only the caller's `format.schema` is left untouched.
    assert json_schema["schema"]["additionalProperties"] is False
    assert "additionalProperties" not in format.schema
    assert format.schema == schema_before


T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    items: list[T]


@pytest.mark.parametrize(
    ("formattable", "expected"),
    [(int | None, "int_None"), (Page[int], "Page_int")],
)
def test_strict_format_name_matches_openai_pattern(
    formattable: Any,  # noqa: ANN401
    expected: str,
) -> None:
    """OpenAI rejects schema names outside `^[a-zA-Z0-9_-]+$`."""
    _, _, kwargs = encode_request(
        model_id="openai/gpt-4o",
        messages=[llm.messages.user("Hi")],
        format=llm.format(formattable, mode="strict"),
        tools=Toolkit(None),
        params={},
        feature_info=feature_info_for_openai_model("gpt-4o"),
        provider_id="openai:completions",
    )

    json_schema = cast(dict[str, Any], kwargs.get("response_format"))["json_schema"]
    assert json_schema["name"] == expected


def test_encode_named_participants() -> None:
    """Keep participant names on user and assistant chat messages."""
    messages = [
        llm.messages.user("What is the weather?", name="alice"),
        llm.messages.assistant(
            [
                "I'll check.",
                llm.ToolCall(id="call_1", name="weather", args="{}"),
            ],
            model_id="openai/gpt-4o",
            provider_id="openai",
            name="weather_agent",
        ),
        llm.messages.user(
            [
                llm.ToolOutput(id="call_1", name="weather", result="sunny"),
                "For Paris.",
                "Today.",
            ],
            name="bob",
        ),
        llm.messages.user("Another question"),
        llm.messages.user("Anonymous user", name=""),
    ]
    _, _, kwargs = encode_request(
        model_id="openai/gpt-4o",
        messages=messages,
        format=None,
        tools=Toolkit(None),
        params={},
        feature_info=feature_info_for_openai_model("gpt-4o"),
        provider_id="openai:completions",
    )
    assert kwargs.get("messages") == [
        {"role": "user", "content": "What is the weather?", "name": "alice"},
        {
            "role": "assistant",
            "content": "I'll check.",
            "name": "weather_agent",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "weather", "arguments": "{}"},
                },
            ],
        },
        {"role": "tool", "content": "sunny", "tool_call_id": "call_1"},
        {
            "role": "user",
            "content": [
                {"text": "For Paris.", "type": "text"},
                {"text": "Today.", "type": "text"},
            ],
            "name": "bob",
        },
        {"role": "user", "content": "Another question"},
        {"role": "user", "content": "Anonymous user"},
    ]


def test_encode_named_assistant_with_raw_message() -> None:
    """Merge the explicit participant name without changing the saved raw message."""
    raw_message: llm.Jsonable = {
        "role": "assistant",
        "content": None,
        "refusal": "I cannot answer that.",
    }
    messages = [
        llm.messages.assistant(
            "I cannot answer that.",
            model_id="openai/gpt-4o",
            provider_id="openai:completions",
            provider_model_name="gpt-4o:completions",
            raw_message=raw_message,
            name="assistant_1",
        ),
        llm.messages.assistant(
            "I cannot answer that.",
            model_id="openai/gpt-4o",
            provider_id="openai:completions",
            provider_model_name="gpt-4o:completions",
            raw_message=raw_message,
        ),
    ]
    _, _, kwargs = encode_request(
        model_id="openai/gpt-4o",
        messages=messages,
        format=None,
        tools=Toolkit(None),
        params={},
        feature_info=feature_info_for_openai_model("gpt-4o"),
        provider_id="openai:completions",
    )
    assert kwargs.get("messages") == [
        {
            "role": "assistant",
            "content": None,
            "refusal": "I cannot answer that.",
            "name": "assistant_1",
        },
        {
            "role": "assistant",
            "content": None,
            "refusal": "I cannot answer that.",
        },
    ]
    assert raw_message == {
        "role": "assistant",
        "content": None,
        "refusal": "I cannot answer that.",
    }
