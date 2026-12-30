"""Simple smoke tests for the call decorator."""

from typing import Any

import pytest

from mirascope import llm


class TestCallDecoratorSmokeTests:
    """Smoke tests for each call type.

    This just checks that we're returning the correct Call type as a general
    smoke test. We don't need to unit test tools, format, etc, because the e2e
    tests make extensive use of the `llm.call` decorator, so we get full
    coverage of the relevant code.
    """

    def test_sync_call_creation(self) -> None:
        """Test that a sync function creates a Call."""

        @llm.call("openai/gpt-4o-mini")
        def my_call(question: str) -> str:
            return f"Answer this: {question}"

        assert isinstance(my_call, llm.Call)

    @pytest.mark.asyncio
    async def test_async_call_creation(self) -> None:
        """Test that an async function creates an AsyncCall."""

        @llm.call("openai/gpt-4o-mini")
        async def my_async_call(question: str) -> str:
            return f"Answer this: {question}"

        assert isinstance(my_async_call, llm.AsyncCall)

    def test_context_call_creation(self) -> None:
        """Test that a sync function with ctx parameter creates a ContextCall."""

        @llm.call("openai/gpt-4o-mini")
        def my_context_call(ctx: llm.Context[str], question: str) -> str:
            return f"Context: {ctx.deps}. Question: {question}"

        assert isinstance(my_context_call, llm.ContextCall)

    @pytest.mark.asyncio
    async def test_async_context_call_creation(self) -> None:
        """Test that an async function with ctx parameter creates an AsyncContextCall."""

        @llm.call("openai/gpt-4o-mini")
        async def my_async_context_call(ctx: llm.Context[str], question: str) -> str:
            return f"Context: {ctx.deps}. Question: {question}"

        assert isinstance(my_async_context_call, llm.AsyncContextCall)


class TestCallDecoratorParamValidation:
    """Tests for parameter validation in llm.call()."""

    def test_valid_params_accepted(self) -> None:
        """Test that all valid Params keys are accepted with a ModelId."""

        @llm.call(
            "openai/gpt-4o-mini",
            temperature=0.5,
            max_tokens=100,
            top_p=0.9,
            top_k=10,
            seed=42,
            stop_sequences=["STOP"],
            thinking=llm.ThinkingConfig(level="low"),
        )
        def my_call(question: str) -> str:
            return question

        assert my_call.model.model_id == "openai/gpt-4o-mini"
        assert my_call.model.params.get("temperature") == 0.5
        assert my_call.model.params.get("seed") == 42

    def test_unknown_kwarg_raises_type_error(self) -> None:
        """Test that unknown kwargs raise TypeError naming the argument."""
        bad_kwargs: dict[str, Any] = {"nonsense_kwarg": 123}
        with pytest.raises(TypeError, match="nonsense_kwarg"):
            llm.call("openai/gpt-4o-mini", **bad_kwargs)

    def test_removed_provider_kwarg_with_slash_model_raises_type_error(self) -> None:
        """Test that removed provider= kwarg raises TypeError with migration hint."""
        bad_kwargs: dict[str, Any] = {"provider": "openai", "nonsense_kwarg": 123}
        with pytest.raises(TypeError, match="provider") as exc_info:
            llm.call("openai/gpt-4o-mini", **bad_kwargs)

        message = str(exc_info.value)
        assert "nonsense_kwarg" in message
        assert "openai/gpt-4o-mini" in message

    def test_removed_provider_kwarg_without_slash_raises_type_error_before_value_error(
        self,
    ) -> None:
        """Test that provider= is caught as TypeError before model_id format check."""
        bad_kwargs: dict[str, Any] = {"provider": "openai"}
        with pytest.raises(TypeError, match="provider") as exc_info:
            llm.call(model="gpt-4o-mini", **bad_kwargs)

        assert "openai/gpt-4o-mini" in str(exc_info.value)

    def test_params_with_model_instance_raises_type_error(self) -> None:
        """Test that passing params alongside a Model instance raises TypeError."""
        model = llm.Model("openai/gpt-4o-mini")
        extra_params: dict[str, Any] = {"temperature": 0.5}
        with pytest.raises(TypeError, match="temperature"):
            llm.call(model, **extra_params)

    def test_provider_kwarg_with_model_instance_raises_type_error_with_hint(
        self,
    ) -> None:
        """Test that passing provider= with a Model instance gives the provider hint."""
        model = llm.Model("openai/gpt-4o-mini")
        bad_kwargs: dict[str, Any] = {"provider": "openai"}
        with pytest.raises(TypeError, match="provider") as exc_info:
            llm.call(model, **bad_kwargs)

        assert "openai/gpt-4o-mini" in str(exc_info.value)
