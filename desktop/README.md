# Sift Desktop (`desktop/`)

Native cross-platform GUI built with **PySide6 (Qt 6)** for **Windows and Linux**.  
It shares the exact same SQLite/FTS5 index and settings as the Web UI and CLI — index once, search from anywhere.

## Install & Run

From the repository root:

```bash
pip install -r requirements.txt -r desktop/requirements.txt
```

### Linux / macOS
```bash
chmod +x desktop/run.sh
./desktop/run.sh
```

### Windows (10 / 11)
Double-click **`desktop\run.bat`**, or run:
```powershell
desktop\run.bat
```

### Optional CLI flags
```bash
python -m desktop --load-sample          # create & index sample files if empty
python -m desktop --data-dir ./portable  # custom index directory
python -m desktop --theme dark           # start in dark mode
```

## Features
- Native OS folder picker (`QFileDialog`) and background indexing (`QThread`) with progress bar
- Instant split-pane layout: ranked results list with thumbnails/icons on the left, live image/text/metadata preview on the right
- Light and dark themes matching Sift's warm neutral & slate-teal design
- Local hybrid search by default + optional **Gemini / OpenAI** reranking and one-click AI descriptions
- Keyboard shortcuts: `Ctrl+K` or `/` focus search, `↑`/`↓` navigate results, `Enter` open file, `Esc` clear/close
