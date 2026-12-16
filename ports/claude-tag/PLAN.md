# Port plan: tag.py to claude-tag (Rust)

Contract: `tag.py` at baseline commit c87b3e0 (live working-tree version, 436 lines), plus the two modules it imports: `config.py` (`DB_PATH`) and `ingest.py` (`init_db`).

## Argv (hand-parsed `sys.argv`, not argparse: no prefix matching)
| argv | Behavior | Exit |
|---|---|---|
| (none) | print `__doc__` + `\n`. No database access. | 1 |
| `set [--backfill] <sid> <tag> [label...]` | `--backfill` only when it is argv[2]. Fewer than 2 args after it: 2 usage lines. `tag` is lowercased (`str.lower`). Label = remaining args joined with one space; absent = NULL; `""` stays `""`. A tag outside `VALID_TAGS` prints 2 warning lines and continues. | 0 / 1 |
| `get <sid>` | one JSON line: `{"tag": ..., "label": ..., "started_at": ...}` or `null`. Extra args ignored. | 0 / 1 |
| `history <sid>` | text table, sid cut to 8 code points | 0 / 1 |
| `list` | tag table, time allocation, untagged count | 0 |
| `suggest` | dry-run table of inferred tags | 0 |
| `auto-tag [min_conf]` | `float(argv[2])`; bad value: 2 usage lines. Applies `set --backfill` per session. | 0 / 1 |
| anything else | `Unknown command: <cmd>` + `__doc__` + `\n` | 1 |

Order: with 1 or more args, `init_db` runs BEFORE any argument check, so every subcommand (usage errors and unknown commands too) creates or opens the database and runs `schema.sql`.

## Files
- Reads and writes `$HOME/.claude/telemetry.db` (`Path.home()` reads `$HOME`). No env override, no `--db` flag.
- `init_db`: `sqlite3.connect` (creates the file, mode 0644 minus umask; fails if `~/.claude` is missing), `PRAGMA journal_mode=WAL`, `PRAGMA foreign_keys=ON`, `executescript(schema.sql)`. The script holds `INSERT OR IGNORE INTO config`, so every run takes the write lock briefly, `get` included.
- Busy timeout 5 s (Python default `timeout=5.0`). Locked past 5 s: exception, exit 1.
- `set --backfill` for a session with no `sessions` row reads `$HOME/.claude/projects/*/<sid>.jsonl` (Python 3.12 pathlib glob: scandir order, every entry that `is_dir()` follows symlinks, hidden names match `*`, exact case-sensitive name match). Per file: text mode UTF-8, `errors="ignore"`, universal newlines (`\r`, `\n`, `\r\n`), `json.loads(line).get("timestamp")`; `ValueError` skips the line; first truthy value wins.
- Import side effect: `config.py` opens the database read-only at import to read `tracking_start_date` and ignores `OperationalError`. No net effect on files.

## Transactions (Python sqlite3 legacy mode)
- `set_tag`: implicit `BEGIN` before the `UPDATE`; `UPDATE` (close active tags) -> `SELECT sessions.started_at` -> optional stub `INSERT INTO sessions` -> `INSERT INTO session_tags` -> `COMMIT`. Prints come after the commit. An exception before the commit rolls back.
- `auto-tag`: computes the candidate list once, then one `set_tag` (own commit) per session.
- `foreign_keys=ON` stays: `session_tags.session_id` references `sessions`.

## Timestamps
`now_iso()`: UTC, `%Y-%m-%dT%H:%M:%S.mmmZ`, milliseconds truncated. One value per `set_tag` call, used for `ended_at` and the new `started_at`.

## Output bytes that must match
- `json.dumps` default: `", "` and `": "` separators, `ensure_ascii=True` (`\uXXXX` lowercase hex, surrogate pairs above U+FFFF), floats as `repr`, `None` -> `null`.
- f-string specs: `{x:Ns}` left pad by code points, `{n:3d}` / `{n:>4d}` right pad, `{h:6.1f}`, `{p:4.0f}` (round half to even on the exact binary value), `{float}` = Python `repr` (shortest round trip; fixed for exponent -4..15, else `1e-05` / `1e+16`; `nan`, `inf`).
- `{untagged[1] or 0}`: `0.0` and `None` print `0`.
- `{display:30s}` etc. raise on a non-text value in Python (crash, exit 1); the port exits 1 as well.
- The em dash in the suggest footer and the literal `python tag.py` usage strings stay as they are.

## Exit codes and streams
- Success 0. Usage errors 1. Any exception: traceback on stderr, exit 1.
- stdout is block-buffered when piped; on a closed pipe Python exits 120 (flush fails at shutdown) or 1 (write fails mid-run). Measured in parity, not assumed.

## Subprocesses, network, time zone
None. No network. All timestamps UTC.

## Callers
Shell callers:
- `~/.claude/commands/tag.md:11` (the `/tag` command): `python3 /Users/steeeve/claude-repos/tools/claude-telemetry/tag.py set "${CLAUDE_SESSION_ID}" $ARGUMENTS`.
- `~/.claude/skills/wrap-up/SKILL.md:72-78`: `get`, `set --backfill`, `history`. Mirror: `~/.claude-anthropic/skills/wrap-up/SKILL.md:72-78`.
- `harness-hooks session-tag-reminder` (`src/small_hooks/tag_reminder.rs:73`): `python3 <telemetry_dir>/tag.py get <sid>`, stdin inherited, stderr to null, stdout trailing newlines stripped. Live: `~/.claude/settings.json` SessionStart `startup` runs `/Users/steeeve/bin/harness-hooks session-tag-reminder`.
- `claude-telemetry/hooks/session-tag-reminder.sh:23` (reached through the symlink `~/.claude/hooks/session-tag-reminder.sh`): the old shell hook; no settings entry runs it now. harness-hooks resolves the symlink only to find `tag.py`.
- `claude-telemetry/commands/tag.md:10` (template that `install.sh` copies with `__TELEMETRY_DIR__` replaced).
- Docs only: `claude-telemetry/README.md`, `HANDOFF.md`, `~/claude-repos/knowledge/*.md`, `.bak` skill copies, harness-hooks `ports/` evidence.

Generated files that name the path: none found (no plist, cron line or gate spec; `launchctl list` and `crontab -l` show no telemetry job).

Python importers:
- `claude-telemetry/telemetry.py:297-311` imports `list_all`, `suggest_tags`, `auto_tag` (subcommands `tags`, `suggest-tags`, `auto-tag`). The pipeline is dormant since 2026-10-19 (README), and nothing schedules it. It still needs those 3 names: tag.py stays as an import-safe shim.

Pattern matchers (not callers): `~/.claude/skills/mine/scripts/session_mine.py:244` counts `python3 ... tag.py` commands in session logs.

## Port design
- One binary `claude-tag` in this repo (`Cargo.toml` at the repo root, `src/main.rs`). rusqlite 0.43 `bundled` (SQLite 3.54.1; Python links 3.53.1). No other crate.
- `schema.sql` embedded with `include_str!` (same file `init_db` reads). `__doc__` text in `src/usage.txt`, extracted byte for byte with `ast`.
- JSON line reader: a small strict parser that accepts what `json.loads` accepts (`NaN`, `Infinity`, `-Infinity`, lone surrogate escapes; integers over 4300 digits rejected as `ValueError`), so `jsonl_start` skips the same lines.
- Values read as `rusqlite::types::Value` where Python would print any type (`started_at`, `ended_at`, the untagged hours).

## Intended differences (Python behavior, port behavior)
1. Exception text: Python prints a traceback; the port prints one `claude-tag: <error>` line. Exit 1 in both.
2. `set --backfill` with glob characters or `/` in the session id: Python globs; the port matches the name literally. Session ids are UUIDs.
3. A truthy non-string top-level `timestamp` in a transcript: Python stores that value; the port exits 1. Claude Code writes ISO strings.
4. A corrupt (not a database) `telemetry.db` with no arguments: Python fails at import, exit 1, no output; the port prints usage, exit 1.
5. `auto-tag` with Unicode decimal digits in `min_conf` (for example Arabic-Indic): Python parses them; the port prints usage, exit 1.
6. Non-UTF-8 argv bytes: the port exits 1 after `init_db` with no stdout. Python can print a warning line first, then fails, exit 1.

## Cutover (orchestrator-owned, after review)
1. `install -m 755 target/release/claude-tag ~/bin/claude-tag` (no `.prev`: the command is new).
2. `tag.py` becomes a shim: `__main__` execs `~/bin/claude-tag` with the same argv; `list_all(conn)`, `suggest_tags(conn)`, `auto_tag(conn, min_confidence=0.0)` run the binary. They ignore `conn`, so `telemetry.py --db <other>` reads `~/.claude/telemetry.db` for those 3 subcommands (dormant path; named for Steve).
3. Caller edits (orchestrator commits in `~/.claude`): `/tag` command and the wrap-up skill (both profiles) switch to `claude-tag`; the `commands/tag.md` template switches in this repo.
4. Merge `port/tag-reminder` in harness-hooks, rebuild and install `~/bin/harness-hooks`.
