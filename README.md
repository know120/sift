# Sift — Search Local Files by Description

**Sift** is a cross-platform Python desktop application with a local web UI for **Windows and Linux** that lets you find files by describing what they contain, look like, or are about.

- **Local & private by default**: Indexes files on your computer using SQLite FTS5 BM25, synonym expansion, fuzzy filename/path matching, and natural-language filter hints — zero API keys or internet required.
- **Upgradeable local AI**: Install `requirements-ai.txt` to enable offline dense semantic embeddings (`all-MiniLM-L6-v2` via SentenceTransformers) and cross-modal **CLIP visual image search** (`clip-ViT-B-32`).
- **Optional Cloud AI**: Plug in a **Google Gemini** or **OpenAI** API key (via Settings or `GEMINI_API_KEY` / `OPENAI_API_KEY`) for query expansion, AI reranking with match explanations, and vision image captioning.
- **Rich format support**:
  - **Text, Markdown & Source Code** (`.txt`, `.md`, `.py`, `.js`, `.ts`, `.sql`, `.json`, `.yaml`, `.csv`, etc.)
  - **Documents** (`.pdf`, `.docx`, `.pptx`, `.xlsx`, `.rtf`, `.odt`)
  - **Images & Screenshots** (dimensions, orientation, tone, dominant color palette, EXIF camera/date metadata, optional Tesseract OCR, optional CLIP visual search, optional Cloud Vision captioning)
  - **Everything else** (tokenized filenames, folder paths, size, extension, modified date)

### Four Interfaces — One Shared Index

| Interface | Folder | Launch (Linux) | Launch (Windows) |
| --- | --- | --- | --- |
| **Local Web UI** | [`sift/`](sift/) | `./run.sh` | `run.bat` |
| **Native Desktop (PySide6)** | [`desktop/`](desktop/) | `./desktop/run.sh` | `desktop\run.bat` |
| **Terminal CLI** | [`cli/`](cli/) | `./cli/run.sh "query"` | `cli\run.bat "query"` |
| **MCP Server (stdio)** | [`mcp/`](mcp/) | `./mcp/run.sh` | `mcp\run.bat` |

All four read and write the same local SQLite/FTS5 index — index once, search from whichever interface (or AI assistant) you prefer. See [`desktop/README.md`](desktop/README.md), [`cli/README.md`](cli/README.md), and [`mcp/README.md`](mcp/README.md) for full details.

> **Work Account Search (Branch `feat/workspace-cloud-search`)**: Connect **Google Workspace** (Gmail, Drive, Google Chat) and **Microsoft 365** (Outlook Mail, OneDrive/SharePoint, Teams Chat) for live federated search — see [`docs/WORKSPACE_SETUP.md`](docs/WORKSPACE_SETUP.md).

---

## Screenshots

### Home & Recently Modified
![Sift Home Screen](docs/screenshots/home.png)

### Natural-Language Search (Light & Dark Themes)
| Light Mode | Dark Mode |
| --- | --- |
| ![Search Results in Light Mode](docs/screenshots/search-light.png) | ![Search Results in Dark Mode](docs/screenshots/search-dark.png) |

### Preview Drawer (with Palette & Metadata)
![File Preview Drawer](docs/screenshots/preview-drawer.png)

### Indexed Folders & Settings
| Folder Browser | Search & AI Settings |
| --- | --- |
| ![Indexed Folders and Directory Browser](docs/screenshots/folders-browser.png) | ![Search and AI Settings](docs/screenshots/settings.png) |

### Native Desktop App (PySide6)
| Light Mode | Dark Mode |
| --- | --- |
| ![Sift PySide6 Desktop Light Mode](docs/screenshots/desktop-pyside6.png) | ![Sift PySide6 Desktop Dark Mode](docs/screenshots/desktop-pyside6-dark.png) |

---

## Quick Start

### Linux (Ubuntu, Debian, Fedora, Arch, etc.)

```bash
chmod +x run.sh
./run.sh
```

Or run manually:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m sift
```

### Windows (10 / 11)

Double-click **`run.bat`**, or run in PowerShell / Command Prompt:

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python -m sift
```

The app starts a local server at **`http://127.0.0.1:8765`** and opens it in your default browser.

### Optional CLI flags

```bash
python -m sift --port 9000              # Custom port
python -m sift --no-browser             # Don't auto-open browser
python -m sift --add-folder ~/Documents # Index a folder on startup
python -m sift --load-sample            # Create and index sample files to try Sift
python -m sift --data-dir ./portable    # Store SQLite DB and thumbnails in a custom folder
```

---

## Optional: Local Neural Semantic & Visual Search (Offline)

Install the optional AI stack to enable dense embeddings and visual image search without sending files anywhere:

```bash
pip install -r requirements-ai.txt
```

Sift automatically detects `sentence-transformers` (or lightweight ONNX `fastembed`) on next launch and starts indexing text chunks and image visual vectors locally.

For **OCR on screenshots and scanned images**, install Tesseract:
- **Linux (Ubuntu/Debian)**: `sudo apt-get install tesseract-ocr`
- **Windows**: Install Tesseract from UB Mannheim and add it to `PATH`

---

## Optional: Cloud AI Enhancement (Gemini or OpenAI)

1. Open **Settings** in the Sift UI.
2. Select **Local + Cloud AI**.
3. Choose **Google Gemini** or **OpenAI**, paste your API key (or set `GEMINI_API_KEY` / `OPENAI_API_KEY` in your environment), and click **Test connection**.
4. Choose which enhancements to use: query expansion, top-result reranking with match reasons, and/or auto-captioning images during indexing.

If no cloud key is set or a cloud request fails, Sift gracefully falls back to local hybrid search.

---

## Keyboard Shortcuts

| Shortcut | Action |
|---|---|
| `Ctrl+K` / `Cmd+K` or `/` | Focus search bar |
| `↑` / `↓` | Move between search results |
| `Enter` | Open selected result preview |
| `Esc` | Close preview drawer or modal |

---

## Data Storage

- **Linux**: `~/.local/share/sift/` (or `$XDG_DATA_HOME/sift/`)
- **Windows**: `%LOCALAPPDATA%\Sift\`
- Override anytime with `SIFT_DATA_DIR`.

Your original files are **never modified or deleted** — Sift only stores extracted text snippets, metadata, thumbnails, and vectors inside its local SQLite database.

---

## Running Tests

```bash
pip install pytest httpx
pytest -v
```
