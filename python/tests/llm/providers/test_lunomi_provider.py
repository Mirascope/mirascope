"""Tests for LunomiProvider."""

import logging
import os

import pytest

from mirascope import llm
from mirascope.llm.providers.lunomi.provider import LunomiProvider
from mirascope.llm.providers.openai.completions._utils import (
    CompletionsModelFeatureInfo,
    encode_request,
)
from mirascope.llm.tools import Toolkit


class _InspectableLunomiProvider(LunomiProvider):
    def model_name(self, model_id: str) -> str:
        return self._model_name(model_id)

    def model_feature_info(self, model_id: str) -> CompletionsModelFeatureInfo:
        return self._model_feature_info(model_id)


def test_lunomi_provider_initialization() -> None:
    """Test LunomiProvider initialization with api_key."""
    provider = _InspectableLunomiProvider(api_key="test-api-key")
    assert provider.id == "lunomi"
    assert provider.default_scope == []


def test_lunomi_provider_missing_api_key() -> None:
    """Test LunomiProvider raises error when API key is missing."""
    original_key = os.environ.pop("LUNOMI_API_KEY", None)
    try:
        with pytest.raises(ValueError) as exc_info:
            LunomiProvider()
        assert "Lunomi API key is required" in str(exc_info.value)
        assert "LUNOMI_API_KEY" in str(exc_info.value)
    finally:
        if original_key is not None:
            os.environ["LUNOMI_API_KEY"] = original_key


def test_lunomi_provider_uses_env_var() -> None:
    """Test LunomiProvider uses LUNOMI_API_KEY from environment."""
    original_key = os.environ.get("LUNOMI_API_KEY")
    os.environ["LUNOMI_API_KEY"] = "env-test-key"
    try:
        provider = _InspectableLunomiProvider()
        assert provider.id == "lunomi"
    finally:
        if original_key is not None:
            os.environ["LUNOMI_API_KEY"] = original_key
        else:
            os.environ.pop("LUNOMI_API_KEY", None)


def test_lunomi_provider_default_base_url() -> None:
    """Test LunomiProvider uses the Lunomi API by default."""
    provider = _InspectableLunomiProvider(api_key="test-key")
    assert str(provider.client.base_url) == "https://api.lunomi.io/v1/"
    assert str(provider.async_client.base_url) == "https://api.lunomi.io/v1/"


def test_lunomi_provider_custom_base_url() -> None:
    """Test LunomiProvider with custom base_url."""
    provider = _InspectableLunomiProvider(
        api_key="test-key", base_url="https://example.com/v1"
    )
    assert provider.id == "lunomi"
    assert str(provider.client.base_url) == "https://example.com/v1/"


def test_lunomi_provider_model_name() -> None:
    """Test LunomiProvider strips 'lunomi/' prefix from model_id."""
    provider = _InspectableLunomiProvider(api_key="test-key")
    assert (
        provider.model_name("lunomi/deepseek-v4.1-flash-uncensored")
        == "deepseek-v4.1-flash-uncensored"
    )
    assert (
        provider.model_name("deepseek-v4.1-flash-uncensored")
        == "deepseek-v4.1-flash-uncensored"
    )
    assert (
        provider.model_name("lunomi/qwen4-35b-a3b-uncensored")
        == "qwen4-35b-a3b-uncensored"
    )


def test_lunomi_provider_model_feature_info() -> None:
    """Test _model_feature_info enables strict JSON schema support."""
    provider = _InspectableLunomiProvider(api_key="test-key")
    info = provider.model_feature_info("lunomi/deepseek-v4.1-flash-uncensored")
    assert info == CompletionsModelFeatureInfo(strict_support=True)


def test_lunomi_accepts_temperature(caplog: pytest.LogCaptureFixture) -> None:
    """Test that Lunomi models accept temperature without warning."""
    provider = _InspectableLunomiProvider(api_key="test-key")
    model_id = "lunomi/deepseek-v4.1-flash-uncensored"

    feature_info = provider.model_feature_info(model_id)
    messages = [llm.messages.user("Say hello")]
    toolkit = Toolkit([])

    with caplog.at_level(logging.WARNING):
        encode_request(
            model_id=model_id,
            messages=messages,
            tools=toolkit,
            format=None,
            params={"temperature": 0.5},
            feature_info=feature_info,
            provider_id="lunomi",
        )

    assert "Skipping unsupported parameter: temperature" not in caplog.text
