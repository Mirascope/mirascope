"""Tests for ops missing optional dependency handling."""

import os
import subprocess
import sys
from types import ModuleType
from typing import Any
from unittest.mock import patch

import pytest

from mirascope import _stubs, ops
from mirascope.ops._internal.instrumentation.providers.openai import (
    OpenAIInstrumentation,
)

# ruff: noqa: ANN401
# pyright: reportPrivateUsage=false


class TestOpsMissingDependencies:
    """Test that ops missing dependencies are handled gracefully with stubs."""

    def test_ops_imports_are_available(self) -> None:
        """Test that ops imports work (will be real in test environment)."""
        # Should be importable without error
        assert ops.trace is not None
        assert ops.span is not None
        assert ops.configure is not None
        assert ops.session is not None

    def test_stub_module_if_missing_with_missing_package(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test stub_module_if_missing when package is not installed."""
        import builtins

        from mirascope._stubs import stub_module_if_missing

        # Add fake extra to EXTRA_IMPORTS
        monkeypatch.setitem(
            _stubs.EXTRA_IMPORTS, "fake_ops_package", ["fake_ops_package"]
        )

        # Mock __import__ to raise ImportError for test package
        original_import = builtins.__import__

        def mock_import(name: str, *args: Any, **kwargs: Any) -> ModuleType:
            if name == "fake_ops_package":
                raise ImportError(f"No module named '{name}'")
            return original_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", mock_import)

        # Should return False and install stub
        result = stub_module_if_missing("test.fake.ops.module", "fake_ops_package")
        assert result is False
        assert "test.fake.ops.module" in sys.modules

        # Clean up
        del sys.modules["test.fake.ops.module"]

    def test_stub_creates_helpful_error_messages(self) -> None:
        """Test that stub error messages mention ops."""
        from mirascope._stubs import _StubModule

        stub = _StubModule("test.ops.module", "ops")
        stub_class = stub.SomeOpsClass

        with pytest.raises(
            ImportError,
            match="The 'ops' packages are required to use SomeOpsClass",
        ):
            stub_class()

    def test_ops_classes_can_be_used_in_type_hints(self) -> None:
        """Test that ops classes can be used in type hints without failing."""

        # Should be able to use in type hints without errors
        def function_with_hint(x: ops.Trace) -> ops.Trace:  # type: ignore
            return x

        # Should be able to pass around the class itself
        classes = [ops.Trace, ops.Span]
        assert len(classes) == 2


def test_ops_without_provider_sdks() -> None:
    """Exercise a fresh import without relying on the parent process's module cache."""
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
for name in ("openai", "anthropic", "google.genai", "mlx_lm"):
    sys.modules[name] = None
from mirascope import llm, ops

@ops.trace
def echo(value: str) -> str:
    return value

assert echo("ok") == "ok"
assert llm.Model("openai/gpt-4o").model_id == "openai/gpt-4o"
for integration in ("openai_v2", "anthropic", "google_genai"):
    assert "opentelemetry.instrumentation." + integration not in sys.modules
for provider, instrument in (
    ("openai", ops.instrument_openai),
    ("anthropic", ops.instrument_anthropic),
    ("google", ops.instrument_google_genai),
):
    try:
        instrument()
    except ImportError as exc:
        assert f"mirascope[{provider}]" in str(exc), str(exc)
    else:
        raise AssertionError(provider)
""",
        ],
        check=True,
    )


def test_missing_ops_package(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(_stubs.EXTRA_IMPORTS, "ops", ["missing_ops_dependency"])
    assert not _stubs.stub_module_if_missing("test.missing_ops", "ops")
    del sys.modules["test.missing_ops"]


def test_missing_provider_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(_stubs.EXTRA_IMPORTS, "openai", ["missing_provider.sdk"])
    with pytest.raises(ImportError, match=r"mirascope\[openai\]"):
        ops.instrument_openai()


def test_instrumentor_import_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    key = "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"
    monkeypatch.setenv(key, "original")
    error = ModuleNotFoundError("unrelated_dependency")
    with (
        patch.object(OpenAIInstrumentation, "_create_instrumentor", side_effect=error),
        pytest.raises(ModuleNotFoundError) as exc,
    ):
        ops.instrument_openai(capture_content="enabled")
    assert os.environ[key] == "original"
    assert not ops.is_openai_instrumented()
    assert exc.value is error
