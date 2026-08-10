#!/usr/bin/env python3
"""
Claude Code Telemetry — Main CLI entrypoint.

Usage:
    python telemetry.py init                # First-time setup (creates DB, sets tracking start to today)
    python telemetry.py init --start-date 2026-03-01T00:00:00Z  # Custom start date
    python telemetry.py ingest              # Ingest new records (from tracking start)
    python telemetry.py ingest --historical # Ingest ALL historical records (for testing)
    python telemetry.py metrics             # Compute derived metrics
    python telemetry.py git                 # Correlate git commits to sessions
    python telemetry.py all                 # Run ingest + metrics + git
    python telemetry.py watch               # Start real-time watcher daemon
    python telemetry.py query               # Interactive SQL query mode
    python telemetry.py summary             # Print summary dashboard
"""

import argparse
import sqlite3
import sys
from pathlib import Path

from config import DB_PATH, TRACKING_START
from git_correlator import run_git_correlation
from ingest import init_db, run_bulk_ingest
from metrics import compute_all


def _run_reclassify(db_path):
    """Action-based reclassification + failure-based error loops. Runs after
    compute_all so it overrides the weaker text-only categories and keyword loops."""
    from reclassify import run as reclassify_run
    rc, null = reclassify_run(db_path)
    print(f"Reclassified {rc} prompts ({null} still unclassified)")


def print_summary(db_path: Path = DB_PATH):
    """Print a summary dashboard of telemetry data."""
    conn = init_db(db_path)

    print("=" * 60)
    print("  Claude Code Telemetry Dashboard")
    print("=" * 60)

    # Sessions
    sessions = conn.execute(
        "SELECT COUNT(*), MIN(started_at), MAX(ended_at) FROM sessions"
    ).fetchone()
    print(f"\nSessions: {sessions[0]}")
    if sessions[1]:
        print(f"  Earliest: {sessions[1]}")
        print(f"  Latest:   {sessions[2]}")

    # Messages
    msg_stats = conn.execute(
        "SELECT type, COUNT(*) FROM messages GROUP BY type"
    ).fetchall()
    print(f"\nMessages:")
    for msg_type, count in msg_stats:
        print(f"  {msg_type:12s}: {count:,}")

    # Token usage
    tokens = conn.execute(
        "SELECT SUM(total_input_tokens), SUM(total_output_tokens), "
        "SUM(total_cache_read), SUM(total_cache_write) FROM sessions"
    ).fetchone()
    print(f"\nToken Usage:")
    print(f"  Input:        {tokens[0] or 0:>12,}")
    print(f"  Output:       {tokens[1] or 0:>12,}")
    print(f"  Cache Read:   {tokens[2] or 0:>12,}")
    print(f"  Cache Write:  {tokens[3] or 0:>12,}")

    # Tool calls
    tool_stats = conn.execute(
        "SELECT tool_name, COUNT(*) as cnt FROM tool_calls "
        "GROUP BY tool_name ORDER BY cnt DESC LIMIT 10"
    ).fetchall()
    if tool_stats:
        print(f"\nTop Tool Calls:")
        for name, count in tool_stats:
            print(f"  {name:20s}: {count:,}")

    # Time allocation
    time_stats = conn.execute(
        "SELECT SUM(total_human_time), SUM(total_ai_time), "
        "SUM(total_error_loop_time) FROM session_metrics"
    ).fetchone()
    if time_stats and time_stats[0]:
        human = time_stats[0] or 0
        ai = time_stats[1] or 0
        error = time_stats[2] or 0
        total = human + ai
        print(f"\nTime Allocation:")
        print(f"  Human thinking: {human:>8.0f}s ({human/total*100:.0f}%)" if total > 0 else "")
        print(f"  AI execution:   {ai:>8.0f}s ({ai/total*100:.0f}%)" if total > 0 else "")
        print(f"  Error loops:    {error:>8.0f}s")

    # Task categories
    categories = conn.execute(
        "SELECT task_category, COUNT(*) as cnt FROM prompt_pairs "
        "WHERE task_category IS NOT NULL "
        "GROUP BY task_category ORDER BY cnt DESC"
    ).fetchall()
    if categories:
        print(f"\nTask Categories:")
        for cat, count in categories:
            print(f"  {cat:20s}: {count:,}")

    # File operations
    file_stats = conn.execute(
        "SELECT SUM(lines_added), SUM(lines_removed), COUNT(DISTINCT file_path) "
        "FROM file_operations"
    ).fetchone()
    if file_stats and file_stats[2]:
        print(f"\nFile Operations:")
        print(f"  Unique files:   {file_stats[2]:,}")
        print(f"  Lines added:    {file_stats[0] or 0:,}")
        print(f"  Lines removed:  {file_stats[1] or 0:,}")

    # Git commits
    git_stats = conn.execute(
        "SELECT COUNT(*), SUM(CASE WHEN session_id IS NOT NULL THEN 1 ELSE 0 END), "
        "SUM(insertions), SUM(deletions) FROM git_commits"
    ).fetchone()
    if git_stats and git_stats[0]:
        print(f"\nGit Commits:")
        print(f"  Total:          {git_stats[0]:,}")
        print(f"  AI-correlated:  {git_stats[1]:,}")
        print(f"  Insertions:     {git_stats[2] or 0:,}")
        print(f"  Deletions:      {git_stats[3] or 0:,}")

    # Error loops
    error_loops = conn.execute(
        "SELECT COUNT(*), SUM(duration_seconds), AVG(exchange_count), "
        "SUM(CASE WHEN resolved THEN 1 ELSE 0 END) FROM error_loops"
    ).fetchone()
    if error_loops and error_loops[0]:
        print(f"\nError Loops:")
        print(f"  Count:          {error_loops[0]:,}")
        print(f"  Total time:     {error_loops[1] or 0:.0f}s")
        print(f"  Avg exchanges:  {error_loops[2] or 0:.1f}")
        print(f"  Resolved:       {error_loops[3]:,}/{error_loops[0]:,}")

    # Feature cycles
    cycles = conn.execute(
        "SELECT branch, tag, label, cycle_hours, session_count, "
        "commit_count, prompt_count, total_insertions, total_deletions "
        "FROM feature_cycles ORDER BY last_commit_at DESC"
    ).fetchall()
    if cycles:
        print(f"\nFeature Cycles:")
        for c in cycles:
            branch, tag, label, hours, sessions, commits, prompts, ins, dels = c
            tag_str = f" [{tag}]" if tag else ""
            label_str = f" ({label})" if label else ""
            hours_str = f"{hours:.1f}h" if hours is not None else "?"
            print(f"  {branch}{tag_str}{label_str}")
            print(f"    {hours_str} | {sessions} sessions | {commits} commits | {prompts} prompts | +{ins}/-{dels}")

    print(f"\n{'=' * 60}")
    conn.close()


def run_init(db_path: Path = DB_PATH, start_date: str | None = None):
    """First-time setup: create DB and set tracking start date."""
    from datetime import datetime, timezone
    conn = init_db(db_path)

    if start_date:
        conn.execute(
            "INSERT OR REPLACE INTO config (key, value) VALUES ('tracking_start_date', ?)",
            (start_date,)
        )
    else:
        # Check if already initialized
        row = conn.execute(
            "SELECT value FROM config WHERE key = 'tracking_start_date'"
        ).fetchone()
        if row:
            print(f"Already initialized. Tracking start: {row[0]}")
            print(f"Database: {db_path}")
            print(f"To change, run: python telemetry.py init --start-date <ISO-8601>")
            conn.close()
            return

    # Read back what was set
    row = conn.execute(
        "SELECT value FROM config WHERE key = 'tracking_start_date'"
    ).fetchone()
    conn.commit()
    conn.close()

    print(f"Initialized.")
    print(f"  Database:       {db_path}")
    print(f"  Tracking start: {row[0]}")
    print(f"\nNext: run 'python telemetry.py all' to ingest and compute metrics.")


def interactive_query(db_path: Path = DB_PATH):
    """Interactive SQL query mode."""
    conn = init_db(db_path)
    print("Claude Code Telemetry — Interactive SQL")
    print("Type SQL queries, 'tables' to list tables, or 'quit' to exit.\n")

    while True:
        try:
            query = input("sql> ").strip()
        except (EOFError, KeyboardInterrupt):
            break

        if not query:
            continue
        if query.lower() in ("quit", "exit", "q"):
            break
        if query.lower() == "tables":
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            ).fetchall()
            for (name,) in rows:
                count = conn.execute(f"SELECT COUNT(*) FROM [{name}]").fetchone()[0]
                print(f"  {name:30s} ({count:,} rows)")
            continue

        try:
            cursor = conn.execute(query)
            if cursor.description:
                cols = [d[0] for d in cursor.description]
                rows = cursor.fetchall()
                if rows:
                    # Simple table format
                    widths = [max(len(str(c)), max(len(str(r[i])) for r in rows))
                              for i, c in enumerate(cols)]
                    header = " | ".join(c.ljust(w) for c, w in zip(cols, widths))
                    print(header)
                    print("-" * len(header))
                    for row in rows[:50]:  # Limit output
                        print(" | ".join(str(v).ljust(w) for v, w in zip(row, widths)))
                    if len(rows) > 50:
                        print(f"  ... ({len(rows)} total rows)")
                else:
                    print("(no results)")
            else:
                print(f"OK ({conn.total_changes} changes)")
        except sqlite3.Error as e:
            print(f"Error: {e}")

    conn.close()


def main():
    parser = argparse.ArgumentParser(description="Claude Code Telemetry Pipeline")
    parser.add_argument("command", choices=["init", "ingest", "metrics", "git", "all", "watch", "query", "summary", "tags", "suggest-tags", "auto-tag", "enrich"],
                        help="Command to run")
    parser.add_argument("--db", type=str, default=str(DB_PATH), help="Database path")
    parser.add_argument("--historical", action="store_true", help="Include historical data")
    parser.add_argument("--start-date", type=str, default=TRACKING_START, help="Tracking start (ISO 8601)")
    parser.add_argument("--limit", type=int, default=None, help="enrich: max sessions to process")
    parser.add_argument("--all-sessions", action="store_true", help="enrich: re-run even already-enriched sessions")

    args = parser.parse_args()
    db_path = Path(args.db)

    if args.command == "init":
        run_init(db_path, args.start_date if args.start_date != TRACKING_START else None)

    elif args.command == "ingest":
        run_bulk_ingest(db_path, args.start_date, args.historical)

    elif args.command == "metrics":
        compute_all(db_path)
        _run_reclassify(db_path)

    elif args.command == "git":
        run_git_correlation(db_path)

    elif args.command == "all":
        run_bulk_ingest(db_path, args.start_date, args.historical)
        compute_all(db_path)
        _run_reclassify(db_path)
        run_git_correlation(db_path)

    elif args.command == "enrich":
        from llm_enrich import run as enrich_run
        enrich_run(db_path, limit=args.limit, only_missing=not args.all_sessions)

    elif args.command == "watch":
        from watcher import run_watcher
        run_watcher(db_path)

    elif args.command == "query":
        interactive_query(db_path)

    elif args.command == "summary":
        print_summary(db_path)

    elif args.command == "tags":
        from tag import list_all
        conn = init_db(db_path)
        list_all(conn)
        conn.close()

    elif args.command == "suggest-tags":
        from tag import suggest_tags
        conn = init_db(db_path)
        suggest_tags(conn)
        conn.close()

    elif args.command == "auto-tag":
        from tag import auto_tag
        conn = init_db(db_path)
        auto_tag(conn, min_confidence=0.0)
        conn.close()


if __name__ == "__main__":
    main()
