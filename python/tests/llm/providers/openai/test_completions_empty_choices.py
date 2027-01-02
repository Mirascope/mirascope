"""Tests for OpenAI Completions decode_response with empty choices."""

import pytest
from openai.types import chat as openai_types

from mirascope.llm.exceptions import APIError
from mirascope.llm.providers.openai.completions._utils.decode import decode_response


def test_decode_response_empty_choices_raises_api_error() -> None:
    """decode_response raises APIError instead of IndexError when choices is empty."""
    response = openai_types.ChatCompletion(
        id="chatcmpl-empty",
        object="chat.completion",
        created=1677652288,
        model="gpt-4o",
        choices=[],
    )

    with pytest.raises(APIError, match="No choices in response") as exc_info:
        decode_response(
            response, model_id="openai/gpt-4o", provider_id="openai:completions"
        )

    assert exc_info.value.provider == "openai:completions"
