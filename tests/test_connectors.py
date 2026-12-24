"""Tests for Google Workspace & Microsoft 365 federated search connectors."""

from __future__ import annotations

import json
import os
import stat
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from cli.main import main as cli_main
from sift.connectors.base import OAuthManager, TokenStore, generate_pkce_pair
from sift.connectors.google_workspace import search_google_workspace
from sift.connectors.microsoft365 import search_microsoft365
from sift.db import Database
from sift.embeddings import EmbeddingEngine
from sift.indexer import Indexer
from sift.sample_data import create_sample_workspace
from sift.search import run_search
from sift.server import create_app


def _make_oauth(tmp_path: Path, *, google: bool = False, microsoft: bool = False) -> OAuthManager:
    store = TokenStore(tmp_path / "tokens.json")
    future = time.time() + 3600
    if google:
        store.set("google", {"access_token": "g-tok", "refresh_token": "g-ref", "expires_at": future, "account": "alice@company.com"})
    if microsoft:
        store.set("microsoft", {"access_token": "m-tok", "refresh_token": "m-ref", "expires_at": future, "account": "alice@corp.onmicrosoft.com"})
    return OAuthManager(store=store)


def test_pkce_and_token_store_permissions(tmp_path: Path):
    verifier, challenge = generate_pkce_pair()
    assert len(verifier) >= 43
    assert verifier != challenge

    store = TokenStore(tmp_path / "tokens.json")
    store.set("google", {"access_token": "secret", "expires_at": time.time() + 3600})
    assert store.get("google")["access_token"] == "secret"
    if os.name != "nt":
        mode = stat.S_IMODE(store.path.stat().st_mode)
        assert mode == 0o600
    store.delete("google")
    assert store.get("google") is None


def test_token_auto_refresh(tmp_path: Path):
    store = TokenStore(tmp_path / "tokens.json")
    store.set("google", {"access_token": "expired", "refresh_token": "ref-123", "expires_at": time.time() - 10})
    oauth = OAuthManager(store=store)
    with patch("sift.connectors.base.http_post_form", return_value={"access_token": "fresh-tok", "expires_in": 3600}) as mock_post:
        tok = oauth.get_valid_access_token("google", token_url="https://oauth2.googleapis.com/token", client_id="cid")
        assert tok == "fresh-tok"
        assert mock_post.called
        assert store.get("google")["access_token"] == "fresh-tok"


def test_google_workspace_search_and_partial_isolation(tmp_path: Path):
    oauth = _make_oauth(tmp_path, google=True)
    settings = {
        "google_client_id": "cid",
        "google_enable_gmail": True,
        "google_enable_drive": True,
        "google_enable_chat": True,
    }

    def fake_get(url: str, headers=None, timeout=10.0):
        if "gmail.googleapis.com/gmail/v1/users/me/messages?" in url:
            return {"messages": [{"id": "m1"}]}
        if "gmail.googleapis.com/gmail/v1/users/me/messages/m1" in url:
            return {
                "id": "m1",
                "threadId": "t1",
                "snippet": "Please approve the Q4 budget proposal",
                "internalDate": str(int(time.time() * 1000)),
                "payload": {"headers": [{"name": "Subject", "value": "Q4 Budget Proposal"}, {"name": "From", "value": "cfo@company.com"}]},
            }
        if "drive/v3/files" in url:
            return {
                "files": [
                    {
                        "id": "d1",
                        "name": "Q4 Budget Sheet",
                        "mimeType": "application/vnd.google-apps.spreadsheet",
                        "modifiedTime": "2026-12-20T10:00:00Z",
                        "webViewLink": "https://docs.google.com/spreadsheets/d/d1",
                        "owners": [{"displayName": "Finance"}],
                    }
                ]
            }
        if "chat.googleapis.com/v1/spaces" in url:
            raise RuntimeError("HTTP 403: Google Chat API not enabled")
        return {}

    with patch("sift.connectors.google_workspace.http_get_json", side_effect=fake_get):
        hits, notes = search_google_workspace(oauth, settings, "budget", requested_sources={"gmail", "gdrive", "gchat"})
        sources = {h["source"] for h in hits}
        assert sources == {"gmail", "gdrive"}
        assert any("gchat search skipped" in n for n in notes)


def test_microsoft365_search_separate_teams_call_and_fallback(tmp_path: Path):
    oauth = _make_oauth(tmp_path, microsoft=True)
    settings = {
        "microsoft_client_id": "mid",
        "microsoft_tenant_id": "organizations",
        "microsoft_enable_mail": True,
        "microsoft_enable_files": True,
        "microsoft_enable_teams": True,
    }

    entity_calls = []

    def fake_post(url: str, payload: dict, headers=None, timeout=14.0):
        etype = payload["requests"][0]["entityTypes"][0]
        entity_calls.append(etype)
        if etype == "message":
            raise RuntimeError("403 search endpoint disabled")
        if etype == "driveItem":
            return {
                "value": [
                    {
                        "hitsContainers": [
                            {
                                "hits": [
                                    {
                                        "hitId": "od1",
                                        "summary": "Budget deck slides",
                                        "resource": {
                                            "id": "od1",
                                            "name": "Budget.pptx",
                                            "webUrl": "https://contoso.sharepoint.com/Budget.pptx",
                                            "lastModifiedDateTime": "2026-12-21T10:00:00Z",
                                            "size": 1024,
                                        },
                                    }
                                ]
                            }
                        ]
                    }
                ]
            }
        if etype == "chatMessage":
            return {
                "value": [
                    {
                        "hitsContainers": [
                            {
                                "hits": [
                                    {
                                        "hitId": "tm1",
                                        "summary": "Can you share the budget numbers?",
                                        "resource": {
                                            "id": "tm1",
                                            "from": {"user": {"displayName": "Bob"}},
                                            "body": {"content": "<p>Can you share the <b>budget</b> numbers?</p>"},
                                            "createdDateTime": "2026-12-22T09:00:00Z",
                                            "webUrl": "https://teams.microsoft.com/l/message/tm1",
                                        },
                                    }
                                ]
                            }
                        ]
                    }
                ]
            }
        return {}

    def fake_get(url: str, headers=None, timeout=12.0):
        assert "/me/messages?" in url
        return {
            "value": [
                {
                    "id": "om1",
                    "subject": "FY26 Budget Review",
                    "bodyPreview": "Attached budget review spreadsheet",
                    "from": {"emailAddress": {"name": "Finance Team", "address": "fin@corp.com"}},
                    "receivedDateTime": "2026-12-22T12:00:00Z",
                    "webLink": "https://outlook.office.com/mail/id/om1",
                }
            ]
        }

    with patch("sift.connectors.microsoft365.http_post_json", side_effect=fake_post), \
         patch("sift.connectors.microsoft365.http_get_json", side_effect=fake_get):
        hits, notes = search_microsoft365(oauth, settings, "budget", requested_sources={"outlook", "onedrive", "teams"})
        assert notes == []
        assert "chatMessage" in entity_calls
        assert {h["source"] for h in hits} == {"outlook", "onedrive", "teams"}
        teams_hit = next(h for h in hits if h["source"] == "teams")
        assert "<b>" not in teams_hit["snippet"]


def test_federated_search_api_and_cli(tmp_path: Path, capsys, monkeypatch):
    monkeypatch.setenv("SIFT_DATA_DIR", str(tmp_path / "data"))
    app = create_app(db_path=tmp_path / "fed.db", start_services=False)
    client = TestClient(app)

    # Secrets masked in settings API
    r = client.put(
        "/api/settings",
        json={
            "google_client_id": "g-client.apps.googleusercontent.com",
            "google_client_secret": "g-secret-4321",
            "microsoft_client_id": "m-client-id",
            "microsoft_client_secret": "m-secret-9876",
        },
    )
    assert r.status_code == 200
    assert r.json()["settings"]["google_client_secret"] == "••••4321"
    assert r.json()["settings"]["microsoft_client_secret"] == "••••9876"

    # Connectors status
    cs = client.get("/api/connectors/status").json()
    assert cs["google"]["configured"] is True
    assert cs["microsoft"]["configured"] is True

    # Federated search merges local + mocked Google Chat + Outlook Mail
    app.state.oauth.store.set("google", {"access_token": "gt", "expires_at": time.time() + 3600, "account": "me@work.com"})
    fake_g_hit = {
        "id": "gchat:1",
        "source": "gchat",
        "source_label": "Google Chat",
        "is_remote": True,
        "web_url": "https://mail.google.com/chat/u/0/#chat/space/1",
        "name": "Engineering — Priya",
        "category": "chat",
        "bucket": "chat",
        "size": 0,
        "modified_at": time.time(),
        "snippet": "Let's finalize the budget forecast today",
        "sender": "Priya",
        "score": 88.0,
        "reasons": ["Google Chat", "Chat"],
        "metadata": {},
        "has_thumbnail": False,
    }
    with patch("sift.search.search_google_workspace", return_value=([fake_g_hit], [])):
        sr = client.get("/api/search", params={"q": "budget", "bucket": "chat", "sources": "local,google"}).json()
        assert sr["total"] == 1
        assert sr["results"][0]["source"] == "gchat"
        assert "gchat" in sr["sources_used"]

    # CLI connectors status
    assert cli_main(["--data-dir", str(tmp_path / "data"), "connectors", "status"]) == 0
    cli_status = json.loads(capsys.readouterr().out)
    assert "google" in cli_status and "microsoft" in cli_status
