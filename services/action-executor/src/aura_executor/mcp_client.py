"""Sync helpers that spawn the k8s MCP server over stdio and call a tool. Used by correlator + executor."""
import asyncio
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

_SERVER = StdioServerParameters(
    command=sys.executable,
    args=["-m", "aura_executor.mcp_servers.k8s_server"],
)


def _text(result) -> str:
    parts = []
    for c in getattr(result, "content", []) or []:
        if getattr(c, "text", None) is not None:
            parts.append(c.text)
    return "".join(parts)


async def _call(tool: str, args: dict) -> str:
    async with stdio_client(_SERVER) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            res = await session.call_tool(tool, args or {})
            return _text(res)


async def _list() -> list:
    async with stdio_client(_SERVER) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            return [{"name": t.name, "description": (t.description or "").split("\n")[0]} for t in tools.tools]


def mcp_call(tool: str, **args) -> str:
    """Call one MCP tool, return its text result."""
    return asyncio.run(_call(tool, args))


def mcp_list_tools() -> list:
    return asyncio.run(_list())
