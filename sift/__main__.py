"""CLI entry point for launching Sift on Windows, Linux, and macOS."""

from __future__ import annotations

import argparse
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn

from .config import DEFAULT_HOST, DEFAULT_PORT
from .platform_utils import normalize_path
from .sample_data import create_sample_workspace
from .server import create_app


def _open_browser_later(url: str, delay: float = 0.9) -> None:
    def _runner() -> None:
        time.sleep(delay)
        try:
            webbrowser.open(url)
        except Exception:
            pass

    threading.Thread(target=_runner, daemon=True).start()


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="sift",
        description="Search local files by natural-language description (Windows & Linux).",
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"Bind host (default: {DEFAULT_HOST})")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"Bind port (default: {DEFAULT_PORT})")
    parser.add_argument("--no-browser", action="store_true", help="Do not open the web browser automatically")
    parser.add_argument("--add-folder", action="append", default=[], help="Add and index a folder on startup")
    parser.add_argument("--load-sample", action="store_true", help="Create and index sample files on first launch")
    parser.add_argument("--data-dir", help="Custom directory for SQLite index and thumbnails")
    args = parser.parse_args()

    if args.data_dir:
        import os

        os.environ["SIFT_DATA_DIR"] = str(Path(args.data_dir).expanduser().resolve())

    app = create_app(start_services=True)
    db = app.state.db
    indexer = app.state.indexer

    for raw in args.add_folder:
        p = Path(normalize_path(raw))
        if p.is_dir():
            fo = db.add_folder(str(p))
            indexer.start_index(folder_id=int(fo["id"]), force=False)

    if args.load_sample and not db.list_folders():
        from .config import get_data_dir

        sample_dir = create_sample_workspace(get_data_dir() / "sample_workspace")
        fo = db.add_folder(str(sample_dir), label="Sample Files")
        indexer.index_folder_sync(int(fo["id"]), force=False)

    url = f"http://{args.host}:{args.port}"
    print(f"Sift is running at {url}")
    if not args.no_browser:
        _open_browser_later(url)

    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
