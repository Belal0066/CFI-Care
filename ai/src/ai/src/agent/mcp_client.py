"""
MCP Client for Clinical Reasoning (Ticket 2.3).
Connects to a FastMCP server (likely on user laptop) via SSE.
"""
import asyncio
import logging
import json
from typing import List, Dict, Any, Optional
from mcp import ClientSession
from mcp.client.sse import sse_client
from src.shared.config import config

logger = logging.getLogger(__name__)

class MCPToolManager:
    """
    Manages connection to MCP server and tool mapping.
    """
    def __init__(self, server_url: Optional[str] = None):
        self.server_url = server_url or config.mcp_server_url

    def _connect(self):
        # Explicit timeouts: the SDK defaults are 5 s connect and 300 s read.
        return sse_client(
            url=self.server_url,
            timeout=config.mcp_connect_timeout_s,
            sse_read_timeout=config.mcp_tool_timeout_s,
        )
        self.tools: List[Dict[str, Any]] = []
        self._session: Optional[ClientSession] = None
        self._streams: Optional[Any] = None

    async def get_tools_for_llm(self) -> List[Dict[str, Any]]:
        """
        Connects to MCP and returns tools in OpenAI format.
        """
        logger.info(f"Connecting to MCP at {self.server_url}...")
        try:
            # Note: Using context manager inside a method for long-lived session is tricky
            # In a production app, we'd manage the lifecycle better.
            # For this workflow, we'll connect, list, and store.
            async with self._connect() as (read, write):
                async with ClientSession(read, write) as session:
                    await asyncio.wait_for(session.initialize(), config.mcp_tool_timeout_s)
                    mcp_tools = await asyncio.wait_for(session.list_tools(), config.mcp_tool_timeout_s)
                    
                    self.tools = []
                    for tool in mcp_tools.tools:
                        self.tools.append({
                            "type": "function",
                            "function": {
                                "name": tool.name,
                                "description": tool.description,
                                "parameters": tool.inputSchema
                            }
                        })
                    logger.info(f"✓ Found {len(self.tools)} MCP tools")
                    return self.tools
        except Exception as e:
            logger.error(f"Failed to fetch tools from MCP: {type(e).__name__}: {e}")
            return []

    async def call_tool(self, name: str, arguments: Dict[str, Any]) -> Any:
        """
        Invokes a tool on the remote MCP server.

        The whole call (connect, initialize, tool run) is bounded by
        config.mcp_tool_timeout_s; on expiry this raises TimeoutError.
        """
        logger.info(f"Calling remote tool: {name} with args: {arguments}")

        async def _call():
            async with self._connect() as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.call_tool(name, arguments)
                    return result.content

        try:
            return await asyncio.wait_for(_call(), config.mcp_tool_timeout_s)
        except asyncio.TimeoutError as e:
            logger.error(f"MCP tool {name} timed out after {config.mcp_tool_timeout_s:.0f}s")
            raise TimeoutError(f"MCP tool {name} timed out after {config.mcp_tool_timeout_s:.0f}s") from e
        except Exception as e:
            logger.error(f"Error calling MCP tool {name}: {type(e).__name__}: {e}")
            raise

# Singleton instance
mcp_manager = MCPToolManager()
