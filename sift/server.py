"""FastAPI backend server serving the Sift REST API, SSE progress stream, thumbnails, and web UI."""

from __future__ import annotations

import asyncio
import hashlib
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .cloud import (
    cloud_status,
    describe_image_with_cloud,
    summarize_file_with_cloud,
    test_cloud_connection,
)
from .config import get_data_dir, get_thumb_dir
from .connectors import (
    OAuthManager,
    TokenStore,
    managed_meta,
    resolve_connector_settings,
    test_google_connection,
    test_microsoft_connection,
)
from .connectors.google_workspace import (
    GOOGLE_AUTH_URL,
    GOOGLE_TOKEN_URL,
    fetch_google_profile,
    google_scopes,
)
from .connectors.microsoft365 import (
    fetch_microsoft_profile,
    microsoft_authorize_url,
    microsoft_scopes,
    microsoft_token_url,
)
from .db import Database
from .embeddings import EmbeddingEngine
from .extractors import ocr_available
from .indexer import Indexer
from .platform_utils import (
    browse_directory,
    get_os_info,
    normalize_path,
    open_file_in_os,
    reveal_in_folder,
)
from .sample_data import create_sample_workspace
from .search import run_search

STATIC_DIR = Path(__file__).parent / "static"


class AddFolderRequest(BaseModel):
    path: str
    label: str | None = None
    index_now: bool = True


class IndexRequest(BaseModel):
    folder_id: int | None = None
    force: bool = False


class SettingsUpdateRequest(BaseModel):
    search_mode: str | None = None
    cloud_provider: str | None = None
    gemini_model: str | None = None
    openai_model: str | None = None
    gemini_api_key: str | None = None
    openai_api_key: str | None = None
    enable_local_embeddings: bool | None = None
    embedding_model: str | None = None
    clip_model: str | None = None
    enable_ocr: bool | None = None
    cloud_caption_images: bool | None = None
    cloud_rerank: bool | None = None
    cloud_query_expand: bool | None = None
    max_file_size_mb: int | None = None
    index_hidden: bool | None = None
    auto_watch: bool | None = None
    ignore_patterns: list[str] | None = None
    federated_search_enabled: bool | None = None
    google_client_id: str | None = None
    google_client_secret: str | None = None
    google_enable_gmail: bool | None = None
    google_enable_drive: bool | None = None
    google_enable_chat: bool | None = None
    microsoft_client_id: str | None = None
    microsoft_client_secret: str | None = None
    microsoft_tenant_id: str | None = None
    microsoft_enable_mail: bool | None = None
    microsoft_enable_files: bool | None = None
    microsoft_enable_teams: bool | None = None


_SECRET_KEYS = ("gemini_api_key", "openai_api_key", "google_client_secret", "microsoft_client_secret")


def _mask_settings(settings: dict[str, Any]) -> dict[str, Any]:
    out = dict(settings)
    for key in _SECRET_KEYS:
        raw = str(out.get(key) or "")
        out[f"{key}_set"] = bool(raw)
        out[key] = f"••••{raw[-4:]}" if len(raw) >= 4 else ("••••" if raw else "")
    return out


def _connectors_summary(oauth: OAuthManager, settings: dict[str, Any]) -> dict[str, Any]:
    eff = resolve_connector_settings(settings)
    mm = managed_meta(settings)
    g_tok = oauth.store.get("google")
    m_tok = oauth.store.get("microsoft")
    return {
        "federated_enabled": bool(eff.get("federated_search_enabled", True)),
        "managed_file": mm["managed_file"],
        "google": {
            "configured": bool(mm["google_client_id"]),
            "managed": mm["google_managed"],
            "config_source": mm["google_source"],
            "connected": bool(g_tok),
            "account": (g_tok or {}).get("account", ""),
            "display_name": (g_tok or {}).get("display_name", ""),
            "auth": oauth.auth_state("google"),
            "services": {
                "gmail": bool(eff.get("google_enable_gmail", True)),
                "gdrive": bool(eff.get("google_enable_drive", True)),
                "gchat": bool(eff.get("google_enable_chat", True)),
            },
        },
        "microsoft": {
            "configured": bool(mm["microsoft_client_id"]),
            "managed": mm["microsoft_managed"],
            "config_source": mm["microsoft_source"],
            "connected": bool(m_tok),
            "account": (m_tok or {}).get("account", ""),
            "display_name": (m_tok or {}).get("display_name", ""),
            "tenant_id": mm["microsoft_tenant_id"],
            "auth": oauth.auth_state("microsoft"),
            "services": {
                "outlook": bool(eff.get("microsoft_enable_mail", True)),
                "onedrive": bool(eff.get("microsoft_enable_files", True)),
                "teams": bool(eff.get("microsoft_enable_teams", True)),
            },
        },
    }


def create_app(db_path: Path | None = None, start_services: bool = True) -> FastAPI:
    db = Database(db_path=db_path)
    cfg = db.get_settings()
    embeddings = EmbeddingEngine(
        enabled=bool(cfg.get("enable_local_embeddings", True)),
        text_model_name=str(cfg.get("embedding_model", "all-MiniLM-L6-v2")),
        clip_model_name=str(cfg.get("clip_model", "clip-ViT-B-32")),
    )
    indexer = Indexer(db=db, embeddings=embeddings)
    oauth = OAuthManager(store=TokenStore(db.db_path.parent / "tokens.json"))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if start_services:
            indexer.start_background_services()
        yield
        if start_services:
            indexer.stop_background_services()
        db.close()

    app = FastAPI(title="Sift File Search", version="1.1.0", lifespan=lifespan)
    app.state.db = db
    app.state.embeddings = embeddings
    app.state.indexer = indexer
    app.state.oauth = oauth

    # ── Status & Overview ────────────────────────────────────────────────────

    @app.get("/api/status")
    def api_status() -> dict[str, Any]:
        settings = db.get_settings()
        return {
            "os": get_os_info(),
            "stats": db.get_stats(),
            "index": indexer.status(),
            "embeddings": embeddings.status(),
            "cloud": cloud_status(settings),
            "connectors": _connectors_summary(oauth, settings),
            "ocr_available": ocr_available(),
            "data_dir": str(get_data_dir()),
        }

    # ── Search ───────────────────────────────────────────────────────────────

    @app.get("/api/search")
    def api_search(
        q: str = Query("", max_length=500),
        folder_id: int | None = Query(None),
        bucket: str = Query("all"),
        timeframe: str = Query("any"),
        sort: str = Query("relevance"),
        limit: int = Query(40, ge=1, le=200),
        use_cloud: bool | None = Query(None),
        sources: str | None = Query(None),
    ) -> dict[str, Any]:
        source_list = [s.strip() for s in sources.split(",") if s.strip()] if sources else None
        return run_search(
            db,
            embeddings,
            query=q,
            folder_id=folder_id,
            bucket=bucket,
            timeframe=timeframe,
            sort=sort,
            limit=limit,
            use_cloud=use_cloud,
            oauth=oauth,
            sources=source_list,
        )

    @app.get("/api/recent")
    def api_recent(limit: int = Query(12, ge=1, le=60), folder_id: int | None = Query(None)) -> dict[str, Any]:
        files = db.list_recent_files(limit=limit, folder_id=folder_id)
        for f in files:
            f["has_thumbnail"] = f["category"] == "image"
        return {"files": files}

    # ── Files & Preview ──────────────────────────────────────────────────────

    @app.get("/api/files/{file_id}")
    def api_get_file(file_id: int) -> dict[str, Any]:
        record = db.get_file(file_id)
        if not record:
            raise HTTPException(status_code=404, detail="File not found in index.")
        record["full_text_preview"] = db.get_file_full_text(file_id)[:15000]
        record["exists_on_disk"] = Path(record["path"]).exists()
        record["has_thumbnail"] = record["category"] == "image"
        return record

    @app.get("/api/files/{file_id}/thumbnail")
    def api_file_thumbnail(file_id: int, size: int = Query(480, ge=64, le=1200)):
        record = db.get_file(file_id)
        if not record or record["category"] != "image":
            raise HTTPException(status_code=404, detail="Image not found.")
        src = Path(record["path"])
        if not src.is_file():
            raise HTTPException(status_code=404, detail="Source file missing on disk.")

        thumb_key = hashlib.sha1(f"{src}:{record['mtime_ns']}:{size}".encode("utf-8")).hexdigest()
        thumb_path = get_thumb_dir() / f"{thumb_key}.jpg"
        if not thumb_path.is_file():
            try:
                from PIL import Image, ImageOps

                with Image.open(src) as img:
                    img = ImageOps.exif_transpose(img).convert("RGB")
                    img.thumbnail((size, size))
                    img.save(str(thumb_path), format="JPEG", quality=84)
            except Exception as exc:
                raise HTTPException(status_code=422, detail=f"Could not render thumbnail: {exc}") from exc
        return FileResponse(thumb_path, media_type="image/jpeg")

    @app.post("/api/files/{file_id}/open")
    def api_open_file(file_id: int) -> dict[str, Any]:
        record = db.get_file(file_id)
        if not record:
            raise HTTPException(status_code=404, detail="File not found.")
        ok, msg = open_file_in_os(record["path"])
        return {"ok": ok, "message": msg}

    @app.post("/api/files/{file_id}/reveal")
    def api_reveal_file(file_id: int) -> dict[str, Any]:
        record = db.get_file(file_id)
        if not record:
            raise HTTPException(status_code=404, detail="File not found.")
        ok, msg = reveal_in_folder(record["path"])
        return {"ok": ok, "message": msg}

    @app.post("/api/files/{file_id}/reindex")
    def api_reindex_file(file_id: int) -> dict[str, Any]:
        record = db.get_file(file_id)
        if not record:
            raise HTTPException(status_code=404, detail="File not found.")
        p = Path(record["path"])
        if not p.is_file():
            db.delete_file_by_path(record["path"])
            raise HTTPException(status_code=404, detail="File no longer exists on disk and was removed from index.")
        ok = indexer.index_single_file(int(record["folder_id"]), Path(record["folder_path"]), p, force=True)
        if not ok:
            raise HTTPException(status_code=500, detail="Re-indexing failed.")
        return api_get_file(file_id)

    @app.post("/api/files/{file_id}/describe")
    def api_describe_file_ai(file_id: int) -> dict[str, Any]:
        settings = db.get_settings()
        c_stat = cloud_status(settings)
        if not c_stat["key_configured"] or c_stat["provider"] not in {"gemini", "openai"}:
            raise HTTPException(
                status_code=400,
                detail="Configure a Gemini or OpenAI API key in Settings to generate cloud AI descriptions.",
            )
        record = db.get_file(file_id)
        if not record:
            raise HTTPException(status_code=404, detail="File not found.")
        src = Path(record["path"])
        if not src.is_file():
            raise HTTPException(status_code=404, detail="File no longer exists on disk.")
        try:
            if record["category"] == "image":
                desc = describe_image_with_cloud(src, settings)
            else:
                text = db.get_file_full_text(file_id) or record.get("content_preview") or record.get("summary", "")
                desc = summarize_file_with_cloud(record["name"], text, settings)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Cloud AI error: {exc}") from exc

        emb = embeddings.embed_query(f"{record['name']} {desc}") if embeddings.enabled else None
        db.update_ai_description(file_id, desc, text_embedding=emb, embedding_model=embeddings.active_model_label())
        return {"ok": True, "ai_description": desc}

    # ── Folders & Indexing ───────────────────────────────────────────────────

    @app.get("/api/folders")
    def api_list_folders() -> dict[str, Any]:
        return {"folders": db.list_folders()}

    @app.post("/api/folders")
    def api_add_folder(body: AddFolderRequest) -> dict[str, Any]:
        try:
            normalized = normalize_path(body.path)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid path: {exc}") from exc
        target = Path(normalized)
        if not target.exists() or not target.is_dir():
            raise HTTPException(status_code=400, detail=f"Directory does not exist: {normalized}")

        folder = db.add_folder(normalized, label=body.label)
        indexer.restart_watcher()
        started = False
        if body.index_now:
            started = indexer.start_index(folder_id=int(folder["id"]), force=False)
        return {"folder": folder, "indexing_started": started}

    @app.delete("/api/folders/{folder_id}")
    def api_delete_folder(folder_id: int) -> dict[str, Any]:
        ok = db.delete_folder(folder_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Folder not found.")
        indexer.restart_watcher()
        return {"ok": True}

    @app.post("/api/folders/sample")
    def api_create_sample_folder() -> dict[str, Any]:
        sample_dir = get_data_dir() / "sample_workspace"
        create_sample_workspace(sample_dir)
        folder = db.add_folder(str(sample_dir), label="Sample Files")
        counts = indexer.index_folder_sync(int(folder["id"]), force=False)
        indexer.restart_watcher()
        return {"folder": db.get_folder(int(folder["id"])), "counts": counts}

    @app.post("/api/index/start")
    def api_start_index(body: IndexRequest) -> dict[str, Any]:
        started = indexer.start_index(folder_id=body.folder_id, force=body.force)
        if not started:
            return JSONResponse(status_code=409, content={"ok": False, "detail": "Indexing is already in progress."})
        return {"ok": True, "index": indexer.status()}

    @app.post("/api/index/cancel")
    def api_cancel_index() -> dict[str, Any]:
        indexer.cancel()
        return {"ok": True}

    @app.get("/api/index/events")
    async def api_index_events():
        async def event_stream():
            prev = ""
            while True:
                payload = json.dumps(indexer.status())
                if payload != prev:
                    yield f"data: {payload}\n\n"
                    prev = payload
                await asyncio.sleep(0.35)

        return StreamingResponse(event_stream(), media_type="text/event-stream")

    @app.post("/api/index/clear")
    def api_clear_index() -> dict[str, Any]:
        if indexer.status()["running"]:
            raise HTTPException(status_code=409, detail="Stop indexing before clearing the index.")
        db.clear_index()
        return {"ok": True}

    @app.get("/api/fs/browse")
    def api_browse_fs(path: str | None = Query(None), hidden: bool = Query(False)) -> dict[str, Any]:
        try:
            return browse_directory(path, show_hidden=hidden)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ── Settings & Cloud Test ────────────────────────────────────────────────

    @app.get("/api/settings")
    def api_get_settings() -> dict[str, Any]:
        raw = db.get_settings()
        return {
            "settings": _mask_settings(raw),
            "cloud": cloud_status(raw),
            "connectors": _connectors_summary(oauth, raw),
            "embeddings": embeddings.status(),
            "ocr_available": ocr_available(),
        }

    @app.put("/api/settings")
    def api_update_settings(body: SettingsUpdateRequest) -> dict[str, Any]:
        updates: dict[str, Any] = {}
        data = body.model_dump(exclude_none=True)
        for k, v in data.items():
            # Skip masked placeholders sent back untouched by the UI
            if k in _SECRET_KEYS and isinstance(v, str) and v.startswith("••••"):
                continue
            updates[k] = v

        saved = db.update_settings(updates)
        embeddings.configure(
            enabled=bool(saved.get("enable_local_embeddings", True)),
            text_model_name=str(saved.get("embedding_model", "all-MiniLM-L6-v2")),
            clip_model_name=str(saved.get("clip_model", "clip-ViT-B-32")),
        )
        if "auto_watch" in updates:
            indexer.restart_watcher()
        return {
            "settings": _mask_settings(saved),
            "cloud": cloud_status(saved),
            "connectors": _connectors_summary(oauth, saved),
            "embeddings": embeddings.status(),
        }

    @app.post("/api/cloud/test")
    def api_test_cloud() -> dict[str, Any]:
        settings = db.get_settings()
        ok, msg = test_cloud_connection(settings)
        return {"ok": ok, "message": msg}

    # ── Work Account Connectors (Google Workspace & Microsoft 365) ───────────

    @app.get("/api/connectors/status")
    def api_connectors_status() -> dict[str, Any]:
        return _connectors_summary(oauth, db.get_settings())

    @app.post("/api/connectors/{provider}/connect")
    def api_connector_connect(provider: str, open_browser: bool = Query(True)) -> dict[str, Any]:
        if provider not in {"google", "microsoft"}:
            raise HTTPException(status_code=404, detail="Unknown connector provider.")
        settings = resolve_connector_settings(db.get_settings())
        try:
            if provider == "google":
                state = oauth.start_pkce_flow(
                    "google",
                    authorize_url=GOOGLE_AUTH_URL,
                    token_url=GOOGLE_TOKEN_URL,
                    client_id=str(settings.get("google_client_id") or "").strip(),
                    client_secret=str(settings.get("google_client_secret") or "").strip(),
                    scopes=google_scopes(settings),
                    extra_auth_params={"access_type": "offline", "prompt": "consent"},
                    redirect_port=8766,
                    open_browser=open_browser,
                    profile_fetcher=fetch_google_profile,
                )
            else:
                state = oauth.start_pkce_flow(
                    "microsoft",
                    authorize_url=microsoft_authorize_url(settings),
                    token_url=microsoft_token_url(settings),
                    client_id=str(settings.get("microsoft_client_id") or "").strip(),
                    client_secret=str(settings.get("microsoft_client_secret") or "").strip(),
                    scopes=microsoft_scopes(settings),
                    extra_auth_params={"prompt": "select_account"},
                    redirect_port=8767,
                    open_browser=open_browser,
                    profile_fetcher=fetch_microsoft_profile,
                )
            return {"ok": True, "auth": state}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/connectors/{provider}/auth-state")
    def api_connector_auth_state(provider: str) -> dict[str, Any]:
        if provider not in {"google", "microsoft"}:
            raise HTTPException(status_code=404, detail="Unknown connector provider.")
        return {"auth": oauth.auth_state(provider), "connectors": _connectors_summary(oauth, db.get_settings())}

    @app.post("/api/connectors/{provider}/disconnect")
    def api_connector_disconnect(provider: str) -> dict[str, Any]:
        if provider not in {"google", "microsoft"}:
            raise HTTPException(status_code=404, detail="Unknown connector provider.")
        oauth.disconnect(provider)
        return {"ok": True, "connectors": _connectors_summary(oauth, db.get_settings())}

    @app.post("/api/connectors/{provider}/test")
    def api_connector_test(provider: str) -> dict[str, Any]:
        if provider not in {"google", "microsoft"}:
            raise HTTPException(status_code=404, detail="Unknown connector provider.")
        settings = db.get_settings()
        ok, msg = (
            test_google_connection(oauth, settings)
            if provider == "google"
            else test_microsoft_connection(oauth, settings)
        )
        return {"ok": ok, "message": msg}

    # ── Static Frontend ──────────────────────────────────────────────────────

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    def serve_index():
        index_file = STATIC_DIR / "index.html"
        if not index_file.is_file():
            raise HTTPException(status_code=404, detail="Frontend assets not found.")
        return FileResponse(index_file)

    return app
