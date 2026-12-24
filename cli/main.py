"""Cross-platform terminal CLI for Sift file search (shares core index with web & desktop apps)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

# Ensure repo root is importable when invoked as `python cli/main.py`
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sift.cloud import (
    cloud_status,
    describe_image_with_cloud,
    summarize_file_with_cloud,
)
from sift.config import DEFAULT_SETTINGS, get_data_dir
from sift.connectors import (
    OAuthManager,
    TokenStore,
    managed_meta,
    resolve_connector_settings,
    test_google_connection,
    test_microsoft_connection,
)
from sift.connectors.google_workspace import (
    GOOGLE_AUTH_URL,
    GOOGLE_TOKEN_URL,
    fetch_google_profile,
    google_scopes,
)
from sift.connectors.microsoft365 import (
    fetch_microsoft_profile,
    microsoft_authorize_url,
    microsoft_scopes,
    microsoft_token_url,
)
from sift.db import Database
from sift.embeddings import EmbeddingEngine
from sift.extractors import ocr_available
from sift.indexer import Indexer
from sift.platform_utils import (
    human_size,
    normalize_path,
    open_file_in_os,
    reveal_in_folder,
)
from sift.sample_data import create_sample_workspace
from sift.search import run_search

try:
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text

    HAS_RICH = True
except ImportError:
    HAS_RICH = False


KNOWN_COMMANDS = {
    "search",
    "folders",
    "index",
    "stats",
    "info",
    "open",
    "reveal",
    "describe",
    "connectors",
    "config",
    "clear",
    "-h",
    "--help",
}

_SECRET_SETTINGS = {"gemini_api_key", "openai_api_key", "google_client_secret", "microsoft_client_secret"}


def _open_context(data_dir: str | None = None) -> tuple[Database, EmbeddingEngine, Indexer, OAuthManager]:
    if data_dir:
        os.environ["SIFT_DATA_DIR"] = str(Path(data_dir).expanduser().resolve())
    db = Database()
    cfg = db.get_settings()
    embeddings = EmbeddingEngine(
        enabled=bool(cfg.get("enable_local_embeddings", True)),
        text_model_name=str(cfg.get("embedding_model", "all-MiniLM-L6-v2")),
        clip_model_name=str(cfg.get("clip_model", "clip-ViT-B-32")),
    )
    indexer = Indexer(db=db, embeddings=embeddings)
    oauth = OAuthManager(store=TokenStore(db.db_path.parent / "tokens.json"))
    return db, embeddings, indexer, oauth


def _resolve_folder_id(db: Database, ref: str | None) -> int | None:
    if ref is None or ref == "":
        return None
    folders = db.list_folders()
    if ref.isdigit():
        fid = int(ref)
        if any(int(f["id"]) == fid for f in folders):
            return fid
    ref_low = ref.lower()
    for f in folders:
        if f["label"].lower() == ref_low or str(f["path"]).lower() == ref_low:
            return int(f["id"])
    raise SystemExit(f"Error: folder '{ref}' not found. Run `sift-cli folders list` to see indexed folders.")


def _fmt_date(ts: float | None) -> str:
    if not ts:
        return "—"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def _mask_key(val: str) -> str:
    if not val:
        return ""
    return f"••••{val[-4:]}" if len(val) >= 4 else "••••"


def _score_bar(score: float, width: int = 8) -> str:
    filled = max(0, min(width, round((score / 100.0) * width)))
    return "█" * filled + "░" * (width - filled)


# ── Command Handlers ─────────────────────────────────────────────────────────


def cmd_search(args: argparse.Namespace) -> int:
    query = " ".join(args.query).strip()
    db, embeddings, _, oauth = _open_context(args.data_dir)
    try:
        folder_id = _resolve_folder_id(db, args.folder)
        use_cloud: bool | None = None
        if args.cloud:
            use_cloud = True
        elif args.no_cloud:
            use_cloud = False
        sources = [s.strip() for s in args.source.split(",") if s.strip()] if args.source else None

        res = run_search(
            db,
            embeddings,
            query=query,
            folder_id=folder_id,
            bucket=args.bucket,
            timeframe=args.timeframe,
            sort=args.sort,
            limit=args.limit,
            use_cloud=use_cloud,
            oauth=oauth,
            sources=sources,
        )
    finally:
        db.close()

    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.paths:
        for item in res["results"]:
            print(item["path"])
        return 0

    results = res["results"]
    if not results:
        print(f"No matches found for {query!r} ({res['took_ms']} ms · {res['engine']}).")
        for note in res.get("notes", []):
            print(f"Note: {note}")
        return 0

    if HAS_RICH and not args.plain:
        console = Console()
        table = Table(
            title=f"Sift — {res['total']} result{'s' if res['total'] != 1 else ''} in {res['took_ms']} ms ({res['engine']})",
            show_lines=True,
            expand=True,
        )
        table.add_column("ID", style="dim", width=5, justify="right")
        table.add_column("Match", width=14)
        table.add_column("File", ratio=2)
        table.add_column("Snippet & Reasons", ratio=3)
        table.add_column("Modified", width=12, style="dim")

        for item in results:
            pct = int(round(item.get("score", 0)))
            score_txt = Text(f"{pct:3d}% ", style="bold cyan" if pct >= 70 else "yellow")
            score_txt.append(_score_bar(pct), style="cyan" if pct >= 70 else "dim")

            rel = item.get("metadata", {}).get("relative_path") or item["path"]
            file_cell = Text(item["name"], style="bold")
            file_cell.append(f"\n{item.get('folder_label', '')} · {rel}", style="dim")
            file_cell.append(f"\n{item['category']} · {human_size(item['size'])}", style="dim")

            snip_parts = []
            if item.get("snippet"):
                snip_parts.append(item["snippet"].replace("\n", " "))
            if item.get("match_note"):
                snip_parts.append(f"AI: {item['match_note']}")
            if item.get("reasons"):
                snip_parts.append("[" + ", ".join(item["reasons"]) + "]")

            table.add_row(
                str(item["id"]),
                score_txt,
                file_cell,
                "\n".join(snip_parts),
                _fmt_date(item["modified_at"])[:10],
            )
        console.print(table)
        for note in res.get("notes", []):
            console.print(f"[yellow]Note:[/yellow] {note}")
    else:
        print(f"Found {res['total']} result(s) in {res['took_ms']} ms · {res['engine']}")
        for item in results:
            pct = int(round(item.get("score", 0)))
            reasons = ", ".join(item.get("reasons", []))
            print(f"\n[{item['id']}] {pct}%  {item['name']}  ({human_size(item['size'])}, {reasons})")
            print(f"     {item['path']}")
            if item.get("snippet"):
                print(f"     {item['snippet'][:200]}")
            if item.get("match_note"):
                print(f"     AI: {item['match_note']}")
        for note in res.get("notes", []):
            print(f"\nNote: {note}")
    return 0


def cmd_folders(args: argparse.Namespace) -> int:
    db, embeddings, indexer = _open_context(args.data_dir)[:3]
    try:
        action = args.folders_action

        if action == "list":
            folders = db.list_folders()
            if args.json:
                print(json.dumps(folders, indent=2))
                return 0
            if not folders:
                print("No folders indexed yet. Add one with: sift-cli folders add <path>")
                return 0
            if HAS_RICH:
                table = Table(title="Indexed Folders")
                table.add_column("ID", width=5, justify="right", style="dim")
                table.add_column("Label", style="bold")
                table.add_column("Files", justify="right")
                table.add_column("Size", justify="right")
                table.add_column("Last Indexed", style="dim")
                table.add_column("Path")
                for fo in folders:
                    table.add_row(
                        str(fo["id"]),
                        fo["label"],
                        str(fo.get("actual_file_count", 0)),
                        human_size(fo.get("total_bytes", 0)),
                        _fmt_date(fo.get("last_indexed_at")),
                        fo["path"],
                    )
                Console().print(table)
            else:
                for fo in folders:
                    print(f"[{fo['id']}] {fo['label']} ({fo.get('actual_file_count', 0)} files) — {fo['path']}")
            return 0

        if action == "add":
            target = Path(normalize_path(args.path))
            if not target.is_dir():
                print(f"Error: directory does not exist: {target}", file=sys.stderr)
                return 1
            folder = db.add_folder(str(target), label=args.label)
            print(f"Added folder [{folder['id']}] {folder['label']} ({folder['path']})")
            if not args.no_index:
                counts = indexer.index_folder_sync(int(folder["id"]), force=False)
                print(
                    f"Indexed: {counts['indexed']} updated, {counts['skipped']} unchanged, "
                    f"{counts['removed']} removed, {counts['failed']} failed"
                )
            return 0

        if action == "remove":
            fid = _resolve_folder_id(db, args.target)
            if fid is None or not db.delete_folder(fid):
                print(f"Error: could not remove folder {args.target!r}", file=sys.stderr)
                return 1
            print(f"Removed folder [{fid}] from index (files on disk were untouched).")
            return 0

        if action == "sample":
            sample_dir = get_data_dir() / "sample_workspace"
            create_sample_workspace(sample_dir)
            folder = db.add_folder(str(sample_dir), label="Sample Files")
            counts = indexer.index_folder_sync(int(folder["id"]), force=False)
            print(f"Sample workspace ready at: {sample_dir}")
            print(f"Indexed {counts['indexed']} sample files ({counts['skipped']} unchanged).")
            return 0

        return 1
    finally:
        db.close()


def cmd_index(args: argparse.Namespace) -> int:
    db, _, indexer = _open_context(args.data_dir)[:3]
    try:
        if args.folder:
            fid = _resolve_folder_id(db, args.folder)
            folders = [db.get_folder(fid)] if fid is not None else []
        else:
            folders = db.list_folders()

        if not folders:
            print("No folders to index. Add one with: sift-cli folders add <path>")
            return 0

        totals = {"indexed": 0, "skipped": 0, "removed": 0, "failed": 0}
        for fo in folders:
            if not fo:
                continue
            print(f"Indexing [{fo['id']}] {fo['label']} ({fo['path']})…")
            c = indexer.index_folder_sync(int(fo["id"]), force=args.force)
            for k in totals:
                totals[k] += int(c.get(k, 0))
            print(
                f"  → {c['indexed']} updated, {c['skipped']} unchanged, "
                f"{c['removed']} removed, {c['failed']} failed"
            )
        print(
            f"Done: {totals['indexed']} updated, {totals['skipped']} unchanged, "
            f"{totals['removed']} removed, {totals['failed']} failed."
        )
        return 0
    finally:
        db.close()


def cmd_stats(args: argparse.Namespace) -> int:
    db, embeddings, _ = _open_context(args.data_dir)[:3]
    try:
        stats = db.get_stats()
        cfg = db.get_settings()
        payload = {
            "data_dir": str(get_data_dir()),
            "stats": stats,
            "embeddings": embeddings.status(),
            "cloud": cloud_status(cfg),
            "ocr_available": ocr_available(),
        }
    finally:
        db.close()

    if args.json:
        print(json.dumps(payload, indent=2))
        return 0

    if HAS_RICH:
        b = stats["buckets"]
        c = payload["cloud"]
        e = payload["embeddings"]
        lines = [
            f"[bold]Data directory:[/bold] {payload['data_dir']}",
            f"[bold]Indexed files:[/bold]  {stats['total_files']:,} ({human_size(stats['total_bytes'])}) across {stats['folder_count']} folder(s)",
            f"[bold]Breakdown:[/bold]      Text/Code: {b['text_code']}  ·  Documents: {b['document']}  ·  Images: {b['image']}  ·  Other: {b['other']}",
            f"[bold]Chunks/Vectors:[/bold] {stats['chunk_count']:,} chunks  ·  {stats['embedded_files']:,} embedded files",
            f"[bold]Local backend:[/bold]  {e['available_backend']}  (CLIP: {'yes' if e['has_clip'] else 'no'}, OCR: {'yes' if payload['ocr_available'] else 'no'})",
            f"[bold]Cloud AI:[/bold]       {'enabled (' + c['provider'] + ')' if c['enabled'] else 'disabled'}",
        ]
        Console().print(Panel("\n".join(lines), title="Sift Index Status", expand=False))
    else:
        print(json.dumps(payload, indent=2))
    return 0


def cmd_info(args: argparse.Namespace) -> int:
    db, _, _ = _open_context(args.data_dir)[:3]
    try:
        record = db.get_file(args.file_id)
        if not record:
            print(f"Error: file ID {args.file_id} not found.", file=sys.stderr)
            return 1
        record["full_text_preview"] = db.get_file_full_text(args.file_id)[:3000]
        record["exists_on_disk"] = Path(record["path"]).exists()
    finally:
        db.close()

    if args.json:
        print(json.dumps(record, indent=2, ensure_ascii=False))
        return 0

    if HAS_RICH:
        console = Console()
        meta = record.get("metadata", {})
        header = (
            f"[bold]{record['name']}[/bold]  [dim]({record['category']} {record['ext']})[/dim]\n"
            f"Path: {record['path']}\n"
            f"Size: {human_size(record['size'])}  ·  Modified: {_fmt_date(record['modified_at'])}  ·  "
            f"On disk: {'yes' if record['exists_on_disk'] else 'NO'}"
        )
        if meta.get("width") and meta.get("height"):
            header += f"\nImage: {meta['width']}×{meta['height']} ({meta.get('orientation', '')})"
        if meta.get("dominant_colors"):
            header += f"  ·  Palette: {', '.join(meta['dominant_colors'])}"
        console.print(Panel(header, title=f"File #{record['id']}"))
        desc = record.get("ai_description") or record.get("summary")
        if desc:
            console.print(Panel(desc, title="Description"))
        if record.get("full_text_preview"):
            console.print(Panel(record["full_text_preview"][:2000], title="Extracted Content"))
    else:
        print(f"#{record['id']} {record['name']} ({record['category']})")
        print(f"Path: {record['path']}")
        print(f"Size: {human_size(record['size'])}  Modified: {_fmt_date(record['modified_at'])}")
        print(f"\nDescription:\n{record.get('ai_description') or record.get('summary')}")
        if record.get("full_text_preview"):
            print(f"\nContent preview:\n{record['full_text_preview'][:1200]}")
    return 0


def cmd_open_or_reveal(args: argparse.Namespace, reveal: bool = False) -> int:
    db, _, _ = _open_context(args.data_dir)[:3]
    try:
        record = db.get_file(args.file_id)
        if not record:
            print(f"Error: file ID {args.file_id} not found.", file=sys.stderr)
            return 1
        ok, msg = reveal_in_folder(record["path"]) if reveal else open_file_in_os(record["path"])
        print(msg, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1
    finally:
        db.close()


def cmd_describe(args: argparse.Namespace) -> int:
    db, embeddings, _ = _open_context(args.data_dir)[:3]
    try:
        cfg = db.get_settings()
        c_stat = cloud_status(cfg)
        if not c_stat["key_configured"] or c_stat["provider"] not in {"gemini", "openai"}:
            print("Error: configure a Gemini or OpenAI API key first.", file=sys.stderr)
            return 1
        record = db.get_file(args.file_id)
        if not record:
            print(f"Error: file ID {args.file_id} not found.", file=sys.stderr)
            return 1
        src = Path(record["path"])
        if not src.is_file():
            print("Error: file no longer exists on disk.", file=sys.stderr)
            return 1
        if record["category"] == "image":
            desc = describe_image_with_cloud(src, cfg)
        else:
            text = db.get_file_full_text(args.file_id) or record.get("content_preview") or record.get("summary", "")
            desc = summarize_file_with_cloud(record["name"], text, cfg)
        emb = embeddings.embed_query(f"{record['name']} {desc}") if embeddings.enabled else None
        db.update_ai_description(args.file_id, desc, text_embedding=emb, embedding_model=embeddings.active_model_label())
        print(desc)
        return 0
    finally:
        db.close()


def cmd_config(args: argparse.Namespace) -> int:
    db, _, _ = _open_context(args.data_dir)[:3]
    try:
        if args.config_action == "show":
            cfg = db.get_settings()
            masked = dict(cfg)
            for k in _SECRET_SETTINGS:
                masked[k] = _mask_key(str(masked.get(k) or ""))
            print(json.dumps(masked, indent=2))
            return 0
        if args.config_action == "set":
            key = args.key
            if key not in DEFAULT_SETTINGS:
                print(f"Error: unknown setting '{key}'. Allowed: {', '.join(sorted(DEFAULT_SETTINGS))}", file=sys.stderr)
                return 1
            raw = args.value
            cur_type = type(DEFAULT_SETTINGS[key])
            val: Any
            if cur_type is bool:
                val = raw.lower() in {"1", "true", "yes", "on"}
            elif cur_type is int:
                val = int(raw)
            elif cur_type is list:
                val = [x.strip() for x in raw.split(",") if x.strip()]
            else:
                val = raw
            db.update_settings({key: val})
            shown = _mask_key(val) if key in _SECRET_SETTINGS else val
            print(f"Updated {key} = {shown!r}")
            return 0
        return 1
    finally:
        db.close()


def cmd_connectors(args: argparse.Namespace) -> int:
    import time

    db, _, _, oauth = _open_context(args.data_dir)
    try:
        cfg = resolve_connector_settings(db.get_settings())
        mm = managed_meta(cfg)
        action = args.conn_action

        if action == "status":
            g_tok = oauth.store.get("google")
            m_tok = oauth.store.get("microsoft")
            payload = {
                "federated_search_enabled": bool(cfg.get("federated_search_enabled", True)),
                "managed_file": mm["managed_file"],
                "google": {
                    "configured": bool(mm["google_client_id"]),
                    "managed": mm["google_managed"],
                    "config_source": mm["google_source"],
                    "connected": bool(g_tok),
                    "account": (g_tok or {}).get("account", ""),
                    "services": {
                        "gmail": bool(cfg.get("google_enable_gmail", True)),
                        "gdrive": bool(cfg.get("google_enable_drive", True)),
                        "gchat": bool(cfg.get("google_enable_chat", True)),
                    },
                },
                "microsoft": {
                    "configured": bool(mm["microsoft_client_id"]),
                    "managed": mm["microsoft_managed"],
                    "config_source": mm["microsoft_source"],
                    "connected": bool(m_tok),
                    "account": (m_tok or {}).get("account", ""),
                    "tenant_id": mm["microsoft_tenant_id"],
                    "services": {
                        "outlook": bool(cfg.get("microsoft_enable_mail", True)),
                        "onedrive": bool(cfg.get("microsoft_enable_files", True)),
                        "teams": bool(cfg.get("microsoft_enable_teams", True)),
                    },
                },
            }
            print(json.dumps(payload, indent=2))
            return 0

        provider = args.provider
        if action == "disconnect":
            oauth.disconnect(provider)
            print(f"Disconnected {provider}.")
            return 0

        if action == "test":
            ok, msg = (
                test_google_connection(oauth, cfg)
                if provider == "google"
                else test_microsoft_connection(oauth, cfg)
            )
            print(msg, file=sys.stdout if ok else sys.stderr)
            return 0 if ok else 1

        if action == "connect":
            if provider == "google":
                st = oauth.start_pkce_flow(
                    "google",
                    authorize_url=GOOGLE_AUTH_URL,
                    token_url=GOOGLE_TOKEN_URL,
                    client_id=str(cfg.get("google_client_id") or "").strip(),
                    client_secret=str(cfg.get("google_client_secret") or "").strip(),
                    scopes=google_scopes(cfg),
                    extra_auth_params={"access_type": "offline", "prompt": "consent"},
                    redirect_port=8766,
                    open_browser=not args.no_browser,
                    profile_fetcher=fetch_google_profile,
                )
            else:
                st = oauth.start_pkce_flow(
                    "microsoft",
                    authorize_url=microsoft_authorize_url(cfg),
                    token_url=microsoft_token_url(cfg),
                    client_id=str(cfg.get("microsoft_client_id") or "").strip(),
                    client_secret=str(cfg.get("microsoft_client_secret") or "").strip(),
                    scopes=microsoft_scopes(cfg),
                    extra_auth_params={"prompt": "select_account"},
                    redirect_port=8767,
                    open_browser=not args.no_browser,
                    profile_fetcher=fetch_microsoft_profile,
                )
            print(f"Open this URL to sign in:\n{st['auth_url']}\n")
            print("Waiting for browser callback (up to 180s)…")
            for _ in range(360):
                cur = oauth.auth_state(provider)
                if cur["state"] == "connected":
                    print(f"Connected as {cur['account']}")
                    return 0
                if cur["state"] == "error":
                    print(f"Sign-in failed: {cur['error']}", file=sys.stderr)
                    return 1
                time.sleep(0.5)
            print("Sign-in timed out.", file=sys.stderr)
            return 1
        return 1
    finally:
        db.close()


def cmd_clear(args: argparse.Namespace) -> int:
    if not args.yes:
        reply = input("Clear the entire local Sift index? (files on disk are untouched) [y/N]: ").strip().lower()
        if reply not in {"y", "yes"}:
            print("Cancelled.")
            return 0
    db, _, _ = _open_context(args.data_dir)[:3]
    try:
        db.clear_index()
        print("Search index cleared.")
        return 0
    finally:
        db.close()


# ── Argparse Builder ─────────────────────────────────────────────────────────


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sift-cli",
        description="Search local files, Google Workspace, and Microsoft 365 by description.",
    )
    parser.add_argument("--data-dir", help="Custom directory for SQLite index and thumbnails")
    sub = parser.add_subparsers(dest="command")

    # search
    p_search = sub.add_parser("search", help="Search indexed files, mail, chat, and cloud drives")
    p_search.add_argument("query", nargs="*", help="Natural-language description")
    p_search.add_argument(
        "-b",
        "--bucket",
        default="all",
        choices=["all", "text_code", "document", "image", "mail", "chat", "other"],
    )
    p_search.add_argument(
        "-S",
        "--source",
        help="Comma-separated sources: local,google,microsoft,work,all,gmail,gchat,gdrive,outlook,teams,onedrive",
    )
    p_search.add_argument("-f", "--folder", help="Filter by folder ID or label")
    p_search.add_argument("-t", "--timeframe", default="any", choices=["any", "today", "week", "month", "quarter", "year"])
    p_search.add_argument("-s", "--sort", default="relevance", choices=["relevance", "recent", "oldest", "name", "size"])
    p_search.add_argument("-n", "--limit", type=int, default=20, help="Maximum results (default: 20)")
    cloud_grp = p_search.add_mutually_exclusive_group()
    cloud_grp.add_argument("--cloud", action="store_true", help="Force optional cloud AI enhancement")
    cloud_grp.add_argument("--no-cloud", action="store_true", help="Force local-only search")
    p_search.add_argument("--json", action="store_true", help="Output JSON")
    p_search.add_argument("--paths", action="store_true", help="Print only file paths/URLs (one per line)")
    p_search.add_argument("--plain", action="store_true", help="Plain text output without rich tables")

    # folders
    p_folders = sub.add_parser("folders", help="Manage indexed folders")
    f_sub = p_folders.add_subparsers(dest="folders_action", required=True)
    pf_list = f_sub.add_parser("list", help="List indexed folders")
    pf_list.add_argument("--json", action="store_true")
    pf_add = f_sub.add_parser("add", help="Add and index a folder")
    pf_add.add_argument("path", help="Directory path")
    pf_add.add_argument("--label", help="Friendly folder label")
    pf_add.add_argument("--no-index", action="store_true", help="Add without indexing immediately")
    pf_rm = f_sub.add_parser("remove", help="Remove a folder from the index")
    pf_rm.add_argument("target", help="Folder ID, label, or path")
    f_sub.add_parser("sample", help="Create and index sample workspace files")

    # index
    p_idx = sub.add_parser("index", help="Scan and index watched folders")
    p_idx.add_argument("-f", "--folder", help="Specific folder ID or label")
    p_idx.add_argument("--force", action="store_true", help="Re-index unchanged files")

    # stats
    p_stats = sub.add_parser("stats", help="Show index statistics and AI backend status")
    p_stats.add_argument("--json", action="store_true")

    # info / open / reveal / describe
    p_info = sub.add_parser("info", help="Show full metadata and preview for a file ID")
    p_info.add_argument("file_id", type=int)
    p_info.add_argument("--json", action="store_true")

    p_open = sub.add_parser("open", help="Open a file with the default OS application")
    p_open.add_argument("file_id", type=int)

    p_reveal = sub.add_parser("reveal", help="Show a file in its containing folder")
    p_reveal.add_argument("file_id", type=int)

    p_desc = sub.add_parser("describe", help="Generate a Cloud AI description for a file ID")
    p_desc.add_argument("file_id", type=int)

    # connectors
    p_conn = sub.add_parser("connectors", help="Connect Google Workspace & Microsoft 365 work accounts")
    cn_sub = p_conn.add_subparsers(dest="conn_action", required=True)
    cn_sub.add_parser("status", help="Show connected work accounts")
    cn_connect = cn_sub.add_parser("connect", help="Sign in via OAuth 2.0 PKCE browser flow")
    cn_connect.add_argument("provider", choices=["google", "microsoft"])
    cn_connect.add_argument("--no-browser", action="store_true", help="Print sign-in URL instead of opening browser")
    cn_disc = cn_sub.add_parser("disconnect", help="Remove stored OAuth token")
    cn_disc.add_argument("provider", choices=["google", "microsoft"])
    cn_test = cn_sub.add_parser("test", help="Verify work account token")
    cn_test.add_argument("provider", choices=["google", "microsoft"])

    # config
    p_cfg = sub.add_parser("config", help="View or update settings")
    c_sub = p_cfg.add_subparsers(dest="config_action", required=True)
    c_sub.add_parser("show", help="Print current settings (secrets masked)")
    pc_set = c_sub.add_parser("set", help="Set a configuration value")
    pc_set.add_argument("key")
    pc_set.add_argument("value")

    # clear
    p_clr = sub.add_parser("clear", help="Clear the entire local search index")
    p_clr.add_argument("-y", "--yes", action="store_true", help="Skip confirmation prompt")

    return parser


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    # Allow shorthand: `sift-cli "my description"` -> `sift-cli search "my description"`
    if raw and not raw[0].startswith("-") and raw[0] not in KNOWN_COMMANDS:
        raw = ["search"] + raw

    parser = build_parser()
    args = parser.parse_args(raw)

    if not args.command:
        parser.print_help()
        return 0

    handlers = {
        "search": cmd_search,
        "folders": cmd_folders,
        "index": cmd_index,
        "stats": cmd_stats,
        "info": cmd_info,
        "open": lambda a: cmd_open_or_reveal(a, reveal=False),
        "reveal": lambda a: cmd_open_or_reveal(a, reveal=True),
        "describe": cmd_describe,
        "connectors": cmd_connectors,
        "config": cmd_config,
        "clear": cmd_clear,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
