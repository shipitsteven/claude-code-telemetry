"""Action-based reclassification backbone.

Rewrites messages.task_category for real prompts using a three-tier signal,
strongest first:

  1. Tool fingerprint  — what actually ran in the turn (deterministic, reliable)
  2. Text regex        — the existing CATEGORY_PATTERNS on prompt text
  3. Neighbor inherit  — conversational follow-ups ("yes do that") take the
                         category of the previous classified turn in the session

Also recomputes error_loops from real tool failures (tool_calls.is_error) instead
of the word "error" appearing in text. Idempotent: run inside `telemetry.py all`.
"""
import json
import re
import sqlite3
from config import (DB_PATH, CATEGORY_PATTERNS, TOOL_CATEGORY_RULES,
                    CATEGORY_PRIORITY, ERROR_LOOP_GAP_THRESHOLD)

REAL_PROMPT = (
    "type = 'user' AND is_sidechain = 0 "
    "AND NOT (content_raw LIKE '%\"type\": \"tool_result\"%')"
)


def _text_category(text):
    if not text:
        return None
    for category, patterns in CATEGORY_PATTERNS.items():
        for pattern in patterns:
            if re.search(pattern, text):
                return category
    return None


def _tool_category(tool_rows):
    """tool_rows: list of (tool_name, input_json, file_path). Returns category or None."""
    if not tool_rows:
        return None
    names = [t[0] for t in tool_rows]
    bash_cmds = " ".join(
        (json.loads(ij).get("command", "") if ij else "")
        for tn, ij, _ in tool_rows if tn == "Bash"
    )
    files = " ".join(fp for _, _, fp in tool_rows if fp)

    matched = set()
    for cat, rule in TOOL_CATEGORY_RULES.items():
        if rule.get("tools", set()) & set(names):
            matched.add(cat)
        for pat in rule.get("bash", []):
            if bash_cmds and re.search(pat, bash_cmds):
                matched.add(cat)
        for pat in rule.get("file", []):
            if files and re.search(pat, files):
                matched.add(cat)
        if rule.get("read_heavy") and names.count("Read") >= 2 \
                and not ({"Write", "Edit"} & set(names)):
            matched.add(cat)

    for cat in CATEGORY_PRIORITY:
        if cat in matched:
            return cat
    return None


def reclassify_messages(conn):
    """Backbone reclassification. Returns (n_reclassified, n_still_null)."""
    sessions = [r[0] for r in conn.execute("SELECT session_id FROM sessions")]
    reclassified = still_null = 0

    for sid in sessions:
        prompts = conn.execute(
            f"SELECT uuid, timestamp, content_text FROM messages "
            f"WHERE session_id = ? AND {REAL_PROMPT} ORDER BY timestamp ASC",
            (sid,)
        ).fetchall()

        last_cat = None
        for i, (uuid, ts, text) in enumerate(prompts):
            # Tools that ran in this turn = calls between this prompt and the next.
            next_ts = prompts[i + 1][1] if i + 1 < len(prompts) else "9999"
            tool_rows = conn.execute(
                "SELECT tool_name, input_json, file_path FROM tool_calls "
                "WHERE session_id = ? AND requested_at >= ? AND requested_at < ?",
                (sid, ts, next_ts)
            ).fetchall()

            cat = _tool_category(tool_rows) or _text_category(text)
            if cat is None and last_cat is not None:
                cat = last_cat  # conversational follow-up inherits
            if cat is None:
                still_null += 1
            else:
                reclassified += 1
                last_cat = cat
            conn.execute("UPDATE messages SET task_category = ? WHERE uuid = ?", (cat, uuid))

    conn.commit()
    return reclassified, still_null


def recompute_error_loops_from_failures(conn):
    """Group real tool failures (is_error=1) into loops by time proximity.

    Replaces the keyword-based error_loops. A loop = consecutive failures within
    ERROR_LOOP_GAP_THRESHOLD seconds; resolved if a later success closes it.
    """
    conn.execute("DELETE FROM error_loops")
    from metrics import ts_to_epoch, _save_error_loop

    sessions = [r[0] for r in conn.execute("SELECT session_id FROM sessions")]
    for sid in sessions:
        rows = conn.execute(
            "SELECT requested_at, is_error FROM tool_calls "
            "WHERE session_id = ? AND requested_at IS NOT NULL "
            "ORDER BY requested_at ASC",
            (sid,)
        ).fetchall()

        loop = None
        for ts, is_err in rows:
            if not ts:
                continue
            epoch = ts_to_epoch(ts)
            if is_err:
                if loop is None:
                    loop = {"start_ts": ts, "end_ts": ts, "end_epoch": epoch, "pair_ids": [1]}
                elif epoch - loop["end_epoch"] <= ERROR_LOOP_GAP_THRESHOLD:
                    loop["end_ts"] = ts
                    loop["end_epoch"] = epoch
                    loop["pair_ids"].append(1)
                else:
                    _save_error_loop(conn, sid, loop, resolved=True)
                    loop = {"start_ts": ts, "end_ts": ts, "end_epoch": epoch, "pair_ids": [1]}
            elif loop is not None:
                _save_error_loop(conn, sid, loop, resolved=True)
                loop = None
        if loop is not None:
            _save_error_loop(conn, sid, loop, resolved=False)
    conn.commit()


def run(db_path=DB_PATH):
    conn = sqlite3.connect(db_path)
    rc, null = reclassify_messages(conn)
    recompute_error_loops_from_failures(conn)
    conn.close()
    return rc, null


if __name__ == "__main__":
    rc, null = run()
    print(f"Reclassified {rc} prompts; {null} still unclassified.")
