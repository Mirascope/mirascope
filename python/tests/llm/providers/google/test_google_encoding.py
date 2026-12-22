"""Tests for Google document encoding."""

import base64
import copy
import json
from typing import Annotated, Any, Literal

import httpx
import pytest
from google import genai
from google.genai import types as genai_types
from inline_snapshot import snapshot
from pydantic import BaseModel, Field, ValidationError, WithJsonSchema, create_model

from mirascope import llm
from mirascope.llm.content.document import (
    Base64DocumentSource,
    Document,
    TextDocumentSource,
)
from mirascope.llm.exceptions import FeatureNotSupportedError
from mirascope.llm.providers.google._utils import encode_request
from mirascope.llm.providers.google._utils.encode import (
    _raw_message_has_format_tool,  # pyright: ignore[reportPrivateUsage]
)
from mirascope.llm.tools import Toolkit


def test_constrained_tool_schema_is_google_compatible() -> None:
    """Keep supported constraints, without passing arbitrary JSON Schema to Google."""

    class Details(BaseModel):
        code: Annotated[str, Field(max_length=3, examples=["abc"])]
        values: list[Annotated[int, Field(multiple_of=2, ge=0)]]

    @llm.tool
    def constrained_tool(
        count: Annotated[int, Field(ge=1, le=5, multiple_of=2, examples=[2])],
        details: Details,
        option: Annotated[
            str | None, Field(json_schema_extra={"x-ui": "textarea"})
        ] = None,
    ) -> int:
        return count

    original = constrained_tool.parameters.model_dump(by_alias=True, exclude_none=True)
    assert original["properties"]["count"]["multipleOf"] == 2
    _, _, kwargs = encode_request(
        model_id="google/gemini-2.5-flash",
        messages=[llm.messages.user("Use the tool")],
        tools=Toolkit([constrained_tool]),
        format=None,
        params={},
    )
    config = genai_types.GenerateContentConfig.model_validate(kwargs.get("config", {}))
    assert config.tools is not None
    assert isinstance(config.tools[0], genai_types.Tool)
    declarations = config.tools[0].function_declarations
    assert declarations is not None
    schema = declarations[0].parameters
    assert schema is not None and schema.properties is not None
    count = schema.properties["count"]
    assert (count.minimum, count.maximum) == (1, 5)
    nested = schema.properties["details"]
    assert nested.properties is not None
    assert nested.properties["code"].max_length == 3
    items = nested.properties["values"].items
    assert items is not None and items.minimum == 0
    assert (
        constrained_tool.parameters.model_dump(by_alias=True, exclude_none=True)
        == original
    )
    output = constrained_tool.execute(
        llm.ToolCall(
            id="invalid",
            name=constrained_tool.name,
            args='{"count": 3, "details": {"code": "abc", "values": [2]}}',
        )
    )
    assert isinstance(output.error, llm.ToolExecutionError)
    assert isinstance(output.error.tool_exception, ValidationError)


@pytest.mark.parametrize(
    "extra",
    [
        {"examples": [2], "multipleOf": 2, "exclusiveMinimum": 0, "const": 2},
        {"items": {"type": "integer", "multipleOf": 2}},
        {"anyOf": [{"type": "integer", "examples": [2]}]},
        {"properties": {"examples": {"type": "integer", "examples": [2]}}},
    ],
)
def test_google_filters_only_schema_keywords(extra: dict[str, Any]) -> None:
    """Filter schema nodes, not property names or data such as defaults."""

    @llm.tool
    def constrained_tool(value: Annotated[int, Field(json_schema_extra=extra)]) -> int:
        return value

    _, _, kwargs = encode_request(
        model_id="google/gemini-2.5-flash",
        messages=[llm.messages.user("Use the tool")],
        tools=Toolkit([constrained_tool]),
        format=None,
        params={},
    )
    config = genai_types.GenerateContentConfig.model_validate(kwargs.get("config", {}))
    assert config.tools is not None
    assert isinstance(config.tools[0], genai_types.Tool)
    declarations = config.tools[0].function_declarations
    assert declarations is not None and declarations[0].parameters is not None
    properties = declarations[0].parameters.properties
    assert properties is not None
    if "properties" in extra:
        assert properties["value"].properties is not None
        assert "examples" in properties["value"].properties


def test_google_keeps_description_of_model_typed_tool_parameter() -> None:
    """A description next to a `$ref` survives resolving the reference."""

    class Address(BaseModel):
        """A postal address."""

        street: str
        city: str

    @llm.tool
    def ship_order(order_id: str, address: Address) -> str:
        """Ship an order.

        Args:
            order_id: The order to ship.
            address: The customer's delivery address.
        """
        return order_id

    _, _, kwargs = encode_request(
        model_id="google/gemini-2.5-flash",
        messages=[llm.messages.user("Use the tool")],
        tools=Toolkit([ship_order]),
        format=None,
        params={},
    )
    config = genai_types.GenerateContentConfig.model_validate(kwargs.get("config", {}))
    assert config.tools is not None
    assert isinstance(config.tools[0], genai_types.Tool)
    declarations = config.tools[0].function_declarations
    assert declarations is not None and declarations[0].parameters is not None
    properties = declarations[0].parameters.properties
    assert properties is not None
    assert properties["order_id"].description == "The order to ship."
    address = properties["address"]
    assert address.description == "The customer's delivery address."
    assert address.properties is not None
    assert set(address.properties) == {"street", "city"}


def test_google_keeps_description_of_nested_format_field() -> None:
    """Tool-mode structured output retains the field description beside a `$ref`."""

    class Address(BaseModel):
        """A postal address."""

        street: str

    class Delivery(BaseModel):
        address: Address = Field(description="The delivery destination.")

    _, _, kwargs = encode_request(
        model_id="google/gemini-2.5-flash",
        messages=[llm.messages.user("Provide a delivery")],
        tools=Toolkit(None),
        format=llm.format(Delivery, mode="tool"),
        params={},
    )
    config = genai_types.GenerateContentConfig.model_validate(kwargs.get("config", {}))
    assert config.tools is not None
    assert isinstance(config.tools[0], genai_types.Tool)
    declarations = config.tools[0].function_declarations
    assert declarations is not None and declarations[0].parameters is not None
    properties = declarations[0].parameters.properties
    assert properties is not None
    address = properties["address"]
    assert address.description == "The delivery destination."
    assert address.properties is not None
    assert "street" in address.properties


def test_google_strict_format_schema_survives_sending() -> None:
    """Sending a strict format leaves `format.schema` intact for later requests."""

    class Author(BaseModel):
        name: str

    class Book(BaseModel):
        title: str
        subtitle: str | None
        author: Author

    format = llm.format(Book, mode="strict")
    assert format is not None
    schema_before = copy.deepcopy(format.schema)
    _, _, kwargs = encode_request(
        model_id="google/gemini-2.5-flash",
        messages=[llm.messages.user("Recommend a book")],
        tools=Toolkit(None),
        format=format,
        params={},
    )
    sent: list[dict[str, Any]] = []

    class RequestCaptured(Exception):
        pass

    def capture_request(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["generationConfig"]["responseSchema"])
        raise RequestCaptured

    with (
        httpx.Client(transport=httpx.MockTransport(capture_request)) as http_client,
        genai.Client(
            vertexai=False,
            api_key="test-key",
            http_options=genai_types.HttpOptions(httpx_client=http_client),
        ) as client,
        pytest.raises(RequestCaptured),
    ):
        client.models.generate_content(**kwargs)

    # The SDK did rewrite the schema it sent, just not the caller's copy.
    assert sent[0]["properties"]["subtitle"]["nullable"] is True
    assert format.schema == schema_before


class TreeNode(BaseModel):
    """A node in a tree."""

    name: str
    children: list["TreeNode"] = []


def test_google_sends_self_referential_tool_parameter_as_json_schema() -> None:
    """A self-referential model can't be inlined, so its `$defs` are kept."""

    @llm.tool
    def count_nodes(root: TreeNode) -> int:
        """Count the nodes in a tree."""
        return 1

    _, _, kwargs = encode_request(
        model_id="google/gemini-2.5-flash",
        messages=[llm.messages.user("Use the tool")],
        tools=Toolkit([count_nodes]),
        format=None,
        params={},
    )
    config = genai_types.GenerateContentConfig.model_validate(kwargs.get("config", {}))
    assert config.tools is not None
    assert isinstance(config.tools[0], genai_types.Tool)
    declarations = config.tools[0].function_declarations
    assert declarations is not None
    declaration = declarations[0]
    assert declaration.name == "count_nodes"
    assert declaration.description == "Count the nodes in a tree."
    assert declaration.parameters is None
    assert declaration.parameters_json_schema == snapshot(
        {
            "$defs": {
                "TreeNode": {
                    "description": "A node in a tree.",
                    "properties": {
                        "name": {"title": "Name", "type": "string"},
                        "children": {
                            "default": [],
                            "items": {"$ref": "#/$defs/TreeNode"},
                            "title": "Children",
                            "type": "array",
                        },
                    },
                    "required": ["name"],
                    "title": "TreeNode",
                    "type": "object",
                }
            },
            "additionalProperties": False,
            "properties": {"root": {"$ref": "#/$defs/TreeNode"}},
            "required": ["root"],
            "type": "object",
        }
    )


def test_google_sends_dict_tool_parameter_as_json_schema() -> None:
    """Google's `Schema` rejects `additionalProperties`, so a `dict` goes as JSON Schema."""

    @llm.tool
    def save_scores(scores: dict[str, int]) -> str:
        """Save test scores by subject."""
        return ""

    _, _, kwargs = encode_request(
        model_id="google/gemini-2.5-flash",
        messages=[llm.messages.user("Use the tool")],
        tools=Toolkit([save_scores]),
        format=None,
        params={},
    )
    config = genai_types.GenerateContentConfig.model_validate(kwargs.get("config", {}))
    assert config.tools is not None
    assert isinstance(config.tools[0], genai_types.Tool)
    declarations = config.tools[0].function_declarations
    assert declarations is not None
    declaration = declarations[0]
    assert declaration.parameters is None
    assert declaration.parameters_json_schema == snapshot(
        {
            "additionalProperties": False,
            "properties": {
                "scores": {
                    "additionalProperties": {"type": "integer"},
                    "title": "Scores",
                    "type": "object",
                }
            },
            "required": ["scores"],
            "type": "object",
        }
    )


def test_google_sends_strict_format_with_dict_as_json_schema() -> None:
    """A strict format with a `dict` field uses `response_json_schema`."""

    class Report(BaseModel):
        title: str
        scores: dict[str, int]

    format = llm.format(Report, mode="strict")
    assert format is not None
    _, _, kwargs = encode_request(
        model_id="google/gemini-2.5-flash",
        messages=[llm.messages.user("Make a report")],
        tools=Toolkit(None),
        format=format,
        params={},
    )
    config = kwargs.get("config", {})
    assert "response_schema" not in config
    assert config.get("response_json_schema") == format.schema


class _Category(BaseModel):
    name: str
    subcategories: list["_Category"] = []


def test_google_sends_strict_self_referential_format_as_json_schema() -> None:
    """A strict format for a self-referential model is sent as JSON Schema."""
    format = llm.format(_Category, mode="strict")
    assert format is not None
    _, _, kwargs = encode_request(
        model_id="google/gemini-2.5-flash",
        messages=[llm.messages.user("Make a category tree")],
        tools=Toolkit(None),
        format=format,
        params={},
    )
    config = kwargs.get("config", {})
    assert "response_schema" not in config
    assert config.get("response_json_schema") == format.schema

    sent: list[dict[str, Any]] = []

    class RequestCaptured(Exception):
        pass

    def capture_request(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["generationConfig"])
        raise RequestCaptured

    with (
        httpx.Client(transport=httpx.MockTransport(capture_request)) as http_client,
        genai.Client(
            vertexai=False,
            api_key="test-key",
            http_options=genai_types.HttpOptions(httpx_client=http_client),
        ) as client,
        pytest.raises(RequestCaptured),
    ):
        client.models.generate_content(**kwargs)

    assert sent[0]["responseJsonSchema"] == format.schema


def test_google_strict_non_recursive_defs_use_response_schema() -> None:
    """A strict format with only non-recursive `$defs` keeps `response_schema`."""

    class Author(BaseModel):
        name: str

    class Book(BaseModel):
        title: str
        author: Author

    format = llm.format(Book, mode="strict")
    assert format is not None
    _, _, kwargs = encode_request(
        model_id="google/gemini-2.5-flash",
        messages=[llm.messages.user("Recommend a book")],
        tools=Toolkit(None),
        format=format,
        params={},
    )
    config = kwargs.get("config", {})
    assert "response_json_schema" not in config
    assert config.get("response_schema") == format.schema


class _Email(BaseModel):
    kind: Literal["email"]
    address: str


class _Sms(BaseModel):
    kind: Literal["sms"]
    phone: str


_Tagged = Annotated[_Email | _Sms, Field(discriminator="kind")]
_Described = Annotated[_Tagged, Field(description="Where to send it")]


@pytest.mark.parametrize("mode", ["strict", "tool"])
@pytest.mark.parametrize(
    ("tagged", "untagged"),
    [
        (_Tagged, _Email | _Sms),
        (_Tagged | None, _Email | _Sms | None),
        (list[_Tagged | None], list[_Email | _Sms | None]),
        (dict[str, _Tagged], dict[str, _Email | _Sms]),
        (
            _Described | None,
            Annotated[_Email | _Sms | None, Field(description="Where to send it")],
        ),
    ],
)
def test_google_sends_discriminated_union_like_plain_union(
    mode: Literal["strict", "tool"],
    tagged: Any,  # noqa: ANN401
    untagged: Any,  # noqa: ANN401
) -> None:
    """Google's `Schema` has no `oneOf`, so a discriminated union goes as `anyOf`."""
    sent: list[dict[str, Any]] = []

    class RequestCaptured(Exception):
        pass

    def capture_request(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        raise RequestCaptured

    with (
        httpx.Client(transport=httpx.MockTransport(capture_request)) as http_client,
        genai.Client(
            vertexai=False,
            api_key="test-key",
            http_options=genai_types.HttpOptions(httpx_client=http_client),
        ) as client,
    ):
        for annotation in (tagged, untagged):
            model = create_model("Notification", target=(annotation, ...))
            _, _, kwargs = encode_request(
                model_id="google/gemini-2.5-flash",
                messages=[llm.messages.user("Notify me")],
                tools=Toolkit(None),
                format=llm.format(model, mode=mode),
                params={},
            )
            with pytest.raises(RequestCaptured):
                client.models.generate_content(**kwargs)

    assert '"address"' in json.dumps(sent[0]) and '"phone"' in json.dumps(sent[0])
    assert sent[0] == sent[1]


def test_google_keeps_optional_object_that_has_one_of() -> None:
    """Only a union is merged into the optional field, not an object with `oneOf`."""
    contact = {
        "type": "object",
        "properties": {"id": {"type": "string"}, "name": {"type": "string"}},
        "oneOf": [{"required": ["id"]}, {"required": ["name"]}],
    }

    @llm.tool
    def notify(
        contact: Annotated[dict[str, str], WithJsonSchema(contact)] | None,
    ) -> str:
        """Notify a contact."""
        return ""

    _, _, kwargs = encode_request(
        model_id="google/gemini-2.5-flash",
        messages=[llm.messages.user("Use the tool")],
        tools=Toolkit([notify]),
        format=None,
        params={},
    )
    config = genai_types.GenerateContentConfig.model_validate(kwargs.get("config", {}))
    assert config.tools is not None
    assert isinstance(config.tools[0], genai_types.Tool)
    declarations = config.tools[0].function_declarations
    assert declarations is not None
    assert declarations[0].parameters is not None
    assert declarations[0].parameters.model_dump(
        mode="json", exclude_none=True, exclude={"required"}
    ) == snapshot(
        {
            "properties": {
                "contact": {
                    "any_of": [
                        {
                            "properties": {
                                "id": {"type": "STRING"},
                                "name": {"type": "STRING"},
                            },
                            "type": "OBJECT",
                        },
                        {"type": "NULL"},
                    ],
                    "title": "Contact",
                }
            },
            "type": "OBJECT",
        }
    )


def test_encode_base64_document() -> None:
    """Test encoding a base64 document source as inline_data for Google."""
    doc = Document(
        source=Base64DocumentSource(
            type="base64_document_source",
            data="JVBERi0xLjQ=",
            media_type="application/pdf",
        )
    )
    messages = [llm.messages.user(["Read this", doc])]
    _, _, kwargs = encode_request(
        model_id="google/gemini-2.5-flash",
        messages=messages,
        format=None,
        tools=Toolkit(None),
        params={},
    )
    assert kwargs == snapshot(
        {
            "model": "gemini-2.5-flash",
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"text": "Read this"},
                        {
                            "inline_data": {
                                "data": base64.b64decode("JVBERi0xLjQ="),
                                "mime_type": "application/pdf",
                            }
                        },
                    ],
                }
            ],
            "config": {},
        }
    )


def test_encode_text_document() -> None:
    """Test encoding a text document source as raw inline_data for Google."""
    doc = Document(
        source=TextDocumentSource(
            type="text_document_source",
            data="Hello, world!",
            media_type="text/plain",
        )
    )
    messages = [llm.messages.user(["Read this", doc])]
    _, _, kwargs = encode_request(
        model_id="google/gemini-2.5-flash",
        messages=messages,
        format=None,
        tools=Toolkit(None),
        params={},
    )
    assert kwargs == snapshot(
        {
            "model": "gemini-2.5-flash",
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"text": "Read this"},
                        {
                            "inline_data": {
                                "data": b"Hello, world!",
                                "mime_type": "text/plain",
                            }
                        },
                    ],
                }
            ],
            "config": {},
        }
    )


@pytest.mark.parametrize(
    ("text", "mime_type"),
    [
        ("Hello, 世界!\n", "text/plain"),
        ('{"answer": "你好"}', "application/json"),
    ],
)
def test_encode_text_document_preserves_wire_bytes(
    text: str, mime_type: Literal["text/plain", "application/json"]
) -> None:
    original_bytes = text.encode("utf-8")
    doc = llm.Document.from_bytes(original_bytes, mime_type=mime_type)
    _, _, kwargs = encode_request(
        model_id="google/gemini-2.5-flash",
        messages=[llm.messages.user(["Read this", doc])],
        format=None,
        tools=llm.Toolkit(None),
        params={},
    )
    received: list[bytes] = []

    class RequestCaptured(Exception):
        pass

    def capture_request(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        inline_data = body["contents"][0]["parts"][1]["inlineData"]
        assert inline_data["mimeType"] == mime_type
        received.append(base64.b64decode(inline_data["data"]))
        raise RequestCaptured

    with (
        httpx.Client(transport=httpx.MockTransport(capture_request)) as http_client,
        genai.Client(
            vertexai=False,
            api_key="test-key",
            http_options=genai_types.HttpOptions(httpx_client=http_client),
        ) as client,
        pytest.raises(RequestCaptured),
    ):
        client.models.generate_content(**kwargs)

    assert received == [original_bytes]


def test_encode_url_document_throws() -> None:
    """Test that URL document source throws FeatureNotSupportedError for Google."""
    doc = Document.from_url("https://example.com/doc.pdf")
    messages = [llm.messages.user(["Read this", doc])]

    with pytest.raises(FeatureNotSupportedError):
        encode_request(
            model_id="google/gemini-2.5-flash",
            messages=messages,
            format=None,
            tools=Toolkit(None),
            params={},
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
            model_id="google/gemini-2.5-flash",
            provider_id="google",
        ),
    ]
    _, _, kwargs = encode_request(
        model_id="google/gemini-2.5-flash",
        messages=messages,
        format=None,
        tools=Toolkit(None),
        params={},
    )
    assert kwargs["contents"] == snapshot(
        [
            {
                "role": "model",
                "parts": [
                    {
                        "function_call": {
                            "name": "no_args_tool",
                            "args": {},
                            "id": "call_1",
                        }
                    },
                    {
                        "function_call": {
                            "name": "whitespace_args_tool",
                            "args": {},
                            "id": "call_2",
                        }
                    },
                ],
            }
        ]
    )


def test_encode_tool_output_json_serialization() -> None:
    """Test that tool output results (dict, list, string, primitive) are encoded properly for Google."""
    messages = [
        llm.UserMessage(
            content=[
                llm.ToolOutput(
                    id="call_dict",
                    name="search",
                    result={"hits": [1, 2], "ok": True},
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
        model_id="google/gemini-2.5-flash",
        messages=messages,
        format=None,
        tools=Toolkit(None),
        params={},
    )
    contents = kwargs.get("contents")
    assert isinstance(contents, list)
    first_content = contents[0]
    assert isinstance(first_content, dict)
    parts = first_content.get("parts")
    assert parts == [
        {
            "function_response": {
                "id": "call_dict",
                "name": "search",
                "response": {"hits": [1, 2], "ok": True},
            }
        },
        {
            "function_response": {
                "id": "call_list",
                "name": "list_items",
                "response": {"output": ["alpha", "beta"]},
            }
        },
        {
            "function_response": {
                "id": "call_str",
                "name": "get_name",
                "response": {"output": "Alice"},
            }
        },
        {
            "function_response": {
                "id": "call_int",
                "name": "count",
                "response": {"output": 42},
            }
        },
    ]
