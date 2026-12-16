mod pyfmt;
mod pyjson;

use pyfmt::{json_value, py_float, py_repr, py_str, text, truthy};
use rusqlite::types::Value;
use rusqlite::{Connection, OpenFlags, OptionalExtension, params};
use std::ffi::OsString;
use std::fs::File;
use std::io::{self, BufRead, BufReader, BufWriter, Write};
use std::os::unix::ffi::OsStrExt;
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

const USAGE: &str = include_str!("usage.txt");
const SCHEMA: &str = include_str!("../schema.sql");

const VALID_TAGS: [&str; 11] = [
    "feature",
    "bug",
    "chore",
    "refactoring",
    "investigation",
    "spec",
    "doc",
    "orchestration",
    "tools",
    "learn",
    "oncall",
];

const DIR_TAG_RULES: [(&str, &str); 3] = [
    (".claude", "tools"),
    ("claude-telemetry", "tools"),
    ("claude-repos/tools", "tools"),
];

pub enum Fail {
    Exit(u8),
    Stdout,
    Err(String),
}

impl<E: std::fmt::Display> From<E> for Fail {
    fn from(e: E) -> Self {
        Fail::Err(e.to_string())
    }
}

pub type R<T> = Result<T, Fail>;

// Python block-buffers a piped stdout; a failed write there ends in exit 120 at shutdown.
struct Out(BufWriter<io::Stdout>);

impl Out {
    fn line(&mut self, s: &str) -> R<()> {
        self.0
            .write_all(s.as_bytes())
            .and_then(|()| self.0.write_all(b"\n"))
            .map_err(|_| Fail::Stdout)
    }
}

fn home() -> PathBuf {
    match std::env::var_os("HOME") {
        Some(h) => {
            let b = h.as_bytes();
            let end = b.iter().rposition(|&c| c != b'/').map_or(0, |i| i + 1);
            if end == 0 {
                PathBuf::from("/")
            } else {
                PathBuf::from(std::ffi::OsStr::from_bytes(&b[..end]))
            }
        }
        None => std::env::home_dir().unwrap_or_default(),
    }
}

fn init_db() -> rusqlite::Result<Connection> {
    let path = home().join(".claude").join("telemetry.db");
    let flags = OpenFlags::SQLITE_OPEN_READ_WRITE
        | OpenFlags::SQLITE_OPEN_CREATE
        | OpenFlags::SQLITE_OPEN_NO_MUTEX;
    let conn = Connection::open_with_flags(path, flags)?;
    conn.busy_timeout(Duration::from_secs(5))?;
    conn.execute_batch("PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;")?;
    conn.execute_batch(SCHEMA)?;
    Ok(conn)
}

fn now_iso() -> String {
    let d = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default();
    let secs = d.as_secs() as i64;
    let (days, sod) = (secs.div_euclid(86_400), secs.rem_euclid(86_400));
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = doy - (153 * mp + 2) / 5 + 1;
    let month = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = yoe + era * 400 + i64::from(month <= 2);
    format!(
        "{year:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}.{:03}Z",
        sod / 3600,
        sod % 3600 / 60,
        sod % 60,
        d.subsec_millis()
    )
}

fn first_timestamp(path: &Path) -> R<Option<String>> {
    let mut r = BufReader::new(File::open(path)?);
    let mut raw = Vec::new();
    loop {
        raw.clear();
        if r.read_until(b'\n', &mut raw)? == 0 {
            return Ok(None);
        }
        let mut chunk = raw.as_slice();
        if let Some(c) = chunk.strip_suffix(b"\n") {
            chunk = c.strip_suffix(b"\r").unwrap_or(c);
        }
        // Universal newlines: a lone \r also ends a line.
        for piece in chunk.split(|&c| c == b'\r') {
            let line: String = piece.utf8_chunks().map(|c| c.valid()).collect();
            if let Some(ts) = pyjson::top_timestamp(&line)? {
                return Ok(Some(ts));
            }
        }
    }
}

// Python globs `projects/*/<sid>.jsonl`: scandir order, dirs through symlinks, exact name match.
fn jsonl_start(session_id: &str) -> R<Option<String>> {
    let projects = home().join(".claude").join("projects");
    if !projects.is_dir() {
        return Ok(None);
    }
    let Ok(entries) =
        std::fs::read_dir(&projects).and_then(|it| it.collect::<io::Result<Vec<_>>>())
    else {
        return Ok(None);
    };
    let want = format!("{session_id}.jsonl");
    for dir in entries {
        if !std::fs::metadata(dir.path()).is_ok_and(|m| m.is_dir()) {
            continue;
        }
        let Ok(files) =
            std::fs::read_dir(dir.path()).and_then(|it| it.collect::<io::Result<Vec<_>>>())
        else {
            continue;
        };
        for f in files {
            if f.file_name().as_bytes() == want.as_bytes()
                && let Some(ts) = first_timestamp(&f.path())?
            {
                return Ok(Some(ts));
            }
        }
    }
    Ok(None)
}

fn set_tag(
    conn: &Connection,
    out: &mut Out,
    session_id: &str,
    tag: &str,
    label: Option<&str>,
    backfill: bool,
) -> R<()> {
    let now = Value::Text(now_iso());
    let tx = conn.unchecked_transaction()?;
    tx.execute(
        "UPDATE session_tags SET ended_at = ? WHERE session_id = ? AND ended_at IS NULL",
        params![now, session_id],
    )?;
    let existing: Option<Value> = tx
        .query_row(
            "SELECT started_at FROM sessions WHERE session_id = ?",
            [session_id],
            |r| r.get(0),
        )
        .optional()?;
    let tag_start = match existing {
        None => {
            let stub = if backfill {
                jsonl_start(session_id)?.map(Value::Text)
            } else {
                None
            };
            let stub = stub.unwrap_or_else(|| now.clone());
            tx.execute(
                "INSERT INTO sessions (session_id, started_at) VALUES (?, ?)",
                params![session_id, stub],
            )?;
            stub
        }
        Some(start) if backfill => {
            let start = if truthy(&start) {
                start
            } else {
                let first: Value = tx.query_row(
                    "SELECT MIN(timestamp) FROM messages WHERE session_id = ?",
                    [session_id],
                    |r| r.get(0),
                )?;
                first
            };
            if truthy(&start) { start } else { now.clone() }
        }
        Some(_) => now.clone(),
    };
    tx.execute(
        "INSERT INTO session_tags (session_id, tag, label, started_at) VALUES (?, ?, ?, ?)",
        params![session_id, tag, label, tag_start],
    )?;
    tx.commit()?;

    let mut display = tag.to_string();
    if let Some(l) = label.filter(|l| !l.is_empty()) {
        display.push_str(&format!(" ({l})"));
    }
    out.line(&format!("Tagged: {display}"))?;
    if backfill {
        out.line(&format!(
            "  started_at backfilled to: {}",
            py_str(&tag_start)?
        ))?;
    }
    Ok(())
}

fn get_tag_json(conn: &Connection, out: &mut Out, session_id: &str) -> R<()> {
    let row: Option<(Value, Value, Value)> = conn
        .query_row(
            "SELECT tag, label, started_at FROM session_tags \
             WHERE session_id = ? AND ended_at IS NULL \
             ORDER BY started_at DESC LIMIT 1",
            [session_id],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
        )
        .optional()?;
    match row {
        Some((tag, label, started)) => out.line(&format!(
            "{{\"tag\": {}, \"label\": {}, \"started_at\": {}}}",
            json_value(&tag)?,
            json_value(&label)?,
            json_value(&started)?
        )),
        None => out.line("null"),
    }
}

fn prefix(s: &str, n: usize) -> &str {
    s.char_indices().nth(n).map_or(s, |(i, _)| &s[..i])
}

fn show_history(conn: &Connection, out: &mut Out, session_id: &str) -> R<()> {
    let mut stmt = conn.prepare(
        "SELECT st.tag, st.label, st.started_at, \
         COALESCE(st.ended_at, s.ended_at) as effective_end, \
         st.ended_at IS NULL as was_auto_closed \
         FROM session_tags st \
         JOIN sessions s ON s.session_id = st.session_id \
         WHERE st.session_id = ? ORDER BY st.started_at ASC",
    )?;
    let rows: Vec<[Value; 5]> = stmt
        .query_map([session_id], |r| {
            Ok([r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?])
        })?
        .collect::<rusqlite::Result<_>>()?;
    let short = prefix(session_id, 8);
    if rows.is_empty() {
        return out.line(&format!("No tags for session {short}..."));
    }
    out.line(&format!("Tag history for session {short}...:"))?;
    for [tag, label, started, ended, auto_closed] in &rows {
        let status = if *ended == Value::Null {
            "ACTIVE".to_string()
        } else if truthy(auto_closed) {
            format!("-> {} (auto)", py_str(ended)?)
        } else {
            format!("-> {}", py_str(ended)?)
        };
        let mut display = text(tag)?.to_string();
        if truthy(label) {
            display.push_str(&format!(" ({})", py_str(label)?));
        }
        out.line(&format!("  {}  {display:30}  {status}", py_str(started)?))?;
    }
    Ok(())
}

fn real(v: &Value) -> R<f64> {
    match v {
        Value::Real(f) => Ok(*f),
        Value::Integer(i) => Ok(*i as f64),
        _ => Err(Fail::Err(format!(
            "unsupported format string for {}",
            py_str(v)?
        ))),
    }
}

fn list_all(conn: &Connection, out: &mut Out) -> R<()> {
    let mut stmt = conn.prepare(
        "SELECT st.session_id, s.slug, st.tag, st.label, st.started_at, \
         COALESCE(st.ended_at, s.ended_at) as effective_end, \
         st.ended_at IS NULL AND s.ended_at IS NOT NULL as auto_closed \
         FROM session_tags st \
         LEFT JOIN sessions s ON s.session_id = st.session_id \
         ORDER BY st.started_at DESC",
    )?;
    let rows: Vec<[Value; 7]> = stmt
        .query_map([], |r| {
            Ok([
                r.get(0)?,
                r.get(1)?,
                r.get(2)?,
                r.get(3)?,
                r.get(4)?,
                r.get(5)?,
                r.get(6)?,
            ])
        })?
        .collect::<rusqlite::Result<_>>()?;
    if rows.is_empty() {
        return out.line("No tags recorded.");
    }
    out.line(&format!(
        "{:20} {:15} {:25} {:25} {:8}",
        "Session", "Tag", "Label", "Started", "Status"
    ))?;
    out.line(&"-".repeat(95))?;
    for [session_id, slug, tag, label, started, ended, auto_closed] in &rows {
        let name = if truthy(slug) {
            text(slug)?.to_string()
        } else {
            format!("{}...", prefix(text(session_id)?, 12))
        };
        let status = if *ended == Value::Null {
            "ACTIVE"
        } else if truthy(auto_closed) {
            "auto"
        } else {
            "ended"
        };
        let label = if truthy(label) { text(label)? } else { "" };
        out.line(&format!(
            "{name:20} {:15} {label:25} {:25} {status:8}",
            text(tag)?,
            text(started)?
        ))?;
    }

    let mut stmt = conn.prepare(
        "SELECT st.tag, COUNT(*) as sessions, \
         ROUND(SUM(\
           (julianday(COALESCE(st.ended_at, s.ended_at)) - julianday(st.started_at)) * 24\
         ), 1) as hours \
         FROM session_tags st \
         JOIN sessions s ON s.session_id = st.session_id \
         WHERE st.tag NOT IN ('--backfill', 'tool') \
         AND COALESCE(st.ended_at, s.ended_at) IS NOT NULL \
         GROUP BY st.tag ORDER BY hours DESC",
    )?;
    let time_rows: Vec<(Value, i64, Value)> = stmt
        .query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))?
        .collect::<rusqlite::Result<_>>()?;
    if !time_rows.is_empty() {
        let mut total_hours = 0.0_f64;
        for (_, _, h) in &time_rows {
            if truthy(h) {
                total_hours += real(h)?;
            }
        }
        out.line(&format!("\n{:40}", "Time Allocation"))?;
        out.line(&"-".repeat(40))?;
        for (tag, sessions, hours) in &time_rows {
            let hours = real(hours)?;
            let pct = if total_hours > 0.0 {
                hours / total_hours * 100.0
            } else {
                0.0
            };
            out.line(&format!(
                "  {:15} {sessions:3} sessions  {hours:6.1}h  ({pct:4.0}%)",
                text(tag)?
            ))?;
        }
        out.line(&format!("  {:15} {:>12} {total_hours:6.1}h", "TOTAL", ""))?;
    }

    let (count, hours): (i64, Value) = conn.query_row(
        "SELECT COUNT(*), \
         ROUND(SUM((julianday(s.ended_at) - julianday(s.started_at)) * 24), 1) \
         FROM sessions s \
         WHERE s.session_id NOT IN (SELECT DISTINCT session_id FROM session_tags) \
         AND s.cwd IS NOT NULL AND s.ended_at IS NOT NULL",
        [],
        |r| Ok((r.get(0)?, r.get(1)?)),
    )?;
    if count > 0 {
        let h = if truthy(&hours) {
            py_str(&hours)?
        } else {
            "0".to_string()
        };
        out.line(&format!("\n  Untagged:  {count} sessions, ~{h}h"))?;
    }
    Ok(())
}

struct Candidate {
    session_id: String,
    slug: Value,
    user_msgs: i64,
    categories: Vec<(Value, i64)>,
    suggested_tag: &'static str,
    confidence: f64,
    hint: String,
}

fn infer_tag(categories: &[(Value, i64)], cwd: &Value) -> R<(&'static str, f64, String)> {
    if truthy(cwd) {
        let cwd = text(cwd)?;
        for (pattern, tag) in DIR_TAG_RULES {
            if cwd.contains(pattern) {
                return Ok((tag, 0.9, format!("in {pattern}")));
            }
        }
    }
    let total: i64 = categories.iter().map(|(_, n)| n).sum();
    if total == 0 {
        return Ok(("chore", 0.1, "no message data".into()));
    }
    let ratio = |name: &str| {
        let mut r = 0.0;
        for (k, n) in categories {
            if matches!(k, Value::Text(t) if t == name) {
                r = *n as f64 / total as f64;
            }
        }
        r
    };
    let debugging = ratio("debugging");
    let implementation = ratio("implementation");
    let refactoring = ratio("refactoring");
    let spec = ratio("spec_generation");
    Ok(if refactoring >= 0.3 {
        ("refactoring", 0.7, "dominant refactoring".into())
    } else if debugging >= 0.4 && implementation < 0.2 {
        ("bug", 0.6, "debugging-heavy".into())
    } else if implementation >= 0.25 {
        ("feature", 0.5, "implementation-heavy".into())
    } else if spec >= 0.3 {
        ("investigation", 0.5, "spec-heavy".into())
    } else if debugging >= 0.2 && implementation >= 0.15 {
        ("feature", 0.4, "impl+debug mix".into())
    } else {
        ("chore", 0.3, "orchestration/mixed".into())
    })
}

fn untagged_sessions(conn: &Connection) -> R<Vec<Candidate>> {
    let mut stmt = conn.prepare(
        "SELECT s.session_id, s.slug, s.cwd, s.started_at, s.ended_at, \
           (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.session_id AND m.type = 'user') as user_msgs \
         FROM sessions s \
         WHERE s.session_id NOT IN (SELECT DISTINCT session_id FROM session_tags) \
           AND s.cwd IS NOT NULL \
           AND s.ended_at IS NOT NULL \
         ORDER BY s.started_at DESC",
    )?;
    let rows: Vec<(Value, Value, Value, i64)> = stmt
        .query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(5)?)))?
        .collect::<rusqlite::Result<_>>()?;
    let mut cats = conn.prepare(
        "SELECT task_category, COUNT(*) \
         FROM prompt_pairs WHERE session_id = ? AND task_category IS NOT NULL \
         GROUP BY task_category",
    )?;
    let mut results = Vec::new();
    for (session_id, slug, cwd, user_msgs) in rows {
        if user_msgs < 2 {
            continue;
        }
        let categories: Vec<(Value, i64)> = cats
            .query_map([&session_id], |r| Ok((r.get(0)?, r.get(1)?)))?
            .collect::<rusqlite::Result<_>>()?;
        let (suggested_tag, confidence, hint) = infer_tag(&categories, &cwd)?;
        results.push(Candidate {
            session_id: text(&session_id)?.to_string(),
            slug,
            user_msgs,
            categories,
            suggested_tag,
            confidence,
            hint,
        });
    }
    Ok(results)
}

fn display_name(c: &Candidate) -> R<String> {
    Ok(if truthy(&c.slug) {
        text(&c.slug)?.to_string()
    } else {
        format!("{}...", prefix(&c.session_id, 12))
    })
}

fn suggest_tags(conn: &Connection, out: &mut Out) -> R<()> {
    let sessions = untagged_sessions(conn)?;
    if sessions.is_empty() {
        return out.line("No untagged sessions to suggest tags for.");
    }
    out.line(&format!(
        "{:25} {:12} {:5} {:25} {:30} {:>4}",
        "Session", "Suggested", "Conf", "Reason", "Categories", "Msgs"
    ))?;
    out.line(&"-".repeat(105))?;
    for s in &sessions {
        let mut sorted: Vec<&(Value, i64)> = s.categories.iter().collect();
        sorted.sort_by_key(|(_, n)| -n);
        let cats = sorted
            .iter()
            .map(|(k, n)| Ok(format!("{}:{n}", py_str(k)?)))
            .collect::<R<Vec<_>>>()?
            .join(", ");
        let conf_bar = "*".repeat((s.confidence * 5.0) as usize);
        out.line(&format!(
            "{:25} {:12} {conf_bar:5} {:25} {cats:30} {:>4}",
            display_name(s)?,
            s.suggested_tag,
            s.hint,
            s.user_msgs
        ))?;
    }
    out.line(&format!(
        "\n{} untagged sessions. Run 'python tag.py auto-tag' to apply.",
        sessions.len()
    ))?;
    let low_conf = sessions.iter().filter(|s| s.confidence < 0.5).count();
    if low_conf > 0 {
        out.line(&format!(
            "  ({low_conf} with low confidence \u{2014} review before applying)"
        ))?;
    }
    Ok(())
}

fn auto_tag(conn: &Connection, out: &mut Out, min_confidence: f64) -> R<()> {
    let sessions = untagged_sessions(conn)?;
    if sessions.is_empty() {
        return out.line("No untagged sessions to tag.");
    }
    let (mut applied, mut skipped) = (0, 0);
    for s in &sessions {
        if s.confidence < min_confidence {
            skipped += 1;
            continue;
        }
        let label = format!("[auto] {}", s.hint);
        set_tag(
            conn,
            out,
            &s.session_id,
            s.suggested_tag,
            Some(&label),
            true,
        )?;
        applied += 1;
    }
    out.line(&format!(
        "\nApplied {applied} tags, skipped {skipped} (below {} confidence).",
        py_repr(min_confidence)
    ))
}

fn run(argv: &[OsString], out: &mut Out) -> R<()> {
    if argv.len() < 2 {
        out.line(USAGE)?;
        return Err(Fail::Exit(1));
    }
    let conn = init_db()?;
    let argv: Vec<&str> = argv
        .iter()
        .map(|a| {
            a.to_str()
                .ok_or_else(|| Fail::Err("argument is not valid UTF-8".into()))
        })
        .collect::<R<_>>()?;
    match argv[1] {
        "set" => {
            let mut args = &argv[2..];
            let backfill = args.first() == Some(&"--backfill");
            if backfill {
                args = &args[1..];
            }
            if args.len() < 2 {
                out.line("Usage: python tag.py set [--backfill] <session_id> <tag> [label]")?;
                out.line(&format!("Valid tags: {}", VALID_TAGS.join(", ")))?;
                return Err(Fail::Exit(1));
            }
            let tag = args[1].to_lowercase();
            let label = (args.len() > 2).then(|| args[2..].join(" "));
            if !VALID_TAGS.contains(&tag.as_str()) {
                out.line(&format!(
                    "Warning: '{tag}' is not a standard tag. Standard tags: {}",
                    VALID_TAGS.join(", ")
                ))?;
                out.line("Proceeding anyway (custom tags are allowed).")?;
            }
            set_tag(&conn, out, args[0], &tag, label.as_deref(), backfill)?;
            if backfill {
                out.line("(backfilled to session start)")?;
            }
        }
        "get" => {
            if argv.len() < 3 {
                out.line("Usage: python tag.py get <session_id>")?;
                return Err(Fail::Exit(1));
            }
            get_tag_json(&conn, out, argv[2])?;
        }
        "history" => {
            if argv.len() < 3 {
                out.line("Usage: python tag.py history <session_id>")?;
                return Err(Fail::Exit(1));
            }
            show_history(&conn, out, argv[2])?;
        }
        "list" => list_all(&conn, out)?,
        "suggest" => suggest_tags(&conn, out)?,
        "auto-tag" => {
            let mut min_conf = 0.0;
            if argv.len() > 2 {
                let Some(v) = py_float(argv[2]) else {
                    out.line("Usage: python tag.py auto-tag [min_confidence]")?;
                    out.line("  min_confidence: 0.0-1.0, default 0.0 (apply all)")?;
                    return Err(Fail::Exit(1));
                };
                min_conf = v;
            }
            auto_tag(&conn, out, min_conf)?;
        }
        cmd => {
            out.line(&format!("Unknown command: {cmd}"))?;
            out.line(USAGE)?;
            return Err(Fail::Exit(1));
        }
    }
    Ok(())
}

fn main() -> ExitCode {
    let argv: Vec<OsString> = std::env::args_os().collect();
    let mut out = Out(BufWriter::with_capacity(8192, io::stdout()));
    let result = run(&argv, &mut out);
    let flushed = out.0.flush().is_ok();
    let code = match result {
        Ok(()) => 0,
        Err(Fail::Exit(c)) => c,
        Err(Fail::Stdout) => 120,
        Err(Fail::Err(msg)) => {
            let _ = writeln!(io::stderr(), "claude-tag: {msg}");
            1
        }
    };
    ExitCode::from(if flushed { code } else { 120 })
}
