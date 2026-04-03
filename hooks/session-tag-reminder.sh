#!/bin/bash
# Claude Code hook: SessionStart
# Prints a visible reminder if no active tag exists for this session.
#
# This script is symlinked from the telemetry repo into ~/.claude/hooks/.
# It resolves its own location to find tag.py, so it works from any clone path.

DB_PATH="$HOME/.claude/telemetry.db"

# Resolve the real path of this script (follows symlinks)
SCRIPT_PATH="$(cd "$(dirname "$(readlink "$0" || echo "$0")")" && pwd)"
TELEMETRY_DIR="$(cd "$SCRIPT_PATH/.." && pwd)"

# Read hook input from stdin
INPUT=$(cat)
SESSION_ID=$(echo "$INPUT" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('session_id',''))" 2>/dev/null)

if [ -z "$SESSION_ID" ] || [ ! -f "$DB_PATH" ]; then
    exit 0
fi

# Check if session already has an active tag
CURRENT_TAG=$(python3 "$TELEMETRY_DIR/tag.py" get "$SESSION_ID" 2>/dev/null)

if [ "$CURRENT_TAG" = "null" ] || [ -z "$CURRENT_TAG" ]; then
    echo "--- No work tag set. Type: tag: <category> [description] ---"
    echo "--- Categories: feature | bug | chore | refactoring | investigation | spec | doc | tools | learn ---"
fi

exit 0
