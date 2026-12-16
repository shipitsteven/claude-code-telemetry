#!/usr/bin/env python3
"""
Session tag management for Claude Code telemetry.

Usage:
    python tag.py set <session_id> <tag> [label]              # Set/switch active tag
    python tag.py set --backfill <session_id> <tag> [label]   # Tag from session start
    python tag.py get <session_id>                             # Get current active tag
    python tag.py history <session_id>                         # Show tag history for session
    python tag.py list                                         # List all tags across sessions
    python tag.py suggest                                      # Suggest tags for untagged sessions (dry-run)
    python tag.py auto-tag                                     # Apply suggested tags to untagged sessions

Tags: feature, bug, chore, refactoring, investigation, spec, doc, orchestration, tools, learn, oncall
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
    "oncall",
]


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def jsonl_start(session_id: str) -> str | None:
    """First timestamp in the session transcript, for sessions not ingested yet."""
    for path in (Path.home() / ".claude" / "projects").glob(f"*/{session_id}.jsonl"):
        with open(path, errors="ignore") as f:
            for line in f:
                try:
                    ts = json.loads(line).get("timestamp")
                except ValueError:
                    continue
                if ts:
                    return ts
    return None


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
        stub_start = (jsonl_start(session_id) if backfill else None) or now
        conn.execute(
            "INSERT INTO sessions (session_id, started_at) VALUES (?, ?)",
            (session_id, stub_start)
        )
        tag_start = stub_start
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
        "SELECT st.tag, st.label, st.started_at, "
        "COALESCE(st.ended_at, s.ended_at) as effective_end, "
        "st.ended_at IS NULL as was_auto_closed "
        "FROM session_tags st "
        "JOIN sessions s ON s.session_id = st.session_id "
        "WHERE st.session_id = ? ORDER BY st.started_at ASC",
        (session_id,)
    ).fetchall()
    if not rows:
        print(f"No tags for session {session_id[:8]}...")
        return

    print(f"Tag history for session {session_id[:8]}...:")
    for tag, label, started, ended, auto_closed in rows:
        if ended is None:
            status = "ACTIVE"
        elif auto_closed:
            status = f"-> {ended} (auto)"
        else:
            status = f"-> {ended}"
        display = tag
        if label:
            display += f" ({label})"
        print(f"  {started}  {display:30s}  {status}")


def list_all(conn: sqlite3.Connection):
    """List all tagged sessions, with time allocation summary."""
    rows = conn.execute(
        "SELECT st.session_id, s.slug, st.tag, st.label, st.started_at, "
        "COALESCE(st.ended_at, s.ended_at) as effective_end, "
        "st.ended_at IS NULL AND s.ended_at IS NOT NULL as auto_closed "
        "FROM session_tags st "
        "LEFT JOIN sessions s ON s.session_id = st.session_id "
        "ORDER BY st.started_at DESC"
    ).fetchall()
    if not rows:
        print("No tags recorded.")
        return

    print(f"{'Session':20s} {'Tag':15s} {'Label':25s} {'Started':25s} {'Status':8s}")
    print("-" * 95)
    for session_id, slug, tag, label, started, ended, auto_closed in rows:
        name = slug or session_id[:12] + "..."
        if ended is None:
            status = "ACTIVE"
        elif auto_closed:
            status = "auto"
        else:
            status = "ended"
        print(f"{name:20s} {tag:15s} {(label or ''):25s} {started:25s} {status:8s}")

    # Time allocation summary
    time_rows = conn.execute(
        "SELECT st.tag, COUNT(*) as sessions, "
        "ROUND(SUM("
        "  (julianday(COALESCE(st.ended_at, s.ended_at)) - julianday(st.started_at)) * 24"
        "), 1) as hours "
        "FROM session_tags st "
        "JOIN sessions s ON s.session_id = st.session_id "
        "WHERE st.tag NOT IN ('--backfill', 'tool') "
        "AND COALESCE(st.ended_at, s.ended_at) IS NOT NULL "
        "GROUP BY st.tag ORDER BY hours DESC"
    ).fetchall()

    if time_rows:
        total_hours = sum(r[2] or 0 for r in time_rows)
        print(f"\n{'Time Allocation':40s}")
        print("-" * 40)
        for tag, sessions, hours in time_rows:
            pct = (hours / total_hours * 100) if total_hours > 0 else 0
            print(f"  {tag:15s} {sessions:3d} sessions  {hours:6.1f}h  ({pct:4.0f}%)")
        print(f"  {'TOTAL':15s} {'':>12s} {total_hours:6.1f}h")

    # Untagged sessions
    untagged = conn.execute(
        "SELECT COUNT(*), "
        "ROUND(SUM((julianday(s.ended_at) - julianday(s.started_at)) * 24), 1) "
        "FROM sessions s "
        "WHERE s.session_id NOT IN (SELECT DISTINCT session_id FROM session_tags) "
        "AND s.cwd IS NOT NULL AND s.ended_at IS NOT NULL"
    ).fetchone()
    if untagged and untagged[0] > 0:
        print(f"\n  Untagged:  {untagged[0]} sessions, ~{untagged[1] or 0}h")


# --- Auto-tagging heuristics ---

# Directory patterns -> tag mapping (first match wins)
_DIR_TAG_RULES: list[tuple[str, str]] = [
    (".claude", "tools"),
    ("claude-telemetry", "tools"),
    ("claude-repos/tools", "tools"),
]

# Map message-level task_category distributions to session-level tags
# Returns (tag, confidence, label_hint)
def _infer_tag_from_categories(categories: dict[str, int], cwd: str | None) -> tuple[str, float, str]:
    """Infer a session tag from task_category distribution and working directory.

    Returns (tag, confidence 0-1, label_hint).
    """
    # Rule 1: Directory-based (high confidence)
    if cwd:
        for pattern, tag in _DIR_TAG_RULES:
            if pattern in cwd:
                return tag, 0.9, f"in {pattern}"

    total = sum(categories.values()) if categories else 0
    if total == 0:
        return "chore", 0.1, "no message data"

    # Compute ratios
    ratios = {k: v / total for k, v in categories.items()}
    debugging_ratio = ratios.get("debugging", 0)
    impl_ratio = ratios.get("implementation", 0)
    refactor_ratio = ratios.get("refactoring", 0)
    spec_ratio = ratios.get("spec_generation", 0)

    # Rule 2: Dominant refactoring
    if refactor_ratio >= 0.3:
        return "refactoring", 0.7, "dominant refactoring"

    # Rule 3: Debugging-heavy with low implementation -> bug
    if debugging_ratio >= 0.4 and impl_ratio < 0.2:
        return "bug", 0.6, "debugging-heavy"

    # Rule 4: Implementation-heavy -> feature
    if impl_ratio >= 0.25:
        return "feature", 0.5, "implementation-heavy"

    # Rule 5: Spec-heavy -> spec/investigation
    if spec_ratio >= 0.3:
        return "investigation", 0.5, "spec-heavy"

    # Rule 6: Mixed debugging + implementation -> feature (building with errors)
    if debugging_ratio >= 0.2 and impl_ratio >= 0.15:
        return "feature", 0.4, "impl+debug mix"

    # Fallback: orchestration-heavy sessions are usually chore
    return "chore", 0.3, "orchestration/mixed"


def _get_untagged_sessions(conn: sqlite3.Connection) -> list[dict]:
    """Find untagged sessions with enough data to infer a tag."""
    rows = conn.execute(
        "SELECT s.session_id, s.slug, s.cwd, s.started_at, s.ended_at, "
        "  (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.session_id AND m.type = 'user') as user_msgs "
        "FROM sessions s "
        "WHERE s.session_id NOT IN (SELECT DISTINCT session_id FROM session_tags) "
        "  AND s.cwd IS NOT NULL "
        "  AND s.ended_at IS NOT NULL "
        "ORDER BY s.started_at DESC"
    ).fetchall()

    results = []
    for session_id, slug, cwd, started, ended, user_msgs in rows:
        if user_msgs < 2:
            continue  # Skip trivial sessions

        # Get category distribution
        cat_rows = conn.execute(
            "SELECT task_category, COUNT(*) "
            "FROM prompt_pairs WHERE session_id = ? AND task_category IS NOT NULL "
            "GROUP BY task_category",
            (session_id,)
        ).fetchall()
        categories = {cat: cnt for cat, cnt in cat_rows}

        tag, confidence, hint = _infer_tag_from_categories(categories, cwd)

        results.append({
            "session_id": session_id,
            "slug": slug,
            "cwd": cwd,
            "started_at": started,
            "user_msgs": user_msgs,
            "categories": categories,
            "suggested_tag": tag,
            "confidence": confidence,
            "hint": hint,
        })

    return results


def suggest_tags(conn: sqlite3.Connection):
    """Print suggested tags for untagged sessions (dry-run)."""
    sessions = _get_untagged_sessions(conn)
    if not sessions:
        print("No untagged sessions to suggest tags for.")
        return

    print(f"{'Session':25s} {'Suggested':12s} {'Conf':5s} {'Reason':25s} {'Categories':30s} {'Msgs':>4s}")
    print("-" * 105)
    for s in sessions:
        name = s["slug"] or s["session_id"][:12] + "..."
        cats = ", ".join(f"{k}:{v}" for k, v in sorted(s["categories"].items(), key=lambda x: -x[1]))
        conf_bar = "*" * int(s["confidence"] * 5)
        print(f"{name:25s} {s['suggested_tag']:12s} {conf_bar:5s} {s['hint']:25s} {cats:30s} {s['user_msgs']:>4d}")

    print(f"\n{len(sessions)} untagged sessions. Run 'python tag.py auto-tag' to apply.")
    low_conf = sum(1 for s in sessions if s["confidence"] < 0.5)
    if low_conf:
        print(f"  ({low_conf} with low confidence — review before applying)")


def auto_tag(conn: sqlite3.Connection, min_confidence: float = 0.0):
    """Apply suggested tags to untagged sessions (backfilled to session start)."""
    sessions = _get_untagged_sessions(conn)
    if not sessions:
        print("No untagged sessions to tag.")
        return

    applied = 0
    skipped = 0
    for s in sessions:
        if s["confidence"] < min_confidence:
            skipped += 1
            continue
        label = f"[auto] {s['hint']}"
        set_tag(conn, s["session_id"], s["suggested_tag"], label, backfill=True)
        applied += 1

    print(f"\nApplied {applied} tags, skipped {skipped} (below {min_confidence} confidence).")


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

    elif cmd == "suggest":
        suggest_tags(conn)

    elif cmd == "auto-tag":
        min_conf = 0.0
        if len(sys.argv) > 2:
            try:
                min_conf = float(sys.argv[2])
            except ValueError:
                print(f"Usage: python tag.py auto-tag [min_confidence]")
                print(f"  min_confidence: 0.0-1.0, default 0.0 (apply all)")
                sys.exit(1)
        auto_tag(conn, min_conf)

    else:
        print(f"Unknown command: {cmd}")
        print(__doc__)
        sys.exit(1)

    conn.close()


if __name__ == "__main__":
    main()
