"""Enable launching the MCP server via `python -m mcp` from the repository root."""

from .server import main

if __name__ == "__main__":
    raise SystemExit(main())
