"""Resolve Google Workspace & Microsoft 365 OAuth config from env vars or managed JSON.

Precedence (highest to lowest):
  1. Environment variables (SIFT_GOOGLE_CLIENT_ID, SIFT_MICROSOFT_CLIENT_ID, ...)
  2. Managed JSON file (SIFT_MANAGED_CONFIG path, <data_dir>/sift_managed.json, or <repo>/sift_managed.json)
  3. User settings stored in SQLite

This lets an IT admin configure the company's OAuth app registration once so end users
only see a one-click SSO "Sign in" button without ever entering a Client ID.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from ..config import get_data_dir

MANAGED_ENV_MAP: dict[str, str] = {
    "google_client_id": "SIFT_GOOGLE_CLIENT_ID",
    "google_client_secret": "SIFT_GOOGLE_CLIENT_SECRET",
    "microsoft_client_id": "SIFT_MICROSOFT_CLIENT_ID",
    "microsoft_client_secret": "SIFT_MICROSOFT_CLIENT_SECRET",
    "microsoft_tenant_id": "SIFT_MICROSOFT_TENANT_ID",
}

MANAGED_BOOL_KEYS: tuple[str, ...] = (
    "federated_search_enabled",
    "google_enable_gmail",
    "google_enable_drive",
    "google_enable_chat",
    "microsoft_enable_mail",
    "microsoft_enable_files",
    "microsoft_enable_teams",
)

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _load_managed_json() -> tuple[dict[str, Any], str]:
    candidates: list[Path] = []
    explicit = (os.environ.get("SIFT_MANAGED_CONFIG") or "").strip()
    if explicit:
        candidates.append(Path(explicit).expanduser())
    candidates.append(get_data_dir() / "sift_managed.json")
    candidates.append(_REPO_ROOT / "sift_managed.json")

    for path in candidates:
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data, str(path)
            except Exception:
                continue
    return {}, ""


def resolve_connector_settings(settings: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return effective connector settings overlaid with managed JSON and env vars."""
    effective = dict(settings or {})
    managed_data, managed_path = _load_managed_json()
    sources: dict[str, str] = {}

    for key, env_name in MANAGED_ENV_MAP.items():
        env_val = (os.environ.get(env_name) or "").strip()
        if env_val:
            effective[key] = env_val
            sources[key] = "env"
        elif managed_data.get(key) not in (None, ""):
            effective[key] = str(managed_data[key]).strip()
            sources[key] = "managed_file"
        elif str(effective.get(key) or "").strip():
            sources[key] = "settings"
        else:
            sources[key] = "none"

    for bkey in MANAGED_BOOL_KEYS:
        if bkey in managed_data and isinstance(managed_data[bkey], bool):
            effective[bkey] = managed_data[bkey]
            sources[bkey] = "managed_file"

    effective["_managed_sources"] = sources
    effective["_managed_file"] = managed_path
    return effective


def managed_meta(settings: dict[str, Any]) -> dict[str, Any]:
    """Summarize whether Google / Microsoft OAuth apps are pre-configured externally."""
    eff = resolve_connector_settings(settings)
    sources = eff.get("_managed_sources", {})
    g_src = sources.get("google_client_id", "none")
    m_src = sources.get("microsoft_client_id", "none")
    return {
        "google_managed": g_src in {"env", "managed_file"},
        "google_source": g_src,
        "google_client_id": str(eff.get("google_client_id") or "").strip(),
        "microsoft_managed": m_src in {"env", "managed_file"},
        "microsoft_source": m_src,
        "microsoft_client_id": str(eff.get("microsoft_client_id") or "").strip(),
        "microsoft_tenant_id": str(eff.get("microsoft_tenant_id") or "organizations").strip() or "organizations",
        "managed_file": eff.get("_managed_file", ""),
    }
