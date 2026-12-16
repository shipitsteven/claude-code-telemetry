# Port plan: tag.py to claude-tag (Rust)

Contract: `tag.py` at baseline commit c87b3e0 (live working-tree version, 436 lines), plus the two modules it imports: `config.py` (`DB_PATH`) and `ingest.py` (`init_db`).

## Argv (hand-parsed `sys.argv`, not argparse: no prefix matching)
| argv | Behavior | Exit |
|---|---|---|
| (none) | print `__doc__` + `\n`. Only the `config.py` import-time read touches the database. | 1 |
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
- `set --backfill` for a session with no `sessions` row reads `$HOME/.claude/projects/*/<sid>.jsonl` (Python 3.12 pathlib glob: scandir order, only the `*` part needs `is_dir()` (follows symlinks), hidden names match `*`, exact case-sensitive name match for the last part, which matches any entry type: a directory or broken symlink with that name makes `open()` raise, exit 1). Per file: text mode UTF-8, `errors="ignore"`, universal newlines (`\r`, `\n`, `\r\n`), `json.loads(line).get("timestamp")`; `ValueError` skips the line; first truthy value wins. Duplicate keys: the last wins. A line that is valid JSON but not an object raises `AttributeError`, and 9998 or more nesting levels raise `RecursionError` (measured on 3.12.13): both end the run, exit 1, rollback.
- This scan runs inside the `set_tag` transaction, after the `UPDATE`, so the write lock is held while transcripts are read.
- Import side effect: `config.py` opens the database (read-write connection, `SELECT` only) at import to read `tracking_start_date` and ignores `OperationalError`. It runs for every argv, the no-argument case too. No net effect on files.
- `schema.sql` is read at run time from the script folder.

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
- stdout layers (measured on 3.12.13 with a closed pipe): TextIOWrapper keeps pending bytes until they reach 8192 (or a newline on a TTY), then hands them to a BufferedWriter of `st_blksize` bytes (16384 for a pipe, 4096 for a file). The first `write(2)` happens when that buffer cannot take the next chunk. A failed write raises `BrokenPipeError` mid-run (the run stops there; `auto-tag` keeps the tags committed so far), and the failed flush at shutdown makes the exit code 120.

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
- One binary `claude-tag` in this repo (`Cargo.toml` at the repo root, `src/main.rs`, `src/pyfmt.rs`, `src/pyjson.rs`, `src/pyout.rs`). rusqlite 0.43 `bundled` (SQLite 3.54.1; Python links 3.53.1). No other crate.
- `schema.sql` embedded with `include_str!` (same file `init_db` reads). `__doc__` text in `src/usage.txt`, extracted byte for byte with `ast`.
- JSON line reader: a small strict parser that accepts what `json.loads` accepts (`NaN`, `Infinity`, `-Infinity`, lone surrogate escapes; integers over 4300 digits rejected as `ValueError`), so `jsonl_start` skips the same lines. Non-object lines, 9998+ levels, a lone-surrogate timestamp (Python fails at the INSERT) and a truthy non-string timestamp end the run with exit 1.
- Values read as `rusqlite::types::Value` where Python would print any type (`started_at`, `ended_at`, the untagged hours).
- Argument decoding: each subcommand decodes only the arguments it reads, at the point where Python first binds or prints them. A non-UTF-8 argument fails there with exit 1, after the same output; an unused one is ignored. A non-UTF-8 `auto-tag` value prints the usage lines, as `float()` raises `ValueError`.
- stdout goes through the same two layers as Python (`src/pyout.rs`); a write error ends the run with exit 120. On every error path the buffered lines are flushed first, and the connection is dropped (not `process::exit`), so SQLite removes `-wal` and `-shm` as Python's close does.

## Intended differences (Python behavior, port behavior)
1. Exception text: Python prints a traceback; the port prints one `claude-tag: <error>` line. Exit 1 in both.
2. `set --backfill` with glob characters or `/` in the session id: Python globs; the port matches the name literally. Session ids are UUIDs.
3. A truthy number or `true` as the top-level `timestamp` in a transcript: Python stores it (as text, by column affinity) and prints it; the port exits 1. A list or dict fails in both. Claude Code writes ISO strings.
4. No arguments: Python opens the database at import (a corrupt file fails the import: exit 1, no output; a lock held in exclusive locking mode delays the usage text by 5 s); the port prints usage at once, exit 1.
5. `auto-tag` with Unicode decimal digits in `min_conf` (for example Arabic-Indic): Python parses them; the port prints usage, exit 1.
6. `set` lowercases the tag with Rust's Unicode tables, which are newer than Python 3.12's Unicode 15.0. 54 code points, all unassigned in Unicode 15.0, get a lowercase mapping in the port and stay unchanged in Python: U+A7CB, U+A7CC, U+A7CE, U+A7D2, U+A7D4, U+A7DA, U+A7DC (Latin Extended-D), U+10D50 to U+10D65 (22 Garay capitals) and U+16EA0 to U+16EB8 (25 capitals). Every other code point lowercases the same (sweep of 1112063 code points, `lower_sweep.txt` in the evidence folder).
7. BLOB values in printed columns: Python `history` prints the bytes repr (`b'...'`); the port exits 1. Nothing writes BLOBs to these tables.
8. `schema.sql` is embedded at build time; a schema edit needs a rebuild. Python reads it per run.
9. Encoding: the port always writes UTF-8 and reads transcripts as UTF-8. Python follows `PYTHONIOENCODING` and the locale (UTF-8 here).
10. The hook no longer needs `python3` 3.10+ on the hook PATH (`/usr/bin/python3` is 3.9.6 and fails on `str | None`) or the `~/.claude/hooks/session-tag-reminder.sh` symlink to locate `tag.py`.

## Cutover (orchestrator-owned, after review)
1. `install -m 755 target/release/claude-tag ~/bin/claude-tag` (no `.prev`: the command is new).
2. `tag.py` becomes a shim: `__main__` execs `~/bin/claude-tag` with the same argv; `list_all(conn)`, `suggest_tags(conn)`, `auto_tag(conn, min_confidence=0.0)` run the binary and exit with its non-zero code. They ignore `conn`, so `telemetry.py --db <other>` reads `~/.claude/telemetry.db` for those 3 subcommands (dormant path; named for Steve).
3. Caller edits (orchestrator commits in `~/.claude`): `/tag` command and the wrap-up skill (both profiles) switch to `claude-tag`; the `commands/tag.md` template switches in this repo.
4. Merge `port/tag-reminder` in harness-hooks, rebuild and install `~/bin/harness-hooks`. The branch starts at `origin/master` (local `master` is 3 commits behind it), so review it with `git diff origin/master...port/tag-reminder`.
5. Not owned here: `~/.claude/skills/mine/scripts/session_mine.py:244` counts `python3 ... tag.py` commands; it stops counting tag commands once callers run `claude-tag`.
