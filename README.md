# The Desktop Janitor

An intelligent, **fully local** file organizer. It watches your messy folders
(Downloads, Desktop, ...) and, when a new file lands, asks a local
[Ollama](https://ollama.com) model to pick the best category and quietly moves
the file into a clean, nested folder structure.

> **It never renames your files or folders.** The only change it makes to a name
> is appending a `(1)`, `(2)`, ... suffix when a same-named file already exists in
> the destination, so nothing is ever overwritten.

```text
[Messy Downloads] -> [Watcher] -> [Debounce] -> [Extractor] -> [Local LLM] -> [Organizer] -> [Organized/Category/...]
```

## Features

- **100% offline & free** - classification runs on a local Ollama model. No API
  keys, no cloud, no per-file cost.
- **No renaming** - originals keep their exact names; files are only sorted.
- **Fixed category taxonomy** - the model must choose from a known list (defined
  in [`config.py`](config.py)), preventing random folder sprawl.
- **Safe debouncing** - ignores partial downloads (`.crdownload`, `.part`,
  `.tmp`, ...) and waits until a file stops growing before touching it.
- **Confidence threshold** - uncertain files go to an `_Unsorted/` review folder
  instead of being misfiled.
- **Collision-safe moves** - never overwrites; appends a numeric suffix instead.
- **Idempotent** - a SQLite ledger fingerprints processed files so re-scans and
  duplicate events don't double-process.
- **Undo** - reverse the most recent batch of moves with one command.
- **Dry run** - preview every intended move without changing anything.
- **Windows-friendly** - retries moves when a file is briefly locked by a browser
  or antivirus.

## Requirements

- Python 3.14 (works on 3.12+; the project was verified on 3.14.3).
- [Ollama](https://ollama.com/download) installed and running locally.

## Setup

1. **Install Ollama** and pull a small, JSON-capable model:

```bash
ollama pull qwen2.5:3b
```

Make sure the Ollama server is running (the desktop app starts it
automatically, or run `ollama serve`).

2. **Create a virtual environment and install dependencies:**

```bash
python -m venv .venv
.\.venv\Scripts\activate        # Windows PowerShell
# source .venv/bin/activate     # macOS/Linux
pip install -r requirements.txt
```

3. **Configure** by copying the template and editing it:

```bash
copy .env.example .env          # Windows
# cp .env.example .env          # macOS/Linux
```

Set at least `WATCH_DIRS` and `OUTPUT_DIR` in `.env`.

## Usage

Check your configuration and that Ollama is reachable:

```bash
python main.py status
```

Preview what would happen without moving anything (recommended first run):

```bash
python main.py run --dry-run
```

Start organizing for real (Ctrl+C to stop):

```bash
python main.py run
```

Undo the most recent batch of moves:

```bash
python main.py undo
```

### `run` options

- `--dry-run` - show intended moves, change nothing.
- `--no-scan-existing` - only react to new files, ignore files already present.
- `--verbose` / `-v` - debug-level logging.

## Configuration reference (`.env`)

| Variable | Description |
| --- | --- |
| `WATCH_DIRS` | Comma-separated absolute paths to monitor. |
| `OUTPUT_DIR` | Root folder where category folders are created. |
| `OLLAMA_MODEL` | Local model name (e.g. `qwen2.5:3b`). |
| `OLLAMA_HOST` | Ollama server URL (default `http://localhost:11434`). |
| `CONFIDENCE_THRESHOLD` | Below this, files go to `_Unsorted/` (0.0-1.0). |
| `STABLE_CHECK_SECONDS` | How long a file's size must stay constant before moving. |
| `STABLE_POLL_INTERVAL` | Seconds between size checks. |

## How it works

1. **Watcher** ([`watcher.py`](watcher.py)) - watchdog emits `on_created` /
   `on_modified` / `on_moved` events; cheap filters drop temp files and anything
   already inside the output tree, then enqueue survivors.
2. **Debounce** - the worker waits until the file's size is stable (handles
   in-flight downloads/copies).
3. **Extractor** ([`extractor.py`](extractor.py)) - gathers filename, extension,
   MIME type, size, modified time, and a short safe text preview for
   text/markdown/csv/log/PDF files.
4. **Classifier** ([`classifier.py`](classifier.py)) - sends the metadata to the
   local model with a strict JSON schema ([`models.py`](models.py)) so the
   response is always schema-valid. Any failure degrades to a low-confidence
   result that routes to `_Unsorted/`.
5. **Organizer** ([`organizer.py`](organizer.py)) - creates the destination
   directory and moves the file, preserving its name (numeric suffix only on
   collision), with retries for Windows file locks.
6. **Ledger** ([`ledger.py`](ledger.py)) - records every move in SQLite for
   idempotency and undo.

State (the SQLite ledger and rotating logs) lives in `OUTPUT_DIR/.janitor/`.

## Notes & limitations

- The first classification after starting Ollama may be slow while the model
  loads into memory; subsequent files are fast.
- Monitoring is non-recursive (top level of each watched folder only) to avoid
  descending into folders you've already organized.
- If Ollama is unreachable, the app keeps running and sends everything to
  `_Unsorted/` so nothing is lost.
