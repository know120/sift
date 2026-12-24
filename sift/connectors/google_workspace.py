"""Google Workspace (Work Account) connector: Gmail, Google Drive, and Google Chat."""

from __future__ import annotations

import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime
from typing import Any

from .base import (
    OAuthManager,
    format_http_error,
    http_get_json,
    lexical_match_score,
    normalize_remote_hit,
    parse_iso_timestamp,
    strip_html,
)
from .managed_config import resolve_connector_settings

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"


def google_scopes(settings: dict[str, Any]) -> list[str]:
    eff = resolve_connector_settings(settings)
    scopes = ["openid", "email", "profile"]
    if eff.get("google_enable_gmail", True):
        scopes.append("https://www.googleapis.com/auth/gmail.readonly")
    if eff.get("google_enable_drive", True):
        scopes.append("https://www.googleapis.com/auth/drive.readonly")
    if eff.get("google_enable_chat", True):
        scopes.append("https://www.googleapis.com/auth/chat.spaces.readonly")
        scopes.append("https://www.googleapis.com/auth/chat.messages.readonly")
    return scopes


def fetch_google_profile(access_token: str) -> dict[str, str]:
    data = http_get_json(
        "https://openidconnect.googleapis.com/v1/userinfo",
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=10.0,
    )
    return {
        "email": str(data.get("email") or ""),
        "name": str(data.get("name") or data.get("email") or ""),
    }


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def get_google_token(oauth: OAuthManager, settings: dict[str, Any]) -> str | None:
    eff = resolve_connector_settings(settings)
    return oauth.get_valid_access_token(
        "google",
        token_url=GOOGLE_TOKEN_URL,
        client_id=str(eff.get("google_client_id") or "").strip(),
        client_secret=str(eff.get("google_client_secret") or "").strip(),
        scopes=google_scopes(eff),
    )


def test_google_connection(oauth: OAuthManager, settings: dict[str, Any]) -> tuple[bool, str]:
    token = get_google_token(oauth, settings)
    if not token:
        return False, "Not signed in to Google Workspace (or token expired)."
    try:
        info = fetch_google_profile(token)
        acct = info.get("email") or info.get("name") or "Google Workspace account"
        return True, f"Connected as {acct}"
    except Exception as exc:
        return False, format_http_error(exc)


def _search_gmail(token: str, query: str, limit: int) -> list[dict[str, Any]]:
    headers = _auth_header(token)
    params = urllib.parse.urlencode({"q": query, "maxResults": max(1, min(limit, 15))})
    listing = http_get_json(f"https://gmail.googleapis.com/gmail/v1/users/me/messages?{params}", headers=headers, timeout=12.0)
    msgs = listing.get("messages") or []
    if not msgs:
        return []

    def _fetch_one(ref: dict[str, Any]) -> dict[str, Any] | None:
        mid = ref.get("id")
        if not mid:
            return None
        meta_qs = urllib.parse.urlencode(
            [("format", "metadata"), ("metadataHeaders", "Subject"), ("metadataHeaders", "From"), ("metadataHeaders", "Date")]
        )
        m = http_get_json(
            f"https://gmail.googleapis.com/gmail/v1/users/me/messages/{urllib.parse.quote(str(mid))}?{meta_qs}",
            headers=headers,
            timeout=10.0,
        )
        hdrs = {h.get("name", "").lower(): h.get("value", "") for h in (m.get("payload", {}).get("headers") or [])}
        subject = hdrs.get("subject") or "(No subject)"
        sender = hdrs.get("from") or ""
        snippet = strip_html(m.get("snippet") or "")
        thread_id = m.get("threadId") or mid
        internal_ms = m.get("internalDate")
        ts = float(internal_ms) / 1000.0 if internal_ms else None
        if ts is None and hdrs.get("date"):
            try:
                ts = parsedate_to_datetime(hdrs["date"]).timestamp()
            except Exception:
                ts = None
        web_url = f"https://mail.google.com/mail/u/0/#all/{thread_id}"
        score = lexical_match_score(query, subject, snippet, sender, base=46.0)
        return normalize_remote_hit(
            source="gmail",
            item_id=str(mid),
            name=subject,
            category="mail",
            snippet=snippet,
            web_url=web_url,
            modified_at=ts or parse_iso_timestamp(None),
            score=score,
            sender=sender,
            location=f"From: {sender}" if sender else "Gmail",
            size=int(m.get("sizeEstimate") or 0),
            ext=".email",
            mime_type="message/rfc822",
            metadata={"thread_id": thread_id, "labels": m.get("labelIds") or []},
            reasons=["Gmail", "Mail"],
        )

    hits: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=min(6, len(msgs))) as pool:
        for res in pool.map(_fetch_one, msgs):
            if res:
                hits.append(res)
    return hits


def _search_gdrive(token: str, query: str, limit: int) -> list[dict[str, Any]]:
    headers = _auth_header(token)
    escaped = query.replace("\\", "\\\\").replace("'", "\\'")
    q_expr = f"trashed = false and (fullText contains '{escaped}' or name contains '{escaped}')"
    params = urllib.parse.urlencode(
        {
            "q": q_expr,
            "pageSize": max(1, min(limit, 20)),
            "fields": "files(id,name,mimeType,size,modifiedTime,webViewLink,description,owners(displayName,emailAddress))",
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
        }
    )
    data = http_get_json(f"https://www.googleapis.com/drive/v3/files?{params}", headers=headers, timeout=12.0)
    hits: list[dict[str, Any]] = []
    for f in data.get("files") or []:
        fid = str(f.get("id") or "")
        name = str(f.get("name") or "(Untitled)")
        mime = str(f.get("mimeType") or "")
        owners = f.get("owners") or []
        owner_str = owners[0].get("displayName") or owners[0].get("emailAddress") or "" if owners else ""
        desc = strip_html(f.get("description") or "")
        snippet = desc or f"{mime.replace('application/vnd.google-apps.', 'Google ')} file" + (f" owned by {owner_str}" if owner_str else "")
        web_url = str(f.get("webViewLink") or f"https://drive.google.com/file/d/{fid}/view")
        cat = "image" if mime.startswith("image/") else "document"
        score = lexical_match_score(query, name, snippet, owner_str, base=45.0)
        hits.append(
            normalize_remote_hit(
                source="gdrive",
                item_id=fid,
                name=name,
                category=cat,
                snippet=snippet,
                web_url=web_url,
                modified_at=parse_iso_timestamp(f.get("modifiedTime")),
                score=score,
                sender=owner_str,
                location=f"Google Drive · {owner_str}" if owner_str else "Google Drive",
                size=int(f.get("size") or 0),
                mime_type=mime,
                reasons=["Google Drive", "Cloud file"],
            )
        )
    return hits


def _search_gchat(token: str, query: str, limit: int) -> list[dict[str, Any]]:
    """Search messages across the user's Google Chat spaces (requires Workspace Business/Enterprise)."""
    headers = _auth_header(token)
    q_low = query.lower().strip()
    q_terms = [t for t in q_low.split() if len(t) >= 2]
    if not q_terms:
        return []

    spaces_resp = http_get_json(
        "https://chat.googleapis.com/v1/spaces?pageSize=20",
        headers=headers,
        timeout=10.0,
    )
    spaces = spaces_resp.get("spaces") or []
    if not spaces:
        return []

    def _scan_space(space: dict[str, Any]) -> list[dict[str, Any]]:
        sname = space.get("name") or ""
        if not sname:
            return []
        display = space.get("displayName") or space.get("spaceType") or "Direct message"
        params = urllib.parse.urlencode({"pageSize": 30, "orderBy": "createTime desc"})
        try:
            resp = http_get_json(
                f"https://chat.googleapis.com/v1/{sname}/messages?{params}",
                headers=headers,
                timeout=10.0,
            )
        except Exception:
            return []
        out: list[dict[str, Any]] = []
        for m in resp.get("messages") or []:
            text = strip_html(m.get("text") or m.get("formattedText") or "")
            if not text:
                continue
            low = text.lower()
            if not any(t in low for t in q_terms):
                continue
            msg_name = str(m.get("name") or "")
            msg_id = msg_name.split("/")[-1] if msg_name else display
            sender_obj = m.get("sender") or {}
            sender = sender_obj.get("displayName") or sender_obj.get("name") or "Workspace user"
            space_id = sname.split("/")[-1]
            web_url = f"https://mail.google.com/chat/u/0/#chat/space/{space_id}"
            score = lexical_match_score(query, text, display, sender, base=44.0)
            out.append(
                normalize_remote_hit(
                    source="gchat",
                    item_id=msg_name or msg_id,
                    name=f"{display} — {sender}",
                    category="chat",
                    snippet=text[:300],
                    web_url=web_url,
                    modified_at=parse_iso_timestamp(m.get("createTime")),
                    score=score,
                    sender=sender,
                    location=f"Google Chat · {display}",
                    ext=".chat",
                    mime_type="application/x-google-chat",
                    metadata={"space": sname, "space_name": display},
                    reasons=["Google Chat", "Chat"],
                )
            )
        return out

    all_hits: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=min(5, len(spaces))) as pool:
        for batch in pool.map(_scan_space, spaces[:15]):
            all_hits.extend(batch)
    all_hits.sort(key=lambda h: (h["score"], h["modified_at"]), reverse=True)
    return all_hits[:limit]


def search_google_workspace(
    oauth: OAuthManager,
    settings: dict[str, Any],
    query: str,
    *,
    requested_sources: set[str],
    limit: int = 12,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Run enabled Google Workspace federated searches and isolate per-service errors."""
    wanted = requested_sources & {"gmail", "gdrive", "gchat"}
    if not wanted or not query.strip():
        return [], []

    eff = resolve_connector_settings(settings)
    token = get_google_token(oauth, eff)
    if not token:
        return [], []

    tasks: dict[str, Any] = {}
    if "gmail" in wanted and eff.get("google_enable_gmail", True):
        tasks["gmail"] = lambda: _search_gmail(token, query, limit)
    if "gdrive" in wanted and eff.get("google_enable_drive", True):
        tasks["gdrive"] = lambda: _search_gdrive(token, query, limit)
    if "gchat" in wanted and eff.get("google_enable_chat", True):
        tasks["gchat"] = lambda: _search_gchat(token, query, limit)

    if not tasks:
        return [], []

    hits: list[dict[str, Any]] = []
    notes: list[str] = []
    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        futures = {name: pool.submit(fn) for name, fn in tasks.items()}
        for name, fut in futures.items():
            try:
                hits.extend(fut.result())
            except Exception as exc:
                notes.append(f"{name} search skipped: {format_http_error(exc)}")
    return hits, notes
