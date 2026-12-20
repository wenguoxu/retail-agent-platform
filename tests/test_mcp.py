import asyncio
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def test_mcp_session(tmp_path):
    async def run():
        params = StdioServerParameters(command=sys.executable, args=["-m", "retail.mcp_server"],
                                       env={"RETAIL_DATA": str(tmp_path), "PYTHONUTF8": "1"})
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                assert {t.name for t in (await session.list_tools()).tools} == {"find_policy", "my_order"}
                result = await session.call_tool("my_order", {"order_id": "DEMO2026110004"})
                assert not result.isError
                assert "DEMO2026110004" in result.content[0].text

    asyncio.run(run())
