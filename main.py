"""The Desktop Janitor - CLI orchestrator and daemon lifecycle controller.

Commands:
    run      Watch the configured folders and organize files as they arrive.
    status   Show the current configuration, Ollama health, and move stats.
    undo     Reverse the most recent batch of moves.

Design: watchdog observers push candidate paths onto a single ``queue.Queue``
consumed by one worker thread, so files are processed serially (no races, no
partial reads). Each file flows through: stability wait -> fingerprint/dedupe ->
extract -> classify -> organize -> record.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

import typer
from rich.console import Console
from rich.logging import RichHandler
from rich.table import Table

from classifier import Classifier
from config import Settings, load_settings
from extractor import extract
from ledger import Ledger, compute_fingerprint
from organizer import OrganizeResult, organize
from watcher import JanitorEventHandler, should_ignore, wait_until_stable

console = Console()
logger = logging.getLogger("janitor")

app = typer.Typer(
    add_completion=False,
    help="The Desktop Janitor - intelligent local file organizer (no renaming).",
)


def _setup_logging(settings: Settings, verbose: bool) -> None:
    settings.state_dir.mkdir(parents=True, exist_ok=True)
    level = logging.DEBUG if verbose else logging.INFO

    root = logging.getLogger("janitor")
    root.setLevel(level)
    root.handlers.clear()

    console_handler = RichHandler(
        console=console, show_path=False, rich_tracebacks=True, markup=False
    )
    console_handler.setLevel(level)
    root.addHandler(console_handler)

    file_handler = RotatingFileHandler(
        settings.log_path, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    root.addHandler(file_handler)

    # Route the module loggers (extractor, classifier, ...) into the janitor tree.
    for name in ("extractor", "classifier", "organizer", "watcher", "ledger"):
        mod_logger = logging.getLogger(name)
        mod_logger.setLevel(level)
        mod_logger.parent = root
        mod_logger.propagate = True


class Engine:
    """Owns the queue, worker thread, ledger, and classifier."""

    def __init__(self, settings: Settings, *, dry_run: bool) -> None:
        self._settings = settings
        self._dry_run = dry_run
        self._queue: "queue.Queue[Path]" = queue.Queue()
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None
        self._ledger = Ledger(settings.db_path)
        self._batch_id = Ledger.new_batch_id()
        self._classifier = Classifier(settings)
        self._processed = 0
        self._moved = 0

    @property
    def queue(self) -> "queue.Queue[Path]":
        return self._queue

    def start(self) -> None:
        self._worker = threading.Thread(target=self._run_worker, daemon=True)
        self._worker.start()

    def stop(self) -> None:
        self._stop.set()
        if self._worker is not None:
            self._worker.join(timeout=10)
        self._ledger.close()

    def enqueue_existing(self) -> None:
        """Queue files already sitting in the watched folders at startup."""
        for watch_dir in self._settings.watch_dirs:
            if not watch_dir.exists():
                continue
            for entry in watch_dir.iterdir():
                if entry.is_file() and not should_ignore(entry, self._settings):
                    self._queue.put(entry)

    def _run_worker(self) -> None:
        while not self._stop.is_set():
            try:
                path = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self._process(path)
            except Exception as exc:  # noqa: BLE001 - keep the worker alive
                logger.exception("Unexpected error processing %s: %s", path, exc)
            finally:
                self._queue.task_done()

    def _process(self, path: Path) -> None:
        # Re-check ignore rules: an event may have been queued before a rename.
        if should_ignore(path, self._settings):
            return
        if not wait_until_stable(path, self._settings):
            logger.debug("File vanished or never stabilized: %s", path)
            return
        if not path.exists():
            return

        try:
            fingerprint = compute_fingerprint(path)
        except OSError as exc:
            logger.warning("Could not fingerprint %s: %s", path, exc)
            return

        if self._ledger.is_seen(fingerprint):
            logger.info("Already organized, skipping: %s", path.name)
            return

        payload = extract(path, self._settings)
        classification = self._classifier.classify(payload)
        result = organize(
            path, classification, self._settings, dry_run=self._dry_run
        )
        self._processed += 1
        self._report(result, classification.confidence)

        if result.moved and not self._dry_run:
            self._moved += 1
            self._ledger.record(
                batch_id=self._batch_id,
                fingerprint=fingerprint,
                source_path=result.source,
                dest_path=result.destination,
                category=result.category,
                confidence=classification.confidence,
            )

    def _report(self, result: OrganizeResult, confidence: float) -> None:
        tag = "_Unsorted" if result.routed_to_unsorted else result.category
        arrow = "would move" if result.dry_run else ("moved" if result.moved else "FAILED")
        msg = (
            f"[{arrow}] {result.source.name} -> {tag}/  "
            f"(conf {confidence:.2f})"
        )
        if result.message and not result.moved and not result.dry_run:
            msg += f"  [{result.message}]"
        if result.moved or result.dry_run:
            console.print(msg, style="green" if result.moved else "yellow")
        else:
            console.print(msg, style="red")

    def wait_idle(self) -> None:
        self._queue.join()

    @property
    def stats(self) -> tuple[int, int]:
        return self._processed, self._moved


@app.command()
def run(
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Show intended moves without touching any files."
    ),
    scan_existing: bool = typer.Option(
        True,
        "--scan-existing/--no-scan-existing",
        help="Also organize files already present when starting.",
    ),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Verbose logging."),
) -> None:
    """Watch configured folders and organize files into category folders."""
    from watchdog.observers import Observer

    settings = load_settings()
    _setup_logging(settings, verbose)

    if not settings.watch_dirs:
        console.print(
            "No WATCH_DIRS configured. Copy .env.example to .env and set them.",
            style="bold red",
        )
        raise typer.Exit(code=1)

    settings.output_dir.mkdir(parents=True, exist_ok=True)

    engine = Engine(settings, dry_run=dry_run)
    ok, message = engine._classifier.health_check()
    style = "green" if ok else "bold yellow"
    console.print(f"Ollama: {message}", style=style)
    if not ok:
        console.print(
            "Continuing anyway; unclassifiable files will go to _Unsorted.",
            style="yellow",
        )

    if dry_run:
        console.print("DRY RUN - no files will be moved.", style="bold cyan")

    engine.start()

    observer = Observer()
    handler = JanitorEventHandler(engine.queue, settings)
    watched = []
    for watch_dir in settings.watch_dirs:
        if watch_dir.exists():
            observer.schedule(handler, str(watch_dir), recursive=False)
            watched.append(str(watch_dir))
        else:
            console.print(f"Watch dir does not exist: {watch_dir}", style="yellow")

    if not watched:
        console.print("None of the watch dirs exist. Exiting.", style="bold red")
        engine.stop()
        raise typer.Exit(code=1)

    if scan_existing:
        engine.enqueue_existing()

    observer.start()
    console.print(
        f"Watching {len(watched)} folder(s). Output -> {settings.output_dir}. "
        "Press Ctrl+C to stop.",
        style="bold green",
    )

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        console.print("\nStopping...", style="bold")
    finally:
        observer.stop()
        observer.join()
        engine.wait_idle()
        engine.stop()
        processed, moved = engine.stats
        console.print(
            f"Done. Processed {processed} file(s), moved {moved}.", style="bold"
        )


@app.command()
def status(
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Verbose logging."),
) -> None:
    """Show configuration, Ollama health, and lifetime move statistics."""
    settings = load_settings()
    _setup_logging(settings, verbose)

    table = Table(title="Desktop Janitor - Configuration")
    table.add_column("Setting", style="cyan", no_wrap=True)
    table.add_column("Value", style="white")
    table.add_row("Watch dirs", "\n".join(str(p) for p in settings.watch_dirs) or "(none)")
    table.add_row("Output dir", str(settings.output_dir))
    table.add_row("Ollama model", settings.ollama_model)
    table.add_row("Ollama host", settings.ollama_host)
    table.add_row("Confidence threshold", f"{settings.confidence_threshold:.2f}")
    table.add_row("Stability window (s)", f"{settings.stable_check_seconds:.1f}")
    console.print(table)

    try:
        classifier = Classifier(settings)
        ok, message = classifier.health_check()
        console.print(f"Ollama: {message}", style="green" if ok else "bold red")
    except Exception as exc:  # noqa: BLE001
        console.print(f"Ollama client error: {exc}", style="bold red")

    try:
        ledger = Ledger(settings.db_path)
        total = ledger.total_moved()
        counts = ledger.counts_by_category()
        ledger.close()
        console.print(f"\nTotal files organized: {total}", style="bold")
        if counts:
            cat_table = Table(title="By category")
            cat_table.add_column("Category", style="cyan")
            cat_table.add_column("Count", justify="right", style="white")
            for category, n in counts.items():
                cat_table.add_row(category, str(n))
            console.print(cat_table)
    except Exception as exc:  # noqa: BLE001
        console.print(f"Could not read ledger: {exc}", style="yellow")


@app.command()
def undo(
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Skip the confirmation prompt."
    ),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Verbose logging."),
) -> None:
    """Reverse the most recent batch of moves (move files back to their origin)."""
    settings = load_settings()
    _setup_logging(settings, verbose)

    ledger = Ledger(settings.db_path)
    batch_id = ledger.latest_batch_id()
    if batch_id is None:
        console.print("Nothing to undo.", style="yellow")
        ledger.close()
        raise typer.Exit()

    moves = ledger.moves_in_batch(batch_id)
    console.print(
        f"Most recent batch {batch_id} contains {len(moves)} move(s).", style="bold"
    )
    if not yes:
        confirmed = typer.confirm("Move these files back to their original locations?")
        if not confirmed:
            console.print("Aborted.", style="yellow")
            ledger.close()
            raise typer.Exit()

    reverted = 0
    for move in moves:
        dest = Path(move.dest_path)
        source = Path(move.source_path)
        if not dest.exists():
            console.print(f"Missing, skip: {dest}", style="yellow")
            continue
        try:
            source.parent.mkdir(parents=True, exist_ok=True)
            final_source = source
            # Avoid clobbering anything now sitting at the original location.
            counter = 1
            while final_source.exists():
                final_source = source.with_name(
                    f"{source.stem} ({counter}){source.suffix}"
                )
                counter += 1
            import shutil

            shutil.move(str(dest), str(final_source))
            ledger.mark_reverted(move.id)
            reverted += 1
            console.print(f"Reverted {dest.name} -> {final_source}", style="green")
        except OSError as exc:
            console.print(f"Failed to revert {dest}: {exc}", style="red")

    ledger.close()
    console.print(f"Undo complete. Reverted {reverted} file(s).", style="bold")


if __name__ == "__main__":
    app()
