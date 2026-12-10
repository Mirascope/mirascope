"""Tests for encoding Mirascope messages into GenAI semconv payloads."""

from __future__ import annotations

import base64
import json

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from mirascope import llm, ops
from mirascope.llm.content import Document, Text
from mirascope.llm.content.document import (
    Base64DocumentSource,
    TextDocumentSource,
    URLDocumentSource,
)
from mirascope.llm.messages import UserMessage
from mirascope.ops._internal.instrumentation.llm.common import start_model_span
from mirascope.ops._internal.instrumentation.llm.encode import split_request_messages


def test_split_request_messages_serializes_documents() -> None:
    """Documents in user messages are encoded instead of raising."""
    message = UserMessage(
        content=[
            Text(text="Summarize these."),
            Document(
                source=Base64DocumentSource(
                    type="base64_document_source",
                    data="JVBERi0xLjQ=",
                    media_type="application/pdf",
                )
            ),
            Document(
                source=TextDocumentSource(
                    type="text_document_source",
                    data="hello",
                    media_type="text/plain",
                )
            ),
            Document(
                source=URLDocumentSource(
                    type="url_document_source", url="https://example.com/a.pdf"
                )
            ),
        ],
        name=None,
    )

    system, inputs = split_request_messages([message])

    assert system == []
    assert inputs == [
        {
            "role": "user",
            "parts": [
                {"type": "text", "content": "Summarize these."},
                {
                    "type": "blob",
                    "modality": "document",
                    "mime_type": "application/pdf",
                    "content": "JVBERi0xLjQ=",
                },
                {
                    "type": "blob",
                    "modality": "document",
                    "mime_type": "text/plain",
                    "content": base64.b64encode(b"hello").decode("utf-8"),
                },
                {
                    "type": "uri",
                    "modality": "document",
                    "uri": "https://example.com/a.pdf",
                },
            ],
        }
    ]


def test_model_span_with_document_does_not_raise(
    tracer_provider: TracerProvider, span_exporter: InMemorySpanExporter
) -> None:
    """Starting a traced model span with a Document in the messages works."""
    ops.configure(tracer_provider=tracer_provider)
    message = UserMessage(
        content=[
            Document(
                source=URLDocumentSource(
                    type="url_document_source", url="https://example.com/a.pdf"
                )
            )
        ],
        name=None,
    )

    with start_model_span(
        llm.Model("openai/gpt-4o-mini"), messages=[message], tools=None, format=None
    ):
        pass

    spans = span_exporter.get_finished_spans()
    assert len(spans) == 1
    attributes = spans[0].attributes or {}
    assert json.loads(str(attributes["gen_ai.input.messages"])) == [
        {
            "role": "user",
            "parts": [
                {
                    "type": "uri",
                    "modality": "document",
                    "uri": "https://example.com/a.pdf",
                }
            ],
        }
    ]
