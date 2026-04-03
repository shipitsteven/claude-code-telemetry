#!/bin/bash
set -euo pipefail

# Claude Code Telemetry — Uninstall Script
# Removes hooks, slash commands, and background watcher service.
# Does NOT delete the database (~/.claude/telemetry.db) — your data is preserved.

CLAUDE_DIR="$HOME/.claude"
PLIST_NAME="com.claude.telemetry-watcher"
PLIST_DEST="$HOME/Library/LaunchAgents/$PLIST_NAME.plist"

echo "Claude Code Telemetry Uninstaller"
echo "=================================="
echo ""

# ── 1. Stop and remove watcher service ────────────────────────────

if [ -f "$PLIST_DEST" ]; then
    launchctl unload "$PLIST_DEST" 2>/dev/null || true
    rm "$PLIST_DEST"
    echo "[ok] Watcher service stopped and removed"
else
    echo "[skip] No watcher service found"
fi

# ── 2. Remove slash command ───────────────────────────────────────

TAG_CMD="$CLAUDE_DIR/commands/tag.md"
if [ -f "$TAG_CMD" ]; then
    rm "$TAG_CMD"
    echo "[ok] /tag command removed"
else
    echo "[skip] No /tag command found"
fi

# ── 3. Remove hook symlink ────────────────────────────────────────

HOOK="$CLAUDE_DIR/hooks/session-tag-reminder.sh"
if [ -L "$HOOK" ] || [ -f "$HOOK" ]; then
    rm "$HOOK"
    echo "[ok] SessionStart hook removed"
    # Restore backup if one exists
    if [ -f "$HOOK.bak" ]; then
        mv "$HOOK.bak" "$HOOK"
        echo "     restored previous hook from backup"
    fi
else
    echo "[skip] No hook found"
fi

# ── 4. Remove hook from settings.json ─────────────────────────────

SETTINGS_FILE="$CLAUDE_DIR/settings.json"
if [ -f "$SETTINGS_FILE" ] && grep -q "session-tag-reminder" "$SETTINGS_FILE" 2>/dev/null; then
    python3 -c "
import json

with open('$SETTINGS_FILE', 'r') as f:
    settings = json.load(f)

hooks = settings.get('hooks', {})
session_start = hooks.get('SessionStart', [])

for block in session_start:
    if block.get('matcher') == 'startup':
        block['hooks'] = [
            h for h in block.get('hooks', [])
            if 'session-tag-reminder' not in h.get('command', '')
        ]
        # Remove empty blocks
        if not block['hooks']:
            session_start.remove(block)

# Clean up empty structures
if not session_start:
    hooks.pop('SessionStart', None)
if not hooks:
    settings.pop('hooks', None)

with open('$SETTINGS_FILE', 'w') as f:
    json.dump(settings, f, indent=4)

print('[ok] Hook entry removed from settings.json')
"
else
    echo "[skip] No hook entry in settings.json"
fi

# ── Done ──────────────────────────────────────────────────────────

echo ""
echo "=================================="
echo "Uninstall complete."
echo ""
echo "Your telemetry database is preserved at: $CLAUDE_DIR/telemetry.db"
echo "To delete it: rm $CLAUDE_DIR/telemetry.db"
echo ""
echo "Restart Claude Code for changes to take effect."
