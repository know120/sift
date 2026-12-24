"""Cross-platform configuration and default settings for Sift."""

from __future__ import annotations

import os
import platform
from pathlib import Path
from typing import Any

APP_NAME = "Sift"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765


def get_data_dir() -> Path:
    """Return a platform-appropriate writable data directory for Sift."""
    env_dir = os.environ.get("SIFT_DATA_DIR")
    if env_dir:
        path = Path(env_dir).expanduser().resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path

    system = platform.system().lower()
    if system == "windows":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        path = Path(base) / APP_NAME if base else Path.home() / f".{APP_NAME.lower()}"
    elif system == "darwin":
        path = Path.home() / "Library" / "Application Support" / APP_NAME
    else:
        xdg = os.environ.get("XDG_DATA_HOME")
        path = Path(xdg) / APP_NAME.lower() if xdg else Path.home() / ".local" / "share" / APP_NAME.lower()

    path.mkdir(parents=True, exist_ok=True)
    return path


def get_db_path() -> Path:
    return get_data_dir() / "sift.db"


def get_thumb_dir() -> Path:
    d = get_data_dir() / "thumbnails"
    d.mkdir(parents=True, exist_ok=True)
    return d


DEFAULT_IGNORE_PATTERNS: list[str] = [
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".venv",
    "venv",
    "env",
    "dist",
    "build",
    "target",
    ".next",
    ".nuxt",
    ".idea",
    ".vscode",
    "$RECYCLE.BIN",
    "System Volume Information",
    "Thumbs.db",
    ".DS_Store",
]

DEFAULT_SETTINGS: dict[str, Any] = {
    "search_mode": "hybrid_local",  # hybrid_local | hybrid_cloud
    "cloud_provider": "none",  # none | gemini | openai
    "gemini_model": "gemini-2.5-flash",
    "openai_model": "gpt-4o-mini",
    "gemini_api_key": "",
    "openai_api_key": "",
    "enable_local_embeddings": True,
    "embedding_model": "all-MiniLM-L6-v2",
    "clip_model": "clip-ViT-B-32",
    "enable_ocr": True,
    "cloud_caption_images": False,
    "cloud_rerank": True,
    "cloud_query_expand": True,
    "max_file_size_mb": 25,
    "max_text_chars": 120000,
    "chunk_size": 900,
    "chunk_overlap": 150,
    "index_hidden": False,
    "auto_watch": True,
    "ignore_patterns": DEFAULT_IGNORE_PATTERNS,
    # Federated work account connectors (Google Workspace & Microsoft 365)
    "federated_search_enabled": True,
    "google_client_id": "",
    "google_client_secret": "",
    "google_enable_gmail": True,
    "google_enable_drive": True,
    "google_enable_chat": True,
    "microsoft_client_id": "",
    "microsoft_client_secret": "",
    "microsoft_tenant_id": "organizations",
    "microsoft_enable_mail": True,
    "microsoft_enable_files": True,
    "microsoft_enable_teams": True,
}

# File extensions categorized for extraction and UI filtering
TEXT_CODE_EXTENSIONS: set[str] = {
    ".txt", ".md", ".markdown", ".rst", ".org", ".log", ".csv", ".tsv",
    ".json", ".jsonl", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf",
    ".env", ".xml", ".html", ".htm", ".css", ".scss", ".sass", ".less",
    ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".vue", ".svelte",
    ".py", ".pyi", ".ipynb", ".rb", ".php", ".java", ".kt", ".kts",
    ".scala", ".c", ".h", ".cpp", ".cc", ".cxx", ".hpp", ".cs", ".fs",
    ".go", ".rs", ".swift", ".m", ".mm", ".dart", ".lua", ".pl", ".r",
    ".sql", ".sh", ".bash", ".zsh", ".fish", ".bat", ".cmd", ".ps1",
    ".dockerfile", ".makefile", ".cmake", ".gradle", ".tf", ".hcl",
    ".proto", ".graphql", ".gql", ".tex", ".bib", ".srt", ".vtt",
}

SPECIAL_TEXT_FILENAMES: set[str] = {
    "readme", "license", "changelog", "makefile", "dockerfile",
    "procfile", "gemfile", "rakefile", "vagrantfile", ".gitignore",
    ".dockerignore", ".editorconfig", "requirements.txt",
}

DOCUMENT_EXTENSIONS: set[str] = {
    ".pdf", ".docx", ".pptx", ".xlsx", ".xlsm", ".odt", ".rtf",
}

IMAGE_EXTENSIONS: set[str] = {
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tiff", ".tif", ".ico",
}

MEDIA_EXTENSIONS: set[str] = {
    ".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm",
    ".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a",
}

ARCHIVE_EXTENSIONS: set[str] = {
    ".zip", ".tar", ".gz", ".bz2", ".xz", ".7z", ".rar",
}


def classify_extension(path: Path) -> str:
    ext = path.suffix.lower()
    name_lower = path.name.lower()
    if ext in DOCUMENT_EXTENSIONS:
        return "document"
    if ext in IMAGE_EXTENSIONS:
        return "image"
    if ext in TEXT_CODE_EXTENSIONS or name_lower in SPECIAL_TEXT_FILENAMES:
        return "code" if ext not in {".txt", ".md", ".markdown", ".rst", ".org", ".log", ".csv", ".tsv", ".tex", ".srt", ".vtt"} and name_lower not in {"readme", "license", "changelog"} else "text"
    if ext in MEDIA_EXTENSIONS:
        return "media"
    if ext in ARCHIVE_EXTENSIONS:
        return "archive"
    return "other"


def filter_category(file_category: str) -> str:
    """Group granular categories into UI filter buckets."""
    if file_category in {"text", "code"}:
        return "text_code"
    if file_category == "document":
        return "document"
    if file_category == "image":
        return "image"
    return "other"
