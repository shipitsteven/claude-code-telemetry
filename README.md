# Claude Code Telemetry

A local telemetry pipeline that parses Claude Code's JSONL conversation logs into a queryable SQLite database. Measures how AI-assisted development impacts your time allocation, iteration speed, and architectural velocity.

**Zero cloud dependencies.** Everything runs locally — Python 3, SQLite, and your existing `~/.claude/` logs.

---

## Quick Start

```bash
# 1. Clone and install dependencies
git clone <repo-url> ~/claude-telemetry
cd ~/claude-telemetry
pip install -r requirements.txt   # just 'watchdog' for the file watcher

# 2. Run the installer (sets up hooks, slash commands, and optional background service)
./install.sh

# 3. Ingest your logs, compute metrics, correlate git commits
python3 telemetry.py all

# 4. See your dashboard
python3 telemetry.py summary
```

The installer handles everything: initializes the database, installs the `/tag` slash command, adds the SessionStart reminder hook, merges the hook into `settings.json`, and optionally sets up a launchd background watcher.

To uninstall cleanly: `./uninstall.sh` (preserves your database).

Your telemetry database is at `~/.claude/telemetry.db`.

---

## What It Measures

### Time Allocation
| Metric | What It Captures |
|--------|-----------------|
| **Prompt Formulation Time** | Delta between AI response end and your next prompt — your thinking/reading/spec-writing time |
| **Agent Execution Time** | Delta between your prompt and AI response — your waiting time |
| **Error Loop Duration** | Time spent in rapid back-and-forth debugging cycles |

### Task Categories (Auto-Classified)
Every user prompt is automatically tagged via regex heuristics:

| Category | Triggers On |
|----------|------------|
| `spec_generation` | "design", "architect", "spec", "protocol", "what should", "propose" |
| `implementation` | "implement", "create", "build", "write" + "function/class/view/test" |
| `debugging` | "fix", "error", "fail", "crash", "bug", "not working" |
| `refactoring` | "refactor", "rename", "extract", "simplify", "clean up" |
| `orchestration` | "run", "bash", "git", "install", "deploy", "commit" |

### Code Metrics
- **Code Churn Rate** — files written vs. read per session
- **Tool Usage Frequency** — which Claude Code tools you use most (Bash, Read, Edit, etc.)
- **AI Code Contribution** — lines added/removed by AI file-writing tools

### Velocity
- **Session-to-Commit Mapping** — correlates Claude Code sessions to git commits by timestamp overlap
- **Feature Cycle Time** — elapsed time from first session activity to final commit on a branch, with session count, prompt count, and code volume

---

## CLI Reference

```
python3 telemetry.py <command> [options]
```

| Command | Description |
|---------|-------------|
| `init` | First-time setup. Creates DB, sets tracking start to today |
| `ingest` | Parse JSONL logs into SQLite (incremental, idempotent) |
| `metrics` | Compute derived metrics (prompt pairs, error loops, session summaries) |
| `git` | Correlate git commits to sessions |
| `all` | Run `ingest` + `metrics` + `git` in sequence |
| `watch` | Start real-time file watcher daemon |
| `query` | Interactive SQL prompt against the database |
| `summary` | Print a dashboard of all metrics |
| `tags` | List all session tags with time allocation summary |
| `suggest-tags` | Preview auto-tag suggestions for untagged sessions (dry-run) |
| `auto-tag` | Apply auto-tag suggestions to untagged sessions |

### Options

| Flag | Description |
|------|-------------|
| `--db <path>` | Custom database path (default: `~/.claude/telemetry.db`) |
| `--historical` | Include all historical data, not just from tracking start |
| `--start-date <ISO-8601>` | Override tracking start date (e.g., `2026-01-01T00:00:00Z`) |

### Examples

```bash
# Ingest everything (including old sessions, for testing)
python3 telemetry.py ingest --historical

# Set a custom tracking start date
python3 telemetry.py init --start-date 2026-03-01T00:00:00Z

# Interactive SQL
python3 telemetry.py query
sql> SELECT slug, total_human_time, total_ai_time FROM session_metrics JOIN sessions USING(session_id);
sql> tables    -- list all tables with row counts
sql> quit

# Run the watcher in the background (or use launchd — see below)
nohup python3 telemetry.py watch > /tmp/telemetry-watcher.log 2>&1 &
```

---

## Session Tagging

Tag your sessions with what you're working on. Tags are tracked with timestamps so you can switch mid-session and see a timeline of your work.

### In Claude Code (Slash Command)

Type as a prompt in any session:

```
/tag feature auth rewrite
/tag bug login crash
/tag investigation performance bottleneck
```

- A **SessionStart hook** prints a visible reminder at the top of every new session if no tag is set
- To switch tags mid-session, just run `/tag` again — it auto-closes the previous tag with a timestamp
- `/tag` with no arguments shows available categories

#### Retroactive Tagging

Forgot to tag at the start? Use `--backfill` to extend the tag back to the beginning of the session:

```
/tag --backfill feature auth rewrite
```

This sets the tag's `started_at` to the session's first message timestamp, so all prior interactions in the session are covered. Safe to use at any point — it won't duplicate or corrupt existing data.

### From the CLI

```bash
# Set a tag
python3 tag.py set <session_id> <tag> [label]

# Set a tag retroactively (covers from session start)
python3 tag.py set --backfill <session_id> <tag> [label]

# Check current tag
python3 tag.py get <session_id>

# View tag timeline for a session
python3 tag.py history <session_id>

# List all tags with time allocation summary
python3 tag.py list

# Preview auto-tag suggestions for untagged sessions
python3 tag.py suggest

# Apply auto-tags (optional min confidence 0.0-1.0)
python3 tag.py auto-tag [min_confidence]
```

### Auto-Tagging

Sessions you forget to tag can be auto-tagged using heuristics:

1. **Directory rules** (high confidence) — sessions in `~/.claude` or `claude-repos/tools` → `tools`
2. **Category distribution** — uses the auto-classified `task_category` ratios from message content:
   - Dominant debugging with low implementation → `bug`
   - Dominant implementation → `feature`
   - Dominant refactoring → `refactoring`
   - Mixed/orchestration fallback → `chore`

Auto-tagged sessions are labeled with `[auto]` prefix and backfilled to session start. Use `suggest` to preview before `auto-tag` to apply.

### Auto-Close

Tags left open (no `/tag end`) are automatically closed at query time using the session's last message timestamp. The `list` and `history` commands show these as `auto` status. No data is mutated — it's purely query-time via `COALESCE(st.ended_at, s.ended_at)`.

### Available Tags

| Tag | Use When |
|-----|----------|
| `feature` | Building new functionality |
| `bug` | Fixing broken behavior |
| `chore` | Maintenance, deps, config |
| `refactoring` | Restructuring without behavior change |
| `investigation` | Exploring, reading code, research |
| `spec` | Writing specifications or contracts |
| `doc` | Documentation |
| `orchestration` | CI/CD, deployments, tooling |
| `tools` | Building internal tools and utilities |
| `learn` | Learning, experimenting, curiosity-driven exploration |

Custom tags are also accepted.

---

## Setup

Two components integrate with Claude Code:
- **`/tag` slash command** — registers as a proper Claude Code skill for tagging sessions
- **`SessionStart` hook** — prints a visible reminder at session start if no tag is set

### Automated Install

```bash
./install.sh
```

The install script:
1. Generates `~/.claude/commands/tag.md` from the template with the correct repo path
2. Symlinks `~/.claude/hooks/session-tag-reminder.sh` to the repo (auto-updates on `git pull`)
3. Merges the SessionStart hook entry into `~/.claude/settings.json` (safe — won't duplicate)
4. Initializes the database with today as the tracking start
5. Optionally installs the launchd background watcher

To uninstall cleanly: `./uninstall.sh`

**Restart Claude Code** after installing for the `/tag` command and hook to take effect.

### What You'll See

On session start (if untagged):
```
--- No work tag set. Type: tag: <category> [description] ---
--- Categories: feature | bug | chore | refactoring | investigation | spec | doc | tools | learn ---
```

Then type `/tag feature auth rewrite` to tag. To switch mid-session, just `/tag` again.

---

## Background Service (launchd)

The watcher can run as a macOS launchd service that auto-starts on login and restarts on crash. This means your telemetry database stays up-to-date without ever running a manual command.

### Install

```bash
# Copy the plist (update paths inside if your clone is elsewhere)
cp com.claude.telemetry-watcher.plist ~/Library/LaunchAgents/

# Create log directory
mkdir -p ~/Library/Logs/claude-telemetry

# Load the service
launchctl load ~/Library/LaunchAgents/com.claude.telemetry-watcher.plist
```

**Important:** The plist contains absolute paths to Python and the telemetry script. Before loading, edit `com.claude.telemetry-watcher.plist` and update:
- The Python path (find yours with `readlink -f $(which python3)`)
- The script path (wherever you cloned this repo)

### Service Management

```bash
# Check if running (PID in first column, 0 = no errors)
launchctl list | grep claude.telemetry

# View live logs
tail -f ~/Library/Logs/claude-telemetry/watcher.log

# Restart
launchctl unload ~/Library/LaunchAgents/com.claude.telemetry-watcher.plist
launchctl load ~/Library/LaunchAgents/com.claude.telemetry-watcher.plist

# Stop permanently
launchctl unload ~/Library/LaunchAgents/com.claude.telemetry-watcher.plist
rm ~/Library/LaunchAgents/com.claude.telemetry-watcher.plist
```

### What It Does

When running, the watcher:
1. Monitors `~/.claude/projects/` for new or modified `.jsonl` files
2. Incrementally ingests new records into `~/.claude/telemetry.db`
3. Debounces rapid writes (2-second window) to avoid thrashing
4. On shutdown (SIGTERM), computes final metrics before exiting

Logs are at:
- `~/Library/Logs/claude-telemetry/watcher.log` — ingestion activity
- `~/Library/Logs/claude-telemetry/watcher.err` — errors

---

## Database Schema

The SQLite database (`~/.claude/telemetry.db`) contains 12 normalized tables:

### Core Tables

| Table | Description | Primary Key |
|-------|-------------|-------------|
| `sessions` | One row per Claude Code conversation | `session_id` (UUID) |
| `messages` | Every user/assistant/system message | `uuid` |
| `tool_calls` | Every tool invocation (Read, Write, Bash, etc.) | `tool_call_id` |
| `file_operations` | File create/edit operations with line counts | auto-increment |
| `git_commits` | Git commits correlated to sessions | `commit_hash` |

### Derived Tables

| Table | Description |
|-------|-------------|
| `prompt_pairs` | Paired user/assistant exchanges with timing metrics |
| `error_loops` | Groups of consecutive error-debugging exchanges |
| `session_metrics` | Aggregated per-session summaries |
| `feature_cycles` | Per-branch cycle time from first session to last commit |
| `session_tags` | User-applied work tags with start/end times |

### System Tables

| Table | Description |
|-------|-------------|
| `ingestion_log` | Tracks which files have been ingested (for idempotency) |
| `config` | Key-value config (tracking_start_date, schema_version) |

### Entity Relationship

```
sessions ─────┬──── messages ──── tool_calls
              │
              ├──── file_operations
              │
              ├──── git_commits ──── feature_cycles (by branch)
              │
              ├──── prompt_pairs ──── error_loops
              │
              ├──── session_metrics
              │
              └──── session_tags
```

---

## Sample Queries

Pre-built queries are in `queries.sql`. Here are the highlights:

### Time allocation per session
```sql
SELECT s.slug, 
       sm.total_human_time / 60.0 AS human_min,
       sm.total_ai_time / 60.0 AS ai_min,
       ROUND(sm.total_human_time * 100.0 / NULLIF(sm.total_human_time + sm.total_ai_time, 0), 1) AS human_pct
FROM session_metrics sm
JOIN sessions s USING(session_id)
ORDER BY s.started_at DESC;
```

### Task category breakdown
```sql
SELECT task_category, COUNT(*) AS exchanges,
       ROUND(AVG(prompt_formulation_time), 1) AS avg_think_sec,
       ROUND(AVG(agent_execution_time), 1) AS avg_ai_sec
FROM prompt_pairs
WHERE task_category IS NOT NULL
GROUP BY task_category ORDER BY exchanges DESC;
```

### Tool usage frequency
```sql
SELECT tool_name, COUNT(*) AS invocations,
       SUM(is_error) AS errors,
       ROUND(SUM(is_error) * 100.0 / COUNT(*), 1) AS error_pct
FROM tool_calls GROUP BY tool_name ORDER BY invocations DESC;
```

### Error loops
```sql
SELECT s.slug, el.duration_seconds, el.exchange_count,
       CASE WHEN el.resolved THEN 'YES' ELSE 'NO' END AS resolved
FROM error_loops el
JOIN sessions s USING(session_id)
ORDER BY el.duration_seconds DESC;
```

### Daily activity
```sql
SELECT DATE(m.timestamp) AS day,
       COUNT(DISTINCT m.session_id) AS sessions,
       COUNT(CASE WHEN m.type = 'user' THEN 1 END) AS prompts
FROM messages m GROUP BY day ORDER BY day DESC;
```

### Feature cycle time per branch
```sql
SELECT branch, tag, label, cycle_hours,
       session_count, commit_count, prompt_count,
       total_insertions, total_deletions
FROM feature_cycles ORDER BY last_commit_at DESC;
```

### Session-to-commit mapping
```sql
SELECT s.slug, gc.branch, gc.message, gc.insertions, gc.deletions
FROM git_commits gc
JOIN sessions s USING(session_id)
ORDER BY gc.commit_time DESC;
```

See `queries.sql` for more including model usage and code churn.

---

## Architecture

```
~/.claude/projects/**/*.jsonl     (Claude Code writes these)
            │
            ▼
     ┌─────────────┐
     │  ingest.py   │  Parse JSONL → SQLite (idempotent, incremental)
     └──────┬──────┘
            │
            ▼
     ┌─────────────┐
     │  metrics.py  │  Compute prompt pairs, error loops, session metrics, feature cycles
     └──────┬──────┘
            │
            ▼
     ┌──────────────────┐
     │ git_correlator.py │  Match git commits to sessions by timestamp
     └──────┬───────────┘
            │
            ▼
    ~/.claude/telemetry.db        (SQLite — your queryable metrics)
            │
            ├── telemetry.py summary    (dashboard)
            ├── telemetry.py query      (interactive SQL)
            └── telemetry.py tags       (session tags)

Real-time (runs as launchd service):
    watcher.py (watchdog) ──▶ tails JSONL files ──▶ incremental ingest

Session tagging:
    /tag command (commands/tag.md) ──▶ Claude runs tag.py ──▶ session_tags table
    hooks/session-tag-reminder.sh  ──▶ SessionStart banner if untagged

Install:
    install.sh   ──▶ generates commands/hooks/plist from templates
    uninstall.sh ──▶ clean removal (preserves database)
```

---

## File Overview

| File | Purpose |
|------|---------|
| `telemetry.py` | Main CLI entrypoint — all commands |
| `ingest.py` | JSONL parser and SQLite ingestion engine |
| `metrics.py` | Derived metric computation (prompt pairs, error loops, summaries, feature cycles) |
| `git_correlator.py` | Maps git commits to Claude Code sessions |
| `watcher.py` | Watchdog-based daemon for real-time ingestion |
| `tag.py` | Session tag management CLI (`--backfill`, `suggest`, `auto-tag`, auto-close) |
| `config.py` | All configuration: paths, regex patterns, thresholds |
| `schema.sql` | Full SQLite schema (12 tables + indexes) |
| `queries.sql` | 10 pre-built analytical queries |
| `install.sh` | Automated installer — hooks, commands, settings, optional watcher |
| `uninstall.sh` | Clean removal of all installed components |
| `commands/tag.md` | Claude Code `/tag` slash command (template — `__TELEMETRY_DIR__` replaced on install) |
| `hooks/session-tag-reminder.sh` | SessionStart hook — auto-detects repo path via symlink |
| `com.claude.telemetry-watcher.plist.template` | macOS launchd plist template (paths filled on install) |
| `requirements.txt` | Python dependencies (`watchdog`) |
| `TODO.md` | Roadmap for future enhancements |

---

## Requirements

- **Python 3.10+** (uses `match` statement-free code, `str | None` type hints)
- **SQLite** (bundled with Python)
- **watchdog** (pip, only needed for `watch` command)
- **Claude Code** (the logs in `~/.claude/` are the data source)

No cloud services, no external APIs, no LLMs required. The auto-categorization is pure regex.

---

## How Claude Code Logs Work

Claude Code writes one JSONL file per session under `~/.claude/projects/<encoded-project-path>/<session-uuid>.jsonl`. Each line is a JSON record of type:

- **`user`** — your prompts (with optional `tool_result` content)
- **`assistant`** — Claude's responses (with `tool_use` blocks, token usage, model info)
- **`system`** — internal events (commands, compaction, etc.)

Subagent conversations are stored in `<session-uuid>/subagents/agent-<id>.jsonl`.

The ingestion engine handles all record types, deduplicates by UUID, and tracks file offsets for incremental processing.

---

## License

MIT
