"""Tests for Sift CLI (cli/) and native PySide6 desktop GUI (desktop/)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from cli.main import main as cli_main


def test_cli_end_to_end(tmp_path: Path, capsys, monkeypatch):
    data_dir = str(tmp_path / "cli_data")
    monkeypatch.setenv("SIFT_DATA_DIR", data_dir)

    # Create sample workspace & index
    assert cli_main(["folders", "sample"]) == 0
    out = capsys.readouterr().out
    assert "Indexed" in out

    # List folders as JSON
    assert cli_main(["folders", "list", "--json"]) == 0
    folders = json.loads(capsys.readouterr().out)
    assert len(folders) == 1
    assert folders[0]["label"] == "Sample Files"

    # Search with JSON output
    assert cli_main(["search", "blue revenue chart screenshot", "--json"]) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["total"] >= 1
    top = res["results"][0]
    assert top["name"] == "revenue_chart_screenshot.png"

    # Shorthand search (no explicit `search` subcommand) + --paths
    assert cli_main(["jwt auth middleware", "--paths"]) == 0
    paths_out = capsys.readouterr().out.strip().splitlines()
    assert any(p.endswith("jwt_auth_middleware.py") for p in paths_out)

    # File info
    assert cli_main(["info", str(top["id"]), "--json"]) == 0
    info = json.loads(capsys.readouterr().out)
    assert info["metadata"]["width"] == 1280

    # Config set & mask secrets
    assert cli_main(["config", "set", "gemini_api_key", "supersecret9876"]) == 0
    assert "••••9876" in capsys.readouterr().out
    assert cli_main(["config", "show"]) == 0
    cfg = json.loads(capsys.readouterr().out)
    assert cfg["gemini_api_key"] == "••••9876"

    # Stats
    assert cli_main(["stats", "--json"]) == 0
    stats = json.loads(capsys.readouterr().out)
    assert stats["stats"]["total_files"] >= 10


def test_pyside6_desktop_offscreen(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("SIFT_DATA_DIR", str(tmp_path / "qt_data"))

    PySide6 = pytest.importorskip("PySide6")
    assert PySide6 is not None

    from PySide6.QtWidgets import QApplication

    from desktop.app import SiftDesktopWindow
    from sift.sample_data import create_sample_workspace

    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "desktop.db"
    win = SiftDesktopWindow(db_path=db_path, theme="light", start_watcher=False)

    # Index sample workspace into desktop DB
    sample_dir = create_sample_workspace(tmp_path / "sample_ws")
    fo = win.db.add_folder(str(sample_dir), label="Sample Files")
    win.indexer.index_folder_sync(int(fo["id"]))
    win._refresh_header_and_folders()

    # Search and verify preview populates
    win.search_input.setText("blue revenue chart screenshot")
    win.run_search_now()
    assert len(win.results) >= 1
    assert win.results[0]["name"] == "revenue_chart_screenshot.png"
    assert win.pv_title.text() == "revenue_chart_screenshot.png"
    assert "white" in win.pv_palette_row.text()

    # Switch bucket filter & theme cleanly
    win._set_bucket("document")
    assert all(r["category"] == "document" for r in win.results)
    win._set_bucket("all")
    win._toggle_theme()
    assert win.theme == "dark"

    win.close()
    app.processEvents()
