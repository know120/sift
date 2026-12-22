"""Pluggable local embedding engine (SentenceTransformers, FastEmbed, CLIP, and zero-dep status)."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

# Check optional packages once without importing heavy libraries eagerly
def _module_available(name: str) -> bool:
    import importlib.util
    return importlib.util.find_spec(name) is not None


HAS_SENTENCE_TRANSFORMERS = _module_available("sentence_transformers")
HAS_FASTEMBED = _module_available("fastembed")
HAS_PIL = _module_available("PIL")


class EmbeddingEngine:
    """Lazy-loading local text & visual embedding provider."""

    def __init__(
        self,
        enabled: bool = True,
        text_model_name: str = "all-MiniLM-L6-v2",
        clip_model_name: str = "clip-ViT-B-32",
    ) -> None:
        self.enabled = enabled
        self.text_model_name = text_model_name
        self.clip_model_name = clip_model_name
        self._lock = threading.Lock()
        self._text_model: Any = None
        self._text_backend: str = "none"
        self._text_load_attempted = False
        self._text_error: str = ""

        self._clip_model: Any = None
        self._clip_load_attempted = False
        self._clip_error: str = ""

    def configure(self, enabled: bool, text_model_name: str, clip_model_name: str) -> None:
        with self._lock:
            changed_text = text_model_name != self.text_model_name
            changed_clip = clip_model_name != self.clip_model_name
            self.enabled = enabled
            self.text_model_name = text_model_name
            self.clip_model_name = clip_model_name
            if changed_text:
                self._text_model = None
                self._text_backend = "none"
                self._text_load_attempted = False
                self._text_error = ""
            if changed_clip:
                self._clip_model = None
                self._clip_load_attempted = False
                self._clip_error = ""

    def status(self) -> dict[str, Any]:
        if HAS_SENTENCE_TRANSFORMERS:
            available_backend = "sentence-transformers"
        elif HAS_FASTEMBED:
            available_backend = "fastembed"
        else:
            available_backend = "lexical-hybrid"

        return {
            "enabled": self.enabled,
            "available_backend": available_backend,
            "active_text_backend": self._text_backend if self._text_model is not None else ("lexical-hybrid" if available_backend == "lexical-hybrid" else "ready"),
            "has_sentence_transformers": HAS_SENTENCE_TRANSFORMERS,
            "has_fastembed": HAS_FASTEMBED,
            "has_clip": HAS_SENTENCE_TRANSFORMERS and HAS_PIL,
            "text_model": self.text_model_name,
            "clip_model": self.clip_model_name,
            "text_loaded": self._text_model is not None,
            "clip_loaded": self._clip_model is not None,
            "text_error": self._text_error,
            "clip_error": self._clip_error,
        }

    def active_model_label(self) -> str:
        if not self.enabled:
            return "lexical-hybrid"
        if self._text_model is not None:
            return f"{self._text_backend}:{self.text_model_name}"
        if HAS_SENTENCE_TRANSFORMERS:
            return f"sentence-transformers:{self.text_model_name}"
        if HAS_FASTEMBED:
            return f"fastembed:{self.text_model_name}"
        return "lexical-hybrid"

    def _ensure_text_model(self) -> bool:
        if not self.enabled:
            return False
        if self._text_model is not None:
            return True
        if self._text_load_attempted:
            return False
        with self._lock:
            if self._text_model is not None:
                return True
            if self._text_load_attempted:
                return False
            self._text_load_attempted = True

            if HAS_SENTENCE_TRANSFORMERS:
                try:
                    from sentence_transformers import SentenceTransformer

                    self._text_model = SentenceTransformer(self.text_model_name)
                    self._text_backend = "sentence-transformers"
                    logger.info("Loaded SentenceTransformer model %s", self.text_model_name)
                    return True
                except Exception as exc:
                    self._text_error = str(exc)
                    logger.warning("Failed to load sentence-transformers (%s): %s", self.text_model_name, exc)

            if HAS_FASTEMBED:
                try:
                    from fastembed import TextEmbedding

                    model_id = self.text_model_name if "/" in self.text_model_name else "BAAI/bge-small-en-v1.5"
                    self._text_model = TextEmbedding(model_name=model_id)
                    self._text_backend = "fastembed"
                    logger.info("Loaded FastEmbed model %s", model_id)
                    return True
                except Exception as exc:
                    self._text_error = str(exc)
                    logger.warning("Failed to load fastembed: %s", exc)
            return False

    def _ensure_clip_model(self) -> bool:
        if not self.enabled or not HAS_SENTENCE_TRANSFORMERS or not HAS_PIL:
            return False
        if self._clip_model is not None:
            return True
        if self._clip_load_attempted:
            return False
        with self._lock:
            if self._clip_model is not None:
                return True
            if self._clip_load_attempted:
                return False
            self._clip_load_attempted = True
            try:
                from sentence_transformers import SentenceTransformer

                self._clip_model = SentenceTransformer(self.clip_model_name)
                logger.info("Loaded CLIP visual model %s", self.clip_model_name)
                return True
            except Exception as exc:
                self._clip_error = str(exc)
                logger.warning("Failed to load CLIP model (%s): %s", self.clip_model_name, exc)
                return False

    def embed_texts(self, texts: list[str]) -> list[np.ndarray] | None:
        if not texts or not self._ensure_text_model():
            return None
        try:
            if self._text_backend == "sentence-transformers":
                vecs = self._text_model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
                return [np.asarray(v, dtype=np.float32) for v in vecs]
            if self._text_backend == "fastembed":
                vecs = list(self._text_model.embed(texts))
                out = []
                for v in vecs:
                    arr = np.asarray(v, dtype=np.float32)
                    n = float(np.linalg.norm(arr))
                    out.append(arr / n if n > 0 else arr)
                return out
        except Exception as exc:
            self._text_error = str(exc)
            logger.warning("Text embedding failed: %s", exc)
        return None

    def embed_query(self, query: str) -> np.ndarray | None:
        res = self.embed_texts([query])
        return res[0] if res else None

    def embed_image(self, path: Path) -> np.ndarray | None:
        if not self._ensure_clip_model():
            return None
        try:
            from PIL import Image

            with Image.open(path) as img:
                rgb = img.convert("RGB")
                vec = self._clip_model.encode([rgb], normalize_embeddings=True, show_progress_bar=False)[0]
                return np.asarray(vec, dtype=np.float32)
        except Exception as exc:
            self._clip_error = str(exc)
            logger.warning("Image embedding failed for %s: %s", path, exc)
            return None

    def embed_clip_query(self, query: str) -> np.ndarray | None:
        if self._clip_model is None and not self._ensure_clip_model():
            return None
        try:
            vec = self._clip_model.encode([query], normalize_embeddings=True, show_progress_bar=False)[0]
            return np.asarray(vec, dtype=np.float32)
        except Exception as exc:
            logger.warning("CLIP text query embedding failed: %s", exc)
            return None
