"""Background incremental file indexer and cross-platform live folder watcher."""

from __future__ import annotations

import fnmatch
import logging
import os
import queue
import threading
import time
from pathlib import Path
from typing import Any

from .cloud import cloud_status, describe_image_with_cloud
from .db import Database
from .embeddings import EmbeddingEngine
from .extractors import extract_file

logger = logging.getLogger(__name__)

try:
    from watchdog.events import FileSystemEvent, FileSystemEventHandler
    from watchdog.observers import Observer

    HAS_WATCHDOG = True
except ImportError:
    HAS_WATCHDOG = False
    FileSystemEventHandler = object  # type: ignore[assignment,misc]


def _is_ignored(name: str, patterns: list[str], index_hidden: bool) -> bool:
    if not index_hidden and name.startswith(".") and name not in {".env", ".gitignore"}:
        return True
    for pat in patterns:
        if fnmatch.fnmatch(name, pat) or fnmatch.fnmatch(name.lower(), pat.lower()):
            return True
    return False


class _WatchHandler(FileSystemEventHandler):
    def __init__(self, indexer: "Indexer", folder_id: int, folder_root: Path) -> None:
        self.indexer = indexer
        self.folder_id = folder_id
        self.folder_root = folder_root

    def _should_skip(self, src_path: str) -> bool:
        settings = self.indexer.db.get_settings()
        patterns = settings.get("ignore_patterns", [])
        index_hidden = bool(settings.get("index_hidden", False))
        try:
            rel = Path(src_path).relative_to(self.folder_root)
        except ValueError:
            return True
        return any(_is_ignored(part, patterns, index_hidden) for part in rel.parts)

    def on_created(self, event: FileSystemEvent) -> None:  # type: ignore[override]
        if not event.is_directory and not self._should_skip(str(event.src_path)):
            self.indexer.enqueue_single(self.folder_id, self.folder_root, Path(str(event.src_path)))

    def on_modified(self, event: FileSystemEvent) -> None:  # type: ignore[override]
        if not event.is_directory and not self._should_skip(str(event.src_path)):
            self.indexer.enqueue_single(self.folder_id, self.folder_root, Path(str(event.src_path)))

    def on_deleted(self, event: FileSystemEvent) -> None:  # type: ignore[override]
        if not event.is_directory:
            self.indexer.db.delete_file_by_path(str(Path(str(event.src_path)).resolve()))

    def on_moved(self, event: FileSystemEvent) -> None:  # type: ignore[override]
        if not event.is_directory:
            self.indexer.db.delete_file_by_path(str(Path(str(event.src_path)).resolve()))
            dest = Path(str(event.dest_path))
            if not self._should_skip(str(dest)):
                self.indexer.enqueue_single(self.folder_id, self.folder_root, dest)


class Indexer:
    """Thread-safe background indexer with live progress snapshots and watchdog support."""

    def __init__(self, db: Database, embeddings: EmbeddingEngine) -> None:
        self.db = db
        self.embeddings = embeddings
        self._lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._worker: threading.Thread | None = None
        self._single_queue: queue.Queue[tuple[int, Path, Path]] = queue.Queue()
        self._single_thread: threading.Thread | None = None
        self._observer: Any = None
        self._running_watcher = False
        self._state: dict[str, Any] = {
            "running": False,
            "folder_id": None,
            "folder_label": "",
            "total": 0,
            "processed": 0,
            "indexed": 0,
            "skipped": 0,
            "removed": 0,
            "failed": 0,
            "current_file": "",
            "started_at": None,
            "finished_at": None,
            "last_error": "",
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            snap = dict(self._state)
        snap["watcher_active"] = self._running_watcher
        snap["watchdog_available"] = HAS_WATCHDOG
        return snap

    def cancel(self) -> None:
        self._cancel_event.set()

    def start_background_services(self) -> None:
        if self._single_thread is None or not self._single_thread.is_alive():
            self._single_thread = threading.Thread(target=self._single_worker, daemon=True, name="sift-single-idx")
            self._single_thread.start()
        self.restart_watcher()

    def stop_background_services(self) -> None:
        self.cancel()
        if self._observer is not None:
            try:
                self._observer.stop()
                self._observer.join(timeout=3)
            except Exception:
                pass
            self._observer = None
            self._running_watcher = False

    def restart_watcher(self) -> None:
        if not HAS_WATCHDOG:
            return
        if self._observer is not None:
            try:
                self._observer.stop()
                self._observer.join(timeout=2)
            except Exception:
                pass
            self._observer = None
            self._running_watcher = False

        settings = self.db.get_settings()
        if not settings.get("auto_watch", True):
            return

        folders = self.db.list_folders()
        if not folders:
            return

        observer = Observer()
        scheduled = 0
        for fo in folders:
            if not fo.get("enabled", 1):
                continue
            p = Path(fo["path"])
            if p.is_dir():
                try:
                    observer.schedule(_WatchHandler(self, int(fo["id"]), p), str(p), recursive=True)
                    scheduled += 1
                except Exception as exc:
                    logger.warning("Failed to watch %s: %s", p, exc)
        if scheduled > 0:
            observer.start()
            self._observer = observer
            self._running_watcher = True

    def enqueue_single(self, folder_id: int, folder_root: Path, path: Path) -> None:
        self._single_queue.put((folder_id, folder_root, path))

    def _single_worker(self) -> None:
        while True:
            folder_id, folder_root, path = self._single_queue.get()
            try:
                time.sleep(0.15)  # brief debounce for writes finishing
                if path.is_file():
                    self.index_single_file(folder_id, folder_root, path, force=True)
            except Exception as exc:
                logger.warning("Live watch indexing error for %s: %s", path, exc)
            finally:
                self._single_queue.task_done()

    def start_index(self, folder_id: int | None = None, force: bool = False) -> bool:
        with self._lock:
            if self._state["running"]:
                return False
            self._cancel_event.clear()
            self._state.update(
                {
                    "running": True,
                    "folder_id": folder_id,
                    "folder_label": "",
                    "total": 0,
                    "processed": 0,
                    "indexed": 0,
                    "skipped": 0,
                    "removed": 0,
                    "failed": 0,
                    "current_file": "Scanning folders…",
                    "started_at": time.time(),
                    "finished_at": None,
                    "last_error": "",
                }
            )
        self._worker = threading.Thread(
            target=self._run_job, args=(folder_id, force), daemon=True, name="sift-indexer"
        )
        self._worker.start()
        return True

    def index_folder_sync(self, folder_id: int, force: bool = False) -> dict[str, Any]:
        """Run indexing synchronously (used by tests and CLI)."""
        self._cancel_event.clear()
        return self._index_one_folder(folder_id, force=force)

    def _run_job(self, folder_id: int | None, force: bool) -> None:
        try:
            folders = (
                [fo for fo in [self.db.get_folder(folder_id)] if fo]
                if folder_id is not None
                else self.db.list_folders()
            )
            for fo in folders:
                if self._cancel_event.is_set():
                    break
                with self._lock:
                    self._state["folder_id"] = fo["id"]
                    self._state["folder_label"] = fo["label"]
                self._index_one_folder(int(fo["id"]), force=force)
        except Exception as exc:
            logger.exception("Indexing job error")
            with self._lock:
                self._state["last_error"] = str(exc)
        finally:
            with self._lock:
                self._state["running"] = False
                self._state["current_file"] = ""
                self._state["finished_at"] = time.time()

    def _index_one_folder(self, folder_id: int, force: bool = False) -> dict[str, Any]:
        folder = self.db.get_folder(folder_id)
        if not folder:
            return {"indexed": 0, "skipped": 0, "removed": 0, "failed": 0}
        root = Path(folder["path"])
        if not root.is_dir():
            return {"indexed": 0, "skipped": 0, "removed": 0, "failed": 1, "error": f"Folder not found: {root}"}

        settings = self.db.get_settings()
        ignore_patterns: list[str] = list(settings.get("ignore_patterns") or [])
        index_hidden = bool(settings.get("index_hidden", False))

        # Walk directory tree cleanly across Windows/Linux
        discovered: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(root):
            if self._cancel_event.is_set():
                break
            dirnames[:] = [
                d for d in sorted(dirnames) if not _is_ignored(d, ignore_patterns, index_hidden)
            ]
            for fname in sorted(filenames):
                if _is_ignored(fname, ignore_patterns, index_hidden):
                    continue
                discovered.append(Path(dirpath) / fname)

        with self._lock:
            self._state["total"] += len(discovered)

        existing = self.db.get_file_signatures(folder_id)
        seen_paths: set[str] = set()
        counts = {"indexed": 0, "skipped": 0, "removed": 0, "failed": 0}

        for fpath in discovered:
            if self._cancel_event.is_set():
                break
            try:
                resolved = str(fpath.resolve())
                seen_paths.add(resolved)
                st = fpath.stat()
            except OSError:
                counts["failed"] += 1
                with self._lock:
                    self._state["processed"] += 1
                    self._state["failed"] += 1
                continue

            with self._lock:
                self._state["current_file"] = fpath.name

            sig = existing.get(resolved)
            if not force and sig and sig[1] == st.st_size and sig[2] == st.st_mtime_ns:
                counts["skipped"] += 1
                with self._lock:
                    self._state["processed"] += 1
                    self._state["skipped"] += 1
                continue

            ok = self.index_single_file(folder_id, root, fpath, settings=settings, force=force)
            if ok:
                counts["indexed"] += 1
                with self._lock:
                    self._state["processed"] += 1
                    self._state["indexed"] += 1
            else:
                counts["failed"] += 1
                with self._lock:
                    self._state["processed"] += 1
                    self._state["failed"] += 1

        # Remove files deleted since last scan
        if not self._cancel_event.is_set():
            stale_ids = [sig[0] for p, sig in existing.items() if p not in seen_paths]
            if stale_ids:
                self.db.delete_files_by_ids(stale_ids)
                counts["removed"] = len(stale_ids)
                with self._lock:
                    self._state["removed"] += len(stale_ids)

        self.db.update_folder_indexed(folder_id, len(seen_paths))
        return counts

    def index_single_file(
        self,
        folder_id: int,
        folder_root: Path,
        fpath: Path,
        *,
        settings: dict[str, Any] | None = None,
        force: bool = False,
    ) -> bool:
        try:
            cfg = settings or self.db.get_settings()
            resolved = fpath.resolve()
            st = resolved.stat()
            extracted = extract_file(
                resolved,
                folder_root,
                max_file_size_mb=int(cfg.get("max_file_size_mb", 25)),
                max_text_chars=int(cfg.get("max_text_chars", 120000)),
                chunk_size=int(cfg.get("chunk_size", 900)),
                chunk_overlap=int(cfg.get("chunk_overlap", 150)),
                enable_ocr=bool(cfg.get("enable_ocr", True)),
            )

            ai_desc = ""
            c_stat = cloud_status(cfg)
            if (
                extracted.category == "image"
                and c_stat["enabled"]
                and cfg.get("cloud_caption_images", False)
            ):
                try:
                    ai_desc = describe_image_with_cloud(resolved, cfg)
                except Exception as exc:
                    logger.warning("Cloud image caption failed for %s: %s", resolved, exc)

            # Build combined text representation for local dense embedding
            doc_for_embedding = "\n".join(
                p
                for p in [
                    resolved.name,
                    extracted.path_tokens,
                    ai_desc or extracted.summary,
                    extracted.content_preview[:1500],
                ]
                if p
            )
            text_vec = None
            chunk_pairs: list[tuple[str, Any]] = []
            emb_model = self.embeddings.active_model_label()

            if self.embeddings.enabled:
                texts_to_embed = [doc_for_embedding] + extracted.chunks
                embedded = self.embeddings.embed_texts(texts_to_embed)
                if embedded:
                    text_vec = embedded[0]
                    chunk_pairs = list(zip(extracted.chunks, embedded[1:]))
                else:
                    chunk_pairs = [(c, None) for c in extracted.chunks]
            else:
                chunk_pairs = [(c, None) for c in extracted.chunks]

            img_vec = None
            if extracted.category == "image" and self.embeddings.enabled:
                img_vec = self.embeddings.embed_image(resolved)

            self.db.upsert_file(
                folder_id=folder_id,
                path=str(resolved),
                name=resolved.name,
                ext=resolved.suffix.lower(),
                category=extracted.category,
                size=st.st_size,
                mtime_ns=st.st_mtime_ns,
                modified_at=st.st_mtime,
                mime_type=extracted.mime_type,
                path_tokens=extracted.path_tokens,
                summary=extracted.summary,
                content_preview=extracted.content_preview,
                full_text=extracted.full_text,
                metadata=extracted.metadata,
                metadata_text=extracted.metadata_text,
                ai_description=ai_desc,
                text_embedding=text_vec,
                image_embedding=img_vec,
                embedding_model=emb_model if (text_vec is not None or img_vec is not None) else "lexical-hybrid",
                chunks=chunk_pairs,
                status="error" if extracted.error else "indexed",
                error=extracted.error,
            )
            return True
        except Exception as exc:
            logger.warning("Failed to index %s: %s", fpath, exc)
            return False
