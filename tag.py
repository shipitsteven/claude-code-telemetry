#!/usr/bin/env python3
"""Forwarder to ~/bin/claude-tag, the Rust session-tag store built from this repo (src/)."""
import os
import subprocess
import sys

BIN = os.path.expanduser("~/bin/claude-tag")


def _run(*args):
    sys.stdout.flush()
    rc = subprocess.run([BIN, *args]).returncode
    if rc:
        sys.exit(rc)


# telemetry.py imports these three; conn is unused because the binary opens ~/.claude/telemetry.db itself.
def list_all(conn):
    _run("list")


def suggest_tags(conn):
    _run("suggest")


def auto_tag(conn, min_confidence=0.0):
    _run("auto-tag", repr(min_confidence))


if __name__ == "__main__":
    os.execv(BIN, [BIN, *sys.argv[1:]])
