"""Microsoft 365 (Work/School Account) connector via Microsoft Graph Search API."""

from __future__ import annotations

import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from .base import (
    OAuthManager,
    format_http_error,
    http_get_json,
    http_post_json,
    lexical_match_score,
    normalize_remote_hit,
    parse_iso_timestamp,
    strip_html,
)
from .managed_config import resolve_connector_settings


def _tenant(settings: dict[str, Any]) -> str:
    eff = resolve_connector_settings(settings)
    return str(eff.get("microsoft_tenant_id") or "organizations").strip() or "organizations"


def microsoft_authorize_url(settings: dict[str, Any]) -> str:
    return f"https://login.microsoftonline.com/{_tenant(settings)}/oauth2/v2.0/authorize"


def microsoft_token_url(settings: dict[str, Any]) -> str:
    return f"https://login.microsoftonline.com/{_tenant(settings)}/oauth2/v2.0/token"


def microsoft_scopes(settings: dict[str, Any]) -> list[str]:
    eff = resolve_connector_settings(settings)
    scopes = ["offline_access", "User.Read"]
    if eff.get("microsoft_enable_mail", True):
        scopes.append("Mail.Read")
    if eff.get("microsoft_enable_files", True):
        scopes.extend(["Files.Read.All", "Sites.Read.All"])
    if eff.get("microsoft_enable_teams", True):
        scopes.extend(["Chat.Read", "ChannelMessage.Read.All"])
    return scopes


def fetch_microsoft_profile(access_token: str) -> dict[str, str]:
    data = http_get_json(
        "https://graph.microsoft.com/v1.0/me?$select=displayName,mail,userPrincipalName",
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=10.0,
    )
    email = str(data.get("mail") or data.get("userPrincipalName") or "")
    return {"email": email, "name": str(data.get("displayName") or email)}


def get_microsoft_token(oauth: OAuthManager, settings: dict[str, Any]) -> str | None:
    eff = resolve_connector_settings(settings)
    return oauth.get_valid_access_token(
        "microsoft",
        token_url=microsoft_token_url(eff),
        client_id=str(eff.get("microsoft_client_id") or "").strip(),
        client_secret=str(eff.get("microsoft_client_secret") or "").strip(),
        scopes=microsoft_scopes(eff),
    )


def test_microsoft_connection(oauth: OAuthManager, settings: dict[str, Any]) -> tuple[bool, str]:
    token = get_microsoft_token(oauth, settings)
    if not token:
        return False, "Not signed in to Microsoft 365 (or token expired)."
    try:
        info = fetch_microsoft_profile(token)
        acct = info.get("email") or info.get("name") or "Microsoft 365 account"
        return True, f"Connected as {acct}"
    except Exception as exc:
        return False, format_http_error(exc)


def _graph_search_query(token: str, entity_type: str, query: str, limit: int) -> list[dict[str, Any]]:
    payload = {
        "requests": [
            {
                "entityTypes": [entity_type],
                "query": {"queryString": query},
                "from": 0,
                "size": max(1, min(limit, 20)),
            }
        ]
    }
    data = http_post_json(
        "https://graph.microsoft.com/v1.0/search/query",
        payload,
        headers={"Authorization": f"Bearer {token}"},
        timeout=14.0,
    )
    containers = ((data.get("value") or [{}])[0].get("hitsContainers") or [{}])
    return containers[0].get("hits") or []


def _search_outlook(token: str, query: str, limit: int) -> list[dict[str, Any]]:
    try:
        raw_hits = _graph_search_query(token, "message", query, limit)
    except Exception:
        # Fallback for tenants or personal mailboxes where /search/query isn't allowed
        params = urllib.parse.urlencode(
            {
                "$search": f'"{query}"',
                "$top": max(1, min(limit, 15)),
                "$select": "id,subject,bodyPreview,from,receivedDateTime,webLink,hasAttachments",
            }
        )
        data = http_get_json(
            f"https://graph.microsoft.com/v1.0/me/messages?{params}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=12.0,
        )
        raw_hits = [{"hitId": m.get("id", ""), "summary": m.get("bodyPreview", ""), "resource": m} for m in (data.get("value") or [])]

    hits: list[dict[str, Any]] = []
    for h in raw_hits:
        res = h.get("resource") or {}
        mid = str(res.get("id") or h.get("hitId") or "")
        subject = str(res.get("subject") or "(No subject)")
        sender_obj = (res.get("from") or {}).get("emailAddress") or {}
        sender = sender_obj.get("name") or sender_obj.get("address") or ""
        snippet = strip_html(h.get("summary") or res.get("bodyPreview") or "")
        web_url = str(res.get("webLink") or "https://outlook.office.com/mail/")
        score = lexical_match_score(query, subject, snippet, sender, base=46.0)
        hits.append(
            normalize_remote_hit(
                source="outlook",
                item_id=mid,
                name=subject,
                category="mail",
                snippet=snippet,
                web_url=web_url,
                modified_at=parse_iso_timestamp(res.get("receivedDateTime")),
                score=score,
                sender=sender,
                location=f"From: {sender}" if sender else "Outlook Mail",
                ext=".email",
                mime_type="message/rfc822",
                metadata={"has_attachments": bool(res.get("hasAttachments"))},
                reasons=["Outlook", "Mail"],
            )
        )
    return hits


def _search_onedrive(token: str, query: str, limit: int) -> list[dict[str, Any]]:
    raw_hits = _graph_search_query(token, "driveItem", query, limit)
    hits: list[dict[str, Any]] = []
    for h in raw_hits:
        res = h.get("resource") or {}
        fid = str(res.get("id") or h.get("hitId") or "")
        name = str(res.get("name") or "(Untitled)")
        web_url = str(res.get("webUrl") or "")
        snippet = strip_html(h.get("summary") or "")
        parent_ref = res.get("parentReference") or {}
        location = str(parent_ref.get("path") or "OneDrive / SharePoint")
        created_by = ((res.get("createdBy") or {}).get("user") or {}).get("displayName") or ""
        mime = ((res.get("file") or {}).get("mimeType") or "")
        ext = f".{name.rsplit('.', 1)[-1].lower()}" if "." in name else ""
        cat = "image" if mime.startswith("image/") else "document"
        score = lexical_match_score(query, name, snippet, created_by, base=45.0)
        hits.append(
            normalize_remote_hit(
                source="onedrive",
                item_id=fid,
                name=name,
                category=cat,
                snippet=snippet or f"OneDrive / SharePoint file ({location})",
                web_url=web_url,
                modified_at=parse_iso_timestamp(res.get("lastModifiedDateTime")),
                score=score,
                sender=created_by,
                location=location,
                size=int(res.get("size") or 0),
                ext=ext,
                mime_type=mime,
                reasons=["OneDrive", "Cloud file"],
            )
        )
    return hits


def _search_teams(token: str, query: str, limit: int) -> list[dict[str, Any]]:
    # Note: Microsoft Search API requires `chatMessage` to be queried alone.
    raw_hits = _graph_search_query(token, "chatMessage", query, limit)
    hits: list[dict[str, Any]] = []
    for h in raw_hits:
        res = h.get("resource") or {}
        mid = str(res.get("id") or h.get("hitId") or "")
        from_user = ((res.get("from") or {}).get("user") or {})
        sender = str(from_user.get("displayName") or "Teams user")
        body_text = strip_html((res.get("body") or {}).get("content") or h.get("summary") or "")
        subject = str(res.get("subject") or "")
        web_url = str(res.get("webUrl") or "https://teams.microsoft.com/")
        title = subject if subject else f"Teams message from {sender}"
        score = lexical_match_score(query, title, body_text, sender, base=44.0)
        hits.append(
            normalize_remote_hit(
                source="teams",
                item_id=mid,
                name=title,
                category="chat",
                snippet=body_text[:300],
                web_url=web_url,
                modified_at=parse_iso_timestamp(res.get("createdDateTime")),
                score=score,
                sender=sender,
                location=f"Microsoft Teams · {sender}",
                ext=".chat",
                mime_type="application/x-microsoft-teams",
                reasons=["Teams", "Chat"],
            )
        )
    return hits


def search_microsoft365(
    oauth: OAuthManager,
    settings: dict[str, Any],
    query: str,
    *,
    requested_sources: set[str],
    limit: int = 12,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Run enabled Microsoft 365 federated searches and isolate per-service errors."""
    wanted = requested_sources & {"outlook", "onedrive", "teams"}
    if not wanted or not query.strip():
        return [], []

    eff = resolve_connector_settings(settings)
    token = get_microsoft_token(oauth, eff)
    if not token:
        return [], []

    tasks: dict[str, Any] = {}
    if "outlook" in wanted and eff.get("microsoft_enable_mail", True):
        tasks["outlook"] = lambda: _search_outlook(token, query, limit)
    if "onedrive" in wanted and eff.get("microsoft_enable_files", True):
        tasks["onedrive"] = lambda: _search_onedrive(token, query, limit)
    if "teams" in wanted and eff.get("microsoft_enable_teams", True):
        tasks["teams"] = lambda: _search_teams(token, query, limit)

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
