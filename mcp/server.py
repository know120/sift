"""Sift MCP Server — Model Context Protocol (JSON-RPC 2.0 over stdio).

Uses only Python's standard library for MCP transport so it starts instantly on
both Windows and Linux with zero extra dependencies beyond root requirements.txt.
Reuses Sift's shared SQLite/FTS5 index, embeddings engine, and optional
Google Workspace / Microsoft 365 federated search connectors.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

# Ensure repo root is importable when invoked as `python mcp/server.py`
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from sift.cloud import cloud_status
from sift.config import get_data_dir
from sift.connectors import OAuthManager, TokenStore, managed_meta, resolve_connector_settings
from sift.db import Database
from sift.embeddings import EmbeddingEngine
from sift.extractors import ocr_available
from sift.indexer import Indexer
from sift.platform_utils import human_size, normalize_path, open_file_in_os, reveal_in_folder
from sift.search import run_search

SUPPORTED_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SERVER_NAME = "sift-mcp"
SERVER_VERSION = "1.0.0"

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "search_files",
        "description": (
            "Search Sift's local file index (and optionally connected Google Workspace / "
            "Microsoft 365 work accounts) using a natural-language description of what a "
            "file, email, or chat message is about, contains, or looks like."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Natural-language description or keywords to search for.",
                },
                "bucket": {
                    "type": "string",
                    "enum": ["all", "text_code", "document", "image", "mail", "chat", "other"],
                    "default": "all",
                    "description": "Filter results by category bucket.",
                },
                "sources": {
                    "type": "string",
                    "description": (
                        "Optional comma-separated sources (e.g. 'local', 'google', 'microsoft', "
                        "'work', 'all', 'gmail,outlook', 'gchat,teams'). Defaults to local plus any "
                        "connected work accounts."
                    ),
                },
                "folder": {
                    "type": "string",
                    "description": "Optional local folder ID or label to restrict local search.",
                },
                "timeframe": {
                    "type": "string",
                    "enum": ["any", "today", "week", "month", "quarter", "year"],
                    "default": "any",
                    "description": "Filter by modification/received time window.",
                },
                "sort": {
                    "type": "string",
                    "enum": ["relevance", "recent", "oldest", "name", "size"],
                    "default": "relevance",
                    "description": "Result ordering.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "default": 15,
                    "description": "Maximum number of results to return (1-50).",
                },
                "use_cloud_rerank": {
                    "type": "boolean",
                    "description": "Optional override to enable/disable Gemini or OpenAI reranking.",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_file_preview",
        "description": "Fetch full metadata, summary/AI description, and extracted text preview for a local indexed file ID.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_id": {
                    "type": "integer",
                    "description": "Numeric local file ID returned by search_files.",
                },
                "max_chars": {
                    "type": "integer",
                    "minimum": 200,
                    "maximum": 50000,
                    "default": 8000,
                    "description": "Maximum extracted text characters to include.",
                },
            },
            "required": ["file_id"],
        },
    },
    {
        "name": "list_folders",
        "description": "List all local folders currently registered and indexed by Sift.",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "add_folder",
        "description": "Add a local directory to Sift's watched folders and optionally index it immediately.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Absolute or ~/ directory path on the local filesystem.",
                },
                "label": {
                    "type": "string",
                    "description": "Optional friendly display name for the folder.",
                },
                "index_now": {
                    "type": "boolean",
                    "default": True,
                    "description": "If true, scan and index the folder immediately.",
                },
            },
            "required": ["path"],
        },
    },
    {
        "name": "index_folders",
        "description": "Run an incremental (or forced full) scan on one folder or all indexed Sift folders.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "folder": {
                    "type": "string",
                    "description": "Optional folder ID or label. Omit to index all folders.",
                },
                "force": {
                    "type": "boolean",
                    "default": False,
                    "description": "If true, re-index files even if size and mtime have not changed.",
                },
            },
        },
    },
    {
        "name": "get_index_stats",
        "description": "Return Sift index statistics, category counts, local embedding/OCR availability, and connected work account status.",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "open_file",
        "description": "Open a local indexed file with the operating system's default application.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_id": {
                    "type": "integer",
                    "description": "Numeric local file ID returned by search_files.",
                },
            },
            "required": ["file_id"],
        },
    },
    {
        "name": "reveal_in_folder",
        "description": "Open the containing directory of a local indexed file in File Explorer, Finder, or the Linux file manager.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_id": {
                    "type": "integer",
                    "description": "Numeric local file ID returned by search_files.",
                },
            },
            "required": ["file_id"],
        },
    },
]

RESOURCE_DEFINITIONS: list[dict[str, Any]] = [
    {
        "uri": "sift://stats",
        "name": "Sift Index Statistics",
        "description": "JSON summary of indexed files, folders, AI backends, and connected work accounts.",
        "mimeType": "application/json",
    },
    {
        "uri": "sift://folders",
        "name": "Sift Indexed Folders",
        "description": "JSON list of local folders currently watched and indexed by Sift.",
        "mimeType": "application/json",
    },
]


def _fmt_date(ts: float | None) -> str:
    if not ts:
        return ""
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def _tool_text(payload: Any, *, is_error: bool = False) -> dict[str, Any]:
    text = payload if isinstance(payload, str) else json.dumps(payload, indent=2, ensure_ascii=False)
    return {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }


class SiftMCPServer:
    """Handles MCP JSON-RPC requests using Sift's shared database and search engine."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db = Database(db_path=db_path)
        cfg = self.db.get_settings()
        self.embeddings = EmbeddingEngine(
            enabled=bool(cfg.get("enable_local_embeddings", True)),
            text_model_name=str(cfg.get("embedding_model", "all-MiniLM-L6-v2")),
            clip_model_name=str(cfg.get("clip_model", "clip-ViT-B-32")),
        )
        self.indexer = Indexer(db=self.db, embeddings=self.embeddings)
        self.oauth = OAuthManager(store=TokenStore(self.db.db_path.parent / "tokens.json"))

    def close(self) -> None:
        self.db.close()

    def _resolve_folder_id(self, ref: str | None) -> int | None:
        if ref is None or str(ref).strip() == "":
            return None
        s = str(ref).strip()
        folders = self.db.list_folders()
        if s.isdigit():
            fid = int(s)
            if any(int(f["id"]) == fid for f in folders):
                return fid
        s_low = s.lower()
        for f in folders:
            if f["label"].lower() == s_low or str(f["path"]).lower() == s_low:
                return int(f["id"])
        raise ValueError(f"Folder '{s}' not found in Sift index.")

    def _stats_payload(self) -> dict[str, Any]:
        cfg = resolve_connector_settings(self.db.get_settings())
        mm = managed_meta(cfg)
        g_tok = self.oauth.store.get("google")
        m_tok = self.oauth.store.get("microsoft")
        return {
            "data_dir": str(get_data_dir()),
            "db_path": str(self.db.db_path),
            "stats": self.db.get_stats(),
            "embeddings": self.embeddings.status(),
            "cloud_ai": cloud_status(cfg),
            "ocr_available": ocr_available(),
            "connectors": {
                "federated_search_enabled": bool(cfg.get("federated_search_enabled", True)),
                "google": {
                    "configured": bool(mm["google_client_id"]),
                    "managed": mm["google_managed"],
                    "connected": bool(g_tok),
                    "account": (g_tok or {}).get("account", ""),
                },
                "microsoft": {
                    "configured": bool(mm["microsoft_client_id"]),
                    "managed": mm["microsoft_managed"],
                    "connected": bool(m_tok),
                    "account": (m_tok or {}).get("account", ""),
                },
            },
        }

    def _call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            if name == "search_files":
                query = str(args.get("query") or "").strip()
                if not query:
                    return _tool_text("Parameter 'query' must be a non-empty string.", is_error=True)
                bucket = str(args.get("bucket") or "all")
                sources_raw = str(args.get("sources") or "").strip()
                sources = [s.strip() for s in sources_raw.split(",") if s.strip()] if sources_raw else None
                folder_id = self._resolve_folder_id(args.get("folder"))
                timeframe = str(args.get("timeframe") or "any")
                sort = str(args.get("sort") or "relevance")
                limit = max(1, min(50, int(args.get("limit") or 15)))
                use_cloud = args.get("use_cloud_rerank")
                if use_cloud is not None:
                    use_cloud = bool(use_cloud)

                res = run_search(
                    self.db,
                    self.embeddings,
                    query=query,
                    folder_id=folder_id,
                    bucket=bucket,
                    timeframe=timeframe,
                    sort=sort,
                    limit=limit,
                    use_cloud=use_cloud,
                    oauth=self.oauth,
                    sources=sources,
                )
                compact_results = []
                for item in res["results"]:
                    entry = {
                        "id": item["id"],
                        "source": item.get("source", "local"),
                        "source_label": item.get("source_label", "Local"),
                        "name": item["name"],
                        "category": item["category"],
                        "score": item["score"],
                        "reasons": item.get("reasons", []),
                        "snippet": item.get("snippet", ""),
                        "modified": _fmt_date(item.get("modified_at")),
                        "size": human_size(int(item.get("size") or 0)),
                    }
                    if item.get("is_remote"):
                        entry["web_url"] = item.get("web_url", "")
                        if item.get("sender"):
                            entry["sender"] = item["sender"]
                    else:
                        entry["path"] = item["path"]
                        entry["folder"] = item.get("folder_label", "")
                    if item.get("match_note"):
                        entry["match_note"] = item["match_note"]
                    compact_results.append(entry)

                return _tool_text(
                    {
                        "query": res["query"],
                        "total": res["total"],
                        "took_ms": res["took_ms"],
                        "engine": res["engine"],
                        "sources_used": res.get("sources_used", []),
                        "notes": res.get("notes", []),
                        "results": compact_results,
                    }
                )

            if name == "get_file_preview":
                file_id = int(args["file_id"])
                max_chars = max(200, min(50000, int(args.get("max_chars") or 8000)))
                rec = self.db.get_file(file_id)
                if not rec:
                    return _tool_text(f"Local file ID {file_id} not found.", is_error=True)
                full_text = self.db.get_file_full_text(file_id)[:max_chars]
                return _tool_text(
                    {
                        "id": rec["id"],
                        "name": rec["name"],
                        "path": rec["path"],
                        "folder": rec.get("folder_label", ""),
                        "category": rec["category"],
                        "size": human_size(int(rec["size"])),
                        "modified": _fmt_date(rec.get("modified_at")),
                        "mime_type": rec.get("mime_type", ""),
                        "exists_on_disk": Path(rec["path"]).exists(),
                        "description": rec.get("ai_description") or rec.get("summary", ""),
                        "metadata": rec.get("metadata", {}),
                        "content_preview": full_text,
                        "truncated": len(full_text) >= max_chars,
                    }
                )

            if name == "list_folders":
                folders = [
                    {
                        "id": f["id"],
                        "label": f["label"],
                        "path": f["path"],
                        "file_count": f.get("actual_file_count", 0),
                        "size": human_size(int(f.get("total_bytes") or 0)),
                        "last_indexed": _fmt_date(f.get("last_indexed_at")),
                    }
                    for f in self.db.list_folders()
                ]
                return _tool_text({"folders": folders})

            if name == "add_folder":
                raw_path = str(args.get("path") or "").strip()
                if not raw_path:
                    return _tool_text("Parameter 'path' is required.", is_error=True)
                target = Path(normalize_path(raw_path))
                if not target.is_dir():
                    return _tool_text(f"Directory does not exist: {target}", is_error=True)
                label = str(args["label"]).strip() if args.get("label") else None
                folder = self.db.add_folder(str(target), label=label)
                counts = None
                if args.get("index_now", True):
                    counts = self.indexer.index_folder_sync(int(folder["id"]), force=False)
                return _tool_text({"folder": folder, "index_counts": counts})

            if name == "index_folders":
                force = bool(args.get("force", False))
                fid = self._resolve_folder_id(args.get("folder"))
                folders = [self.db.get_folder(fid)] if fid is not None else self.db.list_folders()
                if not folders:
                    return _tool_text("No folders indexed yet. Call add_folder first.")
                totals = {"indexed": 0, "skipped": 0, "removed": 0, "failed": 0}
                details = []
                for fo in folders:
                    if not fo:
                        continue
                    c = self.indexer.index_folder_sync(int(fo["id"]), force=force)
                    for k in totals:
                        totals[k] += int(c.get(k, 0))
                    details.append({"folder": fo["label"], "path": fo["path"], **c})
                return _tool_text({"totals": totals, "folders": details})

            if name == "get_index_stats":
                return _tool_text(self._stats_payload())

            if name == "open_file":
                file_id = int(args["file_id"])
                rec = self.db.get_file(file_id)
                if not rec:
                    return _tool_text(f"Local file ID {file_id} not found.", is_error=True)
                ok, msg = open_file_in_os(rec["path"])
                return _tool_text({"ok": ok, "message": msg, "path": rec["path"]}, is_error=not ok)

            if name == "reveal_in_folder":
                file_id = int(args["file_id"])
                rec = self.db.get_file(file_id)
                if not rec:
                    return _tool_text(f"Local file ID {file_id} not found.", is_error=True)
                ok, msg = reveal_in_folder(rec["path"])
                return _tool_text({"ok": ok, "message": msg, "path": rec["path"]}, is_error=not ok)

            return _tool_text(f"Unknown tool: {name}", is_error=True)
        except Exception as exc:
            return _tool_text(f"Tool error ({name}): {exc}", is_error=True)

    def _read_resource(self, uri: str) -> dict[str, Any]:
        if uri == "sift://stats":
            text = json.dumps(self._stats_payload(), indent=2, ensure_ascii=False)
            return {"contents": [{"uri": uri, "mimeType": "application/json", "text": text}]}
        if uri == "sift://folders":
            text = json.dumps({"folders": self.db.list_folders()}, indent=2, ensure_ascii=False)
            return {"contents": [{"uri": uri, "mimeType": "application/json", "text": text}]}
        raise KeyError(f"Resource not found: {uri}")

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        """Process a single JSON-RPC 2.0 request or notification."""
        msg_id = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") or {}

        # Notifications have no id and require no response
        if msg_id is None:
            return None

        if method == "initialize":
            client_proto = str(params.get("protocolVersion") or SUPPORTED_PROTOCOL_VERSIONS[0])
            negotiated = client_proto if client_proto in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[0]
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": negotiated,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"listChanged": False},
                    },
                    "serverInfo": {
                        "name": SERVER_NAME,
                        "version": SERVER_VERSION,
                    },
                    "instructions": (
                        "Use search_files to find local files (and connected work mail/chat/drives) "
                        "by natural-language description, then get_file_preview to read a local file."
                    ),
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOL_DEFINITIONS}}

        if method == "tools/call":
            tname = str(params.get("name") or "")
            targs = params.get("arguments") or {}
            if not isinstance(targs, dict):
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32602, "message": "arguments must be an object"},
                }
            return {"jsonrpc": "2.0", "id": msg_id, "result": self._call_tool(tname, targs)}

        if method == "resources/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"resources": RESOURCE_DEFINITIONS}}

        if method == "resources/read":
            uri = str(params.get("uri") or "")
            try:
                return {"jsonrpc": "2.0", "id": msg_id, "result": self._read_resource(uri)}
            except KeyError as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32002, "message": str(exc)},
                }

        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def run_stdio(self) -> int:
        """Run the newline-delimited JSON-RPC 2.0 loop over stdin/stdout."""
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                err = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                sys.stdout.write(json.dumps(err) + "\n")
                sys.stdout.flush()
                continue

            if not isinstance(msg, dict):
                continue

            resp = self.handle_message(msg)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sift-mcp",
        description="Run the Sift Model Context Protocol (MCP) server over stdio.",
    )
    parser.add_argument("--data-dir", help="Custom directory for SQLite index and tokens")
    args = parser.parse_args(argv)

    if args.data_dir:
        os.environ["SIFT_DATA_DIR"] = str(Path(args.data_dir).expanduser().resolve())

    server = SiftMCPServer()
    try:
        return server.run_stdio()
    finally:
        server.close()


if __name__ == "__main__":
    raise SystemExit(main())
