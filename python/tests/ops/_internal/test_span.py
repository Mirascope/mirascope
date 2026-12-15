"""Tests for Span explicit tracing functionality."""

from __future__ import annotations

import logging
from collections.abc import Generator

import pytest
from inline_snapshot import snapshot
from opentelemetry import trace as otel_trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_OFF, ALWAYS_ON, ParentBased
from opentelemetry.trace import (
    NoOpTracerProvider,
    format_span_id,
    format_trace_id,
)

import mirascope

from ..utils import extract_span_data


@pytest.fixture
def noop_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fixture that provides a no-op tracer provider for testing."""
    monkeypatch.setattr(otel_trace, "_TRACER_PROVIDER", NoOpTracerProvider())


@pytest.fixture
def unsampled_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[InMemorySpanExporter, None, None]:
    """Use the real SDK with valid contexts that the sampler does not record."""
    provider = TracerProvider(sampler=ParentBased(ALWAYS_OFF))
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(otel_trace, "_TRACER_PROVIDER", provider)
    try:
        yield exporter
    finally:
        provider.shutdown()


def test_noop_span_basic(noop_provider: None) -> None:
    """Test that no-op span handles all operations safely without errors."""
    with mirascope.ops.span("noop") as span:
        assert span.is_noop is True
        assert span.span_id is None

        span.set(a=1, b="x")
        span.event("check", ok=True)
        span.debug("dbg")
        span.info("inf")
        span.warning("warn")
        span.error("err")
        span.critical("crit")


def test_noop_span_with_exception(noop_provider: None) -> None:
    """Test that no-op span handles exceptions gracefully without recording."""
    with (
        pytest.raises(ValueError, match="test error"),
        mirascope.ops.span("error-phase") as span,
    ):
        span.set(test=True)
        raise ValueError("test error")


def test_unsampled_spans_preserve_context_and_downstream_sampling(
    unsampled_provider: InMemorySpanExporter,
) -> None:
    """Unsampled spans still propagate their IDs and parent sampling decision."""
    previous = otel_trace.get_current_span()
    downstream = TracerProvider(sampler=ParentBased(ALWAYS_ON))
    downstream_exporter = InMemorySpanExporter()
    downstream.add_span_processor(SimpleSpanProcessor(downstream_exporter))
    try:
        with mirascope.ops.span("parent") as parent:
            parent_context = parent.span_context
            assert parent_context is not None and parent_context.is_valid
            assert not parent_context.trace_flags.sampled
            assert not parent.is_noop
            assert parent.trace_id == format_trace_id(parent_context.trace_id)
            assert parent.span_id == format_span_id(parent_context.span_id)
            assert otel_trace.get_current_span().get_span_context() == parent_context

            with mirascope.ops.span("child") as child:
                child_context = child.span_context
                assert child_context is not None and child_context.is_valid
                assert child_context.trace_id == parent_context.trace_id
                assert child_context.span_id != parent_context.span_id
                assert not child_context.trace_flags.sampled
                headers: dict[str, str] = {}
                mirascope.ops.inject_context(headers)
                assert headers["traceparent"] == (
                    f"00-{child.trace_id}-{child.span_id}-{child_context.trace_flags:02x}"
                )
                with downstream.get_tracer("downstream").start_as_current_span(
                    "request", context=mirascope.ops.extract_context(headers)
                ) as request:
                    request_context = request.get_span_context()
                    assert request_context.trace_id == child_context.trace_id
                    assert not request_context.trace_flags.sampled

            assert otel_trace.get_current_span().get_span_context() == parent_context
            parent.finish()
            assert otel_trace.get_current_span() is previous

        assert otel_trace.get_current_span() is previous
        assert not unsampled_provider.get_finished_spans()
        assert not downstream_exporter.get_finished_spans()
    finally:
        downstream.shutdown()


def test_unsampled_traced_function_propagates_context(
    unsampled_provider: InMemorySpanExporter,
) -> None:
    """The trace decorator retains valid IDs even when the span is not recorded."""

    @mirascope.ops.trace
    def outgoing_request() -> dict[str, str]:
        headers: dict[str, str] = {}
        mirascope.ops.inject_context(headers)
        return headers

    previous = otel_trace.get_current_span()
    traced = outgoing_request.wrapped()
    assert traced.trace_id is not None
    assert traced.span_id is not None
    prefix, flags = traced.result["traceparent"].rsplit("-", 1)
    assert prefix == f"00-{traced.trace_id}-{traced.span_id}"
    # Other flag bits, such as the W3C random trace ID flag, may be set.
    assert len(flags) == 2 and int(flags, 16) & 1 == 0
    assert otel_trace.get_current_span() is previous
    assert not unsampled_provider.get_finished_spans()


def test_unsampled_span_propagates_its_own_id_under_remote_parent(
    unsampled_provider: InMemorySpanExporter,
) -> None:
    """A local child replaces the remote span ID while preserving the trace ID."""
    headers = {"traceparent": "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-00"}
    previous = otel_trace.get_current_span()
    with mirascope.ops.propagated_context(extract_from=headers):
        remote = otel_trace.get_current_span().get_span_context()
        with mirascope.ops.span("local-child") as child:
            context = child.span_context
            assert context is not None and context.is_valid
            assert context.trace_id == remote.trace_id
            assert context.span_id != remote.span_id
            assert not context.trace_flags.sampled
            outgoing: dict[str, str] = {}
            mirascope.ops.inject_context(outgoing)
            assert outgoing["traceparent"] == (
                f"00-{child.trace_id}-{child.span_id}-00"
            )
        assert otel_trace.get_current_span().get_span_context() == remote
    assert otel_trace.get_current_span() is previous
    assert not unsampled_provider.get_finished_spans()


def test_span_records_attributes_and_events(
    span_exporter: InMemorySpanExporter,
) -> None:
    """Test that configured span records attributes and events correctly."""
    with mirascope.ops.span("op") as span:
        assert span.is_noop is False
        assert span.span_id is not None

        span.set(a=1, b="x")
        span.event("evt", ok=True)
        span.error("boom", code=500)

    spans = span_exporter.get_finished_spans()
    assert len(spans) == 1

    span = spans[0]
    assert extract_span_data(span) == snapshot(
        {
            "name": "op",
            "attributes": {"mirascope.type": "trace", "a": 1, "b": "x"},
            "status": {"status_code": "ERROR", "description": None},
            "events": [
                {"name": "evt", "attributes": {"ok": True}},
                {
                    "name": "error",
                    "attributes": {"message": "boom", "level": "error", "code": 500},
                },
            ],
        }
    )


def test_span_full_lifecycle(span_exporter: InMemorySpanExporter) -> None:
    """Test complete span lifecycle with all logging methods and attributes."""
    with mirascope.ops.span("lifecycle") as span:
        span.set(phase="start", version="1.0", env="test")
        span.debug("Starting process", step=1)
        span.info("Process initialized", ready=True)
        span.warning("Low memory", available_mb=256)
        span.event("custom", data='{"key":"value"}')
        span.error("Connection failed", host="localhost")
        span.critical("System failure", code="CRITICAL_001")

    spans = span_exporter.get_finished_spans()
    assert len(spans) == 1

    span = spans[0]
    assert extract_span_data(span) == snapshot(
        {
            "name": "lifecycle",
            "attributes": {
                "mirascope.type": "trace",
                "phase": "start",
                "version": "1.0",
                "env": "test",
            },
            "status": {"status_code": "ERROR", "description": None},
            "events": [
                {
                    "name": "debug",
                    "attributes": {
                        "message": "Starting process",
                        "level": "debug",
                        "step": 1,
                    },
                },
                {
                    "name": "info",
                    "attributes": {
                        "message": "Process initialized",
                        "level": "info",
                        "ready": True,
                    },
                },
                {
                    "name": "warning",
                    "attributes": {
                        "message": "Low memory",
                        "level": "warning",
                        "available_mb": 256,
                    },
                },
                {"name": "custom", "attributes": {"data": '{"key":"value"}'}},
                {
                    "name": "error",
                    "attributes": {
                        "message": "Connection failed",
                        "level": "error",
                        "host": "localhost",
                    },
                },
                {
                    "name": "critical",
                    "attributes": {
                        "message": "System failure",
                        "level": "error",
                        "code": "CRITICAL_001",
                    },
                },
            ],
        }
    )


def test_span_with_exception_recording(span_exporter: InMemorySpanExporter) -> None:
    """Test that span records exceptions properly with ERROR status."""
    with (
        pytest.raises(RuntimeError, match="Something went wrong"),
        mirascope.ops.span("exception-test") as span,
    ):
        span.set(operation="risky")
        raise RuntimeError("Something went wrong")

    spans = span_exporter.get_finished_spans()
    assert len(spans) == 1

    span = spans[0]
    span_data = extract_span_data(span)
    assert span_data["name"] == "exception-test"
    assert span_data["attributes"] == snapshot(
        {"mirascope.type": "trace", "operation": "risky"}
    )
    assert span_data["status"] == snapshot(
        {"status_code": "ERROR", "description": None}
    )

    events = span_data.get("events", [])
    assert isinstance(events, list)
    assert len([e for e in events if e["name"] == "exception"]) == 1


def test_span_nested_contexts(span_exporter: InMemorySpanExporter) -> None:
    """Test nested span contexts create proper parent-child relationships."""
    with mirascope.ops.span("parent") as parent:
        parent.set(level=1)
        with mirascope.ops.span("child") as child:
            child.set(level=2)
            with mirascope.ops.span("grandchild") as grandchild:
                grandchild.set(level=3)

    spans = span_exporter.get_finished_spans()
    assert len(spans) == 3

    assert extract_span_data(spans[0]) == snapshot(
        {
            "name": "grandchild",
            "attributes": {"mirascope.type": "trace", "level": 3},
            "status": {"status_code": "UNSET", "description": None},
            "events": [],
        }
    )
    assert extract_span_data(spans[1]) == snapshot(
        {
            "name": "child",
            "attributes": {"mirascope.type": "trace", "level": 2},
            "status": {"status_code": "UNSET", "description": None},
            "events": [],
        }
    )
    assert extract_span_data(spans[2]) == snapshot(
        {
            "name": "parent",
            "attributes": {"mirascope.type": "trace", "level": 1},
            "status": {"status_code": "UNSET", "description": None},
            "events": [],
        }
    )


def test_span_id_format(span_exporter: InMemorySpanExporter) -> None:
    """Test that span_id is properly formatted as 16-character hex string."""
    with mirascope.ops.span("format-test") as span:
        span_id = span.span_id
        assert span_id is not None
        assert len(span_id) == 16
        assert all(c in "0123456789abcdef" for c in span_id)


def test_span_concurrent_operations(span_exporter: InMemorySpanExporter) -> None:
    """Test that multiple spans can operate independently without interference."""
    with mirascope.ops.span("operation-1") as span1:
        span1.set(task="first")
        with mirascope.ops.span("operation-2") as span2:
            span2.set(task="second")
            span1.event("still-active")
            span2.event("concurrent")

    spans = span_exporter.get_finished_spans()
    assert len(spans) == 2

    assert extract_span_data(spans[0]) == snapshot(
        {
            "name": "operation-2",
            "attributes": {"mirascope.type": "trace", "task": "second"},
            "status": {"status_code": "UNSET", "description": None},
            "events": [{"name": "concurrent", "attributes": {}}],
        }
    )
    assert extract_span_data(spans[1]) == snapshot(
        {
            "name": "operation-1",
            "attributes": {"mirascope.type": "trace", "task": "first"},
            "status": {"status_code": "UNSET", "description": None},
            "events": [{"name": "still-active", "attributes": {}}],
        }
    )


def test_noop_span_logs_once(
    caplog: pytest.LogCaptureFixture, noop_provider: None
) -> None:
    """Test that warning logs exactly once when spans operate in no-op mode."""
    from mirascope.ops._internal import spans as span_module

    span_module._warned_noop = False  # pyright: ignore[reportPrivateUsage]
    with caplog.at_level(logging.WARNING, logger="mirascope"):
        with mirascope.ops.span("noop-log") as first:
            assert first.is_noop is True
            assert first.span_id is None
            assert first.trace_id is None
            assert first.span_context is None
        with mirascope.ops.span("noop-log-second") as second:
            assert second.is_noop is True
            assert second.span_id is None
            assert second.trace_id is None
            assert second.span_context is None

    warnings = [
        record
        for record in caplog.records
        if "mirascope tracing is not configured" in record.getMessage()
    ]
    assert len(warnings) == 1


def test_span_preserves_complex_attributes(
    span_exporter: InMemorySpanExporter,
) -> None:
    """Test that complex attributes and events are preserved as sequences/strings."""
    with mirascope.ops.span("complex") as span:
        span.set(numbers=[1, 2, 3], payload='{"ok": true}')
        span.event("details", points=[1, 2], info='{"nested": "yes"}')

    spans = span_exporter.get_finished_spans()
    assert len(spans) == 1

    data = extract_span_data(spans[0])
    assert data == snapshot(
        {
            "name": "complex",
            "attributes": {
                "mirascope.type": "trace",
                "numbers": (1, 2, 3),
                "payload": '{"ok": true}',
            },
            "status": {"status_code": "UNSET", "description": None},
            "events": [
                {
                    "name": "details",
                    "attributes": {
                        "points": (1, 2),
                        "info": '{"nested": "yes"}',
                    },
                }
            ],
        }
    )


def test_span_trace_and_context_properties(span_exporter: InMemorySpanExporter) -> None:
    """Test that trace/span IDs are exposed and context round-trips correctly."""
    with mirascope.ops.span("context-check") as span:
        trace_id = span.trace_id
        span_id = span.span_id
        context = span.span_context

    spans = span_exporter.get_finished_spans()
    assert len(spans) == 1

    otel_context = spans[0].get_span_context()
    assert otel_context is not None
    assert trace_id == format_trace_id(otel_context.trace_id)
    assert span_id == format_span_id(otel_context.span_id)
    assert context == otel_context


def test_span_with_session(span_exporter: InMemorySpanExporter) -> None:
    """Test that span records session ID from active session."""
    with (
        mirascope.ops.session(id="session-123"),
        mirascope.ops.span("op-with-session") as span,
    ):
        span.set(task="test")

    spans = span_exporter.get_finished_spans()
    assert len(spans) == 1

    span_data = extract_span_data(spans[0])
    assert span_data == snapshot(
        {
            "name": "op-with-session",
            "attributes": {
                "mirascope.type": "trace",
                "mirascope.ops.session.id": "session-123",
                "task": "test",
            },
            "status": {"status_code": "UNSET", "description": None},
            "events": [],
        }
    )


def test_span_with_session_attributes(span_exporter: InMemorySpanExporter) -> None:
    """Test that span records session ID and attributes."""
    with (
        mirascope.ops.session(
            id="session-456", attributes={"user": "alice", "env": "prod"}
        ),
        mirascope.ops.span("op-with-attrs"),
    ):
        pass

    spans = span_exporter.get_finished_spans()
    assert len(spans) == 1

    span_data = extract_span_data(spans[0])
    assert span_data == snapshot(
        {
            "name": "op-with-attrs",
            "attributes": {
                "mirascope.type": "trace",
                "mirascope.ops.session.id": "session-456",
                "mirascope.ops.session.attributes": '{"user":"alice","env":"prod"}',
            },
            "status": {"status_code": "UNSET", "description": None},
            "events": [],
        }
    )


def test_span_without_session(span_exporter: InMemorySpanExporter) -> None:
    """Test that span works without active session."""
    with mirascope.ops.span("op-no-session") as span:
        span.set(task="test")

    spans = span_exporter.get_finished_spans()
    assert len(spans) == 1

    span_data = extract_span_data(spans[0])
    assert span_data == snapshot(
        {
            "name": "op-no-session",
            "attributes": {"mirascope.type": "trace", "task": "test"},
            "status": {"status_code": "UNSET", "description": None},
            "events": [],
        }
    )


def test_span_nested_session_override(span_exporter: InMemorySpanExporter) -> None:
    """Test that nested session correctly overrides parent session."""
    with mirascope.ops.session(id="outer-session"):
        with mirascope.ops.span("outer-span"):
            pass

        with (
            mirascope.ops.session(id="inner-session"),
            mirascope.ops.span("inner-span"),
        ):
            pass

        with mirascope.ops.span("outer-span-2"):
            pass

    spans = span_exporter.get_finished_spans()
    assert len(spans) == 3

    assert extract_span_data(spans[0]) == snapshot(
        {
            "name": "outer-span",
            "attributes": {
                "mirascope.type": "trace",
                "mirascope.ops.session.id": "outer-session",
            },
            "status": {"status_code": "UNSET", "description": None},
            "events": [],
        }
    )
    assert extract_span_data(spans[1]) == snapshot(
        {
            "name": "inner-span",
            "attributes": {
                "mirascope.type": "trace",
                "mirascope.ops.session.id": "inner-session",
            },
            "status": {"status_code": "UNSET", "description": None},
            "events": [],
        }
    )
    assert extract_span_data(spans[2]) == snapshot(
        {
            "name": "outer-span-2",
            "attributes": {
                "mirascope.type": "trace",
                "mirascope.ops.session.id": "outer-session",
            },
            "status": {"status_code": "UNSET", "description": None},
            "events": [],
        }
    )


def test_span_with_initial_attributes(span_exporter: InMemorySpanExporter) -> None:
    """Test that span accepts initial attributes in constructor."""
    with mirascope.ops.span("init-attrs", user_id="123", action="process") as span:
        span.set(additional="value")

    spans = span_exporter.get_finished_spans()
    assert len(spans) == 1

    span_data = extract_span_data(spans[0])
    assert span_data == snapshot(
        {
            "name": "init-attrs",
            "attributes": {
                "mirascope.type": "trace",
                "user_id": "123",
                "action": "process",
                "additional": "value",
            },
            "status": {"status_code": "UNSET", "description": None},
            "events": [],
        }
    )


def test_span_with_initial_complex_attributes(
    span_exporter: InMemorySpanExporter,
) -> None:
    """Test that span accepts complex initial attributes without serialization."""
    with mirascope.ops.span("complex-init", tags=["a", "b"], config='{"key":"val"}'):
        pass

    spans = span_exporter.get_finished_spans()
    assert len(spans) == 1

    span_data = extract_span_data(spans[0])
    assert span_data == snapshot(
        {
            "name": "complex-init",
            "attributes": {
                "mirascope.type": "trace",
                "tags": ("a", "b"),
                "config": '{"key":"val"}',
            },
            "status": {"status_code": "UNSET", "description": None},
            "events": [],
        }
    )


def test_noop_span_with_initial_attributes(noop_provider: None) -> None:
    """Test that no-op span handles initial attributes without errors."""
    with mirascope.ops.span("noop-init", user_id="456", count=3) as span:
        assert span.is_noop is True
        assert span.span_id is None
