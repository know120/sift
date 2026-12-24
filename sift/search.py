"""Hybrid natural-language file search engine combining lexical, fuzzy, semantic, and optional cloud AI."""

from __future__ import annotations

import math
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from typing import Any

import numpy as np

from .cloud import (
    cloud_status,
    expand_query_with_cloud,
    rerank_results_with_cloud,
)
from .config import filter_category
from .connectors.base import ALL_REMOTE_SOURCES, OAuthManager
from .connectors.google_workspace import search_google_workspace
from .connectors.microsoft365 import search_microsoft365
from .db import Database, blob_to_vec
from .embeddings import EmbeddingEngine

_STOPWORDS: set[str] = {
    "a", "an", "the", "and", "or", "but", "if", "then", "of", "to", "in", "on", "at",
    "for", "with", "about", "from", "by", "as", "is", "are", "was", "were", "be", "been",
    "that", "this", "these", "those", "it", "its", "my", "me", "i", "we", "our", "you",
    "your", "find", "show", "search", "looking", "look", "get", "give", "where", "which",
    "file", "files", "something", "stuff", "thing", "things", "has", "have", "had",
}

# Lightweight offline synonym groups to help zero-dependency description matching
_SYNONYM_GROUPS: list[set[str]] = [
    {"invoice", "receipt", "bill", "billing", "payment", "expense", "purchase", "statement"},
    {"tax", "taxes", "irs", "gst", "vat", "return", "w2", "1099", "filing"},
    {"budget", "finance", "financial", "salary", "payroll", "forecast", "revenue", "profit", "cost", "pricing"},
    {"contract", "agreement", "nda", "terms", "policy", "legal", "license", "lease"},
    {"resume", "cv", "curriculum", "bio", "portfolio", "profile"},
    {"meeting", "notes", "minutes", "agenda", "standup", "retro", "recap", "summary"},
    {"plan", "roadmap", "proposal", "spec", "specification", "architecture", "design", "rfc", "prd"},
    {"report", "analysis", "metrics", "kpi", "dashboard", "quarterly", "annual", "audit"},
    {"photo", "picture", "pic", "image", "img", "snapshot", "portrait", "wallpaper"},
    {"screenshot", "screen", "capture", "ui", "mockup", "wireframe", "interface"},
    {"chart", "graph", "plot", "diagram", "flowchart", "visual", "analytics"},
    {"code", "script", "program", "source", "module", "function", "class", "implementation"},
    {"api", "endpoint", "rest", "graphql", "webhook", "server", "backend", "route"},
    {"auth", "authentication", "login", "oauth", "jwt", "token", "password", "security", "permission"},
    {"database", "db", "sql", "sqlite", "postgres", "mysql", "schema", "migration", "query"},
    {"config", "configuration", "settings", "env", "environment", "yaml", "json", "toml"},
    {"test", "tests", "testing", "pytest", "unit", "benchmark", "spec"},
    {"docker", "container", "deploy", "deployment", "kubernetes", "k8s", "ci", "pipeline"},
    {"travel", "trip", "flight", "hotel", "itinerary", "booking", "ticket", "vacation"},
    {"recipe", "food", "cooking", "ingredients", "meal", "baking"},
    {"dark", "black", "night", "shadow", "noir"},
    {"light", "bright", "white", "daylight"},
    {"blue", "navy", "cyan", "teal", "azure"},
    {"red", "crimson", "maroon", "scarlet"},
    {"green", "emerald", "olive", "lime"},
    {"presentation", "deck", "slides", "slide", "pptx", "keynote", "pitch"},
    {"spreadsheet", "sheet", "excel", "xlsx", "csv", "table", "workbook"},
    {"document", "doc", "docx", "pdf", "paper", "writeup", "guide", "manual", "handbook"},
    {"todo", "task", "tasks", "checklist", "action", "backlog"},
]

_WORD_TO_SYNONYMS: dict[str, set[str]] = {}
for _group in _SYNONYM_GROUPS:
    for _word in _group:
        _WORD_TO_SYNONYMS.setdefault(_word, set()).update(_group - {_word})


_CATEGORY_HINTS: dict[str, tuple[str, list[str]]] = {
    "pdf": ("document", [".pdf"]),
    "docx": ("document", [".docx"]),
    "word": ("document", [".docx", ".doc", ".odt", ".rtf"]),
    "document": ("document", []),
    "doc": ("document", [".docx", ".doc", ".pdf", ".md", ".txt"]),
    "docs": ("document", []),
    "spreadsheet": ("document", [".xlsx", ".xlsm", ".csv"]),
    "excel": ("document", [".xlsx", ".xlsm"]),
    "xlsx": ("document", [".xlsx"]),
    "slides": ("document", [".pptx"]),
    "slide": ("document", [".pptx"]),
    "deck": ("document", [".pptx"]),
    "powerpoint": ("document", [".pptx"]),
    "pptx": ("document", [".pptx"]),
    "presentation": ("document", [".pptx"]),
    "image": ("image", []),
    "images": ("image", []),
    "photo": ("image", []),
    "photos": ("image", []),
    "picture": ("image", []),
    "pictures": ("image", []),
    "pic": ("image", []),
    "screenshot": ("image", []),
    "screenshots": ("image", []),
    "png": ("image", [".png"]),
    "jpg": ("image", [".jpg", ".jpeg"]),
    "jpeg": ("image", [".jpg", ".jpeg"]),
    "python": ("text_code", [".py"]),
    "javascript": ("text_code", [".js", ".jsx", ".mjs"]),
    "typescript": ("text_code", [".ts", ".tsx"]),
    "markdown": ("text_code", [".md", ".markdown"]),
    "script": ("text_code", [".py", ".sh", ".bat", ".ps1", ".js"]),
    "code": ("text_code", []),
    "csv": ("text_code", [".csv"]),
    "json": ("text_code", [".json"]),
    "yaml": ("text_code", [".yaml", ".yml"]),
    "log": ("text_code", [".log"]),
    "video": ("other", []),
    "audio": ("other", []),
    "zip": ("other", [".zip", ".tar", ".gz", ".7z"]),
}


def parse_natural_query(query: str) -> dict[str, Any]:
    """Extract clean keywords, synonyms, implicit category/extension/date hints from a description."""
    q_lower = query.lower().strip()
    raw_tokens = re.findall(r"[a-z0-9_+#]+", q_lower)
    meaningful = [t for t in raw_tokens if len(t) >= 2 and t not in _STOPWORDS]
    if not meaningful:
        meaningful = [t for t in raw_tokens if t]

    inferred_buckets: set[str] = set()
    inferred_exts: set[str] = set()
    for t in raw_tokens:
        if t in _CATEGORY_HINTS:
            bucket, exts = _CATEGORY_HINTS[t]
            inferred_buckets.add(bucket)
            inferred_exts.update(exts)

    # Simple time hints
    now = datetime.now()
    inferred_after: float | None = None
    inferred_year: int | None = None
    if "today" in q_lower:
        inferred_after = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    elif "yesterday" in q_lower:
        inferred_after = (now - timedelta(days=2)).timestamp()
    elif "last week" in q_lower or "this week" in q_lower or "past week" in q_lower:
        inferred_after = (now - timedelta(days=8)).timestamp()
    elif "last month" in q_lower or "this month" in q_lower or "past month" in q_lower:
        inferred_after = (now - timedelta(days=32)).timestamp()

    year_match = re.search(r"\b(20\d{2})\b", q_lower)
    if year_match:
        inferred_year = int(year_match.group(1))

    # Build offline synonym expansion
    expanded: list[str] = []
    seen = set(meaningful)
    for t in meaningful:
        for syn in sorted(_WORD_TO_SYNONYMS.get(t, ())):
            if syn not in seen:
                expanded.append(syn)
                seen.add(syn)
                if len(expanded) >= 18:
                    break

    return {
        "raw": query,
        "tokens": meaningful,
        "synonyms": expanded,
        "inferred_buckets": inferred_buckets,
        "inferred_exts": inferred_exts,
        "inferred_after": inferred_after,
        "inferred_year": inferred_year,
    }


def _escape_fts_token(token: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9]", "", token)
    if not clean:
        return ""
    return f'"{clean}"*'


def _build_fts_query(primary: list[str], extra: list[str]) -> str:
    parts = [_escape_fts_token(t) for t in primary if len(t) >= 2]
    parts += [_escape_fts_token(t) for t in extra[:10] if len(t) >= 2]
    parts = [p for p in parts if p]
    if not parts:
        return ""
    # Deduplicate preserving order
    dedup = list(dict.fromkeys(parts))
    return " OR ".join(dedup)


def _best_snippet(text: str, terms: list[str], window: int = 210) -> str:
    if not text:
        return ""
    flat = re.sub(r"\s+", " ", text).strip()
    if len(flat) <= window:
        return flat
    lower = flat.lower()
    best_pos = -1
    best_hits = -1
    for t in terms:
        if len(t) < 2:
            continue
        pos = lower.find(t.lower())
        if pos == -1:
            continue
        slice_lo = max(0, pos - 40)
        slice_hi = min(len(lower), pos + window - 40)
        seg = lower[slice_lo:slice_hi]
        hits = sum(1 for x in terms if len(x) >= 2 and x.lower() in seg)
        if hits > best_hits:
            best_hits = hits
            best_pos = slice_lo
    if best_pos < 0:
        return flat[:window].rstrip() + "…"
    snippet = flat[best_pos : best_pos + window].strip()
    if best_pos > 0:
        snippet = "…" + snippet
    if best_pos + window < len(flat):
        snippet = snippet + "…"
    return snippet


def _timeframe_to_bounds(timeframe: str | None) -> tuple[float | None, float | None]:
    if not timeframe or timeframe == "any":
        return None, None
    now = time.time()
    days_map = {
        "today": 1,
        "week": 7,
        "month": 30,
        "quarter": 90,
        "year": 365,
    }
    days = days_map.get(timeframe)
    if days is None:
        return None, None
    return now - days * 86400, None


def _bucket_to_categories(bucket: str | None) -> list[str] | None:
    if not bucket or bucket == "all":
        return None
    mapping = {
        "text_code": ["text", "code"],
        "document": ["document"],
        "image": ["image"],
        "other": ["media", "archive", "other"],
        "mail": [],
        "chat": [],
    }
    return mapping.get(bucket)


def _resolve_requested_sources(
    sources: list[str] | None,
    settings: dict[str, Any],
    oauth: OAuthManager | None,
) -> set[str]:
    if sources is not None:
        expanded: set[str] = set()
        for s in sources:
            sl = s.strip().lower()
            if not sl:
                continue
            if sl == "all":
                expanded.add("local")
                expanded.update(ALL_REMOTE_SOURCES)
            elif sl == "work":
                expanded.update(ALL_REMOTE_SOURCES)
            elif sl == "google":
                expanded.update({"gmail", "gchat", "gdrive"})
            elif sl == "microsoft":
                expanded.update({"outlook", "teams", "onedrive"})
            else:
                expanded.add(sl)
        return expanded
    out: set[str] = {"local"}
    if oauth is not None and settings.get("federated_search_enabled", True):
        if oauth.store.get("google"):
            out.update({"gmail", "gchat", "gdrive"})
        if oauth.store.get("microsoft"):
            out.update({"outlook", "teams", "onedrive"})
    return out


def _cosine(a: np.ndarray, b: np.ndarray) -> float:
    if a.shape != b.shape:
        return 0.0
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    if denom == 0.0:
        return 0.0
    return float(np.dot(a, b) / denom)


def _fuzzy_name_score(tokens: list[str], name_lower: str, path_tokens_lower: str) -> float:
    if not tokens:
        return 0.0
    target_words = re.findall(r"[a-z0-9]+", f"{name_lower} {path_tokens_lower}")
    if not target_words:
        return 0.0
    total = 0.0
    for t in tokens:
        if t in name_lower:
            total += 1.0
        elif t in path_tokens_lower:
            total += 0.72
        else:
            best = max((SequenceMatcher(None, t, w).ratio() for w in target_words[:40]), default=0.0)
            if best >= 0.76:
                total += best * 0.65
    return total / len(tokens)


def run_search(
    db: Database,
    embeddings: EmbeddingEngine,
    *,
    query: str,
    folder_id: int | None = None,
    bucket: str = "all",
    timeframe: str = "any",
    sort: str = "relevance",
    limit: int = 40,
    use_cloud: bool | None = None,
    oauth: OAuthManager | None = None,
    sources: list[str] | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    settings = db.get_settings()
    c_status = cloud_status(settings)
    cloud_active = c_status["enabled"] if use_cloud is None else (use_cloud and c_status["key_configured"])
    cloud_notes: list[str] = []
    engine_used = "Local Hybrid"

    req_sources = _resolve_requested_sources(sources, settings, oauth)
    want_local = "local" in req_sources
    want_remote = req_sources & set(ALL_REMOTE_SOURCES)

    parsed = parse_natural_query(query)
    extra_keywords = list(parsed["synonyms"])

    # Optional cloud query expansion
    if cloud_active and query.strip() and settings.get("cloud_query_expand", True):
        try:
            exp = expand_query_with_cloud(query, settings)
            for kw in exp.get("keywords", []):
                if kw not in parsed["tokens"] and kw not in extra_keywords:
                    extra_keywords.insert(0, kw)
            if exp.get("category") and not parsed["inferred_buckets"]:
                parsed["inferred_buckets"].add(exp["category"])
            engine_used = f"Hybrid + {c_status['provider'].title()}"
        except Exception as exc:
            cloud_notes.append(f"Cloud query expansion skipped: {exc}")

    mod_after, mod_before = _timeframe_to_bounds(timeframe)
    categories = _bucket_to_categories(bucket)

    if want_local and categories != []:
        candidates = db.list_files_for_search(
            folder_id=folder_id,
            categories=categories,
            modified_after=mod_after,
            modified_before=mod_before,
        )
    else:
        candidates = []

    if not query.strip():
        candidates.sort(key=lambda r: r["modified_at"], reverse=True)
        items = [_serialize_hit(r, 0.0, ["Recent"], r.get("summary", "")) for r in candidates[:limit]]
        return {
            "query": query,
            "engine": engine_used,
            "cloud_used": False,
            "sources_used": ["local"] if want_local else [],
            "notes": cloud_notes,
            "total": len(candidates),
            "took_ms": round((time.perf_counter() - t0) * 1000, 1),
            "parsed_hints": {
                "tokens": [],
                "inferred_buckets": [],
                "inferred_year": None,
            },
            "results": items,
        }

    # Kick off federated Google Workspace & Microsoft 365 searches concurrently while local runs
    remote_hits: list[dict[str, Any]] = []
    remote_future_pool: ThreadPoolExecutor | None = None
    remote_futures: list[Any] = []
    if oauth is not None and want_remote:
        remote_future_pool = ThreadPoolExecutor(max_workers=2)
        if want_remote & {"gmail", "gdrive", "gchat"}:
            remote_futures.append(
                remote_future_pool.submit(
                    search_google_workspace,
                    oauth,
                    settings,
                    query,
                    requested_sources=want_remote,
                    limit=min(limit, 15),
                )
            )
        if want_remote & {"outlook", "onedrive", "teams"}:
            remote_futures.append(
                remote_future_pool.submit(
                    search_microsoft365,
                    oauth,
                    settings,
                    query,
                    requested_sources=want_remote,
                    limit=min(limit, 15),
                )
            )

    # 1. FTS5 BM25 lexical search (primary + expanded keywords)
    fts_primary = db.fts_search(_build_fts_query(parsed["tokens"], []), limit=250)
    fts_expanded = db.fts_search(_build_fts_query(parsed["tokens"], extra_keywords), limit=300)

    # 2. Local dense embeddings (text + optional CLIP visual)
    q_text_vec = embeddings.embed_query(query) if embeddings.enabled else None
    q_clip_vec = None
    has_image_candidates = any(r.get("image_embedding") is not None for r in candidates)
    if has_image_candidates and embeddings.enabled:
        q_clip_vec = embeddings.embed_clip_query(query)

    if q_text_vec is not None:
        engine_used = "Local Embeddings" if not cloud_active else f"Embeddings + {c_status['provider'].title()}"
        if q_clip_vec is not None:
            engine_used += " + CLIP"

    # Load chunks for semantic/snippet lookup on top candidates
    candidate_ids = [r["id"] for r in candidates]
    chunk_map = db.get_chunks_for_files(candidate_ids) if candidate_ids else {}

    all_terms = list(dict.fromkeys(parsed["tokens"] + extra_keywords[:12]))
    scored: list[dict[str, Any]] = []

    for row in candidates:
        fid = int(row["id"])
        name_lower = row["name"].lower()
        path_tokens_lower = (row.get("path_tokens") or "").lower()
        summary_lower = (row.get("summary") or "").lower()
        ai_desc_lower = (row.get("ai_description") or "").lower()
        preview_lower = (row.get("content_preview") or "").lower()
        meta = row.get("metadata") or {}
        row_bucket = filter_category(row["category"])

        reasons: list[str] = []

        # Lexical FTS score
        fts_p = fts_primary.get(fid, 0.0)
        fts_e = fts_expanded.get(fid, 0.0)
        fts_score = max(fts_p, fts_e * 0.72)

        # Filename & path fuzzy score
        name_score = _fuzzy_name_score(parsed["tokens"], name_lower, path_tokens_lower)
        if name_score >= 0.45:
            reasons.append("Filename")

        # Direct token coverage in content/summary/ai_description/metadata
        combined_text = f"{summary_lower} {ai_desc_lower} {preview_lower} {str(meta).lower()}"
        primary_hits = sum(1 for t in parsed["tokens"] if t in combined_text)
        syn_hits = sum(1 for t in extra_keywords if t in combined_text)
        content_cov = (primary_hits / max(1, len(parsed["tokens"]))) if parsed["tokens"] else 0.0
        syn_cov = min(1.0, syn_hits / max(2, len(parsed["tokens"]) + 1)) if extra_keywords else 0.0

        # Check chunks for deeper matches
        best_chunk_text = ""
        best_chunk_vec_score = 0.0
        best_chunk_lex = 0
        for ch in chunk_map.get(fid, []):
            ch_text = ch["text"]
            ch_low = ch_text.lower()
            hits = sum(1 for t in all_terms if len(t) >= 2 and t in ch_low)
            if hits > best_chunk_lex:
                best_chunk_lex = hits
                best_chunk_text = ch_text
            if q_text_vec is not None and ch.get("embedding"):
                vec = blob_to_vec(ch["embedding"])
                if vec is not None:
                    cs = _cosine(q_text_vec, vec)
                    if cs > best_chunk_vec_score:
                        best_chunk_vec_score = cs
                        best_chunk_text = ch_text

        # Dense semantic score
        sem_score = 0.0
        if q_text_vec is not None and row.get("text_embedding"):
            fvec = blob_to_vec(row["text_embedding"])
            if fvec is not None:
                sem_score = max(sem_score, _cosine(q_text_vec, fvec))
        if best_chunk_vec_score > sem_score:
            sem_score = best_chunk_vec_score

        visual_score = 0.0
        if q_clip_vec is not None and row.get("image_embedding"):
            ivec = blob_to_vec(row["image_embedding"])
            if ivec is not None:
                visual_score = max(0.0, _cosine(q_clip_vec, ivec))

        # Normalize cosine similarity for readability (MiniLM useful range ~0.18–0.75)
        sem_norm = max(0.0, min(1.0, (sem_score - 0.14) / 0.56)) if sem_score > 0 else 0.0
        vis_norm = max(0.0, min(1.0, (visual_score - 0.16) / 0.22)) if visual_score > 0 else 0.0

        # Implicit hints boost (soft, never hides strong content matches)
        hint_boost = 0.0
        if parsed["inferred_buckets"] and row_bucket in parsed["inferred_buckets"]:
            hint_boost += 0.14
        if parsed["inferred_exts"] and row["ext"].lower() in parsed["inferred_exts"]:
            hint_boost += 0.16
        if parsed["inferred_after"] and row["modified_at"] >= parsed["inferred_after"]:
            hint_boost += 0.10
        if parsed["inferred_year"] and meta.get("year") == parsed["inferred_year"]:
            hint_boost += 0.10

        # Combine weighted score
        if q_text_vec is not None or q_clip_vec is not None:
            raw_score = (
                0.38 * max(sem_norm, vis_norm)
                + 0.28 * fts_score
                + 0.18 * name_score
                + 0.12 * max(content_cov, syn_cov * 0.65)
                + hint_boost
            )
        else:
            raw_score = (
                0.42 * fts_score
                + 0.26 * name_score
                + 0.22 * max(content_cov, syn_cov * 0.72)
                + hint_boost
            )

        # Require meaningful signal (avoid returning unrelated files boosted only by hint)
        has_signal = (
            fts_score > 0.01
            or name_score >= 0.42
            or content_cov > 0.0
            or syn_cov >= 0.28
            or sem_norm >= 0.22
            or vis_norm >= 0.25
        )
        if not has_signal and not (
            parsed["inferred_buckets"]
            and row_bucket in parsed["inferred_buckets"]
            and all(t in _CATEGORY_HINTS for t in parsed["tokens"])
        ):
            continue

        if vis_norm >= 0.25:
            reasons.append("Visual AI")
        if sem_norm >= 0.22:
            reasons.append("Semantic")
        if fts_p > 0.05 or content_cov > 0:
            reasons.append("Content")
        elif fts_e > 0.05 or syn_cov > 0:
            reasons.append("Related term")
        if ai_desc_lower and any(t in ai_desc_lower for t in all_terms):
            reasons.append("AI description")
        if row["category"] == "image" and any(
            t in f"{meta.get('tone','')} {' '.join(meta.get('dominant_colors',[]))} {'screenshot' if meta.get('likely_screenshot') else ''}".lower()
            for t in parsed["tokens"]
        ):
            reasons.append("Visual meta")
        if hint_boost >= 0.14 and "Filename" not in reasons:
            reasons.append("File type")
        if not reasons:
            reasons.append("Match")

        snippet_source = row.get("ai_description") if (ai_desc_lower and any(t in ai_desc_lower for t in all_terms)) else (best_chunk_text or row.get("content_preview") or row.get("summary") or "")
        snippet = _best_snippet(snippet_source, all_terms)

        # Map raw score smoothly to 0..100 display confidence
        confidence = min(99.0, max(12.0, round((1.0 - math.exp(-raw_score * 2.4)) * 100, 1)))
        scored.append(_serialize_hit(row, confidence, list(dict.fromkeys(reasons))[:4], snippet, _raw=raw_score))

    # Collect concurrent Google Workspace / Microsoft 365 results
    sources_used: list[str] = ["local"] if want_local and categories != [] else []
    if remote_futures and remote_future_pool is not None:
        try:
            for fut in remote_futures:
                try:
                    rhits, rnotes = fut.result(timeout=18.0)
                    remote_hits.extend(rhits)
                    cloud_notes.extend(rnotes)
                except Exception as exc:
                    cloud_notes.append(f"Workspace search skipped: {exc}")
        finally:
            remote_future_pool.shutdown(wait=False)

    for rh in remote_hits:
        if bucket not in ("", "all") and rh.get("bucket") != bucket:
            continue
        if mod_after is not None and rh["modified_at"] < mod_after:
            continue
        if mod_before is not None and rh["modified_at"] > mod_before:
            continue
        rh["_raw"] = rh["score"] / 100.0
        scored.append(rh)
        if rh["source"] not in sources_used:
            sources_used.append(rh["source"])

    if any(r.get("is_remote") for r in scored):
        engine_used = f"{engine_used} + Work Cloud"

    scored.sort(key=lambda x: x["_raw"], reverse=True)

    # Optional cloud reranking on top candidates
    cloud_used = False
    if cloud_active and scored and settings.get("cloud_rerank", True):
        try:
            ranked = rerank_results_with_cloud(query, scored, settings, top_k=12)
            if ranked:
                cloud_used = True
                by_id = {item["id"]: item for item in scored}
                reranked_items: list[dict[str, Any]] = []
                used_ids: set[Any] = set()
                for entry in ranked:
                    raw_id = entry["id"]
                    rid: Any = raw_id
                    if rid not in by_id:
                        try:
                            rid = int(raw_id)
                        except (TypeError, ValueError):
                            continue
                    if rid not in by_id or rid in used_ids:
                        continue
                    item = by_id[rid]
                    rel = entry.get("relevance")
                    if isinstance(rel, (int, float)):
                        item["score"] = round(max(1.0, min(99.0, float(rel))), 1)
                    if entry.get("reason"):
                        item["match_note"] = str(entry["reason"])
                    if "Cloud AI" not in item["reasons"]:
                        item["reasons"].insert(0, "Cloud AI")
                    reranked_items.append(item)
                    used_ids.add(rid)
                # Append remaining hits after reranked items
                for item in scored:
                    if item["id"] not in used_ids:
                        reranked_items.append(item)
                scored = reranked_items
        except Exception as exc:
            cloud_notes.append(f"Cloud reranking skipped: {exc}")

    # Apply requested sort mode
    if sort == "recent":
        scored.sort(key=lambda x: x["modified_at"], reverse=True)
    elif sort == "oldest":
        scored.sort(key=lambda x: x["modified_at"])
    elif sort == "name":
        scored.sort(key=lambda x: x["name"].lower())
    elif sort == "size":
        scored.sort(key=lambda x: x["size"], reverse=True)

    for item in scored:
        item.pop("_raw", None)

    return {
        "query": query,
        "engine": engine_used,
        "cloud_used": cloud_used,
        "sources_used": sources_used,
        "notes": cloud_notes,
        "total": len(scored),
        "took_ms": round((time.perf_counter() - t0) * 1000, 1),
        "parsed_hints": {
            "tokens": parsed["tokens"],
            "inferred_buckets": sorted(parsed["inferred_buckets"]),
            "inferred_year": parsed["inferred_year"],
        },
        "results": scored[:limit],
    }


def _serialize_hit(
    row: dict[str, Any],
    score: float,
    reasons: list[str],
    snippet: str,
    *,
    _raw: float = 0.0,
) -> dict[str, Any]:
    return {
        "id": row["id"],
        "source": "local",
        "source_label": "Local",
        "is_remote": False,
        "web_url": "",
        "sender": "",
        "folder_id": row["folder_id"],
        "folder_label": row.get("folder_label", ""),
        "folder_path": row.get("folder_path", ""),
        "path": row["path"],
        "name": row["name"],
        "ext": row["ext"],
        "category": row["category"],
        "bucket": filter_category(row["category"]),
        "size": row["size"],
        "modified_at": row["modified_at"],
        "mime_type": row["mime_type"],
        "summary": row.get("summary", ""),
        "ai_description": row.get("ai_description", ""),
        "snippet": snippet,
        "score": score,
        "reasons": reasons,
        "match_note": "",
        "metadata": row.get("metadata", {}),
        "has_thumbnail": row["category"] == "image",
        "_raw": _raw,
    }
