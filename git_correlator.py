"""
Git commit correlator.

Maps git commits to Claude Code sessions by matching commit timestamps
to session time windows.
"""

import re
import sqlite3
import subprocess
from pathlib import Path

from config import DB_PATH, TRACKING_START
from ingest import init_db, ts_to_epoch


def get_git_repos_from_sessions(conn: sqlite3.Connection) -> set[str]:
    """Extract unique project paths that are git repos."""
    rows = conn.execute(
        "SELECT DISTINCT cwd FROM sessions WHERE cwd IS NOT NULL"
    ).fetchall()

    repos = set()
    for (cwd,) in rows:
        path = Path(cwd)
        # Walk up to find .git
        for p in [path] + list(path.parents):
            if (p / ".git").exists():
                repos.add(str(p))
                break
    return repos


def fetch_commits(repo_path: str, since: str = TRACKING_START) -> list[dict]:
    """Fetch git commits from a repo since tracking start."""
    try:
        result = subprocess.run(
            ["git", "-C", repo_path, "log",
             f"--since={since}",
             "--format=%H|%aI|%an|%s",
             "--shortstat"],
            capture_output=True, text=True, timeout=30
        )
        if result.returncode != 0:
            return []
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return []

    commits = []
    lines = result.stdout.strip().split("\n")
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if not line:
            i += 1
            continue

        parts = line.split("|", 3)
        if len(parts) == 4:
            commit = {
                "hash": parts[0],
                "time": parts[1],
                "author": parts[2],
                "message": parts[3],
                "files_changed": 0,
                "insertions": 0,
                "deletions": 0,
            }
            # Look ahead past blank lines for shortstat
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            if j < len(lines):
                stat_line = lines[j].strip()
                if "file" in stat_line or "insertion" in stat_line or "deletion" in stat_line:
                    m = re.search(r"(\d+) file", stat_line)
                    if m:
                        commit["files_changed"] = int(m.group(1))
                    m = re.search(r"(\d+) insertion", stat_line)
                    if m:
                        commit["insertions"] = int(m.group(1))
                    m = re.search(r"(\d+) deletion", stat_line)
                    if m:
                        commit["deletions"] = int(m.group(1))
                    i = j  # Skip to stat line

            commits.append(commit)
        i += 1

    return commits


def get_branch_for_commit(repo_path: str, commit_hash: str) -> str:
    """Get branch name containing a commit."""
    try:
        result = subprocess.run(
            ["git", "-C", repo_path, "branch", "--contains", commit_hash, "--format=%(refname:short)"],
            capture_output=True, text=True, timeout=10
        )
        branches = result.stdout.strip().split("\n")
        return branches[0] if branches else ""
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return ""


def correlate_commit_to_session(conn: sqlite3.Connection, commit_time: str) -> str | None:
    """Find the session that was active when a commit was made."""
    commit_epoch = ts_to_epoch(commit_time)
    if commit_epoch == 0:
        return None

    # Find session whose time window contains the commit
    row = conn.execute(
        "SELECT session_id FROM sessions "
        "WHERE started_at IS NOT NULL AND ended_at IS NOT NULL "
        "AND ? BETWEEN started_at AND ended_at "
        "ORDER BY started_at DESC LIMIT 1",
        (commit_time,)
    ).fetchone()

    if row:
        return row[0]

    # Fallback: find closest session that ended within 5 minutes before commit
    row = conn.execute(
        "SELECT session_id, ended_at FROM sessions "
        "WHERE ended_at IS NOT NULL AND ended_at <= ? "
        "ORDER BY ended_at DESC LIMIT 1",
        (commit_time,)
    ).fetchone()

    if row:
        session_end_epoch = ts_to_epoch(row[1])
        if (commit_epoch - session_end_epoch) < 300:  # 5 minute window
            return row[0]

    return None


def run_git_correlation(db_path: Path = DB_PATH):
    """Discover repos, fetch commits, correlate to sessions."""
    conn = init_db(db_path)

    repos = get_git_repos_from_sessions(conn)
    if not repos:
        print("No git repos found in session working directories.")
        conn.close()
        return

    print(f"Found {len(repos)} git repo(s)")
    total = 0

    for repo in repos:
        commits = fetch_commits(repo)
        if not commits:
            continue

        print(f"  {repo}: {len(commits)} commits since {TRACKING_START}")

        for c in commits:
            # Skip if already in DB
            if conn.execute("SELECT 1 FROM git_commits WHERE commit_hash = ?",
                            (c["hash"],)).fetchone():
                continue

            session_id = correlate_commit_to_session(conn, c["time"])
            branch = get_branch_for_commit(repo, c["hash"])

            conn.execute(
                "INSERT OR IGNORE INTO git_commits "
                "(commit_hash, session_id, project_path, branch, author, "
                "commit_time, message, files_changed, insertions, deletions) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (c["hash"], session_id, repo, branch, c["author"],
                 c["time"], c["message"], c["files_changed"],
                 c["insertions"], c["deletions"])
            )
            total += 1

    conn.commit()
    correlated = conn.execute(
        "SELECT COUNT(*) FROM git_commits WHERE session_id IS NOT NULL"
    ).fetchone()[0]
    print(f"\nCorrelated {correlated}/{total} new commits to sessions")
    conn.close()


if __name__ == "__main__":
    run_git_correlation()
