"""Offline checks for the direct MCP page reading example."""

import runpy
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from mcp.types import CallToolResult, TextContent

from mirascope import llm


@pytest.mark.parametrize(
    ("result", "error"),
    [
        (
            CallToolResult(
                content=[
                    TextContent(type="text", text="# Example Domain\n"),
                    TextContent(type="text", text="\x1b[31m" + "x" * 2100),
                ]
            ),
            None,
        ),
        (
            CallToolResult(
                isError=True, content=[TextContent(type="text", text="Do not print")]
            ),
            "The MCP scrape tool returned an error.",
        ),
        (CallToolResult(content=[]), "The MCP scrape tool returned no text."),
    ],
)
def test_direct_page_read(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    result: CallToolResult,
    error: str | None,
) -> None:
    """Call only scrape, close the session on every outcome, and bound the preview."""
    call_tool = AsyncMock(return_value=result)
    opened: list[str] = []
    closed: list[str] = []

    @asynccontextmanager
    async def transport(url: str) -> AsyncIterator[SimpleNamespace]:
        opened.append(url)
        try:
            yield SimpleNamespace(session=SimpleNamespace(call_tool=call_tool))
        finally:
            closed.append(url)

    monkeypatch.setattr(llm.mcp, "streamable_http_client", transport)
    if error is None:
        runpy.run_module("examples.mcp.direct_page_read", run_name="__main__")
        preview = capsys.readouterr().out.removesuffix("\n")
        assert len(preview) == 2000
        assert preview.startswith("# Example Domain\n")
        assert "\x1b" not in preview
    else:
        with pytest.raises(SystemExit) as exc:
            runpy.run_module("examples.mcp.direct_page_read", run_name="__main__")
        assert exc.value.code == error
        assert not capsys.readouterr().out

    assert opened == closed == ["https://mcp.context.dev/mcp"]
    call_tool.assert_awaited_once_with(
        "scrape",
        {"url": "https://example.com", "formats": ["markdown"], "max_chars": 2000},
    )
