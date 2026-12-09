"""Read-only MCP access to the versioned support policy using the SDK's in-process transport."""
import json

from mcp import Client
from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from .knowledge import retrieve_policy


server = MCPServer("shop-support-policy", version="1.0")


@server.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
def search_return_policy(question: str, policy_version: str = "support-simulator-v1") -> dict:
    """Retrieve applicable shop policy excerpts with immutable source references."""
    return retrieve_policy(question, policy_version=policy_version)


async def read_policy(question: str) -> dict:
    async with Client(server, read_timeout_seconds=5) as client:
        result = await client.call_tool("search_return_policy", {"question": question})
        if result.is_error:
            raise RuntimeError("客服政策知识库未能返回检索结果")
        value = result.structured_content or json.loads(next(c.text for c in result.content if c.type == "text"))
        if not isinstance(value.get("citations"), list):
            raise ValueError("客服政策引用格式无效")
        return value
