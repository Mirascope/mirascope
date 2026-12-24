"""Exercise the public format/parse path with legitimate unhashable annotation metadata."""

import json
from types import GenericAlias
from typing import Annotated, Literal, cast

import pytest
from pydantic import Field

from mirascope import llm

Output = str | list[str] | dict[str, str]


@pytest.mark.parametrize("metadata", [{"origin": "local"}, ["label"], {}, ["a", "b"]])
@pytest.mark.parametrize("shape", ["str", "list", "dict"])
@pytest.mark.parametrize("mode", ["json", "strict"])
def test_annotated_metadata_format_roundtrip(
    metadata: list[str] | dict[str, str], shape: str, mode: Literal["json", "strict"]
) -> None:
    """Classification must not hash the annotation or generic containing it."""
    item = Annotated[str, metadata, Field(min_length=2)]
    if shape == "str":
        annotation, value, bad = item, "hello", "x"
    elif shape == "list":
        annotation, value, bad = GenericAlias(list, item), ["hello", "world"], ["x"]
    else:
        annotation, value, bad = (
            GenericAlias(dict, (str, item)),
            {"a": "hello"},
            {"a": "x"},
        )
    output_format = llm.format(cast(type[Output], annotation), mode=mode)
    assert output_format is not None
    properties = output_format.schema["properties"]
    assert isinstance(properties, dict)
    assert "output" in properties

    def response(data: Output) -> llm.StreamResponse[Output]:
        chunks = iter(
            [
                llm.TextStartChunk(),
                llm.TextChunk(delta=json.dumps({"output": data})),
                llm.TextEndChunk(),
            ]
        )
        return llm.StreamResponse(
            provider_id="openai",
            model_id="openai/gpt-5-mini",
            provider_model_name="gpt-5-mini",
            params={},
            input_messages=[llm.messages.user("Test")],
            chunk_iterator=chunks,
            format=output_format,
        )

    result = response(value)
    result.finish()
    assert result.parse() == value
    invalid = response(bad)
    invalid.finish()
    with pytest.raises(llm.ParseError):
        invalid.parse()
