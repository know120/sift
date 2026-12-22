"""Cross-format file content and metadata extractors for Sift."""

from __future__ import annotations

import mimetypes
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import classify_extension
from .platform_utils import human_size

# Optional dependencies detected cleanly at runtime
try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None  # type: ignore[assignment]

try:
    import docx  # python-docx
except ImportError:
    docx = None  # type: ignore[assignment]

try:
    from pptx import Presentation  # python-pptx
except ImportError:
    Presentation = None  # type: ignore[assignment]

try:
    import openpyxl
except ImportError:
    openpyxl = None  # type: ignore[assignment]

try:
    from PIL import ExifTags, Image, ImageStat
except ImportError:
    Image = None  # type: ignore[assignment]
    ExifTags = None  # type: ignore[assignment]
    ImageStat = None  # type: ignore[assignment]

try:
    import pytesseract
except ImportError:
    pytesseract = None  # type: ignore[assignment]


def ocr_available() -> bool:
    return pytesseract is not None and shutil.which("tesseract") is not None


def tokenize_identifier(text: str) -> str:
    """Split camelCase, PascalCase, snake_case, kebab-case, and paths into searchable words."""
    s = re.sub(r"[/\\._\-]+", " ", text)
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", s)
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def chunk_text(text: str, chunk_size: int = 900, overlap: int = 150, max_chunks: int = 40) -> list[str]:
    clean = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not clean:
        return []
    if len(clean) <= chunk_size:
        return [clean]
    chunks: list[str] = []
    start = 0
    length = len(clean)
    while start < length and len(chunks) < max_chunks:
        end = min(length, start + chunk_size)
        if end < length:
            # Prefer breaking on paragraph, newline, or sentence boundary
            boundary = max(
                clean.rfind("\n\n", start + chunk_size // 2, end),
                clean.rfind("\n", start + chunk_size // 2, end),
                clean.rfind(". ", start + chunk_size // 2, end),
            )
            if boundary > start + chunk_size // 3:
                end = boundary + 1
        piece = clean[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= length:
            break
        start = max(end - overlap, start + 1)
    return chunks


# Named color buckets for describing image palettes without ML models
_COLOR_ANCHORS: list[tuple[str, tuple[int, int, int]]] = [
    ("black", (15, 15, 18)),
    ("white", (245, 245, 245)),
    ("gray", (130, 130, 135)),
    ("silver", (195, 198, 202)),
    ("red", (200, 48, 48)),
    ("crimson", (150, 28, 38)),
    ("orange", (230, 130, 40)),
    ("amber", (215, 165, 45)),
    ("yellow", (240, 220, 65)),
    ("green", (48, 150, 75)),
    ("olive", (115, 130, 60)),
    ("teal", (35, 135, 140)),
    ("cyan", (65, 195, 210)),
    ("blue", (48, 105, 200)),
    ("navy", (30, 50, 110)),
    ("purple", (125, 65, 175)),
    ("pink", (225, 115, 160)),
    ("brown", (125, 80, 50)),
    ("beige", (215, 195, 165)),
]


def _nearest_color_name(rgb: tuple[int, int, int]) -> str:
    r, g, b = rgb
    best_name = "neutral"
    best_dist = 10**9
    for name, (ar, ag, ab) in _COLOR_ANCHORS:
        dist = (r - ar) ** 2 + (g - ag) ** 2 + (b - ab) ** 2
        if dist < best_dist:
            best_dist = dist
            best_name = name
    return best_name


@dataclass
class ExtractedFile:
    category: str
    mime_type: str
    path_tokens: str
    summary: str
    content_preview: str
    full_text: str
    metadata: dict[str, Any] = field(default_factory=dict)
    metadata_text: str = ""
    chunks: list[str] = field(default_factory=list)
    error: str = ""


def _read_text_safe(path: Path, max_chars: int) -> str:
    raw = path.read_bytes()
    # Quick binary null-byte check
    if b"\x00" in raw[:4096]:
        return ""
    for enc in ("utf-8-sig", "utf-8", "utf-16", "latin-1"):
        try:
            text = raw.decode(enc)
            return text[:max_chars]
        except (UnicodeDecodeError, ValueError):
            continue
    return raw.decode("utf-8", errors="ignore")[:max_chars]


def _extract_pdf(path: Path, max_chars: int) -> tuple[str, dict[str, Any]]:
    if PdfReader is None:
        return "", {"extractor_note": "pypdf not installed"}
    reader = PdfReader(str(path))
    meta: dict[str, Any] = {"pages": len(reader.pages)}
    if reader.metadata:
        for k in ("title", "author", "subject", "creator"):
            val = getattr(reader.metadata, k, None)
            if val:
                meta[k] = str(val).strip()
    parts: list[str] = []
    total = 0
    for idx, page in enumerate(reader.pages):
        if total >= max_chars:
            break
        try:
            page_text = page.extract_text() or ""
        except Exception:
            page_text = ""
        if page_text.strip():
            parts.append(page_text)
            total += len(page_text)
        if idx >= 120:
            meta["truncated_pages"] = True
            break
    return "\n\n".join(parts)[:max_chars], meta


def _extract_docx(path: Path, max_chars: int) -> tuple[str, dict[str, Any]]:
    if docx is None:
        return "", {"extractor_note": "python-docx not installed"}
    document = docx.Document(str(path))
    parts: list[str] = []
    for p in document.paragraphs:
        if p.text.strip():
            parts.append(p.text.strip())
    for table in document.tables:
        for row in table.rows:
            cells = [c.text.strip().replace("\n", " ") for c in row.cells if c.text.strip()]
            if cells:
                parts.append(" | ".join(cells))
    meta: dict[str, Any] = {"paragraphs": len(document.paragraphs), "tables": len(document.tables)}
    props = document.core_properties
    if props.title:
        meta["title"] = props.title
    if props.author:
        meta["author"] = props.author
    if props.subject:
        meta["subject"] = props.subject
    return "\n\n".join(parts)[:max_chars], meta


def _extract_pptx(path: Path, max_chars: int) -> tuple[str, dict[str, Any]]:
    if Presentation is None:
        return "", {"extractor_note": "python-pptx not installed"}
    prs = Presentation(str(path))
    parts: list[str] = []
    for i, slide in enumerate(prs.slides, start=1):
        slide_texts: list[str] = []
        for shape in slide.shapes:
            if shape.has_text_frame:
                for p in shape.text_frame.paragraphs:
                    if p.text.strip():
                        slide_texts.append(p.text.strip())
            if shape.has_table:
                for row in shape.table.rows:
                    cells = [c.text.strip() for c in row.cells if c.text.strip()]
                    if cells:
                        slide_texts.append(" | ".join(cells))
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                slide_texts.append(f"Notes: {notes}")
        if slide_texts:
            parts.append(f"[Slide {i}] " + " ".join(slide_texts))
    return "\n\n".join(parts)[:max_chars], {"slides": len(prs.slides)}


def _extract_xlsx(path: Path, max_chars: int) -> tuple[str, dict[str, Any]]:
    if openpyxl is None:
        return "", {"extractor_note": "openpyxl not installed"}
    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    parts: list[str] = []
    sheet_names = list(wb.sheetnames)
    total = 0
    for name in sheet_names[:15]:
        ws = wb[name]
        rows_out: list[str] = [f"[Sheet: {name}]"]
        for r_idx, row in enumerate(ws.iter_rows(values_only=True)):
            if r_idx >= 200 or total >= max_chars:
                break
            vals = [str(v).strip() for v in row if v is not None and str(v).strip() != ""]
            if vals:
                line = " | ".join(vals)
                rows_out.append(line)
                total += len(line)
        parts.append("\n".join(rows_out))
    wb.close()
    return "\n\n".join(parts)[:max_chars], {"sheets": sheet_names, "sheet_count": len(sheet_names)}


def _extract_image(path: Path, enable_ocr: bool = True) -> tuple[str, dict[str, Any], str]:
    """Extract dimensions, aspect/orientation, dominant palette colors, EXIF, and optional OCR text."""
    if Image is None:
        return "", {}, "Image file"
    meta: dict[str, Any] = {}
    desc_parts: list[str] = []
    ocr_text = ""

    with Image.open(path) as img:
        w, h = img.size
        meta["width"] = w
        meta["height"] = h
        meta["format"] = img.format or path.suffix.lstrip(".").upper()
        meta["mode"] = img.mode
        orientation = "square" if abs(w - h) < min(w, h) * 0.1 else ("landscape" if w > h else "portrait")
        meta["orientation"] = orientation
        desc_parts.append(f"{orientation} {meta['format']} image ({w}x{h})")

        # Likely screenshot heuristic
        common_screen_widths = {1280, 1366, 1440, 1536, 1600, 1920, 2560, 2880, 3440, 3840}
        if (w in common_screen_widths or "screen" in path.name.lower() or "shot" in path.name.lower()) and meta["format"] == "PNG":
            meta["likely_screenshot"] = True
            desc_parts.append("screenshot")

        # Dominant colors & brightness
        rgb_img = img.convert("RGB")
        small = rgb_img.copy()
        small.thumbnail((96, 96))
        stat = ImageStat.Stat(small)
        mean_r, mean_g, mean_b = stat.mean
        luminance = 0.299 * mean_r + 0.587 * mean_g + 0.114 * mean_b
        tone = "bright light" if luminance > 185 else ("dark" if luminance < 75 else "balanced mid-tone")
        meta["tone"] = tone
        meta["mean_rgb"] = [round(mean_r), round(mean_g), round(mean_b)]

        try:
            quantized = small.quantize(colors=4, method=Image.Quantize.MEDIANCUT)
            palette = quantized.getpalette() or []
            color_counts = quantized.getcolors() or []
            color_counts.sort(reverse=True)
            color_names: list[str] = []
            for _, idx in color_counts:
                rgb = (palette[idx * 3], palette[idx * 3 + 1], palette[idx * 3 + 2])
                cname = _nearest_color_name(rgb)
                if cname not in color_names:
                    color_names.append(cname)
            meta["dominant_colors"] = color_names[:4]
            if color_names:
                desc_parts.append(f"{tone} palette with {', '.join(color_names[:3])}")
        except Exception:
            pass

        # EXIF metadata
        try:
            exif = img.getexif()
            if exif and ExifTags:
                tag_map = {ExifTags.TAGS.get(k, str(k)): v for k, v in exif.items()}
                for key, target in (
                    ("Make", "camera_make"),
                    ("Model", "camera_model"),
                    ("DateTimeOriginal", "date_taken"),
                    ("DateTime", "date_exif"),
                    ("Software", "software"),
                ):
                    if tag_map.get(key):
                        val = str(tag_map[key]).strip().rstrip("\x00")
                        if val:
                            meta[target] = val
                if meta.get("camera_model"):
                    desc_parts.append(f"shot on {meta['camera_model']}")
                if meta.get("software"):
                    desc_parts.append(f"created with {meta['software']}")
                if meta.get("date_taken"):
                    desc_parts.append(f"taken {meta['date_taken']}")
        except Exception:
            pass

        # Optional OCR via Tesseract
        if enable_ocr and ocr_available():
            try:
                ocr_text = (pytesseract.image_to_string(rgb_img) or "").strip()
                if ocr_text:
                    meta["ocr_chars"] = len(ocr_text)
            except Exception:
                pass

    visual_summary = ", ".join(desc_parts)
    if ocr_text:
        snippet = re.sub(r"\s+", " ", ocr_text)[:220]
        full_summary = f"{visual_summary}. Text in image: {snippet}"
    else:
        full_summary = visual_summary
    return ocr_text, meta, full_summary


def _make_summary(category: str, name: str, text: str, metadata: dict[str, Any], size: int, mtime: float) -> str:
    if category == "image" and metadata.get("summary_hint"):
        return str(metadata["summary_hint"])
    clean = re.sub(r"\s+", " ", text).strip()
    if clean:
        return clean[:280]
    date_str = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d")
    label = metadata.get("title") or tokenize_identifier(Path(name).stem)
    return f"{category.capitalize()} file '{label}' ({human_size(size)}, modified {date_str})"


def extract_file(
    path: Path,
    folder_root: Path,
    *,
    max_file_size_mb: int = 25,
    max_text_chars: int = 120000,
    chunk_size: int = 900,
    chunk_overlap: int = 150,
    enable_ocr: bool = True,
) -> ExtractedFile:
    stat = path.stat()
    size = stat.st_size
    mtime = stat.st_mtime
    category = classify_extension(path)
    mime_type, _ = mimetypes.guess_type(str(path))
    mime_type = mime_type or "application/octet-stream"

    try:
        rel_path = str(path.relative_to(folder_root))
    except ValueError:
        rel_path = str(path)

    path_tokens = tokenize_identifier(f"{rel_path} {path.stem}")
    metadata: dict[str, Any] = {
        "relative_path": rel_path,
        "extension": path.suffix.lower(),
        "size_human": human_size(size),
        "modified_date": datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M"),
        "year": datetime.fromtimestamp(mtime).year,
    }

    full_text = ""
    error = ""
    max_bytes = max(1, max_file_size_mb) * 1024 * 1024

    try:
        if category in {"text", "code"}:
            if size <= max_bytes:
                full_text = _read_text_safe(path, max_text_chars)
                metadata["line_count"] = full_text.count("\n") + (1 if full_text else 0)
            else:
                metadata["skipped_reason"] = f"File exceeds {max_file_size_mb} MB content limit"
        elif category == "document":
            ext = path.suffix.lower()
            if size <= max_bytes:
                if ext == ".pdf":
                    full_text, extra = _extract_pdf(path, max_text_chars)
                    metadata.update(extra)
                elif ext == ".docx":
                    full_text, extra = _extract_docx(path, max_text_chars)
                    metadata.update(extra)
                elif ext == ".pptx":
                    full_text, extra = _extract_pptx(path, max_text_chars)
                    metadata.update(extra)
                elif ext in {".xlsx", ".xlsm"}:
                    full_text, extra = _extract_xlsx(path, max_text_chars)
                    metadata.update(extra)
                elif ext in {".rtf", ".odt"}:
                    full_text = _read_text_safe(path, max_text_chars)
            else:
                metadata["skipped_reason"] = f"File exceeds {max_file_size_mb} MB content limit"
        elif category == "image":
            ocr_text, img_meta, img_summary = _extract_image(path, enable_ocr=enable_ocr)
            metadata.update(img_meta)
            metadata["summary_hint"] = img_summary
            full_text = ocr_text
    except Exception as exc:
        error = str(exc)

    summary = _make_summary(category, path.name, full_text, metadata, size, mtime)
    content_preview = full_text[:3500].strip()

    # Build a rich metadata text blob for FTS matching
    meta_pieces = [
        category,
        path.suffix.lstrip(".").lower(),
        str(metadata.get("title", "")),
        str(metadata.get("author", "")),
        str(metadata.get("subject", "")),
        str(metadata.get("orientation", "")),
        str(metadata.get("tone", "")),
        " ".join(metadata.get("dominant_colors", [])),
        "screenshot" if metadata.get("likely_screenshot") else "",
        str(metadata.get("camera_make", "")),
        str(metadata.get("camera_model", "")),
        str(metadata.get("software", "")),
        " ".join(metadata.get("sheets", [])),
        str(metadata.get("year", "")),
        str(metadata.get("modified_date", "")),
    ]
    metadata_text = " ".join(p for p in meta_pieces if p)

    chunks = chunk_text(full_text, chunk_size=chunk_size, overlap=chunk_overlap) if full_text else []

    return ExtractedFile(
        category=category,
        mime_type=mime_type,
        path_tokens=path_tokens,
        summary=summary,
        content_preview=content_preview,
        full_text=full_text,
        metadata=metadata,
        metadata_text=metadata_text,
        chunks=chunks,
        error=error,
    )
