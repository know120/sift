"""SQLite storage layer with FTS5 full-text search and vector embedding BLOBs."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np

from .config import DEFAULT_SETTINGS, get_db_path


def vec_to_blob(vec: np.ndarray | None) -> bytes | None:
    if vec is None:
        return None
    arr = np.asarray(vec, dtype=np.float32)
    if arr.size == 0:
        return None
    norm = float(np.linalg.norm(arr))
    if norm > 0:
        arr = arr / norm
    return arr.tobytes()


def blob_to_vec(blob: bytes | None) -> np.ndarray | None:
    if not blob:
        return None
    return np.frombuffer(blob, dtype=np.float32)


class Database:
    """Thread-safe SQLite database wrapper for Sift."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path else get_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=30.0)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute("PRAGMA foreign_keys=ON;")

            cur.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS folders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    path TEXT NOT NULL UNIQUE,
                    label TEXT NOT NULL,
                    added_at REAL NOT NULL,
                    last_indexed_at REAL,
                    file_count INTEGER NOT NULL DEFAULT 0,
                    enabled INTEGER NOT NULL DEFAULT 1
                );

                CREATE TABLE IF NOT EXISTS files (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    folder_id INTEGER NOT NULL REFERENCES folders(id) ON DELETE CASCADE,
                    path TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    ext TEXT NOT NULL,
                    category TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    modified_at REAL NOT NULL,
                    mime_type TEXT NOT NULL,
                    path_tokens TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    content_preview TEXT NOT NULL,
                    ai_description TEXT NOT NULL DEFAULT '',
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    text_embedding BLOB,
                    image_embedding BLOB,
                    embedding_model TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'indexed',
                    error TEXT NOT NULL DEFAULT '',
                    indexed_at REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_files_folder ON files(folder_id);
                CREATE INDEX IF NOT EXISTS idx_files_category ON files(category);
                CREATE INDEX IF NOT EXISTS idx_files_modified ON files(modified_at);

                CREATE TABLE IF NOT EXISTS chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
                    chunk_index INTEGER NOT NULL,
                    text TEXT NOT NULL,
                    embedding BLOB
                );

                CREATE INDEX IF NOT EXISTS idx_chunks_file ON chunks(file_id);

                CREATE VIRTUAL TABLE IF NOT EXISTS files_fts USING fts5(
                    file_id UNINDEXED,
                    name,
                    path_tokens,
                    summary,
                    content,
                    ai_description,
                    metadata_text,
                    tokenize='porter unicode61'
                );
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ── Settings ─────────────────────────────────────────────────────────────

    def get_settings(self) -> dict[str, Any]:
        result = dict(DEFAULT_SETTINGS)
        with self._lock:
            rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
        for row in rows:
            try:
                result[row["key"]] = json.loads(row["value"])
            except json.JSONDecodeError:
                result[row["key"]] = row["value"]
        return result

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        allowed = set(DEFAULT_SETTINGS.keys())
        with self._lock:
            for key, val in updates.items():
                if key not in allowed:
                    continue
                self._conn.execute(
                    "INSERT INTO settings(key, value) VALUES(?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, json.dumps(val)),
                )
            self._conn.commit()
        return self.get_settings()

    # ── Folders ──────────────────────────────────────────────────────────────

    def add_folder(self, path: str, label: str | None = None) -> dict[str, Any]:
        now = time.time()
        lbl = label or Path(path).name or path
        with self._lock:
            self._conn.execute(
                "INSERT INTO folders(path, label, added_at) VALUES(?, ?, ?) "
                "ON CONFLICT(path) DO UPDATE SET label=excluded.label, enabled=1",
                (path, lbl, now),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM folders WHERE path=?", (path,)).fetchone()
        return dict(row)

    def list_folders(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT f.*, COUNT(fi.id) AS actual_file_count,
                       COALESCE(SUM(fi.size), 0) AS total_bytes
                FROM folders f
                LEFT JOIN files fi ON fi.folder_id = f.id
                GROUP BY f.id
                ORDER BY f.added_at DESC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def get_folder(self, folder_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM folders WHERE id=?", (folder_id,)).fetchone()
        return dict(row) if row else None

    def delete_folder(self, folder_id: int) -> bool:
        with self._lock:
            file_ids = [
                r["id"]
                for r in self._conn.execute("SELECT id FROM files WHERE folder_id=?", (folder_id,)).fetchall()
            ]
            for fid in file_ids:
                self._conn.execute("DELETE FROM files_fts WHERE file_id=?", (fid,))
            cur = self._conn.execute("DELETE FROM folders WHERE id=?", (folder_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def update_folder_indexed(self, folder_id: int, file_count: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE folders SET last_indexed_at=?, file_count=? WHERE id=?",
                (time.time(), file_count, folder_id),
            )
            self._conn.commit()

    # ── Files ────────────────────────────────────────────────────────────────

    def get_file_signatures(self, folder_id: int) -> dict[str, tuple[int, int, int]]:
        """Map path -> (id, size, mtime_ns) for fast incremental indexing."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, path, size, mtime_ns FROM files WHERE folder_id=?",
                (folder_id,),
            ).fetchall()
        return {r["path"]: (r["id"], r["size"], r["mtime_ns"]) for r in rows}

    def upsert_file(
        self,
        *,
        folder_id: int,
        path: str,
        name: str,
        ext: str,
        category: str,
        size: int,
        mtime_ns: int,
        modified_at: float,
        mime_type: str,
        path_tokens: str,
        summary: str,
        content_preview: str,
        full_text: str,
        metadata: dict[str, Any],
        metadata_text: str,
        ai_description: str = "",
        text_embedding: np.ndarray | None = None,
        image_embedding: np.ndarray | None = None,
        embedding_model: str = "",
        chunks: list[tuple[str, np.ndarray | None]] | None = None,
        status: str = "indexed",
        error: str = "",
    ) -> int:
        now = time.time()
        meta_json = json.dumps(metadata, ensure_ascii=False)
        t_blob = vec_to_blob(text_embedding)
        i_blob = vec_to_blob(image_embedding)

        with self._lock:
            existing = self._conn.execute("SELECT id, ai_description FROM files WHERE path=?", (path,)).fetchone()
            if existing:
                file_id = int(existing["id"])
                final_ai_desc = ai_description if ai_description else existing["ai_description"]
                self._conn.execute(
                    """
                    UPDATE files SET
                        folder_id=?, name=?, ext=?, category=?, size=?, mtime_ns=?,
                        modified_at=?, mime_type=?, path_tokens=?, summary=?,
                        content_preview=?, ai_description=?, metadata_json=?,
                        text_embedding=?, image_embedding=?, embedding_model=?,
                        status=?, error=?, indexed_at=?
                    WHERE id=?
                    """,
                    (
                        folder_id, name, ext, category, size, mtime_ns,
                        modified_at, mime_type, path_tokens, summary,
                        content_preview, final_ai_desc, meta_json,
                        t_blob, i_blob, embedding_model,
                        status, error, now, file_id,
                    ),
                )
                self._conn.execute("DELETE FROM chunks WHERE file_id=?", (file_id,))
                self._conn.execute("DELETE FROM files_fts WHERE file_id=?", (file_id,))
            else:
                final_ai_desc = ai_description
                cur = self._conn.execute(
                    """
                    INSERT INTO files(
                        folder_id, path, name, ext, category, size, mtime_ns,
                        modified_at, mime_type, path_tokens, summary,
                        content_preview, ai_description, metadata_json,
                        text_embedding, image_embedding, embedding_model,
                        status, error, indexed_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        folder_id, path, name, ext, category, size, mtime_ns,
                        modified_at, mime_type, path_tokens, summary,
                        content_preview, final_ai_desc, meta_json,
                        t_blob, i_blob, embedding_model,
                        status, error, now,
                    ),
                )
                file_id = int(cur.lastrowid)

            if chunks:
                self._conn.executemany(
                    "INSERT INTO chunks(file_id, chunk_index, text, embedding) VALUES(?,?,?,?)",
                    [(file_id, idx, text, vec_to_blob(emb)) for idx, (text, emb) in enumerate(chunks)],
                )

            self._conn.execute(
                """
                INSERT INTO files_fts(
                    file_id, name, path_tokens, summary, content, ai_description, metadata_text
                ) VALUES(?,?,?,?,?,?,?)
                """,
                (
                    file_id,
                    name,
                    path_tokens,
                    summary,
                    full_text[:100000],
                    final_ai_desc,
                    metadata_text,
                ),
            )
            self._conn.commit()
            return file_id

    def update_ai_description(
        self,
        file_id: int,
        ai_description: str,
        text_embedding: np.ndarray | None = None,
        embedding_model: str | None = None,
    ) -> None:
        with self._lock:
            if text_embedding is not None:
                self._conn.execute(
                    "UPDATE files SET ai_description=?, text_embedding=?, embedding_model=? WHERE id=?",
                    (ai_description, vec_to_blob(text_embedding), embedding_model or "", file_id),
                )
            else:
                self._conn.execute(
                    "UPDATE files SET ai_description=? WHERE id=?",
                    (ai_description, file_id),
                )
            # Refresh FTS row with new description
            row = self._conn.execute(
                "SELECT file_id, name, path_tokens, summary, content, metadata_text FROM files_fts WHERE file_id=?",
                (file_id,),
            ).fetchone()
            if row:
                self._conn.execute("DELETE FROM files_fts WHERE file_id=?", (file_id,))
                self._conn.execute(
                    """
                    INSERT INTO files_fts(
                        file_id, name, path_tokens, summary, content, ai_description, metadata_text
                    ) VALUES(?,?,?,?,?,?,?)
                    """,
                    (
                        file_id,
                        row["name"],
                        row["path_tokens"],
                        row["summary"],
                        row["content"],
                        ai_description,
                        row["metadata_text"],
                    ),
                )
            self._conn.commit()

    def delete_file_by_path(self, path: str) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT id FROM files WHERE path=?", (path,)).fetchone()
            if not row:
                return False
            self._conn.execute("DELETE FROM files_fts WHERE file_id=?", (row["id"],))
            self._conn.execute("DELETE FROM files WHERE id=?", (row["id"],))
            self._conn.commit()
            return True

    def delete_files_by_ids(self, file_ids: list[int]) -> None:
        if not file_ids:
            return
        with self._lock:
            for fid in file_ids:
                self._conn.execute("DELETE FROM files_fts WHERE file_id=?", (fid,))
                self._conn.execute("DELETE FROM files WHERE id=?", (fid,))
            self._conn.commit()

    def get_file(self, file_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT f.*, fo.label AS folder_label, fo.path AS folder_path
                FROM files f
                JOIN folders fo ON fo.id = f.folder_id
                WHERE f.id=?
                """,
                (file_id,),
            ).fetchone()
        if not row:
            return None
        d = dict(row)
        d.pop("text_embedding", None)
        d.pop("image_embedding", None)
        d["metadata"] = json.loads(d.pop("metadata_json") or "{}")
        return d

    def get_file_full_text(self, file_id: int) -> str:
        with self._lock:
            row = self._conn.execute(
                "SELECT content FROM files_fts WHERE file_id=?", (file_id,)
            ).fetchone()
        return row["content"] if row else ""

    def list_files_for_search(
        self,
        *,
        folder_id: int | None = None,
        categories: list[str] | None = None,
        modified_after: float | None = None,
        modified_before: float | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if folder_id is not None:
            clauses.append("f.folder_id = ?")
            params.append(folder_id)
        if categories:
            placeholders = ",".join("?" for _ in categories)
            clauses.append(f"f.category IN ({placeholders})")
            params.extend(categories)
        if modified_after is not None:
            clauses.append("f.modified_at >= ?")
            params.append(modified_after)
        if modified_before is not None:
            clauses.append("f.modified_at <= ?")
            params.append(modified_before)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT f.id, f.folder_id, fo.label AS folder_label, fo.path AS folder_path,
                       f.path, f.name, f.ext, f.category, f.size, f.modified_at, f.mime_type,
                       f.path_tokens, f.summary, f.content_preview, f.ai_description,
                       f.metadata_json, f.text_embedding, f.image_embedding, f.embedding_model,
                       f.indexed_at
                FROM files f
                JOIN folders fo ON fo.id = f.folder_id
                {where}
                """,
                params,
            ).fetchall()
        results: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["metadata"] = json.loads(d.pop("metadata_json") or "{}")
            results.append(d)
        return results

    def list_recent_files(self, limit: int = 24, folder_id: int | None = None) -> list[dict[str, Any]]:
        where = "WHERE f.folder_id = ?" if folder_id is not None else ""
        params: tuple[Any, ...] = (folder_id, limit) if folder_id is not None else (limit,)
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT f.id, f.folder_id, fo.label AS folder_label, fo.path AS folder_path,
                       f.path, f.name, f.ext, f.category, f.size, f.modified_at, f.mime_type,
                       f.summary, f.content_preview, f.ai_description, f.metadata_json, f.indexed_at
                FROM files f
                JOIN folders fo ON fo.id = f.folder_id
                {where}
                ORDER BY f.modified_at DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        results = []
        for r in rows:
            d = dict(r)
            d["metadata"] = json.loads(d.pop("metadata_json") or "{}")
            results.append(d)
        return results

    def fts_search(self, match_query: str, limit: int = 200) -> dict[int, float]:
        """Run an FTS5 BM25 query and return {file_id: normalized_score}."""
        if not match_query.strip():
            return {}
        try:
            with self._lock:
                rows = self._conn.execute(
                    """
                    SELECT file_id,
                           bm25(files_fts, 0.0, 5.0, 3.0, 2.5, 1.5, 4.0, 2.0) AS rank
                    FROM files_fts
                    WHERE files_fts MATCH ?
                    ORDER BY rank
                    LIMIT ?
                    """,
                    (match_query, limit),
                ).fetchall()
        except sqlite3.OperationalError:
            return {}
        if not rows:
            return {}
        # SQLite bm25() returns negative scores where more negative is better.
        scores = {int(r["file_id"]): max(0.0, -float(r["rank"])) for r in rows}
        max_score = max(scores.values()) if scores else 1.0
        if max_score > 0:
            scores = {k: v / max_score for k, v in scores.items()}
        return scores

    def get_chunks_for_files(self, file_ids: list[int]) -> dict[int, list[dict[str, Any]]]:
        if not file_ids:
            return {}
        out: dict[int, list[dict[str, Any]]] = {}
        # Batch in chunks of 500 to stay under SQLite parameter limits
        with self._lock:
            for i in range(0, len(file_ids), 500):
                batch = file_ids[i : i + 500]
                placeholders = ",".join("?" for _ in batch)
                rows = self._conn.execute(
                    f"SELECT file_id, chunk_index, text, embedding FROM chunks WHERE file_id IN ({placeholders}) ORDER BY chunk_index",
                    batch,
                ).fetchall()
                for r in rows:
                    out.setdefault(int(r["file_id"]), []).append(dict(r))
        return out

    def get_stats(self) -> dict[str, Any]:
        with self._lock:
            total_files = self._conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            total_bytes = self._conn.execute("SELECT COALESCE(SUM(size), 0) FROM files").fetchone()[0]
            folder_count = self._conn.execute("SELECT COUNT(*) FROM folders").fetchone()[0]
            embedded_files = self._conn.execute(
                "SELECT COUNT(*) FROM files WHERE text_embedding IS NOT NULL OR image_embedding IS NOT NULL"
            ).fetchone()[0]
            cat_rows = self._conn.execute(
                "SELECT category, COUNT(*) AS cnt FROM files GROUP BY category"
            ).fetchall()
            chunk_count = self._conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        by_cat = {r["category"]: r["cnt"] for r in cat_rows}
        return {
            "total_files": total_files,
            "total_bytes": total_bytes,
            "folder_count": folder_count,
            "embedded_files": embedded_files,
            "chunk_count": chunk_count,
            "categories": by_cat,
            "buckets": {
                "text_code": by_cat.get("text", 0) + by_cat.get("code", 0),
                "document": by_cat.get("document", 0),
                "image": by_cat.get("image", 0),
                "other": by_cat.get("media", 0) + by_cat.get("archive", 0) + by_cat.get("other", 0),
            },
        }

    def clear_index(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM chunks")
            self._conn.execute("DELETE FROM files_fts")
            self._conn.execute("DELETE FROM files")
            self._conn.execute("UPDATE folders SET last_indexed_at=NULL, file_count=0")
            self._conn.commit()
