"""
Compute derived metrics from ingested telemetry data.

Run after ingestion to populate prompt_pairs, error_loops, and session_metrics.
"""

import re
import sqlite3
from pathlib import Path

from config import DB_PATH, ERROR_LOOP_GAP_THRESHOLD, ERROR_PATTERNS
from ingest import init_db, ts_to_epoch


def compute_prompt_pairs(conn: sqlite3.Connection):
    """Build prompt_pairs from sequential user/assistant messages per session."""
    conn.execute("DELETE FROM prompt_pairs")  # Recompute from scratch

    sessions = conn.execute("SELECT session_id FROM sessions").fetchall()

    for (session_id,) in sessions:
        # A tool_result is a type='user' message but not a typed prompt. Seeding a
        # pair from it inflated prompt counts ~10x and made timing measure tool-loop
        # latency instead of real turns. Sidechain rows are subagent context.
        messages = conn.execute(
            "SELECT uuid, type, timestamp, task_category, content_text "
            "FROM messages WHERE session_id = ? AND type IN ('user', 'assistant') "
            "AND is_sidechain = 0 "
            "AND NOT (type = 'user' AND content_raw LIKE '%\"type\": \"tool_result\"%') "
            "ORDER BY timestamp ASC",
            (session_id,)
        ).fetchall()

        prev_assistant_end: float = 0.0
        prev_user_uuid = None
        pair_buffer = None  # (user_uuid, user_ts, user_category, user_text)

        for msg in messages:
            uuid, msg_type, ts, category, text = msg
            epoch = ts_to_epoch(ts)

            if msg_type == "user":
                # Calculate prompt formulation time
                formulation_time = None
                if prev_assistant_end > 0:
                    formulation_time = epoch - prev_assistant_end
                    if formulation_time < 0:
                        formulation_time = None

                pair_buffer = {
                    "user_uuid": uuid,
                    "user_ts": epoch,
                    "category": category,
                    "text": text,
                    "formulation_time": formulation_time,
                }

            elif msg_type == "assistant" and pair_buffer:
                execution_time = epoch - pair_buffer["user_ts"]
                if execution_time < 0:
                    execution_time = None

                # Count tool calls for this assistant message
                tc_count = conn.execute(
                    "SELECT COUNT(*) FROM tool_calls WHERE message_uuid = ?",
                    (uuid,)
                ).fetchone()[0]

                # Count file reads/writes
                reads = conn.execute(
                    "SELECT COUNT(*) FROM tool_calls WHERE message_uuid = ? "
                    "AND tool_name IN ('Read', 'Glob', 'Grep')", (uuid,)
                ).fetchone()[0]
                writes = conn.execute(
                    "SELECT COUNT(*) FROM tool_calls WHERE message_uuid = ? "
                    "AND tool_name IN ('Write', 'Edit')", (uuid,)
                ).fetchone()[0]

                # Check if this is part of an error loop
                is_error = _is_error_exchange(pair_buffer["text"], text)

                conn.execute(
                    "INSERT INTO prompt_pairs "
                    "(session_id, user_message_uuid, assistant_message_uuid, "
                    "prompt_formulation_time, agent_execution_time, "
                    "task_category, is_error_loop, tool_calls_count, "
                    "files_read, files_written) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (session_id, pair_buffer["user_uuid"], uuid,
                     pair_buffer["formulation_time"], execution_time,
                     pair_buffer["category"], 1 if is_error else 0,
                     tc_count, reads, writes)
                )

                prev_assistant_end = epoch
                pair_buffer = None

    conn.commit()


def _is_error_exchange(user_text: str, assistant_text: str) -> bool:
    """Check if a prompt pair represents error debugging."""
    combined = (user_text or "") + " " + (assistant_text or "")
    return any(re.search(p, combined) for p in ERROR_PATTERNS)


def compute_error_loops(conn: sqlite3.Connection):
    """Identify consecutive error exchanges and group them into loops."""
    conn.execute("DELETE FROM error_loops")

    sessions = conn.execute("SELECT session_id FROM sessions").fetchall()

    for (session_id,) in sessions:
        pairs = conn.execute(
            "SELECT id, user_message_uuid, is_error_loop, "
            "prompt_formulation_time, agent_execution_time "
            "FROM prompt_pairs WHERE session_id = ? "
            "ORDER BY id ASC",
            (session_id,)
        ).fetchall()

        current_loop = None  # {start_pair_id, pairs: [...], start_ts, end_ts}

        for pair in pairs:
            pair_id, user_uuid, is_error, form_time, exec_time = pair

            # Get timestamps
            ts_row = conn.execute(
                "SELECT timestamp FROM messages WHERE uuid = ?", (user_uuid,)
            ).fetchone()
            if not ts_row:
                continue
            ts_epoch = ts_to_epoch(ts_row[0])

            if is_error:
                if current_loop is None:
                    # Start new loop
                    current_loop = {
                        "start_ts": ts_row[0],
                        "end_ts": ts_row[0],
                        "end_epoch": ts_epoch,
                        "pair_ids": [pair_id],
                    }
                elif (ts_epoch - current_loop["end_epoch"]) <= ERROR_LOOP_GAP_THRESHOLD:
                    # Continue loop
                    current_loop["end_ts"] = ts_row[0]
                    current_loop["end_epoch"] = ts_epoch
                    current_loop["pair_ids"].append(pair_id)
                else:
                    # Gap too large — close current, start new
                    _save_error_loop(conn, session_id, current_loop)
                    current_loop = {
                        "start_ts": ts_row[0],
                        "end_ts": ts_row[0],
                        "end_epoch": ts_epoch,
                        "pair_ids": [pair_id],
                    }
            else:
                if current_loop is not None:
                    # Non-error breaks the loop — mark as resolved
                    _save_error_loop(conn, session_id, current_loop, resolved=True)
                    current_loop = None

        # Close any remaining loop (unresolved)
        if current_loop is not None:
            _save_error_loop(conn, session_id, current_loop, resolved=False)

    conn.commit()


def _save_error_loop(conn: sqlite3.Connection, session_id: str,
                     loop: dict, resolved: bool = False):
    """Save an error loop and tag its prompt pairs."""
    if len(loop["pair_ids"]) < 2:
        return  # Single error exchange isn't a "loop"

    duration = ts_to_epoch(loop["end_ts"]) - ts_to_epoch(loop["start_ts"])

    cursor = conn.execute(
        "INSERT INTO error_loops (session_id, started_at, ended_at, "
        "duration_seconds, exchange_count, resolved) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (session_id, loop["start_ts"], loop["end_ts"],
         duration, len(loop["pair_ids"]), 1 if resolved else 0)
    )
    loop_id = cursor.lastrowid

    # Tag prompt pairs with loop ID
    for pair_id in loop["pair_ids"]:
        conn.execute(
            "UPDATE prompt_pairs SET error_loop_id = ? WHERE id = ?",
            (loop_id, pair_id)
        )


def compute_session_metrics(conn: sqlite3.Connection):
    """Aggregate per-session metrics from prompt_pairs and tool_calls."""
    conn.execute("DELETE FROM session_metrics")

    sessions = conn.execute("SELECT session_id, started_at, ended_at FROM sessions").fetchall()

    for session_id, started_at, ended_at in sessions:
        # Time metrics from prompt pairs
        time_stats = conn.execute(
            "SELECT "
            "  SUM(prompt_formulation_time) as total_human, "
            "  SUM(agent_execution_time) as total_ai, "
            "  COUNT(*) as total_prompts "
            "FROM prompt_pairs WHERE session_id = ?",
            (session_id,)
        ).fetchone()

        # Error loop time
        error_stats = conn.execute(
            "SELECT SUM(duration_seconds), COUNT(*) "
            "FROM error_loops WHERE session_id = ?",
            (session_id,)
        ).fetchone()

        # Tool call counts
        tool_count = conn.execute(
            "SELECT COUNT(*) FROM tool_calls WHERE session_id = ?",
            (session_id,)
        ).fetchone()[0]

        # File operation aggregates
        file_stats = conn.execute(
            "SELECT "
            "  SUM(CASE WHEN operation IN ('read') THEN 1 ELSE 0 END) as reads, "
            "  SUM(CASE WHEN operation IN ('create', 'edit', 'write') THEN 1 ELSE 0 END) as writes, "
            "  SUM(lines_added) as lines_added, "
            "  SUM(lines_removed) as lines_removed "
            "FROM file_operations WHERE session_id = ?",
            (session_id,)
        ).fetchone()

        # Also count tool-level reads (Read, Glob, Grep)
        tool_reads = conn.execute(
            "SELECT COUNT(*) FROM tool_calls WHERE session_id = ? "
            "AND tool_name IN ('Read', 'Glob', 'Grep')",
            (session_id,)
        ).fetchone()[0]
        tool_writes = conn.execute(
            "SELECT COUNT(*) FROM tool_calls WHERE session_id = ? "
            "AND tool_name IN ('Write', 'Edit')",
            (session_id,)
        ).fetchone()[0]

        total_reads = (file_stats[0] or 0) + tool_reads
        total_writes = (file_stats[1] or 0) + tool_writes

        # Dominant category
        dominant = conn.execute(
            "SELECT task_category, COUNT(*) as cnt "
            "FROM prompt_pairs WHERE session_id = ? AND task_category IS NOT NULL "
            "GROUP BY task_category ORDER BY cnt DESC LIMIT 1",
            (session_id,)
        ).fetchone()

        total_duration = None
        if started_at and ended_at:
            total_duration = ts_to_epoch(ended_at) - ts_to_epoch(started_at)

        churn_ratio = None
        if total_reads > 0:
            churn_ratio = total_writes / total_reads

        conn.execute(
            "INSERT OR REPLACE INTO session_metrics "
            "(session_id, total_duration_seconds, total_human_time, total_ai_time, "
            "total_error_loop_time, total_prompts, total_tool_calls, "
            "total_files_read, total_files_written, total_lines_added, "
            "total_lines_removed, code_churn_ratio, dominant_category, error_loop_count) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (session_id, total_duration,
             time_stats[0], time_stats[1],
             error_stats[0] or 0, time_stats[2] or 0,
             tool_count, total_reads, total_writes,
             file_stats[2] or 0, file_stats[3] or 0,
             churn_ratio, dominant[0] if dominant else None,
             error_stats[1] or 0)
        )

    conn.commit()


def compute_feature_cycles(conn: sqlite3.Connection):
    """Compute feature cycle time from git commits, sessions, and tags.

    Groups by branch, joining commits to sessions and optionally to session tags.
    Measures elapsed time from first session activity to last commit per branch.
    """
    conn.execute("DELETE FROM feature_cycles")

    # Get all branches with commits
    branches = conn.execute(
        "SELECT DISTINCT branch FROM git_commits WHERE branch IS NOT NULL AND branch != ''"
    ).fetchall()

    for (branch,) in branches:
        # Get commit stats for this branch
        commit_stats = conn.execute(
            "SELECT COUNT(*), MIN(commit_time), MAX(commit_time), "
            "SUM(insertions), SUM(deletions) "
            "FROM git_commits WHERE branch = ?",
            (branch,)
        ).fetchone()
        commit_count, first_commit, last_commit, insertions, deletions = commit_stats

        # Find sessions that produced commits on this branch
        session_ids = conn.execute(
            "SELECT DISTINCT session_id FROM git_commits "
            "WHERE branch = ? AND session_id IS NOT NULL",
            (branch,)
        ).fetchall()
        session_count = len(session_ids)

        # Get earliest session start and prompt count across those sessions
        first_session_at = None
        prompt_count = 0
        if session_ids:
            ids = [s[0] for s in session_ids]
            placeholders = ",".join("?" * len(ids))
            row = conn.execute(
                f"SELECT MIN(started_at) FROM sessions WHERE session_id IN ({placeholders})",
                ids
            ).fetchone()
            first_session_at = row[0] if row else None

            row = conn.execute(
                f"SELECT COUNT(*) FROM prompt_pairs WHERE session_id IN ({placeholders})",
                ids
            ).fetchone()
            prompt_count = row[0] if row else 0

        # Calculate cycle time
        cycle_hours = None
        start_time = first_session_at or first_commit
        if start_time and last_commit:
            start_epoch = ts_to_epoch(start_time)
            end_epoch = ts_to_epoch(last_commit)
            if start_epoch > 0 and end_epoch > 0:
                cycle_hours = round((end_epoch - start_epoch) / 3600, 1)

        # Try to find a matching session tag (tag label matches branch name)
        tag = None
        tag_label = None
        if session_ids:
            ids = [s[0] for s in session_ids]
            placeholders = ",".join("?" * len(ids))
            tag_row = conn.execute(
                f"SELECT tag, label FROM session_tags "
                f"WHERE session_id IN ({placeholders}) "
                f"ORDER BY started_at DESC LIMIT 1",
                ids
            ).fetchone()
            if tag_row:
                tag, tag_label = tag_row

        conn.execute(
            "INSERT INTO feature_cycles "
            "(branch, tag, label, first_session_at, last_commit_at, "
            "cycle_hours, session_count, commit_count, prompt_count, "
            "total_insertions, total_deletions) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (branch, tag, tag_label, first_session_at, last_commit,
             cycle_hours, session_count, commit_count, prompt_count,
             insertions or 0, deletions or 0)
        )

    conn.commit()


def compute_all(db_path: Path = DB_PATH):
    """Run all metric computations in order."""
    conn = init_db(db_path)
    print("Computing prompt pairs...")
    compute_prompt_pairs(conn)
    pairs = conn.execute("SELECT COUNT(*) FROM prompt_pairs").fetchone()[0]
    print(f"  {pairs} prompt pairs")

    print("Detecting error loops...")
    compute_error_loops(conn)
    loops = conn.execute("SELECT COUNT(*) FROM error_loops").fetchone()[0]
    print(f"  {loops} error loops")

    print("Computing session metrics...")
    compute_session_metrics(conn)
    sessions = conn.execute("SELECT COUNT(*) FROM session_metrics").fetchone()[0]
    print(f"  {sessions} session summaries")

    print("Computing feature cycles...")
    compute_feature_cycles(conn)
    cycles = conn.execute("SELECT COUNT(*) FROM feature_cycles").fetchone()[0]
    print(f"  {cycles} feature cycles")

    conn.close()
    print("Done.")


if __name__ == "__main__":
    compute_all()
