"""Optional Cloud AI enhancement clients (Gemini and OpenAI via stdlib urllib)."""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


def resolve_api_key(provider: str, settings: dict[str, Any]) -> tuple[str, str]:
    """Return (api_key, source) where source is 'settings', 'env', or 'none'."""
    if provider == "gemini":
        key = (settings.get("gemini_api_key") or "").strip()
        if key:
            return key, "settings"
        env = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
        if env:
            return env, "env"
    elif provider == "openai":
        key = (settings.get("openai_api_key") or "").strip()
        if key:
            return key, "settings"
        env = (os.environ.get("OPENAI_API_KEY") or "").strip()
        if env:
            return env, "env"
    return "", "none"


def cloud_status(settings: dict[str, Any]) -> dict[str, Any]:
    provider = settings.get("cloud_provider", "none")
    gem_key, gem_src = resolve_api_key("gemini", settings)
    oai_key, oai_src = resolve_api_key("openai", settings)
    active_key, active_src = resolve_api_key(provider, settings)
    enabled = settings.get("search_mode") == "hybrid_cloud" and provider in {"gemini", "openai"} and bool(active_key)
    return {
        "enabled": enabled,
        "provider": provider,
        "key_configured": bool(active_key),
        "key_source": active_src,
        "gemini_ready": bool(gem_key),
        "gemini_source": gem_src,
        "openai_ready": bool(oai_key),
        "openai_source": oai_src,
        "gemini_model": settings.get("gemini_model", "gemini-2.5-flash"),
        "openai_model": settings.get("openai_model", "gpt-4o-mini"),
    }


def _http_json(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: float = 18.0) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _extract_json_block(text: str) -> Any:
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned)
    if fence:
        cleaned = fence.group(1).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        obj = re.search(r"(\{[\s\S]*\}|\[[\s\S]*\])", cleaned)
        if obj:
            return json.loads(obj.group(1))
        raise


def _generate_text(
    prompt: str,
    settings: dict[str, Any],
    *,
    image_path: Path | None = None,
    timeout: float = 20.0,
) -> str:
    provider = settings.get("cloud_provider", "none")
    api_key, _ = resolve_api_key(provider, settings)
    if not api_key:
        raise RuntimeError(f"No API key configured for provider '{provider}'.")

    if provider == "gemini":
        model = settings.get("gemini_model") or "gemini-2.5-flash"
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        parts: list[dict[str, Any]] = [{"text": prompt}]
        if image_path is not None:
            mime, _ = mimetypes.guess_type(str(image_path))
            b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
            parts.append({"inline_data": {"mime_type": mime or "image/png", "data": b64}})
        data = _http_json(
            url,
            {
                "contents": [{"parts": parts}],
                "generationConfig": {"temperature": 0.1},
            },
            headers={},
            timeout=timeout,
        )
        candidates = data.get("candidates") or []
        if not candidates:
            raise RuntimeError("Gemini returned no candidates.")
        c_parts = candidates[0].get("content", {}).get("parts", [])
        return "".join(p.get("text", "") for p in c_parts).strip()

    if provider == "openai":
        model = settings.get("openai_model") or "gpt-4o-mini"
        url = "https://api.openai.com/v1/chat/completions"
        content: Any = prompt
        if image_path is not None:
            mime, _ = mimetypes.guess_type(str(image_path))
            b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
            content = [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": f"data:{mime or 'image/png'};base64,{b64}"}},
            ]
        data = _http_json(
            url,
            {
                "model": model,
                "messages": [{"role": "user", "content": content}],
                "temperature": 0.1,
            },
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout,
        )
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError("OpenAI returned no choices.")
        return str(choices[0]["message"]["content"]).strip()

    raise RuntimeError(f"Unsupported cloud provider: {provider}")


def expand_query_with_cloud(query: str, settings: dict[str, Any]) -> dict[str, Any]:
    """Ask the configured cloud LLM to expand a user description into search keywords & hints."""
    prompt = (
        "You are helping a desktop file search engine find local files from a user's description. "
        "Return ONLY compact JSON with keys: "
        '"keywords" (list of up to 8 concrete lowercase search words/synonyms likely inside filenames or text), '
        '"category" (one of "", "text_code", "document", "image", "other"). '
        f'User description: "{query}"'
    )
    raw = _generate_text(prompt, settings, timeout=12.0)
    parsed = _extract_json_block(raw)
    if not isinstance(parsed, dict):
        return {"keywords": [], "category": ""}
    keywords = [str(k).lower().strip() for k in (parsed.get("keywords") or []) if str(k).strip()][:8]
    cat = str(parsed.get("category") or "").strip()
    if cat not in {"", "text_code", "document", "image", "other"}:
        cat = ""
    return {"keywords": keywords, "category": cat}


def rerank_results_with_cloud(
    query: str,
    candidates: list[dict[str, Any]],
    settings: dict[str, Any],
    top_k: int = 12,
) -> list[dict[str, Any]]:
    """Rerank top local candidates and attach concise natural-language match explanations."""
    if not candidates:
        return []
    subset = candidates[:top_k]
    compact = []
    for item in subset:
        compact.append({
            "id": item["id"],
            "name": item["name"],
            "category": item["category"],
            "summary": (item.get("ai_description") or item.get("summary") or "")[:240],
            "snippet": (item.get("snippet") or "")[:220],
        })
    prompt = (
        "Rank these local files by how well they match the user's description. "
        "Return ONLY a JSON array of objects with keys: "
        '"id" (integer), "relevance" (0-100 integer), "reason" (max 14 words explaining why it matches). '
        "Include only relevant files (relevance >= 20), ordered best first.\n"
        f'User description: "{query}"\n'
        f"Files: {json.dumps(compact, ensure_ascii=False)}"
    )
    raw = _generate_text(prompt, settings, timeout=18.0)
    parsed = _extract_json_block(raw)
    if not isinstance(parsed, list):
        return []
    return [p for p in parsed if isinstance(p, dict) and "id" in p]


def describe_image_with_cloud(image_path: Path, settings: dict[str, Any]) -> str:
    """Generate a rich searchable visual description of an image or screenshot."""
    prompt = (
        "Describe this image concisely in 2-3 sentences for a local file search index. "
        "Mention visible objects, scene, colors, chart/UI layout if it is a screenshot, "
        "and transcribe any prominent text or titles."
    )
    return _generate_text(prompt, settings, image_path=image_path, timeout=25.0)


def summarize_file_with_cloud(name: str, text_preview: str, settings: dict[str, Any]) -> str:
    """Generate a concise searchable description of a document or code file."""
    prompt = (
        "Write a concise 2-sentence searchable summary of this file, mentioning its purpose, "
        "key topics, entities, or technologies.\n"
        f"Filename: {name}\n"
        f"Content excerpt:\n{text_preview[:4000]}"
    )
    return _generate_text(prompt, settings, timeout=20.0)


def test_cloud_connection(settings: dict[str, Any]) -> tuple[bool, str]:
    try:
        out = _generate_text('Reply with exactly: OK', settings, timeout=12.0)
        return True, f"Connected ({settings.get('cloud_provider')}): {out[:40]}"
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="ignore")[:180]
        return False, f"HTTP {exc.code}: {body}"
    except Exception as exc:
        return False, str(exc)
