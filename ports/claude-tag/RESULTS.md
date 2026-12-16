# claude-tag parity results

Harness: `parity/harness.py` with `parity/cases.py` (copied from `/tmp/py-to-rust/tag/parity/`). Each case runs tag.py (baseline c87b3e0, python3 3.12.13) and `claude-tag` in separate sandbox HOMEs, each with its own copy of the fixture database. Compared: exit code, stdout bytes, the file list in `.claude`, and every row of `sessions`, `session_tags` and `config` plus the schema object list. Timestamps written during the run are replaced by `<NOW>` before the compare.

Fixtures:
- `live.db`: a backup-API copy of `~/.claude/telemetry.db` (917 sessions, 672 tags) taken 2026-12-15.
- `archive-small.db`: sessions, tags, prompt pairs and message ids/types/timestamps from `~/.claude/telemetry-archive/telemetry-full-2026-10-19.db.zst` (601 sessions, 350 tags, 229097 messages, 6998 prompt pairs).
- `synth.db`, `synth-nullhours.db`, `empty.db`: built by `cases.py` for edge cases (Unicode, escapes, ties, negative durations, NULL hours, orphan tag, every inference rule).
- Transcript fixtures for `set --backfill` (31 files, `PROJECTS` in `cases.py`).

## Totals
Source: `parity/run2.log` (final run on the release build of 5bcbe39; the hook binary is harness-hooks 05456eb).

| Suite | Cases | Identical | Differences |
|---|---|---|---|
| CLI subcommands | 137 | 133 | 4, all intended (below) |
| Hook `session-tag-reminder`, old (3c9d5b5) vs new (05456eb) | 11 | 11 | 0 |
| Real transcripts: `set --backfill <id>` for every id under `~/.claude/projects` (read through a symlink, writes to a sandbox database) | 470 | 470 | 0; final databases identical |

Source for the sweep row: `parity/sweep2.log`.

## Differences (all listed in PLAN.md as intended)
| Case | tag.py | claude-tag | Plan item |
|---|---|---|---|
| no args, corrupt db | exit 1, no stdout (import of config.py fails) | exit 1, usage text | 4 |
| set non-utf8 label | exit 1 after the custom-tag warning lines | exit 1, no stdout | 6 |
| set backfill transcript s10 (`"timestamp": 5`) | exit 0, stores and prints `5` | exit 1 | 3 |
| set backfill glob star (session id `*`) | globs, takes another file's timestamp | literal match, uses now | 2 |

## Behaviors checked (selection)
- Usage errors, unknown command, case-sensitive commands, extra args.
- `get`: labels with quotes, backslash, newline, DEL, emoji (ensure_ascii bytes), `null` label, empty and odd session ids.
- `list` and `suggest` on 5 databases, including the NULL-hours crash after partial output.
- `auto-tag` with 12 min_confidence spellings on 2 databases (underscores, Unicode space, inf, nan, 1e16), bad values, closed stdout.
- `set`: lowercasing (including Unicode), custom-tag warning, empty label, backfill on started/NULL-start sessions, stub sessions.
- Transcript reader: universal newlines, invalid UTF-8, BOM, NaN/Infinity, lone surrogates, escaped keys, duplicate keys, 4301-digit ints, 9997 vs 9998 nesting levels, falsy values, non-object line, directory and broken symlink named `<id>.jsonl`, hidden and symlinked project folders, case-sensitive names.
- Database missing (created), `.claude` missing, database is a directory, corrupt file, write lock held (both wait 5 s, exit 1), closed stdout pipe (both exit 120; `auto-tag` stops at the same print and leaves the same tags committed).
- Hook: tagged, untagged, unknown, empty and missing session id, bad JSON, database missing, tool missing, database locked.

## Timing (from run2.log)
- `get` median: tag.py 65 ms, claude-tag 30 ms (18 non-locked `get` cases, `parity/results.json`).
- Hook, warm median of 7 runs on the live-db copy: old 106 ms, new 96 ms (`hooktime` probe).

## Smoke (live, read-only)
`claude-tag get 11b62ce7-651f-42a5-836c-0966afb6f2db` printed the same JSON as a direct `mode=ro` SQL read of `~/.claude/telemetry.db`; `get 0044dbb4-36fc-471c-a950-b206316b9177` printed `null` in both. A schema check on a copy showed that `init_db` changes nothing on the live database (`total_changes` 0). The `mode=ro` reads left a 0-byte `telemetry.db-wal` and a `telemetry.db-shm`; `claude-tag get` leaves none (sandbox check).

## Shim check
The draft shim (`tag.py.shim`) was run in a sandbox: `telemetry.py tags`, `suggest-tags`, `auto-tag` and `tag.py get`, `history`, `list`, an unknown command gave the same bytes and exit codes as the original pair; the shim also runs under `/usr/bin/python3` 3.9.6.
