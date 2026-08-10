"""Optional LLM enrichment layer (opt-in).

The action-based backbone (reclassify.py) is always-on and deterministic, but it
mislabels conversational follow-ups ("Yes", "do B then pause") and skill-load
noise, because it can only see one turn's tools. This layer fixes that: one Haiku
call per session reads the real prompts WITH context and returns a category per
prompt plus a one-line session summary.

Zero new dependencies: shells out to the `claude` CLI in headless print mode.
Runs only when you ask (`telemetry.py enrich`), never inside the default `all`.

Writes:
  - messages.llm_category   (per-prompt, overrides task_category in views if set)
  - session_enrichment      (session_id, summary, dominant_category, model, ran_at)
"""
import json
import re
import sqlite3
import subprocess
from config import DB_PATH, CATEGORY_PRIORITY

MODEL = "claude-haiku-4-5-20251001"
TAXONOMY = CATEGORY_PRIORITY  # reuse the same category names as the backbone

REAL_PROMPT = (
    "type = 'user' AND is_sidechain = 0 "
    "AND NOT (content_raw LIKE '%\"type\": \"tool_result\"%')"
)

PROMPT_TEMPLATE = """You are labeling a Claude Code coding session for telemetry.

Categories (use EXACTLY these names): {cats}

Below are the user's prompts in order, numbered. Some are short follow-ups whose
meaning depends on earlier prompts ("yes", "do that", "continue") — infer their
category from context. Ignore lines that are tool/skill boilerplate.

Return ONLY valid JSON, no prose:
{{"summary": "<=12 word session summary", "labels": {{"0": "category", "1": "category", ...}}}}

Prompts:
{prompts}"""


def _ensure_schema(conn):
    conn.execute("ALTER TABLE messages ADD COLUMN llm_category TEXT") \
        if not _has_col(conn, "messages", "llm_category") else None
    conn.execute("""
        CREATE TABLE IF NOT EXISTS session_enrichment (
            session_id TEXT PRIMARY KEY REFERENCES sessions(session_id),
            summary TEXT,
            dominant_category TEXT,
            model TEXT,
            ran_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        )""")
    conn.commit()


def _has_col(conn, table, col):
    return any(r[1] == col for r in conn.execute(f"PRAGMA table_info({table})"))


def _call_haiku(prompt):
    r = subprocess.run(
        ["claude", "-p", "--model", MODEL],
        input=prompt, capture_output=True, text=True, timeout=180,
    )
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[:200])
    return r.stdout.strip()


def _parse_json(text):
    m = re.search(r"\{.*\}", text, re.DOTALL)
    return json.loads(m.group(0)) if m else None


def _fetch_prompts(conn, sid):
    return conn.execute(
        f"SELECT uuid, content_text FROM messages "
        f"WHERE session_id = ? AND {REAL_PROMPT} "
        f"AND content_text NOT LIKE 'Base directory for this skill:%' "
        f"AND length(content_text) > 2 ORDER BY timestamp ASC",
        (sid,)
    ).fetchall()


def _label_session(sid, rows):
    """Pure Haiku call, no DB. Returns (sid, rows, parsed_data) or raises."""
    numbered = "\n".join(f"{i}. {(t or '')[:200]}" for i, (_, t) in enumerate(rows))
    prompt = PROMPT_TEMPLATE.format(cats=", ".join(TAXONOMY), prompts=numbered)
    return sid, rows, _parse_json(_call_haiku(prompt))


def _write_result(conn, sid, rows, data):
    if not data:
        return 0
    labels = data.get("labels", {})
    applied, cats_seen = 0, {}
    for i, (uuid, _) in enumerate(rows):
        cat = labels.get(str(i))
        if cat in TAXONOMY:
            conn.execute("UPDATE messages SET llm_category = ? WHERE uuid = ?", (cat, uuid))
            cats_seen[cat] = cats_seen.get(cat, 0) + 1
            applied += 1
    dominant = max(cats_seen, key=cats_seen.get) if cats_seen else None
    conn.execute(
        "INSERT OR REPLACE INTO session_enrichment "
        "(session_id, summary, dominant_category, model) VALUES (?, ?, ?, ?)",
        (sid, data.get("summary", "")[:200], dominant, MODEL))
    conn.commit()
    return applied


def run(db_path=DB_PATH, limit=None, only_missing=True, workers=12):
    from concurrent.futures import ThreadPoolExecutor, as_completed

    conn = sqlite3.connect(db_path)
    _ensure_schema(conn)
    q = ("SELECT s.session_id FROM sessions s "
         "LEFT JOIN session_enrichment e ON e.session_id = s.session_id "
         "WHERE 1=1")
    if only_missing:
        q += " AND e.session_id IS NULL"
    if limit:
        q += f" LIMIT {int(limit)}"
    sids = [r[0] for r in conn.execute(q)]

    # Fetch all prompt sets up front (single-threaded reads), skip empty sessions.
    work = [(sid, _fetch_prompts(conn, sid)) for sid in sids]
    work = [(sid, rows) for sid, rows in work if rows]

    total = ok = fail = 0
    done = 0
    # Haiku calls run concurrently; DB writes happen here on the main thread.
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_label_session, sid, rows): sid for sid, rows in work}
        for fut in as_completed(futures):
            done += 1
            try:
                sid, rows, data = fut.result()
                n = _write_result(conn, sid, rows, data)
                total += n
                ok += 1
                print(f"  [{done}/{len(work)}] {sid[:8]} — {n} labeled", flush=True)
            except Exception as ex:
                fail += 1
                print(f"  ! {futures[fut][:8]} failed: {str(ex)[:80]}", flush=True)
    conn.close()
    print(f"Enriched {ok} sessions ({fail} failed), {total} prompts labeled.")
    return ok, fail, total


if __name__ == "__main__":
    import sys
    lim = int(sys.argv[1]) if len(sys.argv) > 1 else None
    run(limit=lim)
