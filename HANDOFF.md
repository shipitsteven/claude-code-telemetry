# Telemetry Handoff — Current State

## Context

A local telemetry pipeline at `~/claude-repos/tools/claude-telemetry/` parses Claude Code's JSONL logs into `~/.claude/telemetry.db`. All core features are working.

## What's Working

- `telemetry.py all` — ingests JSONL → SQLite, computes metrics, correlates git commits, computes feature cycles
- `telemetry.py watch` — runs as launchd service (`com.claude.telemetry-watcher`), auto-ingests in real-time
- `/tag` slash command — tags sessions with work categories, supports `--backfill` for retroactive tagging
- SessionStart hook — reminds you to tag
- 12 normalized tables, prompt pair timing, error loop detection, auto-categorization
- Git correlation — discovers repos from session cwds, matches commits to sessions by timestamp
- Feature cycle time — per-branch elapsed time from first session to last commit

## Completed (2026-04-03)

### Retroactive Tagging (`--backfill`)
- `tag.py set --backfill <session_id> <tag> [label]` sets the tag's `started_at` to the session's start time
- Handles mid-session tagging where `sessions.started_at` is NULL by falling back to earliest message timestamp
- `/tag --backfill <category> [description]` works from Claude Code slash command

### Git Correlation (TODO 2 — done)
- Fixed: ingestion UPDATE path now backfills `cwd`, `entrypoint`, `project_path`, and `started_at` via COALESCE
- Fixed: shortstat parsing skips blank lines between format output and `--shortstat`
- Tested: repos discovered from session cwds, commits fetched and stored with correct stats
- Correlation logic verified: direct session window matching + 5-minute fallback both work

### Feature Cycle Time (TODO 3 — done)
- `compute_feature_cycles()` in `metrics.py` groups by branch, joins commits → sessions → tags
- `feature_cycles` table in `schema.sql` stores branch, tag, label, cycle hours, session/commit/prompt counts, insertions/deletions
- Integrated into `compute_all()` pipeline and `telemetry.py summary` output

## Known Limitations

- **Single repo per session**: only `cwd` is checked for repo discovery. Commits to repos outside the session's working directory won't correlate automatically.
- **Uncorrelated commits**: commits made outside Claude Code sessions get `session_id = NULL` (expected behavior).
- **Tracking window**: only commits since `tracking_start_date` are fetched. Adjust via `telemetry.py init --start-date`.
- **Feature cycles without sessions**: branches with commits but no correlated sessions show 0 sessions/prompts (correct but limited).

## Potential Next Steps

- Multi-repo support per session (track repos from tool_calls file paths, not just cwd)
- Tag-to-branch matching heuristics (e.g., `/tag feature auth-rewrite` → `feature/auth-rewrite`)
- Weekly/monthly summary reports
- Cost estimation from token usage
- Export to CSV/JSON for external dashboards

## Key Files

```
~/claude-repos/tools/claude-telemetry/
├── telemetry.py           ← main CLI entrypoint
├── ingest.py              ← JSONL parser + SQLite ingestion
├── metrics.py             ← prompt pairs, error loops, session metrics, feature cycles
├── git_correlator.py      ← repo discovery + commit-to-session matching
├── watcher.py             ← real-time file watcher daemon
├── tag.py                 ← session tag management (with --backfill)
├── config.py              ← paths, regex patterns, thresholds
├── schema.sql             ← 12 tables + indexes
├── queries.sql            ← pre-built analytical queries
├── commands/tag.md        ← Claude Code /tag slash command
├── hooks/                 ← SessionStart reminder hook
└── README.md              ← full documentation
```

## DB Location

`~/.claude/telemetry.db` — query with `python3 telemetry.py query` or any SQLite client.
