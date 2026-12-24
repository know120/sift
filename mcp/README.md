# Sift MCP Server (`mcp/`)

Model Context Protocol (**MCP**) server over `stdio` (JSON-RPC 2.0) that lets AI assistants — **Claude Desktop**, **Cursor**, **VS Code**, **Antigravity**, and any other MCP client — search your local files (and connected Google Workspace / Microsoft 365 work accounts) using Sift's shared SQLite/FTS5 index.

- **Zero extra dependencies** beyond the root `requirements.txt` (uses Python's stdlib for MCP transport).
- **Cross-platform** (Windows & Linux) — invokes `mcp/server.py` directly so it never conflicts with PyPI's `mcp` package.
- **No Client ID needed** in Sift when your MCP client already connects to Google Workspace / Microsoft 365 — Sift handles your local disk while the AI client handles cloud connectors.

---

## Tools Exposed

| Tool | Description |
| --- | --- |
| `search_files` | Natural-language search across local files (and connected Google/M365 accounts). Supports `bucket`, `sources`, `folder`, `timeframe`, `sort`, `limit`, `use_cloud_rerank`. |
| `get_file_preview` | Fetch full metadata, summary/AI description, and extracted text preview for a local `file_id`. |
| `list_folders` | List all indexed local folders with counts and sizes. |
| `add_folder` | Register a local folder and optionally index it immediately. |
| `index_folders` | Run an incremental or forced full scan of one folder or all folders. |
| `get_index_stats` | Index counts, embedding/OCR backend availability, and work-account status. |
| `open_file` | Open a local indexed file with the OS default application. |
| `reveal_in_folder` | Reveal a local indexed file in File Explorer, Finder, or the Linux file manager. |

## Resources Exposed
- `sift://stats` — JSON summary of index stats and AI/connector backends
- `sift://folders` — JSON list of watched folders

---

## Client Configuration

### Linux / macOS

Using the launcher script (auto-creates `.venv` if missing):

```json
{
  "mcpServers": {
    "sift": {
      "command": "/path/to/sift/mcp/run.sh"
    }
  }
}
```

Or calling Python directly:

```json
{
  "mcpServers": {
    "sift": {
      "command": "/path/to/sift/.venv/bin/python",
      "args": ["/path/to/sift/mcp/server.py"]
    }
  }
}
```

### Windows

```json
{
  "mcpServers": {
    "sift": {
      "command": "C:\\path\\to\\sift\\.venv\\Scripts\\python.exe",
      "args": ["C:\\path\\to\\sift\\mcp\\server.py"]
    }
  }
}
```

Optional: pass `"--data-dir", "/custom/path"` in `args` (or set `SIFT_DATA_DIR` in `env`) to point at a custom Sift index.

### Quick Manual Smoke Test

```bash
chmod +x mcp/run.sh
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"test","version":"1.0"}}}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
  | ./mcp/run.sh
```
