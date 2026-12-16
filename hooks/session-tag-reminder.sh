#!/bin/bash
# Claude Code hook: SessionStart
# Prints a visible reminder if no active tag exists for this session.
#
# This script is symlinked from the telemetry repo into ~/.claude/hooks/.

DB_PATH="$HOME/.claude/telemetry.db"

# Read hook input from stdin
INPUT=$(cat)
SESSION_ID=$(echo "$INPUT" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('session_id',''))" 2>/dev/null)

if [ -z "$SESSION_ID" ] || [ ! -f "$DB_PATH" ]; then
    exit 0
fi

# Check if session already has an active tag
CURRENT_TAG=$("$HOME/bin/claude-tag" get "$SESSION_ID" 2>/dev/null)

if [ "$CURRENT_TAG" = "null" ] || [ -z "$CURRENT_TAG" ]; then
    echo "--- No work tag set. Type: tag: <category> [description] ---"
    echo "--- Categories: feature | bug | chore | refactoring | investigation | spec | doc | tools | learn ---"
fi

exit 0
