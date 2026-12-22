# Sift CLI (`cli/`)

Fast, cross-platform terminal interface for **Sift** (Windows & Linux).  
It shares the exact same SQLite/FTS5 index and settings as the Web UI and PySide6 Desktop app — index once, search from anywhere.

## Install & Run

From the repository root:

```bash
pip install -r requirements.txt -r cli/requirements.txt
```

### Linux / macOS
```bash
chmod +x cli/run.sh
./cli/run.sh search "blue revenue chart screenshot"
```

### Windows
```powershell
cli\run.bat search "blue revenue chart screenshot"
```

### Or directly via Python
```bash
python -m cli search "invoice pdf from acme"
python -m cli "jwt auth middleware"          # shorthand for search
```

## Common Commands

```bash
# Manage indexed folders
python -m cli folders list
python -m cli folders add ~/Documents --label Docs
python -m cli folders sample                  # create & index sample files
python -m cli folders remove 1

# Indexing
python -m cli index                           # incremental scan
python -m cli index --force                   # full re-index

# Search with filters & output modes
python -m cli search "budget" --bucket document --sort recent --limit 10
python -m cli search "revenue chart" --cloud  # force optional cloud AI reranking
python -m cli search "python" --paths         # plain file paths for piping
python -m cli search "nda" --json             # machine-readable JSON

# Inspect & act on results
python -m cli info 12
python -m cli open 12                         # open with default OS app
python -m cli reveal 12                       # show in Explorer / Finder / file manager
python -m cli describe 12                     # generate Cloud AI description

# Stats & settings
python -m cli stats
python -m cli config show
python -m cli config set search_mode hybrid_cloud
python -m cli config set cloud_provider gemini
```

Override the index location on any command with `--data-dir <path>` or the `SIFT_DATA_DIR` environment variable.
