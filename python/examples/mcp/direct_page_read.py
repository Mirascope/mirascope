"""Read a public page with one MCP tool call and no language model."""

import asyncio
import re

from mcp.types import TextContent

from mirascope import llm

MAX_CHARS = 2000


async def main() -> None:
    """Print a short preview of the page returned by the MCP server."""
    async with llm.mcp.streamable_http_client("https://mcp.context.dev/mcp") as client:
        result = await client.session.call_tool(
            "scrape",
            {
                "url": "https://example.com",
                "formats": ["markdown"],
                "max_chars": MAX_CHARS,
            },
        )

    if result.isError:
        raise SystemExit("The MCP scrape tool returned an error.")

    text = "\n".join(
        block.text for block in result.content if isinstance(block, TextContent)
    )
    # Do not pass terminal control sequences through from untrusted page content.
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", text)
    if not text.strip():
        raise SystemExit("The MCP scrape tool returned no text.")
    print(text[:MAX_CHARS])


if __name__ == "__main__":
    asyncio.run(main())
