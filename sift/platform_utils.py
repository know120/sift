"""Cross-platform OS utilities for Windows, Linux, and macOS."""

from __future__ import annotations

import os
import platform
import shutil
import string
import subprocess
from pathlib import Path
from typing import Any


def normalize_path(path_str: str | Path) -> str:
    """Normalize a path cleanly across Windows and Linux."""
    return str(Path(path_str).expanduser().resolve())


def get_os_info() -> dict[str, str]:
    return {
        "system": platform.system(),
        "release": platform.release(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "home": str(Path.home()),
    }


def list_roots() -> list[dict[str, str]]:
    """Return filesystem root locations (drives on Windows, / and home on Linux/macOS)."""
    system = platform.system().lower()
    roots: list[dict[str, str]] = []

    home = Path.home()
    roots.append({"label": f"Home ({home.name or home})", "path": str(home), "kind": "home"})

    for sub in ("Documents", "Downloads", "Desktop", "Pictures"):
        candidate = home / sub
        if candidate.is_dir():
            roots.append({"label": sub, "path": str(candidate), "kind": "shortcut"})

    if system == "windows":
        for letter in string.ascii_uppercase:
            drive = Path(f"{letter}:\\")
            if drive.exists():
                roots.append({"label": f"Drive {letter}:", "path": str(drive), "kind": "drive"})
    else:
        roots.append({"label": "Root (/)", "path": "/", "kind": "drive"})
        for mount_parent in ("/mnt", "/media"):
            mp = Path(mount_parent)
            if mp.is_dir():
                try:
                    for entry in sorted(mp.iterdir()):
                        if entry.is_dir():
                            roots.append({"label": entry.name, "path": str(entry), "kind": "drive"})
                except PermissionError:
                    pass

    return roots


def browse_directory(path_str: str | None = None, show_hidden: bool = False) -> dict[str, Any]:
    """List subdirectories of a given path for the cross-platform folder picker."""
    target = Path(path_str).expanduser().resolve() if path_str else Path.home().resolve()
    if not target.exists():
        raise FileNotFoundError(f"Directory not found: {target}")
    if not target.is_dir():
        target = target.parent

    entries: list[dict[str, Any]] = []
    error: str | None = None
    try:
        for entry in sorted(target.iterdir(), key=lambda p: p.name.lower()):
            if not show_hidden and entry.name.startswith("."):
                continue
            try:
                if entry.is_dir():
                    entries.append({"name": entry.name, "path": str(entry)})
            except PermissionError:
                continue
    except PermissionError:
        error = "Permission denied while reading this directory."

    parent = str(target.parent) if target.parent != target else None
    return {
        "current": str(target),
        "parent": parent,
        "roots": list_roots(),
        "directories": entries[:500],
        "error": error,
    }


def open_file_in_os(path_str: str) -> tuple[bool, str]:
    """Open a file with the user's default OS application."""
    path = Path(path_str)
    if not path.exists():
        return False, "File no longer exists on disk."

    system = platform.system().lower()
    try:
        if system == "windows":
            os.startfile(str(path))  # type: ignore[attr-defined]
            return True, "Opened with default Windows application."
        if system == "darwin":
            subprocess.Popen(["open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, "Opened with default macOS application."
        if shutil.which("xdg-open"):
            subprocess.Popen(["xdg-open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, "Opened with default Linux application."
        return False, "No opener (xdg-open) found in this environment."
    except Exception as exc:
        return False, f"Failed to open file: {exc}"


def reveal_in_folder(path_str: str) -> tuple[bool, str]:
    """Open the containing folder and highlight the file where supported."""
    path = Path(path_str)
    if not path.exists():
        return False, "File no longer exists on disk."

    system = platform.system().lower()
    try:
        if system == "windows":
            subprocess.Popen(["explorer", "/select,", str(path)])
            return True, "Revealed in File Explorer."
        if system == "darwin":
            subprocess.Popen(["open", "-R", str(path)])
            return True, "Revealed in Finder."
        parent = str(path.parent)
        for fm in ("nautilus", "dolphin", "nemo", "thunar"):
            if shutil.which(fm):
                args = [fm, "--select", str(path)] if fm in {"nautilus", "dolphin"} else [fm, parent]
                subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True, f"Opened in {fm}."
        if shutil.which("xdg-open"):
            subprocess.Popen(["xdg-open", parent], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, "Opened containing folder."
        return False, "No file manager (xdg-open) found in this environment."
    except Exception as exc:
        return False, f"Failed to reveal file: {exc}"


def human_size(num_bytes: int) -> str:
    size = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{num_bytes} B"
