"""Tests for XAIProvider."""

import logging
import os

import pytest

from mirascope import llm
from mirascope.llm.providers.openai.responses._utils.encode import encode_request
from mirascope.llm.providers.xai import XAIModelId, XAIProvider
from mirascope.llm.providers.xai.model_id import XAI_KNOWN_MODELS


def test_xai_provider_initialization_with_api_key() -> None:
    """`api_key` kwarg should populate both clients without touching the env."""
    provider = XAIProvider(api_key="test-api-key")
    assert provider.id == "xai"
    assert provider.default_scope == "xai/"
    assert provider.client.api_key == "test-api-key"
    assert provider.async_client.api_key == "test-api-key"


def test_xai_provider_missing_api_key() -> None:
    """No api_key, no XAI_API_KEY -> a clear ValueError naming the env var."""
    original_key = os.environ.pop("XAI_API_KEY", None)
    try:
        with pytest.raises(ValueError) as exc_info:
            XAIProvider()
        assert "xAI API key is required" in str(exc_info.value)
        assert "XAI_API_KEY" in str(exc_info.value)
    finally:
        if original_key is not None:
            os.environ["XAI_API_KEY"] = original_key


def test_xai_provider_uses_env_var() -> None:
    """`XAI_API_KEY` should be picked up when no explicit api_key is passed."""
    original_key = os.environ.get("XAI_API_KEY")
    os.environ["XAI_API_KEY"] = "env-test-key"
    try:
        provider = XAIProvider()
        assert provider.client.api_key == "env-test-key"
        assert provider.async_client.api_key == "env-test-key"
    finally:
        if original_key is not None:
            os.environ["XAI_API_KEY"] = original_key
        else:
            os.environ.pop("XAI_API_KEY", None)


def test_xai_provider_default_base_url() -> None:
    """Without an explicit base_url the xAI default should be used."""
    provider = XAIProvider(api_key="test-key")
    assert str(provider.client.base_url) == "https://api.x.ai/v1/"
    assert str(provider.async_client.base_url) == "https://api.x.ai/v1/"


def test_xai_provider_custom_base_url() -> None:
    """An explicit base_url should override the default for both clients."""
    provider = XAIProvider(api_key="test-key", base_url="https://custom.x.ai/v2")
    assert str(provider.client.base_url) == "https://custom.x.ai/v2/"
    assert str(provider.async_client.base_url) == "https://custom.x.ai/v2/"


def test_xai_known_models_surface() -> None:
    """`XAIModelId` should accept known Grok models and the well-known set
    should be non-empty and properly `xai/`-scoped, so editors can autocomplete."""
    sample: XAIModelId = "xai/grok-4-latest"
    assert sample in XAI_KNOWN_MODELS
    assert len(XAI_KNOWN_MODELS) > 0
    assert all(m.startswith("xai/") for m in XAI_KNOWN_MODELS)


@pytest.mark.parametrize("model_id", ["xai/grok-2-latest", "xai/grok-4-latest"])
def test_xai_encode_request_preserves_temperature_and_top_p(
    model_id: str, caplog: pytest.LogCaptureFixture
) -> None:
    """xAI Grok models should forward `temperature` and `top_p` without dropping them."""
    with caplog.at_level(logging.WARNING):
        _, _, kwargs = encode_request(
            model_id=model_id,
            messages=[llm.messages.user("Hello!")],
            tools=llm.Toolkit(tools=[]),
            format=None,
            params={"temperature": 0.7, "top_p": 0.9},
        )

    assert kwargs.get("temperature") == 0.7
    assert kwargs.get("top_p") == 0.9
    assert not caplog.records


def test_openai_reasoning_model_still_drops_temperature_and_top_p() -> None:
    """OpenAI reasoning models should continue to drop `temperature` and `top_p`."""
    _, _, kwargs = encode_request(
        model_id="openai/o3",
        messages=[llm.messages.user("Hello!")],
        tools=llm.Toolkit(tools=[]),
        format=None,
        params={"temperature": 0.7, "top_p": 0.9},
    )

    assert "temperature" not in kwargs
    assert "top_p" not in kwargs
