"""
Claude Code JSONL Telemetry Ingestion Engine.

Parses Claude Code's local JSONL log files into a normalized SQLite database.
Supports both bulk historical ingestion and incremental tailing.
"""

import json
import os
import re
import sqlite3
import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from config import (
    CATEGORY_PATTERNS,
    CLAUDE_DIR,
    DB_PATH,
    ERROR_LOOP_GAP_THRESHOLD,
    ERROR_PATTERNS,
    PROJECTS_DIR,
    SCHEMA_PATH,
    SESSIONS_DIR,
    TOOL_CATEGORIES,
    TRACKING_START,
)


# ── Database Setup ──────────────────────────────────────────────

def init_db(db_path: Path = DB_PATH) -> sqlite3.Connection:
    """Initialize database with schema, return connection."""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    with open(SCHEMA_PATH) as f:
        conn.executescript(f.read())
    return conn


# ── Parsing Helpers ─────────────────────────────────────────────

def decode_project_name(encoded: str) -> str:
    """Decode encoded project folder name back to path."""
    # Pattern: dashes replace slashes, e.g. -Users-jane--claude -> /Users/jane/.claude
    # Double dash = dot in original path
    path = encoded.replace("--", "\x00").replace("-", "/").replace("\x00", "/.")
    return path


def parse_timestamp(ts) -> Optional[str]:
    """Normalize timestamp to ISO 8601 UTC string."""
    if ts is None:
        return None
    if isinstance(ts, (int, float)):
        # Unix milliseconds
        dt = datetime.fromtimestamp(ts / 1000, tz=timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    if isinstance(ts, str):
        return ts  # Already ISO 8601
    return None


def ts_to_epoch(ts_str: str) -> float:
    """Convert ISO 8601 string to epoch seconds."""
    if not ts_str:
        return 0.0
    try:
        # Handle both Z and +00:00 suffixes
        cleaned = ts_str.replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
        return dt.timestamp()
    except (ValueError, TypeError):
        return 0.0


def is_after_tracking_start(timestamp_str: str, start: str = TRACKING_START) -> bool:
    """Check if timestamp is at or after tracking start."""
    return ts_to_epoch(timestamp_str) >= ts_to_epoch(start)


def extract_text_content(content) -> str:
    """Extract concatenated text from message content."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                if block.get("type") == "text":
                    parts.append(block.get("text", ""))
                elif block.get("type") == "tool_result":
                    c = block.get("content", "")
                    if isinstance(c, str):
                        parts.append(c)
                    elif isinstance(c, list):
                        for sub in c:
                            if isinstance(sub, dict) and sub.get("type") == "text":
                                parts.append(sub.get("text", ""))
        return "\n".join(parts)
    return ""


def extract_tool_calls(content) -> list[dict]:
    """Extract tool_use blocks from assistant message content."""
    calls = []
    if not isinstance(content, list):
        return calls
    for block in content:
        if isinstance(block, dict) and block.get("type") == "tool_use":
            calls.append({
                "id": block.get("id", ""),
                "name": block.get("name", ""),
                "input": block.get("input", {}),
            })
    return calls


def extract_tool_results(content) -> list[dict]:
    """Extract tool_result blocks from user message content."""
    results = []
    if not isinstance(content, list):
        return results
    for block in content:
        if isinstance(block, dict) and block.get("type") == "tool_result":
            result_content = block.get("content", "")
            if isinstance(result_content, list):
                result_content = "\n".join(
                    sub.get("text", "") for sub in result_content
                    if isinstance(sub, dict) and sub.get("type") == "text"
                )
            results.append({
                "tool_use_id": block.get("tool_use_id", ""),
                "content": result_content if isinstance(result_content, str) else str(result_content),
                "is_error": 1 if block.get("is_error") else 0,
            })
    return results


def extract_usage(message: dict) -> dict:
    """Extract token usage from assistant message."""
    usage = message.get("usage", {})
    return {
        "input_tokens": usage.get("input_tokens", 0),
        "output_tokens": usage.get("output_tokens", 0),
        "cache_read": usage.get("cache_read_input_tokens", 0),
        "cache_create": usage.get("cache_creation_input_tokens", 0),
    }


# ── Categorization ──────────────────────────────────────────────

def classify_message(text: str) -> Optional[str]:
    """Classify a user message into a task category using regex heuristics."""
    if not text:
        return None
    for category, patterns in CATEGORY_PATTERNS.items():
        for pattern in patterns:
            if re.search(pattern, text):
                return category
    return None


def is_error_content(text: str) -> bool:
    """Check if text contains error indicators."""
    if not text:
        return False
    return any(re.search(p, text) for p in ERROR_PATTERNS)


# ── File Operation Extraction ───────────────────────────────────

def extract_file_operation(record: dict) -> Optional[dict]:
    """Extract file operation details from a toolUseResult record."""
    tur = record.get("toolUseResult")
    if not tur or not isinstance(tur, dict):
        return None

    op_type = tur.get("type", "")  # create, edit
    file_path = tur.get("filePath", "")
    content = tur.get("content", "")
    original = tur.get("originalFile")

    # Content can be a list (structured patches) — convert to string
    if not isinstance(content, str):
        content = str(content) if content else ""
    if original is not None and not isinstance(original, str):
        original = str(original) if original else ""

    lines_added = 0
    lines_removed = 0
    if content:
        lines_added = content.count("\n") + (1 if content and not content.endswith("\n") else 0)
    if original:
        lines_removed = original.count("\n") + (1 if original and not original.endswith("\n") else 0)

    # For edits, compute actual diff
    if op_type == "edit" and original and content:
        orig_lines = set(original.splitlines())
        new_lines = set(content.splitlines())
        lines_added = len(new_lines - orig_lines)
        lines_removed = len(orig_lines - new_lines)

    return {
        "file_path": file_path,
        "operation": op_type,
        "lines_added": lines_added,
        "lines_removed": lines_removed,
        "content_size": len(content) if content else 0,
    }


# ── Core Ingestion ──────────────────────────────────────────────

class Ingester:
    def __init__(self, conn: sqlite3.Connection, tracking_start: str = TRACKING_START):
        self.conn = conn
        self.tracking_start = tracking_start
        self._pending_tool_calls: dict[str, dict] = {}  # tool_use_id -> info

    def get_ingestion_state(self, file_path: str) -> Optional[dict]:
        """Get last ingestion state for a file."""
        row = self.conn.execute(
            "SELECT file_size, file_mtime, last_offset FROM ingestion_log "
            "WHERE file_path = ? ORDER BY ingested_at DESC LIMIT 1",
            (file_path,)
        ).fetchone()
        return dict(row) if row else None

    def should_ingest(self, file_path: str) -> tuple[bool, int]:
        """Check if file needs ingestion, return (should_ingest, start_offset)."""
        path = Path(file_path)
        if not path.exists():
            return False, 0

        stat = path.stat()
        current_size = stat.st_size
        current_mtime = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat()

        state = self.get_ingestion_state(file_path)
        if state is None:
            return True, 0  # Never ingested

        if current_size == state["file_size"] and current_mtime == state["file_mtime"]:
            return False, 0  # No changes

        # File changed — resume from last offset
        return True, state["last_offset"]

    def ingest_file(self, file_path: str, start_offset: int = 0) -> int:
        """Ingest a single JSONL file. Returns number of records processed."""
        path = Path(file_path)
        if not path.exists():
            return 0

        # Determine project/session context from path
        project_encoded = None
        session_from_path = None
        rel = None
        try:
            rel = path.relative_to(PROJECTS_DIR)
            parts = rel.parts
            if parts:
                project_encoded = parts[0]
            # Session ID from filename (UUID.jsonl) or parent dir
            stem = path.stem
            if self._is_uuid(stem):
                session_from_path = stem
            elif len(parts) > 1 and self._is_uuid(parts[1]):
                session_from_path = parts[1]
        except ValueError:
            pass  # Not under projects dir

        count = 0
        with open(path, "r") as f:
            for line_num, line in enumerate(f, 1):
                if line_num <= start_offset:
                    continue
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue

                # Check timestamp filter
                ts = record.get("timestamp")
                if ts:
                    ts_str = parse_timestamp(ts)
                    if ts_str and not is_after_tracking_start(ts_str, self.tracking_start):
                        continue

                self._process_record(record, str(file_path), line_num, project_encoded, session_from_path)
                count += 1

        # Update ingestion log
        stat = path.stat()
        self.conn.execute(
            "INSERT OR REPLACE INTO ingestion_log (file_path, file_size, file_mtime, lines_processed, last_offset) "
            "VALUES (?, ?, ?, ?, ?)",
            (str(file_path), stat.st_size,
             datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
             count, line_num if count > 0 else start_offset)
        )
        self.conn.commit()
        return count

    def _process_record(self, record: dict, source_file: str, source_line: int,
                        project_encoded: Optional[str], session_from_path: Optional[str]):
        """Process a single JSONL record."""
        rec_type = record.get("type", "")
        session_id = record.get("sessionId") or session_from_path
        timestamp = parse_timestamp(record.get("timestamp"))

        # Skip non-message records that don't need DB storage
        if rec_type in ("permission-mode", "last-prompt", "file-history-snapshot"):
            # Still ensure session exists for permission-mode
            if rec_type == "permission-mode" and session_id:
                self._ensure_session(session_id, record, project_encoded)
            return

        if not session_id or not timestamp:
            return

        # Ensure session exists
        self._ensure_session(session_id, record, project_encoded)

        # Process by type
        if rec_type in ("user", "assistant", "system"):
            self._process_message(record, session_id, timestamp, source_file, source_line)

    def _ensure_session(self, session_id: str, record: dict, project_encoded: Optional[str]):
        """Ensure session row exists, update timestamps."""
        existing = self.conn.execute(
            "SELECT session_id FROM sessions WHERE session_id = ?", (session_id,)
        ).fetchone()

        timestamp = parse_timestamp(record.get("timestamp"))
        project_path = decode_project_name(project_encoded) if project_encoded else None

        if not existing:
            self.conn.execute(
                "INSERT INTO sessions (session_id, project_path, project_encoded, slug, "
                "entrypoint, cwd, permission_mode, version, started_at, ended_at, git_branch) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (session_id, project_path, project_encoded,
                 record.get("slug"), record.get("entrypoint"),
                 record.get("cwd"), record.get("permissionMode"),
                 record.get("version"), timestamp, timestamp,
                 record.get("gitBranch"))
            )
        elif timestamp:
            # Update ended_at if later, and fill missing fields
            self.conn.execute(
                "UPDATE sessions SET ended_at = MAX(COALESCE(ended_at, ''), ?), "
                "started_at = COALESCE(started_at, ?), "
                "slug = COALESCE(slug, ?), version = COALESCE(version, ?), "
                "git_branch = COALESCE(git_branch, ?), "
                "cwd = COALESCE(cwd, ?), "
                "entrypoint = COALESCE(entrypoint, ?), "
                "project_path = COALESCE(project_path, ?) "
                "WHERE session_id = ?",
                (timestamp, timestamp,
                 record.get("slug"), record.get("version"),
                 record.get("gitBranch"), record.get("cwd"),
                 record.get("entrypoint"), project_path,
                 session_id)
            )

    def _process_message(self, record: dict, session_id: str, timestamp: str,
                         source_file: str, source_line: int):
        """Process a user/assistant/system message record."""
        uuid = record.get("uuid")
        if not uuid:
            return

        # Check for duplicate
        if self.conn.execute("SELECT 1 FROM messages WHERE uuid = ?", (uuid,)).fetchone():
            return

        rec_type = record.get("type")
        message = record.get("message", {})
        content = message.get("content", record.get("content", ""))
        content_text = extract_text_content(content)

        # Token usage for assistant messages
        usage = extract_usage(message) if rec_type == "assistant" else {}

        # Classify user messages
        category = None
        if rec_type == "user":
            category = classify_message(content_text)

        # Insert message
        self.conn.execute(
            "INSERT OR IGNORE INTO messages "
            "(uuid, session_id, parent_uuid, type, subtype, timestamp, is_sidechain, "
            "model, stop_reason, content_text, content_raw, "
            "input_tokens, output_tokens, cache_read_tokens, cache_create_tokens, "
            "task_category, source_file, source_line) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (uuid, session_id, record.get("parentUuid"), rec_type,
             record.get("subtype"), timestamp,
             1 if record.get("isSidechain") else 0,
             message.get("model"), message.get("stop_reason"),
             content_text, json.dumps(content) if content else None,
             usage.get("input_tokens"), usage.get("output_tokens"),
             usage.get("cache_read"), usage.get("cache_create"),
             category, source_file, source_line)
        )

        # Update session token totals
        if rec_type == "assistant" and usage:
            self.conn.execute(
                "UPDATE sessions SET "
                "total_input_tokens = total_input_tokens + ?, "
                "total_output_tokens = total_output_tokens + ?, "
                "total_cache_read = total_cache_read + ?, "
                "total_cache_write = total_cache_write + ? "
                "WHERE session_id = ?",
                (usage.get("input_tokens", 0), usage.get("output_tokens", 0),
                 usage.get("cache_read", 0), usage.get("cache_create", 0),
                 session_id)
            )

        # Extract tool calls from assistant messages
        if rec_type == "assistant":
            for tc in extract_tool_calls(content):
                self._process_tool_call(tc, uuid, session_id, timestamp)

        # Extract tool results from user messages
        if rec_type == "user":
            for tr in extract_tool_results(content if isinstance(content, list) else []):
                self._process_tool_result(tr, uuid, session_id, timestamp)

        # Extract file operations
        file_op = extract_file_operation(record)
        if file_op:
            tool_call_id = record.get("sourceToolAssistantUUID")
            try:
                self.conn.execute(
                    "INSERT INTO file_operations "
                    "(tool_call_id, session_id, file_path, operation, "
                    "lines_added, lines_removed, content_size, timestamp) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (tool_call_id, session_id, file_op["file_path"],
                     file_op["operation"], file_op["lines_added"],
                     file_op["lines_removed"], file_op["content_size"], timestamp)
                )
            except sqlite3.IntegrityError:
                pass

    def _process_tool_call(self, tool_call: dict, message_uuid: str,
                           session_id: str, timestamp: str):
        """Process a tool_use block from an assistant message."""
        tc_id = tool_call["id"]
        if not tc_id:
            return

        # Determine file_path from input if applicable
        inp = tool_call.get("input", {}) or {}
        file_path = inp.get("file_path") or inp.get("path")

        # Determine operation type
        op_type = None
        name = tool_call["name"]
        if name in ("Write",):
            op_type = "create"
        elif name in ("Edit",):
            op_type = "edit"
        elif name in ("Read",):
            op_type = "read"

        try:
            self.conn.execute(
                "INSERT OR IGNORE INTO tool_calls "
                "(tool_call_id, message_uuid, session_id, tool_name, input_json, "
                "file_path, operation_type, requested_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (tc_id, message_uuid, session_id, name,
                 json.dumps(inp), file_path, op_type, timestamp)
            )
        except sqlite3.IntegrityError:
            pass  # FK constraint — session or message missing

        # Track for matching with results
        self._pending_tool_calls[tc_id] = {
            "message_uuid": message_uuid,
            "session_id": session_id,
        }

    def _process_tool_result(self, tool_result: dict, result_uuid: str,
                             session_id: str, timestamp: str):
        """Process a tool_result block from a user message."""
        tc_id = tool_result["tool_use_id"]
        if not tc_id:
            return

        self.conn.execute(
            "UPDATE tool_calls SET result_text = ?, is_error = ?, "
            "result_uuid = ?, completed_at = ? WHERE tool_call_id = ?",
            (tool_result["content"][:10000],  # Truncate large results
             tool_result["is_error"], result_uuid, timestamp, tc_id)
        )

    @staticmethod
    def _is_uuid(s: str) -> bool:
        """Check if string looks like a UUID."""
        return bool(re.match(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', s))


# ── Bulk Ingestion ──────────────────────────────────────────────

def discover_jsonl_files(base_dir: Path = PROJECTS_DIR) -> list[Path]:
    """Find all JSONL files under projects directory.

    Main session files are returned before subagent files so that
    session rows exist before subagent records reference them.
    """
    main_files = []
    subagent_files = []
    if base_dir.exists():
        for f in base_dir.rglob("*.jsonl"):
            if "subagents" in f.parts:
                subagent_files.append(f)
            else:
                main_files.append(f)
    return sorted(main_files) + sorted(subagent_files)


def run_bulk_ingest(db_path: Path = DB_PATH, tracking_start: str = TRACKING_START,
                    include_historical: bool = False):
    """Run full bulk ingestion of all JSONL files."""
    conn = init_db(db_path)
    start = "2000-01-01T00:00:00Z" if include_historical else tracking_start
    ingester = Ingester(conn, tracking_start=start)

    files = discover_jsonl_files()
    total_records = 0

    print(f"Discovered {len(files)} JSONL files")
    print(f"Tracking start: {start}")
    print(f"Database: {db_path}")
    print()

    for f in files:
        should, offset = ingester.should_ingest(str(f))
        if not should:
            print(f"  SKIP (unchanged): {f.name}")
            continue

        count = ingester.ingest_file(str(f), start_offset=offset)
        total_records += count
        label = f"  +{count:4d} records" if count else "  SKIP (no matching)"
        # Show relative path for readability
        try:
            rel = f.relative_to(PROJECTS_DIR)
        except ValueError:
            rel = f
        print(f"  {label}: {rel}")

    conn.commit()

    # Print summary
    sessions = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
    messages = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    tools = conn.execute("SELECT COUNT(*) FROM tool_calls").fetchone()[0]
    file_ops = conn.execute("SELECT COUNT(*) FROM file_operations").fetchone()[0]

    print(f"\n{'='*50}")
    print(f"Ingestion complete:")
    print(f"  Records processed: {total_records}")
    print(f"  Sessions:          {sessions}")
    print(f"  Messages:          {messages}")
    print(f"  Tool calls:        {tools}")
    print(f"  File operations:   {file_ops}")

    conn.close()
    return total_records


# ── CLI ─────────────────────────────────────────────────────────

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Ingest Claude Code JSONL logs into SQLite")
    parser.add_argument("--db", type=str, default=str(DB_PATH), help="SQLite database path")
    parser.add_argument("--historical", action="store_true",
                        help="Include all historical data (for testing)")
    parser.add_argument("--start-date", type=str, default=TRACKING_START,
                        help="Tracking start date (ISO 8601)")
    args = parser.parse_args()

    run_bulk_ingest(
        db_path=Path(args.db),
        tracking_start=args.start_date,
        include_historical=args.historical,
    )
