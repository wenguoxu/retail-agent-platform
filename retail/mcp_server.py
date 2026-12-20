"""Local stdio tools. The process is scoped to a single synthetic buyer."""
import os
from mcp.server.fastmcp import FastMCP

from .agents import search_policy
from .store import Store

server = FastMCP("retail-read")


@server.tool()
def find_policy(question: str) -> list[dict]:
    """Retrieve up to three Chinese policy documents."""
    return search_policy(question)


@server.tool()
def my_order(order_id: str) -> dict:
    """Look up a demo order owned by the configured buyer."""
    return Store(os.getenv("RETAIL_DATA", "var")).order("buyer", order_id.upper())


if __name__ == "__main__":
    server.run(transport="stdio")
