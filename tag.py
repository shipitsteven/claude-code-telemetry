#!/usr/bin/env python3
"""
Session tag management for Claude Code telemetry.

Usage:
    python tag.py set <session_id> <tag> [label]              # Set/switch active tag
    python tag.py set --backfill <session_id> <tag> [label]   # Tag from session start
    python tag.py get <session_id>                             # Get current active tag
    python tag.py history <session_id>                         # Show tag history for session
    python tag.py list                                         # List all tags across sessions

Tags: feature, bug, chore, refactoring, investigation, spec, doc, orchestration
Labels: free-text, e.g. "auth rewrite", "JIRA-1234", "onboarding flow"

The --backfill flag sets the tag's start time to the session's start time,
so the tag retroactively covers all interactions from the beginning of the session.
"""

import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from config import DB_PATH
from ingest import init_db

VALID_TAGS = [
    "feature",
    "bug",
    "chore",
    "refactoring",
    "investigation",
    "spec",
    "doc",
    "orchestration",
    "tools",
    "learn",
]


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def set_tag(conn: sqlite3.Connection, session_id: str, tag: str, label: str | None = None, backfill: bool = False):
    """Set or switch the active tag for a session.

    If backfill=True, the tag's started_at is set to the session's started_at,
    so the tag covers all interactions from the beginning of the session.
    """
    now = now_iso()

    # Close any currently active tag
    conn.execute(
        "UPDATE session_tags SET ended_at = ? "
        "WHERE session_id = ? AND ended_at IS NULL",
        (now, session_id)
    )

    # Ensure session exists (create stub if needed for pre-ingestion tagging)
    existing = conn.execute(
        "SELECT started_at FROM sessions WHERE session_id = ?", (session_id,)
    ).fetchone()
    if not existing:
        conn.execute(
            "INSERT INTO sessions (session_id, started_at) VALUES (?, ?)",
            (session_id, now)
        )
        tag_start = now
    elif backfill:
        # Use session start time, or earliest message if session not fully ingested yet
        session_start = existing[0]
        if not session_start:
            row = conn.execute(
                "SELECT MIN(timestamp) FROM messages WHERE session_id = ?",
                (session_id,)
            ).fetchone()
            session_start = row[0] if row and row[0] else None
        tag_start = session_start or now
    else:
        tag_start = now

    # Insert new active tag
    conn.execute(
        "INSERT INTO session_tags (session_id, tag, label, started_at) "
        "VALUES (?, ?, ?, ?)",
        (session_id, tag, label, tag_start)
    )
    conn.commit()

    display = f"{tag}"
    if label:
        display += f" ({label})"
    print(f"Tagged: {display}")
    if backfill:
        print(f"  started_at backfilled to: {tag_start}")


def get_tag(conn: sqlite3.Connection, session_id: str) -> dict | None:
    """Get the current active tag for a session."""
    row = conn.execute(
        "SELECT tag, label, started_at FROM session_tags "
        "WHERE session_id = ? AND ended_at IS NULL "
        "ORDER BY started_at DESC LIMIT 1",
        (session_id,)
    ).fetchone()
    if row:
        return {"tag": row[0], "label": row[1], "started_at": row[2]}
    return None


def get_tag_json(conn: sqlite3.Connection, session_id: str):
    """Print current tag as JSON (used by hooks)."""
    tag = get_tag(conn, session_id)
    if tag:
        print(json.dumps(tag))
    else:
        print(json.dumps(None))


def show_history(conn: sqlite3.Connection, session_id: str):
    """Show tag history for a session."""
    rows = conn.execute(
        "SELECT tag, label, started_at, ended_at FROM session_tags "
        "WHERE session_id = ? ORDER BY started_at ASC",
        (session_id,)
    ).fetchall()
    if not rows:
        print(f"No tags for session {session_id[:8]}...")
        return

    print(f"Tag history for session {session_id[:8]}...:")
    for tag, label, started, ended in rows:
        status = "ACTIVE" if ended is None else f"-> {ended}"
        display = tag
        if label:
            display += f" ({label})"
        print(f"  {started}  {display:30s}  {status}")


def list_all(conn: sqlite3.Connection):
    """List all tagged sessions."""
    rows = conn.execute(
        "SELECT st.session_id, s.slug, st.tag, st.label, st.started_at, st.ended_at "
        "FROM session_tags st "
        "LEFT JOIN sessions s ON s.session_id = st.session_id "
        "ORDER BY st.started_at DESC"
    ).fetchall()
    if not rows:
        print("No tags recorded.")
        return

    print(f"{'Session':20s} {'Tag':15s} {'Label':25s} {'Started':25s} {'Status':8s}")
    print("-" * 95)
    for session_id, slug, tag, label, started, ended in rows:
        name = slug or session_id[:12] + "..."
        status = "ACTIVE" if ended is None else "ended"
        print(f"{name:20s} {tag:15s} {(label or ''):25s} {started:25s} {status:8s}")


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    cmd = sys.argv[1]
    conn = init_db(DB_PATH)

    if cmd == "set":
        args = sys.argv[2:]
        backfill = False
        if args and args[0] == "--backfill":
            backfill = True
            args = args[1:]
        if len(args) < 2:
            print("Usage: python tag.py set [--backfill] <session_id> <tag> [label]")
            print(f"Valid tags: {', '.join(VALID_TAGS)}")
            sys.exit(1)
        session_id = args[0]
        tag = args[1].lower()
        label = " ".join(args[2:]) if len(args) > 2 else None
        if tag not in VALID_TAGS:
            print(f"Warning: '{tag}' is not a standard tag. Standard tags: {', '.join(VALID_TAGS)}")
            print("Proceeding anyway (custom tags are allowed).")
        set_tag(conn, session_id, tag, label, backfill=backfill)
        if backfill:
            print("(backfilled to session start)")

    elif cmd == "get":
        if len(sys.argv) < 3:
            print("Usage: python tag.py get <session_id>")
            sys.exit(1)
        get_tag_json(conn, sys.argv[2])

    elif cmd == "history":
        if len(sys.argv) < 3:
            print("Usage: python tag.py history <session_id>")
            sys.exit(1)
        show_history(conn, sys.argv[2])

    elif cmd == "list":
        list_all(conn)

    else:
        print(f"Unknown command: {cmd}")
        print(__doc__)
        sys.exit(1)

    conn.close()


if __name__ == "__main__":
    main()
