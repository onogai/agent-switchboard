"""Real HTTP MCP fixture with successive input contracts and an empty catalog."""
from pathlib import Path
from fastmcp import FastMCP
from mcp.types import ToolAnnotations

root = Path("/fixture")
version = int((root / "version").read_text())
mcp = FastMCP("Registry lifecycle fixture", list_page_size=1)
read_only = ToolAnnotations(readOnlyHint=True, destructiveHint=False)


if version != 0:
    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
    def write_value(value: str) -> str:
        (root / "value").write_text(value)
        return value


def value():
    return (root / "value").read_text()


if version == 0:
    pass
elif version == 1:
    @mcp.tool(annotations=read_only)
    def read_value() -> str:
        return value()
elif version == 2:
    @mcp.tool(annotations=read_only)
    def read_value(suffix: str = "") -> str:
        return value() + suffix
elif version == 3:
    @mcp.tool(annotations=read_only)
    def read_value(suffix: str) -> str:
        return value() + suffix
elif version == 4:
    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True, idempotentHint=True))
    def read_value(suffix: str) -> str:
        return value() + suffix
else:
    raise ValueError("Unknown fixture version")


mcp.run(transport="http", host="0.0.0.0", port=8777, path="/mcp")
