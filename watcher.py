"""
File watcher daemon for real-time JSONL ingestion.

Uses watchdog to monitor ~/.claude/projects/ for new/modified JSONL files
and triggers incremental ingestion + metric recomputation.
"""

import signal
import sys
import time
from pathlib import Path

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from config import DB_PATH, PROJECTS_DIR, TRACKING_START
from ingest import Ingester, init_db
from metrics import compute_all


class JSONLHandler(FileSystemEventHandler):
    """Handle JSONL file creation and modification events."""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._debounce: dict[str, float] = {}
        self._debounce_interval = 2.0  # seconds

    def on_modified(self, event):
        self._handle(event)

    def on_created(self, event):
        self._handle(event)

    def _handle(self, event):
        if event.is_directory:
            return
        if not event.src_path.endswith(".jsonl"):
            return

        # Debounce — JSONL files get rapid appends
        now = time.time()
        last = self._debounce.get(event.src_path, 0)
        if (now - last) < self._debounce_interval:
            return
        self._debounce[event.src_path] = now

        path = event.src_path
        try:
            # Create a fresh connection per callback (watchdog runs on a separate thread)
            conn = init_db(self.db_path)
            ingester = Ingester(conn)

            should, offset = ingester.should_ingest(path)
            if not should:
                conn.close()
                return

            count = ingester.ingest_file(path, start_offset=offset)
            conn.close()
            if count > 0:
                rel = Path(path).name
                print(f"[ingest] +{count} records from {rel}")
        except Exception as e:
            print(f"[error] Failed to ingest {path}: {e}")


def run_watcher(db_path: Path = DB_PATH, watch_dir: Path = PROJECTS_DIR):
    """Run the file watcher daemon."""
    print(f"Claude Code Telemetry Watcher")
    print(f"  Watching: {watch_dir}")
    print(f"  Database: {db_path}")
    print(f"  Tracking from: {TRACKING_START}")
    print()

    # Initialize DB schema on main thread
    conn = init_db(db_path)
    conn.close()

    handler = JSONLHandler(db_path)

    observer = Observer()
    observer.schedule(handler, str(watch_dir), recursive=True)
    observer.start()

    print("Watcher started. Press Ctrl+C to stop.")

    def shutdown(signum, frame):
        print("\nShutting down...")
        observer.stop()
        print("Computing final metrics...")
        compute_all(db_path)
        print("Done.")
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        shutdown(None, None)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Watch Claude Code logs for real-time ingestion")
    parser.add_argument("--db", type=str, default=str(DB_PATH))
    parser.add_argument("--watch-dir", type=str, default=str(PROJECTS_DIR))
    args = parser.parse_args()

    run_watcher(db_path=Path(args.db), watch_dir=Path(args.watch_dir))
