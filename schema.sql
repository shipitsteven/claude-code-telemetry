-- Claude Code Telemetry Schema
-- Tracking starts from a configurable date (default: 2026-04-03)
-- All timestamps stored as ISO 8601 UTC strings

PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

-- ============================================================
-- Core Tables
-- ============================================================

CREATE TABLE IF NOT EXISTS sessions (
    session_id      TEXT PRIMARY KEY,           -- UUID from sessionId field
    project_path    TEXT,                        -- decoded project directory
    project_encoded TEXT,                        -- encoded folder name
    slug            TEXT,                        -- human-readable slug
    entrypoint      TEXT,                        -- cli, claude-vscode, etc.
    cwd             TEXT,                        -- working directory
    permission_mode TEXT,                        -- bypassPermissions, etc.
    version         TEXT,                        -- Claude Code version
    started_at      TEXT,                        -- first record timestamp
    ended_at        TEXT,                        -- last record timestamp
    git_branch      TEXT,                        -- primary branch during session
    total_input_tokens   INTEGER DEFAULT 0,
    total_output_tokens  INTEGER DEFAULT 0,
    total_cache_read     INTEGER DEFAULT 0,
    total_cache_write    INTEGER DEFAULT 0,
    created_at      TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS messages (
    uuid            TEXT PRIMARY KEY,           -- message UUID
    session_id      TEXT NOT NULL REFERENCES sessions(session_id),
    parent_uuid     TEXT,                        -- parent message UUID (tree structure)
    type            TEXT NOT NULL,               -- user, assistant, system
    subtype         TEXT,                        -- local_command, etc. (for system type)
    timestamp       TEXT NOT NULL,               -- ISO 8601
    is_sidechain    INTEGER DEFAULT 0,           -- 1 if subagent context
    model           TEXT,                        -- claude-opus-4-6, claude-haiku-4-5, etc.
    stop_reason     TEXT,                        -- end_turn, tool_use, null
    content_text    TEXT,                        -- concatenated text blocks
    content_raw     TEXT,                        -- full JSON content array
    -- Token usage (assistant messages only)
    input_tokens    INTEGER,
    output_tokens   INTEGER,
    cache_read_tokens    INTEGER,
    cache_create_tokens  INTEGER,
    -- Categorization
    task_category   TEXT,                        -- spec_generation, implementation, debugging, refactoring, orchestration
    -- Source file tracking
    source_file     TEXT,                        -- which JSONL file this came from
    source_line     INTEGER,                     -- line number in source file
    created_at      TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS tool_calls (
    tool_call_id    TEXT PRIMARY KEY,           -- tool_use id (toolu_bdrk_...)
    message_uuid    TEXT NOT NULL REFERENCES messages(uuid),
    session_id      TEXT NOT NULL REFERENCES sessions(session_id),
    tool_name       TEXT NOT NULL,               -- Read, Write, Edit, Bash, Glob, Grep, etc.
    input_json      TEXT,                        -- tool input parameters as JSON
    -- Result tracking (filled when tool_result arrives)
    result_text     TEXT,                        -- tool result content
    is_error        INTEGER DEFAULT 0,           -- 1 if tool returned error
    result_uuid     TEXT,                        -- UUID of the tool_result message
    -- File operation details (for Write/Edit/Create)
    file_path       TEXT,                        -- target file if file operation
    operation_type  TEXT,                        -- create, edit, delete
    -- Timing
    requested_at    TEXT,                        -- when tool_use was in assistant message
    completed_at    TEXT,                        -- when tool_result arrived
    created_at      TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS file_operations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    tool_call_id    TEXT REFERENCES tool_calls(tool_call_id),
    session_id      TEXT NOT NULL REFERENCES sessions(session_id),
    file_path       TEXT NOT NULL,
    operation       TEXT NOT NULL,               -- read, write, edit, create, delete
    lines_added     INTEGER DEFAULT 0,
    lines_removed   INTEGER DEFAULT 0,
    content_size    INTEGER DEFAULT 0,           -- bytes of content
    timestamp       TEXT NOT NULL,
    created_at      TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS git_commits (
    commit_hash     TEXT PRIMARY KEY,
    session_id      TEXT REFERENCES sessions(session_id),  -- correlated session
    project_path    TEXT,
    branch          TEXT,
    author          TEXT,
    commit_time     TEXT,                        -- git commit timestamp
    message         TEXT,
    files_changed   INTEGER,
    insertions      INTEGER,
    deletions       INTEGER,
    created_at      TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

-- ============================================================
-- Derived / Computed Tables
-- ============================================================

CREATE TABLE IF NOT EXISTS prompt_pairs (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id          TEXT NOT NULL REFERENCES sessions(session_id),
    user_message_uuid   TEXT NOT NULL REFERENCES messages(uuid),
    assistant_message_uuid TEXT REFERENCES messages(uuid),
    -- Time metrics (seconds)
    prompt_formulation_time REAL,               -- time user spent before this prompt
    agent_execution_time    REAL,               -- time AI spent responding
    -- Classification
    task_category       TEXT,                    -- inherited or computed
    is_error_loop       INTEGER DEFAULT 0,       -- 1 if this is part of error loop
    error_loop_id       INTEGER,                 -- groups consecutive error exchanges
    -- Context
    tool_calls_count    INTEGER DEFAULT 0,
    files_read          INTEGER DEFAULT 0,
    files_written       INTEGER DEFAULT 0,
    created_at          TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS error_loops (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id      TEXT NOT NULL REFERENCES sessions(session_id),
    started_at      TEXT NOT NULL,
    ended_at        TEXT,
    duration_seconds REAL,
    exchange_count  INTEGER DEFAULT 0,           -- number of back-and-forth in loop
    error_pattern   TEXT,                        -- common error string
    resolved        INTEGER DEFAULT 0            -- 1 if loop ended with success
);

CREATE TABLE IF NOT EXISTS session_metrics (
    session_id              TEXT PRIMARY KEY REFERENCES sessions(session_id),
    total_duration_seconds  REAL,
    total_human_time        REAL,               -- sum of prompt formulation times
    total_ai_time           REAL,               -- sum of agent execution times
    total_error_loop_time   REAL,
    total_prompts           INTEGER DEFAULT 0,
    total_tool_calls        INTEGER DEFAULT 0,
    total_files_read        INTEGER DEFAULT 0,
    total_files_written     INTEGER DEFAULT 0,
    total_lines_added       INTEGER DEFAULT 0,
    total_lines_removed     INTEGER DEFAULT 0,
    code_churn_ratio        REAL,               -- files_written / files_read
    dominant_category       TEXT,                -- most frequent task_category
    error_loop_count        INTEGER DEFAULT 0,
    created_at              TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS feature_cycles (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    branch          TEXT NOT NULL,
    tag             TEXT,                        -- session tag (e.g. "feature")
    label           TEXT,                        -- tag label (e.g. "auth rewrite")
    first_session_at TEXT,                       -- earliest session working on this branch
    last_commit_at  TEXT,                        -- latest commit on this branch
    cycle_hours     REAL,                        -- elapsed time from first session to last commit
    session_count   INTEGER DEFAULT 0,
    commit_count    INTEGER DEFAULT 0,
    prompt_count    INTEGER DEFAULT 0,
    total_insertions INTEGER DEFAULT 0,
    total_deletions  INTEGER DEFAULT 0,
    created_at      TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_feature_cycles_branch ON feature_cycles(branch);

-- ============================================================
-- Session Tagging (user-applied work context)
-- ============================================================

CREATE TABLE IF NOT EXISTS session_tags (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id      TEXT NOT NULL REFERENCES sessions(session_id),
    tag             TEXT NOT NULL,               -- e.g. feature, bug, chore, investigation
    label           TEXT,                        -- free-text description, e.g. "auth rewrite"
    started_at      TEXT NOT NULL,               -- when this tag became active
    ended_at        TEXT,                        -- NULL = currently active
    created_at      TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_session_tags_session ON session_tags(session_id);
CREATE INDEX IF NOT EXISTS idx_session_tags_active ON session_tags(session_id, ended_at);

-- ============================================================
-- Ingestion Tracking (for idempotency)
-- ============================================================

CREATE TABLE IF NOT EXISTS ingestion_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    file_path       TEXT NOT NULL,
    file_size       INTEGER NOT NULL,            -- bytes at time of ingestion
    file_mtime      TEXT NOT NULL,               -- file modification time
    lines_processed INTEGER NOT NULL,
    last_offset     INTEGER NOT NULL DEFAULT 0,  -- last line processed (for incremental)
    ingested_at     TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE(file_path, file_size, file_mtime)
);

CREATE TABLE IF NOT EXISTS config (
    key             TEXT PRIMARY KEY,
    value           TEXT NOT NULL
);

-- Default config: tracking starts from the day the DB is first created
INSERT OR IGNORE INTO config (key, value) VALUES ('tracking_start_date', strftime('%Y-%m-%dT00:00:00Z', 'now'));
INSERT OR IGNORE INTO config (key, value) VALUES ('schema_version', '1');

-- ============================================================
-- Indexes
-- ============================================================

CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id);
CREATE INDEX IF NOT EXISTS idx_messages_timestamp ON messages(timestamp);
CREATE INDEX IF NOT EXISTS idx_messages_type ON messages(type);
CREATE INDEX IF NOT EXISTS idx_messages_category ON messages(task_category);
CREATE INDEX IF NOT EXISTS idx_tool_calls_session ON tool_calls(session_id);
CREATE INDEX IF NOT EXISTS idx_tool_calls_name ON tool_calls(tool_name);
CREATE INDEX IF NOT EXISTS idx_tool_calls_message ON tool_calls(message_uuid);
CREATE INDEX IF NOT EXISTS idx_file_ops_session ON file_operations(session_id);
CREATE INDEX IF NOT EXISTS idx_file_ops_path ON file_operations(file_path);
CREATE INDEX IF NOT EXISTS idx_prompt_pairs_session ON prompt_pairs(session_id);
CREATE INDEX IF NOT EXISTS idx_prompt_pairs_category ON prompt_pairs(task_category);
CREATE INDEX IF NOT EXISTS idx_git_commits_session ON git_commits(session_id);
CREATE INDEX IF NOT EXISTS idx_git_commits_time ON git_commits(commit_time);
