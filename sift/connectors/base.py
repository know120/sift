"""Shared OAuth 2.0 PKCE loopback flow, secure token store, and HTTP helpers for workspace connectors."""

from __future__ import annotations

import base64
import hashlib
import html
import http.server
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..config import get_data_dir

REMOTE_SOURCE_LABELS: dict[str, str] = {
    "local": "Local",
    "gmail": "Gmail",
    "gchat": "Google Chat",
    "gdrive": "Google Drive",
    "outlook": "Outlook Mail",
    "teams": "Teams Chat",
    "onedrive": "OneDrive / SharePoint",
}

ALL_REMOTE_SOURCES: tuple[str, ...] = ("gmail", "gchat", "gdrive", "outlook", "teams", "onedrive")

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def strip_html(text: str) -> str:
    if not text:
        return ""
    unescaped = html.unescape(text)
    cleaned = _HTML_TAG_RE.sub(" ", unescaped)
    return _WS_RE.sub(" ", cleaned).strip()


def parse_iso_timestamp(raw: str | None) -> float:
    if not raw:
        return time.time()
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return time.time()


def http_get_json(url: str, headers: dict[str, str] | None = None, timeout: float = 12.0) -> dict[str, Any]:
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def http_post_json(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str] | None = None,
    timeout: float = 14.0,
) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", **(headers or {})},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def http_post_form(
    url: str,
    form_data: dict[str, str],
    headers: dict[str, str] | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    body = urllib.parse.urlencode(form_data).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded", **(headers or {})},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def format_http_error(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        try:
            body = exc.read().decode("utf-8", errors="ignore")[:240]
            data = json.loads(body)
            msg = (
                (data.get("error") or {}).get("message")
                if isinstance(data.get("error"), dict)
                else (data.get("error_description") or data.get("error"))
            )
            if msg:
                return f"HTTP {exc.code}: {msg}"
        except Exception:
            pass
        return f"HTTP {exc.code}: {exc.reason}"
    return str(exc)


def generate_pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def normalize_remote_hit(
    *,
    source: str,
    item_id: str,
    name: str,
    category: str,
    snippet: str,
    web_url: str,
    modified_at: float,
    score: float,
    sender: str = "",
    location: str = "",
    size: int = 0,
    ext: str = "",
    mime_type: str = "",
    metadata: dict[str, Any] | None = None,
    reasons: list[str] | None = None,
) -> dict[str, Any]:
    source_label = REMOTE_SOURCE_LABELS.get(source, source.title())
    meta = dict(metadata or {})
    if sender:
        meta["sender"] = sender
    if location:
        meta["relative_path"] = location
    return {
        "id": f"{source}:{item_id}",
        "raw_id": item_id,
        "source": source,
        "source_label": source_label,
        "is_remote": True,
        "web_url": web_url,
        "folder_id": None,
        "folder_label": source_label,
        "folder_path": location or source_label,
        "path": web_url or location or source_label,
        "name": name or "(Untitled)",
        "ext": ext,
        "category": category,
        "bucket": "mail" if category == "mail" else ("chat" if category == "chat" else ("document" if category == "document" else "other")),
        "size": max(0, int(size)),
        "modified_at": modified_at,
        "mime_type": mime_type or f"application/x-sift-{source}",
        "summary": snippet,
        "ai_description": "",
        "snippet": snippet,
        "sender": sender,
        "score": round(max(10.0, min(98.0, float(score))), 1),
        "reasons": reasons or [source_label],
        "match_note": "",
        "metadata": meta,
        "has_thumbnail": False,
    }


def lexical_match_score(query: str, *fields: str, base: float = 42.0) -> float:
    """Compute a clean 0..96 relevance score for federated cloud results."""
    q_tokens = [t for t in re.findall(r"[a-z0-9]+", (query or "").lower()) if len(t) >= 2]
    if not q_tokens:
        return base
    combined = " ".join(f.lower() for f in fields if f)
    if not combined:
        return base
    hits = sum(1 for t in q_tokens if t in combined)
    ratio = hits / len(q_tokens)
    title_bonus = 0.0
    if fields and fields[0]:
        first_low = fields[0].lower()
        title_hits = sum(1 for t in q_tokens if t in first_low)
        title_bonus = (title_hits / len(q_tokens)) * 18.0
    phrase_bonus = 10.0 if (query.lower().strip() in combined) else 0.0
    return min(96.0, max(24.0, base + ratio * 32.0 + title_bonus + phrase_bonus))


class TokenStore:
    """Persistent JSON token store saved under Sift's local data directory with 0600 perms."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (get_data_dir() / "tokens.json")
        self._lock = threading.RLock()

    def _read_all(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _write_all(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def get(self, provider: str) -> dict[str, Any] | None:
        with self._lock:
            val = self._read_all().get(provider)
            return dict(val) if isinstance(val, dict) else None

    def set(self, provider: str, token_data: dict[str, Any]) -> None:
        with self._lock:
            all_data = self._read_all()
            all_data[provider] = token_data
            self._write_all(all_data)

    def delete(self, provider: str) -> None:
        with self._lock:
            all_data = self._read_all()
            if provider in all_data:
                del all_data[provider]
                self._write_all(all_data)


class OAuthManager:
    """Manages interactive loopback OAuth 2.0 PKCE flows and token refreshes for Google & Microsoft."""

    def __init__(self, store: TokenStore | None = None) -> None:
        self.store = store or TokenStore()
        self._lock = threading.Lock()
        self._auth_states: dict[str, dict[str, Any]] = {
            "google": {"state": "idle", "auth_url": "", "error": "", "account": ""},
            "microsoft": {"state": "idle", "auth_url": "", "error": "", "account": ""},
        }

    def auth_state(self, provider: str) -> dict[str, Any]:
        with self._lock:
            return dict(self._auth_states.get(provider, {"state": "idle", "auth_url": "", "error": "", "account": ""}))

    def disconnect(self, provider: str) -> None:
        self.store.delete(provider)
        with self._lock:
            self._auth_states[provider] = {"state": "idle", "auth_url": "", "error": "", "account": ""}

    def get_valid_access_token(
        self,
        provider: str,
        *,
        token_url: str,
        client_id: str,
        client_secret: str = "",
        scopes: list[str] | None = None,
    ) -> str | None:
        tok = self.store.get(provider)
        if not tok:
            return None
        access = tok.get("access_token")
        expires_at = float(tok.get("expires_at") or 0)
        if access and time.time() < expires_at - 90:
            return str(access)

        refresh = tok.get("refresh_token")
        if not refresh or not client_id:
            return None

        form = {
            "grant_type": "refresh_token",
            "refresh_token": str(refresh),
            "client_id": client_id,
        }
        if client_secret:
            form["client_secret"] = client_secret
        if scopes and provider == "microsoft":
            form["scope"] = " ".join(scopes)

        try:
            refreshed = http_post_form(token_url, form, timeout=15.0)
            merged = dict(tok)
            merged["access_token"] = refreshed["access_token"]
            if refreshed.get("refresh_token"):
                merged["refresh_token"] = refreshed["refresh_token"]
            merged["expires_at"] = time.time() + int(refreshed.get("expires_in", 3600))
            self.store.set(provider, merged)
            return str(merged["access_token"])
        except Exception:
            return None

    def start_pkce_flow(
        self,
        provider: str,
        *,
        authorize_url: str,
        token_url: str,
        client_id: str,
        scopes: list[str],
        client_secret: str = "",
        extra_auth_params: dict[str, str] | None = None,
        redirect_port: int = 8766,
        open_browser: bool = True,
        profile_fetcher: Any = None,
    ) -> dict[str, Any]:
        """Start a localhost loopback OAuth 2.0 PKCE flow in a background thread."""
        if not client_id.strip():
            raise ValueError(f"Please set the {provider.title()} OAuth Client ID first.")

        state_token = secrets.token_urlsafe(24)
        verifier, challenge = generate_pkce_pair()

        # Bind loopback callback server synchronously so redirect_uri is known immediately.
        server_box: dict[str, Any] = {}
        try:
            callback_server = http.server.HTTPServer(("127.0.0.1", redirect_port), _make_callback_handler(state_token, server_box))
        except OSError:
            callback_server = http.server.HTTPServer(("127.0.0.1", 0), _make_callback_handler(state_token, server_box))
        callback_server.timeout = 180.0
        actual_port = callback_server.server_address[1]
        redirect_uri = f"http://127.0.0.1:{actual_port}/callback"

        params = {
            "client_id": client_id.strip(),
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "scope": " ".join(scopes),
            "state": state_token,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        if extra_auth_params:
            params.update(extra_auth_params)
        auth_url = f"{authorize_url}?{urllib.parse.urlencode(params)}"

        with self._lock:
            self._auth_states[provider] = {
                "state": "pending",
                "auth_url": auth_url,
                "redirect_uri": redirect_uri,
                "error": "",
                "account": "",
            }

        def _wait_and_exchange() -> None:
            try:
                callback_server.handle_request()
                callback_server.server_close()

                if server_box.get("error"):
                    raise RuntimeError(str(server_box["error"]))
                code = server_box.get("code")
                if not code:
                    raise RuntimeError("Sign-in timed out or was cancelled.")

                form = {
                    "grant_type": "authorization_code",
                    "code": str(code),
                    "redirect_uri": redirect_uri,
                    "client_id": client_id.strip(),
                    "code_verifier": verifier,
                }
                if client_secret:
                    form["client_secret"] = client_secret.strip()

                token_resp = http_post_form(token_url, form, timeout=20.0)
                if "access_token" not in token_resp:
                    raise RuntimeError(f"Token response missing access_token: {token_resp}")

                stored: dict[str, Any] = {
                    "access_token": token_resp["access_token"],
                    "refresh_token": token_resp.get("refresh_token", ""),
                    "expires_at": time.time() + int(token_resp.get("expires_in", 3600)),
                    "scope": token_resp.get("scope", " ".join(scopes)),
                    "connected_at": time.time(),
                    "account": "",
                    "display_name": "",
                }

                if profile_fetcher is not None:
                    try:
                        info = profile_fetcher(stored["access_token"])
                        stored["account"] = info.get("email", "")
                        stored["display_name"] = info.get("name", "")
                    except Exception:
                        pass

                self.store.set(provider, stored)
                with self._lock:
                    self._auth_states[provider] = {
                        "state": "connected",
                        "auth_url": "",
                        "error": "",
                        "account": stored["account"] or stored["display_name"] or "Connected",
                    }
            except Exception as exc:
                try:
                    callback_server.server_close()
                except Exception:
                    pass
                with self._lock:
                    self._auth_states[provider] = {
                        "state": "error",
                        "auth_url": "",
                        "error": format_http_error(exc),
                        "account": "",
                    }

        threading.Thread(target=_wait_and_exchange, daemon=True, name=f"sift-oauth-{provider}").start()
        if open_browser:
            try:
                webbrowser.open(auth_url)
            except Exception:
                pass
        return self.auth_state(provider)


def _make_callback_handler(expected_state: str, box: dict[str, Any]):
    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(parsed.query)
            err = (qs.get("error_description") or qs.get("error") or [""])[0]
            got_state = (qs.get("state") or [""])[0]
            code = (qs.get("code") or [""])[0]

            if err:
                box["error"] = err
                msg = f"Sign-in failed: {html.escape(err)}"
                status = 400
            elif got_state != expected_state:
                box["error"] = "OAuth state mismatch."
                msg = "Sign-in failed: state verification mismatch."
                status = 400
            elif not code:
                box["error"] = "Missing authorization code."
                msg = "Sign-in failed: missing authorization code."
                status = 400
            else:
                box["code"] = code
                msg = "You're connected to Sift! You can close this tab and return to the app."
                status = 200

            page = (
                "<!doctype html><html><head><meta charset='utf-8'><title>Sift Sign-in</title>"
                "<style>body{font-family:system-ui,sans-serif;background:#f6f5f1;color:#1a1917;"
                "display:grid;place-items:center;min-height:100vh;margin:0}"
                ".card{background:#fff;padding:28px 34px;border-radius:14px;border:1px solid #dfdcd4;"
                "max-width:460px;text-align:center;box-shadow:0 6px 20px rgba(0,0,0,.06)}"
                "h1{font-size:19px;margin:0 0 8px;color:#1d5b5e}p{margin:0;color:#5e5b54;line-height:1.5}</style>"
                f"</head><body><div class='card'><h1>Sift</h1><p>{msg}</p></div></body></html>"
            ).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)

        def log_message(self, format: str, *args: Any) -> None:
            return

    return _Handler
