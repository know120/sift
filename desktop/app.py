"""Native cross-platform PySide6 desktop GUI for Sift file search."""

from __future__ import annotations

import argparse
import os
import sys
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any

# Ensure repo root is importable when invoked as `python desktop/app.py`
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from desktop.theme import DARK_PALETTE, LIGHT_PALETTE, build_stylesheet
from sift.cloud import (
    cloud_status,
    describe_image_with_cloud,
    summarize_file_with_cloud,
    test_cloud_connection,
)
from sift.config import get_data_dir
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


def _fmt_date(ts: float | None) -> str:
    if not ts:
        return "—"
    return datetime.fromtimestamp(ts).strftime("%b %d, %Y")


def _load_thumb(path_str: str, max_w: int, max_h: int) -> QPixmap | None:
    p = Path(path_str)
    if not p.is_file():
        return None
    pm = QPixmap(str(p))
    if pm.isNull():
        return None
    return pm.scaled(max_w, max_h, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)


def _category_colors(category: str, dark: bool) -> tuple[str, str]:
    if dark:
        mapping = {
            "document": ("#1f2b3a", "#8bb8ee"),
            "code": ("#1a2e30", "#73c8cc"),
            "text": ("#2b2720", "#d6c39d"),
            "image": ("#312029", "#e4a3c2"),
            "mail": ("#352315", "#f6b078"),
            "chat": ("#162f26", "#6ad3ab"),
        }
        return mapping.get(category, ("#24272c", "#a8a69e"))
    mapping = {
        "document": ("#e9eff6", "#245084"),
        "code": ("#e6f0f0", "#1d5b5e"),
        "text": ("#f1ede4", "#6b593a"),
        "image": ("#f3e8ee", "#7c385a"),
        "mail": ("#fdf0e6", "#b54708"),
        "chat": ("#e6f4ee", "#0e6f4d"),
    }
    return mapping.get(category, ("#eeece6", "#5e5b54"))


class DescribeWorker(QThread):
    finished_ok = Signal(str)
    failed = Signal(str)

    def __init__(self, db: Database, embeddings: EmbeddingEngine, file_id: int) -> None:
        super().__init__()
        self.db = db
        self.embeddings = embeddings
        self.file_id = file_id

    def run(self) -> None:
        try:
            settings = self.db.get_settings()
            record = self.db.get_file(self.file_id)
            if not record:
                self.failed.emit("File not found.")
                return
            src = Path(record["path"])
            if not src.is_file():
                self.failed.emit("File no longer exists on disk.")
                return
            if record["category"] == "image":
                desc = describe_image_with_cloud(src, settings)
            else:
                text = self.db.get_file_full_text(self.file_id) or record.get("content_preview") or record.get("summary", "")
                desc = summarize_file_with_cloud(record["name"], text, settings)
            emb = self.embeddings.embed_query(f"{record['name']} {desc}") if self.embeddings.enabled else None
            self.db.update_ai_description(
                self.file_id, desc, text_embedding=emb, embedding_model=self.embeddings.active_model_label()
            )
            self.finished_ok.emit(desc)
        except Exception as exc:
            self.failed.emit(str(exc))


class ResultRowWidget(QWidget):
    """Compact, readable row widget for a single search hit."""

    def __init__(self, item: dict[str, Any], dark: bool = False) -> None:
        super().__init__()
        p = DARK_PALETTE if dark else LIGHT_PALETTE
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 9, 10, 9)
        layout.setSpacing(12)

        # Left thumbnail or category badge
        icon_lbl = QLabel()
        icon_lbl.setFixedSize(62, 48)
        icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        thumb = _load_thumb(item["path"], 62, 48) if item.get("category") == "image" else None
        if thumb is not None:
            icon_lbl.setPixmap(thumb)
            icon_lbl.setStyleSheet(f"background:{p['subtle']}; border:1px solid {p['border']}; border-radius:6px;")
        else:
            if item.get("is_remote"):
                ext_txt = "MAIL" if item.get("category") == "mail" else ("CHAT" if item.get("category") == "chat" else "CLOUD")
            else:
                ext_txt = (item.get("ext") or item.get("category") or "FILE").lstrip(".").upper()[:5] or "FILE"
            bg, fg = _category_colors(item.get("category", "other"), dark)
            icon_lbl.setText(ext_txt)
            icon_lbl.setStyleSheet(
                f"background:{bg}; color:{fg}; border-radius:8px; font-family:Consolas,monospace; font-size:10px; font-weight:700;"
            )
        layout.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignTop)

        # Center text block
        center = QVBoxLayout()
        center.setContentsMargins(0, 0, 0, 0)
        center.setSpacing(3)

        name_lbl = QLabel(item["name"])
        name_lbl.setStyleSheet(f"font-size:13.5px; font-weight:600; color:{p['ink']}; background:transparent;")
        name_lbl.setWordWrap(False)
        center.addWidget(name_lbl)

        rel = item.get("metadata", {}).get("relative_path") or item["path"]
        path_lbl = QLabel(f"{item.get('folder_label', '')} · {rel}")
        path_lbl.setStyleSheet(f"font-size:11px; color:{p['ink_muted']}; font-family:Consolas,monospace; background:transparent;")
        center.addWidget(path_lbl)

        snippet_text = (item.get("snippet") or item.get("summary") or "").replace("\n", " ").strip()
        if len(snippet_text) > 74:
            snippet_text = snippet_text[:74].rstrip() + "…"
        if snippet_text:
            snip_lbl = QLabel(snippet_text)
            snip_lbl.setWordWrap(False)
            snip_lbl.setStyleSheet(f"font-size:12px; color:{p['ink_secondary']}; background:transparent;")
            center.addWidget(snip_lbl)

        reasons = item.get("reasons") or []
        meta_bits = []
        if reasons:
            meta_bits.append("  ·  ".join(reasons[:3]))
        meta_bits.append(human_size(int(item.get("size", 0))))
        meta_bits.append(_fmt_date(item.get("modified_at")))
        meta_lbl = QLabel("   •   ".join(meta_bits))
        meta_lbl.setStyleSheet(f"font-size:11px; color:{p['ink_muted']}; background:transparent;")
        center.addWidget(meta_lbl)

        layout.addLayout(center, 1)

        # Right confidence score + bar
        right = QVBoxLayout()
        right.setContentsMargins(0, 2, 0, 0)
        right.setSpacing(4)
        pct = int(round(item.get("score", 0)))
        if pct > 0:
            score_lbl = QLabel(f"{pct}%")
            score_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
            score_lbl.setStyleSheet(f"font-size:12px; font-weight:700; color:{p['ink_secondary']}; background:transparent;")
            right.addWidget(score_lbl)

            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setValue(pct)
            bar.setTextVisible(False)
            bar.setFixedSize(52, 5)
            right.addWidget(bar)
        right.addStretch(1)
        layout.addLayout(right, 0)


class FoldersDialog(QDialog):
    folders_changed = Signal()

    def __init__(self, parent: QWidget, db: Database, indexer: Indexer) -> None:
        super().__init__(parent)
        self.db = db
        self.indexer = indexer
        self.setWindowTitle("Indexed Folders — Sift")
        self.resize(640, 440)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(12)

        top = QHBoxLayout()
        self.path_input = QLineEdit()
        self.path_input.setPlaceholderText("Folder path (or click Browse…)")
        browse_btn = QPushButton("Browse…")
        browse_btn.clicked.connect(self._browse)
        add_btn = QPushButton("Add folder")
        add_btn.setObjectName("primaryBtn")
        add_btn.clicked.connect(self._add_from_input)
        top.addWidget(self.path_input, 1)
        top.addWidget(browse_btn)
        top.addWidget(add_btn)
        root.addLayout(top)

        self.list_widget = QListWidget()
        root.addWidget(self.list_widget, 1)

        bottom = QHBoxLayout()
        sample_btn = QPushButton("Load sample files")
        sample_btn.clicked.connect(self._load_sample)
        reindex_btn = QPushButton("Re-index all")
        reindex_btn.clicked.connect(self._reindex_all)
        remove_btn = QPushButton("Remove selected")
        remove_btn.setObjectName("dangerBtn")
        remove_btn.clicked.connect(self._remove_selected)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)

        bottom.addWidget(sample_btn)
        bottom.addWidget(reindex_btn)
        bottom.addWidget(remove_btn)
        bottom.addStretch(1)
        bottom.addWidget(close_btn)
        root.addLayout(bottom)

        self._refresh()

    def _refresh(self) -> None:
        self.list_widget.clear()
        for fo in self.db.list_folders():
            label = fo["label"]
            count = fo.get("actual_file_count", 0)
            size = human_size(fo.get("total_bytes", 0))
            last = _fmt_date(fo.get("last_indexed_at"))
            text = f"{label}  ({count} files · {size} · Indexed {last})\n{fo['path']}"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, int(fo["id"]))
            item.setSizeHint(QSize(0, 48))
            self.list_widget.addItem(item)

    def _browse(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Choose folder to index", str(Path.home()))
        if chosen:
            self.path_input.setText(chosen)

    def _add_from_input(self) -> None:
        raw = self.path_input.text().strip()
        if not raw:
            return
        try:
            norm = normalize_path(raw)
        except Exception as exc:
            QMessageBox.warning(self, "Invalid path", str(exc))
            return
        if not Path(norm).is_dir():
            QMessageBox.warning(self, "Not found", f"Directory does not exist:\n{norm}")
            return
        folder = self.db.add_folder(norm)
        self.path_input.clear()
        self.indexer.restart_watcher()
        self.indexer.start_index(folder_id=int(folder["id"]), force=False)
        self._refresh()
        self.folders_changed.emit()

    def _load_sample(self) -> None:
        sample_dir = get_data_dir() / "sample_workspace"
        create_sample_workspace(sample_dir)
        folder = self.db.add_folder(str(sample_dir), label="Sample Files")
        self.indexer.index_folder_sync(int(folder["id"]), force=False)
        self.indexer.restart_watcher()
        self._refresh()
        self.folders_changed.emit()

    def _reindex_all(self) -> None:
        self.indexer.start_index(force=True)
        self.folders_changed.emit()

    def _remove_selected(self) -> None:
        item = self.list_widget.currentItem()
        if not item:
            return
        fid = int(item.data(Qt.ItemDataRole.UserRole))
        ans = QMessageBox.question(
            self,
            "Remove folder",
            "Remove this folder from Sift's search index?\n(Your files on disk will NOT be deleted.)",
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.db.delete_folder(fid)
            self.indexer.restart_watcher()
            self._refresh()
            self.folders_changed.emit()


class SettingsDialog(QDialog):
    settings_saved = Signal()

    def __init__(
        self,
        parent: QWidget,
        db: Database,
        embeddings: EmbeddingEngine,
        indexer: Indexer,
        oauth: OAuthManager | None = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.embeddings = embeddings
        self.indexer = indexer
        self.oauth = oauth
        self.raw = db.get_settings()

        self.setWindowTitle("Search & AI Settings — Sift")
        self.resize(620, 560)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        outer.setSpacing(12)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setSpacing(12)

        # Search mode
        mode_grp = QGroupBox("Search Mode")
        ml = QVBoxLayout(mode_grp)
        self.mode_local = QRadioButton("Local only (default — private & offline)")
        self.mode_cloud = QRadioButton("Local + Cloud AI (Gemini or OpenAI enhancement)")
        if self.raw.get("search_mode") == "hybrid_cloud":
            self.mode_cloud.setChecked(True)
        else:
            self.mode_local.setChecked(True)
        ml.addWidget(self.mode_local)
        ml.addWidget(self.mode_cloud)
        layout.addWidget(mode_grp)

        # Local AI backend
        loc_grp = QGroupBox("Local AI Backend")
        ll = QFormLayout(loc_grp)
        emb_st = self.embeddings.status()
        status_txt = (
            f"Backend: {emb_st['available_backend']}  ·  "
            f"CLIP: {'ready' if emb_st['has_clip'] else 'install requirements-ai.txt'}  ·  "
            f"OCR: {'available' if ocr_available() else 'not installed'}"
        )
        status_lbl = QLabel(status_txt)
        status_lbl.setObjectName("muted")
        status_lbl.setWordWrap(True)
        ll.addRow(status_lbl)

        self.chk_local_emb = QCheckBox("Enable local dense embeddings & CLIP when installed")
        self.chk_local_emb.setChecked(bool(self.raw.get("enable_local_embeddings", True)))
        ll.addRow(self.chk_local_emb)

        self.txt_emb_model = QLineEdit(str(self.raw.get("embedding_model", "all-MiniLM-L6-v2")))
        self.txt_clip_model = QLineEdit(str(self.raw.get("clip_model", "clip-ViT-B-32")))
        ll.addRow("Text model:", self.txt_emb_model)
        ll.addRow("CLIP model:", self.txt_clip_model)
        layout.addWidget(loc_grp)

        # Cloud AI
        cloud_grp = QGroupBox("Cloud AI Enhancement (optional)")
        cl = QFormLayout(cloud_grp)
        self.cmb_provider = QComboBox()
        self.cmb_provider.addItems(["none", "gemini", "openai"])
        self.cmb_provider.setCurrentText(str(self.raw.get("cloud_provider", "none")))
        self.cmb_provider.currentTextChanged.connect(self._sync_cloud_fields)
        cl.addRow("Provider:", self.cmb_provider)

        self.txt_cloud_model = QLineEdit()
        cl.addRow("Model:", self.txt_cloud_model)

        key_row = QHBoxLayout()
        self.txt_cloud_key = QLineEdit()
        self.txt_cloud_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.txt_cloud_key.setPlaceholderText("Paste API key or use GEMINI_API_KEY / OPENAI_API_KEY")
        test_btn = QPushButton("Test")
        test_btn.clicked.connect(self._test_cloud)
        key_row.addWidget(self.txt_cloud_key, 1)
        key_row.addWidget(test_btn)
        cl.addRow("API key:", key_row)

        self.chk_cloud_expand = QCheckBox("Expand descriptions into search synonyms")
        self.chk_cloud_expand.setChecked(bool(self.raw.get("cloud_query_expand", True)))
        self.chk_cloud_rerank = QCheckBox("Rerank top results & explain why files matched")
        self.chk_cloud_rerank.setChecked(bool(self.raw.get("cloud_rerank", True)))
        self.chk_cloud_caption = QCheckBox("Auto-caption new images during indexing")
        self.chk_cloud_caption.setChecked(bool(self.raw.get("cloud_caption_images", False)))
        cl.addRow(self.chk_cloud_expand)
        cl.addRow(self.chk_cloud_rerank)
        cl.addRow(self.chk_cloud_caption)
        layout.addWidget(cloud_grp)

        # Connected work accounts (Google Workspace & Microsoft 365)
        work_grp = QGroupBox("Connected Work Accounts (Mail, Chat && Cloud Files)")
        wl = QFormLayout(work_grp)
        mm = managed_meta(self.raw)
        self.chk_federated = QCheckBox("Include connected Google Workspace && Microsoft 365 in search")
        self.chk_federated.setChecked(bool(self.raw.get("federated_search_enabled", True)))
        wl.addRow(self.chk_federated)

        if mm["google_managed"] or mm["microsoft_managed"]:
            src_bits = []
            if mm["google_managed"]:
                src_bits.append(f"Google ({mm['google_source']})")
            if mm["microsoft_managed"]:
                src_bits.append(f"Microsoft 365 ({mm['microsoft_source']})")
            note = QLabel(f"SSO pre-configured for: {', '.join(src_bits)} — just click Sign in.")
            note.setObjectName("muted")
            note.setWordWrap(True)
            wl.addRow(note)

        self.txt_g_cid = QLineEdit(str(self.raw.get("google_client_id") or ""))
        self.txt_g_cid.setPlaceholderText(
            "Pre-configured via SSO" if mm["google_managed"] else "xxxx.apps.googleusercontent.com"
        )
        self.txt_g_sec = QLineEdit()
        self.txt_g_sec.setEchoMode(QLineEdit.EchoMode.Password)
        g_sec_raw = str(self.raw.get("google_client_secret") or "")
        self.txt_g_sec.setText(f"••••{g_sec_raw[-4:]}" if len(g_sec_raw) >= 4 else "")
        wl.addRow("Google Client ID:", self.txt_g_cid)
        wl.addRow("Google Secret (opt):", self.txt_g_sec)
        g_svcs = QHBoxLayout()
        self.chk_g_gmail = QCheckBox("Gmail")
        self.chk_g_gmail.setChecked(bool(self.raw.get("google_enable_gmail", True)))
        self.chk_g_drive = QCheckBox("Drive")
        self.chk_g_drive.setChecked(bool(self.raw.get("google_enable_drive", True)))
        self.chk_g_chat = QCheckBox("Chat")
        self.chk_g_chat.setChecked(bool(self.raw.get("google_enable_chat", True)))
        g_btn_conn = QPushButton("Sign in")
        g_btn_conn.clicked.connect(lambda: self._connect_work("google"))
        g_btn_disc = QPushButton("Disconnect")
        g_btn_disc.clicked.connect(lambda: self._disconnect_work("google"))
        for w in (self.chk_g_gmail, self.chk_g_drive, self.chk_g_chat, g_btn_conn, g_btn_disc):
            g_svcs.addWidget(w)
        wl.addRow("Google services:", g_svcs)

        self.txt_m_cid = QLineEdit(str(self.raw.get("microsoft_client_id") or ""))
        self.txt_m_cid.setPlaceholderText(
            "Pre-configured via SSO" if mm["microsoft_managed"] else "Entra App (Client) ID"
        )
        self.txt_m_tid = QLineEdit(str(self.raw.get("microsoft_tenant_id") or mm["microsoft_tenant_id"] or "organizations"))
        self.txt_m_sec = QLineEdit()
        self.txt_m_sec.setEchoMode(QLineEdit.EchoMode.Password)
        m_sec_raw = str(self.raw.get("microsoft_client_secret") or "")
        self.txt_m_sec.setText(f"••••{m_sec_raw[-4:]}" if len(m_sec_raw) >= 4 else "")
        wl.addRow("M365 Client ID:", self.txt_m_cid)
        wl.addRow("M365 Tenant ID:", self.txt_m_tid)
        wl.addRow("M365 Secret (opt):", self.txt_m_sec)
        m_svcs = QHBoxLayout()
        self.chk_m_mail = QCheckBox("Outlook")
        self.chk_m_mail.setChecked(bool(self.raw.get("microsoft_enable_mail", True)))
        self.chk_m_files = QCheckBox("OneDrive")
        self.chk_m_files.setChecked(bool(self.raw.get("microsoft_enable_files", True)))
        self.chk_m_teams = QCheckBox("Teams")
        self.chk_m_teams.setChecked(bool(self.raw.get("microsoft_enable_teams", True)))
        m_btn_conn = QPushButton("Sign in")
        m_btn_conn.clicked.connect(lambda: self._connect_work("microsoft"))
        m_btn_disc = QPushButton("Disconnect")
        m_btn_disc.clicked.connect(lambda: self._disconnect_work("microsoft"))
        for w in (self.chk_m_mail, self.chk_m_files, self.chk_m_teams, m_btn_conn, m_btn_disc):
            m_svcs.addWidget(w)
        wl.addRow("M365 services:", m_svcs)
        layout.addWidget(work_grp)

        # Indexing behavior
        idx_grp = QGroupBox("Indexing")
        il = QFormLayout(idx_grp)
        self.spn_max_mb = QSpinBox()
        self.spn_max_mb.setRange(1, 500)
        self.spn_max_mb.setValue(int(self.raw.get("max_file_size_mb", 25)))
        il.addRow("Max file size (MB):", self.spn_max_mb)

        self.chk_watch = QCheckBox("Auto-watch folders for live changes")
        self.chk_watch.setChecked(bool(self.raw.get("auto_watch", True)))
        self.chk_hidden = QCheckBox("Index hidden dotfiles & folders")
        self.chk_hidden.setChecked(bool(self.raw.get("index_hidden", False)))
        il.addRow(self.chk_watch)
        il.addRow(self.chk_hidden)

        self.txt_ignore = QLineEdit(", ".join(self.raw.get("ignore_patterns") or []))
        il.addRow("Ignore patterns:", self.txt_ignore)
        layout.addWidget(idx_grp)

        scroll.setWidget(container)
        outer.addWidget(scroll, 1)

        footer = QHBoxLayout()
        clear_btn = QPushButton("Clear index")
        clear_btn.setObjectName("dangerBtn")
        clear_btn.clicked.connect(self._clear_index)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Save settings")
        save_btn.setObjectName("primaryBtn")
        save_btn.clicked.connect(self._save)
        footer.addWidget(clear_btn)
        footer.addStretch(1)
        footer.addWidget(cancel_btn)
        footer.addWidget(save_btn)
        outer.addLayout(footer)

        self._sync_cloud_fields(self.cmb_provider.currentText())

    def _sync_cloud_fields(self, provider: str) -> None:
        if provider == "gemini":
            self.txt_cloud_model.setText(str(self.raw.get("gemini_model", "gemini-2.5-flash")))
            k = str(self.raw.get("gemini_api_key") or "")
            self.txt_cloud_key.setText(f"••••{k[-4:]}" if len(k) >= 4 else "")
        elif provider == "openai":
            self.txt_cloud_model.setText(str(self.raw.get("openai_model", "gpt-4o-mini")))
            k = str(self.raw.get("openai_api_key") or "")
            self.txt_cloud_key.setText(f"••••{k[-4:]}" if len(k) >= 4 else "")
        else:
            self.txt_cloud_model.clear()
            self.txt_cloud_key.clear()

    def _collect_updates(self) -> dict[str, Any]:
        prov = self.cmb_provider.currentText()
        updates: dict[str, Any] = {
            "search_mode": "hybrid_cloud" if self.mode_cloud.isChecked() else "hybrid_local",
            "cloud_provider": prov,
            "enable_local_embeddings": self.chk_local_emb.isChecked(),
            "embedding_model": self.txt_emb_model.text().strip() or "all-MiniLM-L6-v2",
            "clip_model": self.txt_clip_model.text().strip() or "clip-ViT-B-32",
            "cloud_query_expand": self.chk_cloud_expand.isChecked(),
            "cloud_rerank": self.chk_cloud_rerank.isChecked(),
            "cloud_caption_images": self.chk_cloud_caption.isChecked(),
            "max_file_size_mb": self.spn_max_mb.value(),
            "auto_watch": self.chk_watch.isChecked(),
            "index_hidden": self.chk_hidden.isChecked(),
            "ignore_patterns": [x.strip() for x in self.txt_ignore.text().split(",") if x.strip()],
            "federated_search_enabled": self.chk_federated.isChecked(),
            "google_client_id": self.txt_g_cid.text().strip(),
            "google_enable_gmail": self.chk_g_gmail.isChecked(),
            "google_enable_drive": self.chk_g_drive.isChecked(),
            "google_enable_chat": self.chk_g_chat.isChecked(),
            "microsoft_client_id": self.txt_m_cid.text().strip(),
            "microsoft_tenant_id": self.txt_m_tid.text().strip() or "organizations",
            "microsoft_enable_mail": self.chk_m_mail.isChecked(),
            "microsoft_enable_files": self.chk_m_files.isChecked(),
            "microsoft_enable_teams": self.chk_m_teams.isChecked(),
        }
        g_sec = self.txt_g_sec.text().strip()
        if g_sec and not g_sec.startswith("••••"):
            updates["google_client_secret"] = g_sec
        m_sec = self.txt_m_sec.text().strip()
        if m_sec and not m_sec.startswith("••••"):
            updates["microsoft_client_secret"] = m_sec
        key_val = self.txt_cloud_key.text().strip()
        if prov == "gemini":
            updates["gemini_model"] = self.txt_cloud_model.text().strip() or "gemini-2.5-flash"
            if key_val and not key_val.startswith("••••"):
                updates["gemini_api_key"] = key_val
        elif prov == "openai":
            updates["openai_model"] = self.txt_cloud_model.text().strip() or "gpt-4o-mini"
            if key_val and not key_val.startswith("••••"):
                updates["openai_api_key"] = key_val
        return updates

    def _connect_work(self, provider: str) -> None:
        if self.oauth is None:
            return
        cfg = resolve_connector_settings(self.db.update_settings(self._collect_updates()))
        try:
            if provider == "google":
                self.oauth.start_pkce_flow(
                    "google",
                    authorize_url=GOOGLE_AUTH_URL,
                    token_url=GOOGLE_TOKEN_URL,
                    client_id=str(cfg.get("google_client_id") or "").strip(),
                    client_secret=str(cfg.get("google_client_secret") or "").strip(),
                    scopes=google_scopes(cfg),
                    extra_auth_params={"access_type": "offline", "prompt": "consent"},
                    redirect_port=8766,
                    open_browser=True,
                    profile_fetcher=fetch_google_profile,
                )
            else:
                self.oauth.start_pkce_flow(
                    "microsoft",
                    authorize_url=microsoft_authorize_url(cfg),
                    token_url=microsoft_token_url(cfg),
                    client_id=str(cfg.get("microsoft_client_id") or "").strip(),
                    client_secret=str(cfg.get("microsoft_client_secret") or "").strip(),
                    scopes=microsoft_scopes(cfg),
                    extra_auth_params={"prompt": "select_account"},
                    redirect_port=8767,
                    open_browser=True,
                    profile_fetcher=fetch_microsoft_profile,
                )
            QMessageBox.information(
                self,
                "Sign in started",
                f"Complete {provider.title()} sign-in in your browser window, then click Save.",
            )
        except Exception as exc:
            QMessageBox.warning(self, "Sign in error", str(exc))

    def _disconnect_work(self, provider: str) -> None:
        if self.oauth is not None:
            self.oauth.disconnect(provider)
            QMessageBox.information(self, "Disconnected", f"Disconnected {provider.title()} account.")

    def _test_cloud(self) -> None:
        cfg = self.db.update_settings(self._collect_updates())
        ok, msg = test_cloud_connection(cfg)
        if ok:
            QMessageBox.information(self, "Cloud Connection", msg)
        else:
            QMessageBox.warning(self, "Cloud Connection Failed", msg)

    def _clear_index(self) -> None:
        ans = QMessageBox.question(
            self,
            "Clear index",
            "Clear the entire local search index?\n(Your files on disk will NOT be touched.)",
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.db.clear_index()
            self.settings_saved.emit()

    def _save(self) -> None:
        saved = self.db.update_settings(self._collect_updates())
        self.embeddings.configure(
            enabled=bool(saved.get("enable_local_embeddings", True)),
            text_model_name=str(saved.get("embedding_model", "all-MiniLM-L6-v2")),
            clip_model_name=str(saved.get("clip_model", "clip-ViT-B-32")),
        )
        self.indexer.restart_watcher()
        self.settings_saved.emit()
        self.accept()


class SiftDesktopWindow(QMainWindow):
    """Main PySide6 window with split-pane search results and live file preview."""

    def __init__(self, db_path: Path | None = None, theme: str = "light", start_watcher: bool = True) -> None:
        super().__init__()
        self.db = Database(db_path=db_path)
        cfg = self.db.get_settings()
        self.embeddings = EmbeddingEngine(
            enabled=bool(cfg.get("enable_local_embeddings", True)),
            text_model_name=str(cfg.get("embedding_model", "all-MiniLM-L6-v2")),
            clip_model_name=str(cfg.get("clip_model", "clip-ViT-B-32")),
        )
        self.indexer = Indexer(db=self.db, embeddings=self.embeddings)
        self.oauth = OAuthManager(store=TokenStore(self.db.db_path.parent / "tokens.json"))
        if start_watcher:
            self.indexer.start_background_services()

        self.theme = theme if theme in {"light", "dark"} else "light"
        self.current_bucket = "all"
        self.results: list[dict[str, Any]] = []
        self.active_file_id: int | None = None
        self.active_remote_item: dict[str, Any] | None = None
        self._was_indexing = False
        self._describe_worker: DescribeWorker | None = None

        self.setWindowTitle("Sift — Search files by description")
        self.resize(1220, 760)
        self.setMinimumSize(860, 560)

        self._build_ui()
        self._bind_shortcuts()
        self._apply_theme(self.theme)
        self._refresh_header_and_folders()
        self.run_search_now()

        # Poll indexer status smoothly every 350ms
        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self._poll_indexer)
        self._poll_timer.start(350)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self.run_search_now)

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        main = QVBoxLayout(root)
        main.setContentsMargins(18, 14, 18, 14)
        main.setSpacing(12)

        # ── Top Bar ──
        topbar = QHBoxLayout()
        topbar.setSpacing(10)

        brand_mark = QLabel("S")
        brand_mark.setObjectName("brandMark")
        brand_mark.setFixedSize(28, 28)
        brand_mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        brand_title = QLabel("Sift")
        brand_title.setObjectName("brandTitle")
        brand_sub = QLabel("Desktop")
        brand_sub.setObjectName("muted")
        topbar.addWidget(brand_mark)
        topbar.addWidget(brand_title)
        topbar.addWidget(brand_sub)
        topbar.addStretch(1)

        self.engine_badge = QLabel("Local Hybrid")
        self.engine_badge.setObjectName("engineBadge")
        topbar.addWidget(self.engine_badge)

        self.folders_btn = QPushButton("Folders (0)")
        self.folders_btn.clicked.connect(self._open_folders)
        topbar.addWidget(self.folders_btn)

        self.theme_btn = QPushButton("Dark" if self.theme == "light" else "Light")
        self.theme_btn.clicked.connect(self._toggle_theme)
        topbar.addWidget(self.theme_btn)

        settings_btn = QPushButton("Settings")
        settings_btn.clicked.connect(self._open_settings)
        topbar.addWidget(settings_btn)
        main.addLayout(topbar)

        # ── Search Bar ──
        search_frame = QFrame()
        search_frame.setObjectName("searchBar")
        s_layout = QHBoxLayout(search_frame)
        s_layout.setContentsMargins(12, 5, 6, 5)
        s_layout.setSpacing(8)

        self.search_input = QLineEdit()
        self.search_input.setObjectName("searchInput")
        self.search_input.setPlaceholderText(
            'Describe a file… e.g. "blue revenue chart screenshot" or "JWT auth middleware"'
        )
        self.search_input.textChanged.connect(lambda: self._search_timer.start(180))
        self.search_input.returnPressed.connect(self.run_search_now)

        clear_btn = QPushButton("Clear")
        clear_btn.clicked.connect(self._clear_search)

        search_btn = QPushButton("Search")
        search_btn.setObjectName("primaryBtn")
        search_btn.clicked.connect(self.run_search_now)

        s_layout.addWidget(self.search_input, 1)
        s_layout.addWidget(clear_btn)
        s_layout.addWidget(search_btn)
        main.addWidget(search_frame)

        # ── Quick Chips ──
        chips_row = QHBoxLayout()
        chips_row.setSpacing(6)
        try_lbl = QLabel("Try:")
        try_lbl.setObjectName("muted")
        chips_row.addWidget(try_lbl)
        for label, query in [
            ("invoice PDF", "invoice pdf from acme with gst tax"),
            ("JWT auth script", "python jwt token auth middleware"),
            ("blue chart screenshot", "blue revenue chart screenshot"),
            ("Kyoto trip notes", "kyoto spring travel itinerary notes"),
            ("security NDA", "vendor security nda agreement"),
        ]:
            btn = QPushButton(label)
            btn.setObjectName("chipBtn")
            btn.clicked.connect(lambda _=False, q=query: self._apply_chip(q))
            chips_row.addWidget(btn)
        chips_row.addStretch(1)
        main.addLayout(chips_row)

        # ── Filters Bar ──
        filters = QHBoxLayout()
        filters.setSpacing(8)

        bucket_bar = QFrame()
        bucket_bar.setObjectName("bucketBar")
        bb_layout = QHBoxLayout(bucket_bar)
        bb_layout.setContentsMargins(3, 3, 3, 3)
        bb_layout.setSpacing(2)
        self.bucket_group = QButtonGroup(self)
        self.bucket_group.setExclusive(True)
        for key, title in [
            ("all", "All"),
            ("text_code", "Text && Code"),
            ("document", "Documents"),
            ("image", "Images"),
            ("mail", "Mail"),
            ("chat", "Chat"),
            ("other", "Other"),
        ]:
            b = QPushButton(title)
            b.setObjectName("bucketBtn")
            b.setCheckable(True)
            b.setChecked(key == "all")
            b.clicked.connect(lambda _=False, k=key: self._set_bucket(k))
            self.bucket_group.addButton(b)
            bb_layout.addWidget(b)
        filters.addWidget(bucket_bar)
        filters.addStretch(1)

        self.cmb_source = QComboBox()
        for label, val in [
            ("All sources", ""),
            ("Local only", "local"),
            ("Google Workspace", "google"),
            ("Microsoft 365", "microsoft"),
            ("Mail (Gmail & Outlook)", "gmail,outlook"),
            ("Chat (GChat & Teams)", "gchat,teams"),
        ]:
            self.cmb_source.addItem(label, val)
        self.cmb_source.currentIndexChanged.connect(self.run_search_now)
        filters.addWidget(self.cmb_source)

        self.cmb_folder = QComboBox()
        self.cmb_folder.currentIndexChanged.connect(self.run_search_now)
        filters.addWidget(self.cmb_folder)

        self.cmb_timeframe = QComboBox()
        for label, val in [
            ("Any time", "any"),
            ("Past 24 hours", "today"),
            ("Past 7 days", "week"),
            ("Past 30 days", "month"),
            ("Past year", "year"),
        ]:
            self.cmb_timeframe.addItem(label, val)
        self.cmb_timeframe.currentIndexChanged.connect(self.run_search_now)
        filters.addWidget(self.cmb_timeframe)

        self.cmb_sort = QComboBox()
        for label, val in [
            ("Best match", "relevance"),
            ("Newest first", "recent"),
            ("Oldest first", "oldest"),
            ("Name A–Z", "name"),
            ("Largest first", "size"),
        ]:
            self.cmb_sort.addItem(label, val)
        self.cmb_sort.currentIndexChanged.connect(self.run_search_now)
        filters.addWidget(self.cmb_sort)
        main.addLayout(filters)

        # ── Indexing Banner ──
        self.idx_banner = QFrame()
        self.idx_banner.setObjectName("card")
        ib = QHBoxLayout(self.idx_banner)
        ib.setContentsMargins(12, 7, 12, 7)
        self.idx_label = QLabel("Indexing…")
        self.idx_progress = QProgressBar()
        self.idx_progress.setFixedWidth(160)
        stop_btn = QPushButton("Stop")
        stop_btn.setObjectName("dangerBtn")
        stop_btn.clicked.connect(self.indexer.cancel)
        ib.addWidget(self.idx_label, 1)
        ib.addWidget(self.idx_progress)
        ib.addWidget(stop_btn)
        self.idx_banner.setVisible(False)
        main.addWidget(self.idx_banner)

        # ── Split Main Content ──
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left results pane
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 8, 0)
        left_layout.setSpacing(6)

        self.results_meta = QLabel("")
        self.results_meta.setObjectName("muted")
        left_layout.addWidget(self.results_meta)

        self.results_list = QListWidget()
        self.results_list.setSpacing(2)
        self.results_list.currentRowChanged.connect(self._on_result_selected)
        self.results_list.itemDoubleClicked.connect(lambda _item: self._open_active_file())
        left_layout.addWidget(self.results_list, 1)
        splitter.addWidget(left)

        # Right preview pane
        preview_frame = QFrame()
        preview_frame.setObjectName("previewPane")
        pv_outer = QVBoxLayout(preview_frame)
        pv_outer.setContentsMargins(16, 16, 16, 16)
        pv_outer.setSpacing(10)

        badge_row = QHBoxLayout()
        self.pv_cat = QLabel("PREVIEW")
        self.pv_cat.setObjectName("catBadge")
        badge_row.addWidget(self.pv_cat)
        badge_row.addStretch(1)
        pv_outer.addLayout(badge_row)

        self.pv_title = QLabel("Select a file to preview")
        self.pv_title.setObjectName("previewTitle")
        self.pv_title.setWordWrap(True)
        pv_outer.addWidget(self.pv_title)

        self.pv_path = QLabel("")
        self.pv_path.setObjectName("pathLabel")
        self.pv_path.setWordWrap(True)
        self.pv_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        pv_outer.addWidget(self.pv_path)

        act_row = QHBoxLayout()
        act_row.setSpacing(6)
        self.btn_open = QPushButton("Open file")
        self.btn_open.setObjectName("primaryBtn")
        self.btn_open.clicked.connect(self._open_active_file)
        self.btn_reveal = QPushButton("Show in folder")
        self.btn_reveal.clicked.connect(self._reveal_active_file)
        self.btn_copy = QPushButton("Copy path")
        self.btn_copy.clicked.connect(self._copy_active_path)
        self.btn_reindex = QPushButton("Re-index")
        self.btn_reindex.clicked.connect(self._reindex_active_file)
        for b in (self.btn_open, self.btn_reveal, self.btn_copy, self.btn_reindex):
            b.setEnabled(False)
            act_row.addWidget(b)
        act_row.addStretch(1)
        pv_outer.addLayout(act_row)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        pv_body = QWidget()
        pvb = QVBoxLayout(pv_body)
        pvb.setContentsMargins(0, 4, 4, 4)
        pvb.setSpacing(12)

        self.pv_image = QLabel()
        self.pv_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pv_image.setVisible(False)
        pvb.addWidget(self.pv_image)

        self.pv_palette_row = QLabel("")
        self.pv_palette_row.setObjectName("muted")
        self.pv_palette_row.setVisible(False)
        pvb.addWidget(self.pv_palette_row)

        desc_head = QHBoxLayout()
        dh_lbl = QLabel("DESCRIPTION")
        dh_lbl.setObjectName("sectionHeading")
        self.btn_ai_desc = QPushButton("Enhance with Cloud AI")
        self.btn_ai_desc.setEnabled(False)
        self.btn_ai_desc.clicked.connect(self._describe_active_file)
        desc_head.addWidget(dh_lbl)
        desc_head.addStretch(1)
        desc_head.addWidget(self.btn_ai_desc)
        pvb.addLayout(desc_head)

        desc_box = QFrame()
        desc_box.setObjectName("descBox")
        dbl = QVBoxLayout(desc_box)
        dbl.setContentsMargins(10, 9, 10, 9)
        self.pv_desc = QLabel("Search or pick a file to see its extracted description, text preview, and metadata.")
        self.pv_desc.setWordWrap(True)
        dbl.addWidget(self.pv_desc)
        pvb.addWidget(desc_box)

        self.pv_content_head = QLabel("EXTRACTED CONTENT")
        self.pv_content_head.setObjectName("sectionHeading")
        self.pv_content_head.setVisible(False)
        pvb.addWidget(self.pv_content_head)

        self.pv_code = QPlainTextEdit()
        self.pv_code.setObjectName("codePreview")
        self.pv_code.setReadOnly(True)
        self.pv_code.setMinimumHeight(180)
        self.pv_code.setVisible(False)
        pvb.addWidget(self.pv_code)

        det_head = QLabel("DETAILS")
        det_head.setObjectName("sectionHeading")
        pvb.addWidget(det_head)
        self.pv_details = QLabel("")
        self.pv_details.setWordWrap(True)
        self.pv_details.setObjectName("secondary")
        pvb.addWidget(self.pv_details)
        pvb.addStretch(1)

        scroll.setWidget(pv_body)
        pv_outer.addWidget(scroll, 1)
        splitter.addWidget(preview_frame)

        splitter.setStretchFactor(0, 6)
        splitter.setStretchFactor(1, 5)
        splitter.setSizes([660, 500])
        main.addWidget(splitter, 1)

    def _bind_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+K"), self, self.search_input.setFocus)
        QShortcut(QKeySequence("/"), self, self._focus_search_if_unfocused)
        QShortcut(QKeySequence("Escape"), self, self._clear_search)

    def _focus_search_if_unfocused(self) -> None:
        if not self.search_input.hasFocus():
            self.search_input.setFocus()

    def _apply_theme(self, theme: str) -> None:
        self.theme = theme
        self.setStyleSheet(build_stylesheet(theme))
        self.theme_btn.setText("Dark" if theme == "light" else "Light")
        # Re-render row widgets so inline palette matches active theme
        if self.results:
            cur_row = self.results_list.currentRow()
            self._render_results_list()
            if cur_row >= 0:
                self.results_list.setCurrentRow(cur_row)

    def _toggle_theme(self) -> None:
        self._apply_theme("dark" if self.theme == "light" else "light")

    def _apply_chip(self, query: str) -> None:
        self.search_input.setText(query)
        self.run_search_now()

    def _clear_search(self) -> None:
        self.search_input.clear()
        self.run_search_now()

    def _set_bucket(self, key: str) -> None:
        self.current_bucket = key
        self.run_search_now()

    def _refresh_header_and_folders(self) -> None:
        stats = self.db.get_stats()
        cfg = self.db.get_settings()
        c_stat = cloud_status(cfg)
        emb = self.embeddings.status()

        if c_stat["enabled"]:
            self.engine_badge.setText(f"Local + {c_stat['provider'].title()}")
        elif emb["has_sentence_transformers"]:
            self.engine_badge.setText("Local AI + CLIP" if emb["has_clip"] else "Local AI")
        elif emb["has_fastembed"]:
            self.engine_badge.setText("Local FastEmbed")
        else:
            self.engine_badge.setText("Local Hybrid")

        self.folders_btn.setText(f"Folders ({stats['folder_count']})")

        prev = self.cmb_folder.currentData()
        self.cmb_folder.blockSignals(True)
        self.cmb_folder.clear()
        self.cmb_folder.addItem("All folders", None)
        for fo in self.db.list_folders():
            self.cmb_folder.addItem(f"{fo['label']} ({fo.get('actual_file_count', 0)})", int(fo["id"]))
        if prev is not None:
            idx = self.cmb_folder.findData(prev)
            if idx >= 0:
                self.cmb_folder.setCurrentIndex(idx)
        self.cmb_folder.blockSignals(False)

    def _poll_indexer(self) -> None:
        st = self.indexer.status()
        if st["running"]:
            self._was_indexing = True
            self.idx_banner.setVisible(True)
            total = max(1, int(st.get("total") or 0))
            proc = int(st.get("processed") or 0)
            self.idx_progress.setRange(0, total)
            self.idx_progress.setValue(min(proc, total))
            self.idx_label.setText(f"Indexing {st.get('folder_label', '')}: {st.get('current_file', '')} ({proc}/{st.get('total', 0)})")
        elif self._was_indexing:
            self._was_indexing = False
            self.idx_banner.setVisible(False)
            self._refresh_header_and_folders()
            self.run_search_now()

    def run_search_now(self) -> None:
        query = self.search_input.text().strip()
        folder_id = self.cmb_folder.currentData()
        timeframe = self.cmb_timeframe.currentData() or "any"
        sort = self.cmb_sort.currentData() or "relevance"
        src_val = str(self.cmb_source.currentData() or "").strip()
        sources = [s.strip() for s in src_val.split(",") if s.strip()] if src_val else None

        res = run_search(
            self.db,
            self.embeddings,
            query=query,
            folder_id=folder_id,
            bucket=self.current_bucket,
            timeframe=timeframe,
            sort=sort,
            limit=50,
            oauth=self.oauth,
            sources=sources,
        )
        self.results = res["results"]
        stats = self.db.get_stats()
        if query:
            self.results_meta.setText(
                f"{res['total']} result{'s' if res['total'] != 1 else ''} in {res['took_ms']} ms · {res['engine']}"
            )
        else:
            self.results_meta.setText(
                f"Showing recent files · {stats['total_files']} indexed ({human_size(stats['total_bytes'])})"
            )
        self._render_results_list()
        if self.results:
            self.results_list.setCurrentRow(0)
        else:
            self._clear_preview()

    def _render_results_list(self) -> None:
        self.results_list.clear()
        dark = self.theme == "dark"
        for item in self.results:
            row_widget = ResultRowWidget(item, dark=dark)
            li = QListWidgetItem(self.results_list)
            li.setSizeHint(row_widget.sizeHint().expandedTo(QSize(0, 104)))
            li.setData(Qt.ItemDataRole.UserRole, item["id"])
            self.results_list.addItem(li)
            self.results_list.setItemWidget(li, row_widget)

    def _on_result_selected(self, row: int) -> None:
        if row < 0 or row >= len(self.results):
            return
        item = self.results[row]
        if item.get("is_remote"):
            self._show_remote_preview(item)
        else:
            self._show_preview(int(item["id"]))

    def _show_remote_preview(self, item: dict[str, Any]) -> None:
        self.active_file_id = None
        self.active_remote_item = item
        self.pv_cat.setText(f"{item.get('source_label', item['source'])} · {item['category']}".upper())
        self.pv_title.setText(item["name"])
        self.pv_path.setText(item.get("web_url") or item.get("path", ""))
        self.pv_image.setVisible(False)
        self.pv_palette_row.setVisible(False)
        self.pv_content_head.setVisible(False)
        self.pv_code.setVisible(False)
        self.pv_desc.setText(item.get("snippet") or item.get("summary") or "No preview available.")
        lines = [
            f"Source: {item.get('source_label', item['source'])}",
            f"Type: {item.get('category', '')}",
            f"Modified: {_fmt_date(item.get('modified_at'))}",
        ]
        if item.get("sender"):
            lines.append(f"From / Owner: {item['sender']}")
        if item.get("size"):
            lines.append(f"Size: {human_size(int(item['size']))}")
        self.pv_details.setText("\n".join(lines))
        self.btn_open.setText("Open in browser")
        self.btn_open.setEnabled(bool(item.get("web_url")))
        self.btn_copy.setEnabled(True)
        for b in (self.btn_reveal, self.btn_reindex, self.btn_ai_desc):
            b.setEnabled(False)

    def _clear_preview(self) -> None:
        self.active_file_id = None
        self.active_remote_item = None
        self.btn_open.setText("Open file")
        self.pv_cat.setText("EMPTY")
        self.pv_title.setText("No matching files")
        self.pv_path.setText("")
        self.pv_image.setVisible(False)
        self.pv_palette_row.setVisible(False)
        self.pv_content_head.setVisible(False)
        self.pv_code.setVisible(False)
        self.pv_desc.setText("Add a folder via Folders (or click Load sample files) to begin searching.")
        self.pv_details.setText("")
        for b in (self.btn_open, self.btn_reveal, self.btn_copy, self.btn_reindex, self.btn_ai_desc):
            b.setEnabled(False)

    def _show_preview(self, file_id: int) -> None:
        record = self.db.get_file(file_id)
        if not record:
            return
        self.active_file_id = file_id
        self.active_remote_item = None
        self.btn_open.setText("Open file")
        self.pv_cat.setText(f"{record['category']} {record.get('ext', '')}".strip().upper())
        self.pv_title.setText(record["name"])
        self.pv_path.setText(record["path"])

        for b in (self.btn_open, self.btn_reveal, self.btn_copy, self.btn_reindex, self.btn_ai_desc):
            b.setEnabled(True)

        meta = record.get("metadata") or {}
        if record["category"] == "image":
            pm = _load_thumb(record["path"], 380, 220)
            if pm is not None:
                self.pv_image.setPixmap(pm)
                self.pv_image.setVisible(True)
            else:
                self.pv_image.setVisible(False)
            colors = meta.get("dominant_colors") or []
            if colors:
                self.pv_palette_row.setText("Palette: " + "  ·  ".join(colors))
                self.pv_palette_row.setVisible(True)
            else:
                self.pv_palette_row.setVisible(False)
        else:
            self.pv_image.setVisible(False)
            self.pv_palette_row.setVisible(False)

        self.pv_desc.setText(record.get("ai_description") or record.get("summary") or "No description yet.")

        full_text = self.db.get_file_full_text(file_id)[:12000]
        if full_text.strip():
            self.pv_content_head.setVisible(True)
            self.pv_code.setPlainText(full_text)
            self.pv_code.setVisible(True)
        else:
            self.pv_content_head.setVisible(False)
            self.pv_code.setVisible(False)

        lines = [
            f"Folder: {record.get('folder_label', '')}",
            f"Size: {human_size(int(record.get('size', 0)))}",
            f"Modified: {meta.get('modified_date') or _fmt_date(record.get('modified_at'))}",
            f"MIME: {record.get('mime_type', '')}",
        ]
        if meta.get("pages"):
            lines.append(f"Pages: {meta['pages']}")
        if meta.get("slides"):
            lines.append(f"Slides: {meta['slides']}")
        if meta.get("sheets"):
            lines.append(f"Sheets: {', '.join(meta['sheets'])}")
        if meta.get("width") and meta.get("height"):
            lines.append(f"Dimensions: {meta['width']} × {meta['height']} ({meta.get('orientation', '')})")
        if meta.get("author"):
            lines.append(f"Author: {meta['author']}")
        if record.get("embedding_model"):
            lines.append(f"Index mode: {record['embedding_model']}")
        self.pv_details.setText("\n".join(lines))

    def _open_active_file(self) -> None:
        if self.active_remote_item and self.active_remote_item.get("web_url"):
            webbrowser.open(str(self.active_remote_item["web_url"]))
            return
        if self.active_file_id is None:
            return
        rec = self.db.get_file(self.active_file_id)
        if rec:
            ok, msg = open_file_in_os(rec["path"])
            if not ok:
                QMessageBox.warning(self, "Open file", msg)

    def _reveal_active_file(self) -> None:
        if self.active_file_id is None:
            return
        rec = self.db.get_file(self.active_file_id)
        if rec:
            ok, msg = reveal_in_folder(rec["path"])
            if not ok:
                QMessageBox.warning(self, "Show in folder", msg)

    def _copy_active_path(self) -> None:
        if self.active_remote_item:
            target = self.active_remote_item.get("web_url") or self.active_remote_item.get("path", "")
            QGuiApplication.clipboard().setText(str(target))
            self.statusBar().showMessage("Copied link to clipboard.", 2500)
            return
        if self.active_file_id is None:
            return
        rec = self.db.get_file(self.active_file_id)
        if rec:
            QGuiApplication.clipboard().setText(rec["path"])
            self.statusBar().showMessage("Copied file path to clipboard.", 2500)

    def _reindex_active_file(self) -> None:
        if self.active_file_id is None:
            return
        rec = self.db.get_file(self.active_file_id)
        if not rec:
            return
        p = Path(rec["path"])
        if p.is_file():
            self.indexer.index_single_file(int(rec["folder_id"]), Path(rec["folder_path"]), p, force=True)
            self._show_preview(self.active_file_id)
            self.statusBar().showMessage(f"Re-indexed {rec['name']}.", 2500)

    def _describe_active_file(self) -> None:
        if self.active_file_id is None:
            return
        c_stat = cloud_status(self.db.get_settings())
        if not c_stat["key_configured"] or c_stat["provider"] not in {"gemini", "openai"}:
            QMessageBox.information(
                self,
                "Cloud AI not configured",
                "Open Settings and configure a Gemini or OpenAI API key to generate AI descriptions.",
            )
            return
        self.btn_ai_desc.setEnabled(False)
        self.btn_ai_desc.setText("Generating…")
        self._describe_worker = DescribeWorker(self.db, self.embeddings, self.active_file_id)
        self._describe_worker.finished_ok.connect(self._on_describe_done)
        self._describe_worker.failed.connect(self._on_describe_fail)
        self._describe_worker.start()

    def _on_describe_done(self, desc: str) -> None:
        self.btn_ai_desc.setEnabled(True)
        self.btn_ai_desc.setText("Enhance with Cloud AI")
        self.pv_desc.setText(desc)
        self.statusBar().showMessage("Saved Cloud AI description.", 3000)

    def _on_describe_fail(self, err: str) -> None:
        self.btn_ai_desc.setEnabled(True)
        self.btn_ai_desc.setText("Enhance with Cloud AI")
        QMessageBox.warning(self, "Cloud AI Error", err)

    def _open_folders(self) -> None:
        dlg = FoldersDialog(self, self.db, self.indexer)
        dlg.setStyleSheet(self.styleSheet())
        dlg.folders_changed.connect(self._on_folders_changed)
        dlg.exec()

    def _on_folders_changed(self) -> None:
        self._refresh_header_and_folders()
        self.run_search_now()

    def _open_settings(self) -> None:
        dlg = SettingsDialog(self, self.db, self.embeddings, self.indexer, oauth=self.oauth)
        dlg.setStyleSheet(self.styleSheet())
        dlg.settings_saved.connect(self._on_folders_changed)
        dlg.exec()

    def closeEvent(self, event) -> None:
        self._poll_timer.stop()
        self.indexer.stop_background_services()
        self.db.close()
        super().closeEvent(event)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sift-desktop", description="Native PySide6 desktop GUI for Sift.")
    parser.add_argument("--data-dir", help="Custom directory for SQLite index and thumbnails")
    parser.add_argument("--load-sample", action="store_true", help="Create and index sample files if index is empty")
    parser.add_argument("--theme", choices=["light", "dark"], default="light", help="Initial UI theme")
    args = parser.parse_args(argv)

    if args.data_dir:
        os.environ["SIFT_DATA_DIR"] = str(Path(args.data_dir).expanduser().resolve())

    if args.load_sample:
        tmp_db = Database()
        if not tmp_db.list_folders():
            emb = EmbeddingEngine(enabled=bool(tmp_db.get_settings().get("enable_local_embeddings", True)))
            sample_dir = create_sample_workspace(get_data_dir() / "sample_workspace")
            fo = tmp_db.add_folder(str(sample_dir), label="Sample Files")
            Indexer(tmp_db, emb).index_folder_sync(int(fo["id"]), force=False)
        tmp_db.close()

    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("Sift")
    win = SiftDesktopWindow(theme=args.theme)
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
