#!/bin/bash
set -euo pipefail

# Claude Code Telemetry — Install Script
# Installs hooks, slash commands, and optional background watcher service.
# Run from the repo directory: ./install.sh

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
CLAUDE_DIR="$HOME/.claude"
COMMANDS_DIR="$CLAUDE_DIR/commands"
HOOKS_DIR="$CLAUDE_DIR/hooks"
SETTINGS_FILE="$CLAUDE_DIR/settings.json"
PLIST_NAME="com.claude.telemetry-watcher"
PLIST_DEST="$HOME/Library/LaunchAgents/$PLIST_NAME.plist"
LOG_DIR="$HOME/Library/Logs/claude-telemetry"

PYTHON_PATH="$(which python3)"

echo "Claude Code Telemetry Installer"
echo "================================"
echo "  Repo:   $SCRIPT_DIR"
echo "  Python: $PYTHON_PATH"
echo ""

# ── 1. Create directories ──────────────────────────────────────────

mkdir -p "$COMMANDS_DIR" "$HOOKS_DIR"

# ── 2. Install claude-tag and the /tag slash command ────────────────

cargo build --release --manifest-path "$SCRIPT_DIR/Cargo.toml"
mkdir -p "$HOME/bin"
install -m 755 "$SCRIPT_DIR/target/release/claude-tag" "$HOME/bin/claude-tag"
echo "[ok] claude-tag installed -> $HOME/bin/claude-tag"

TAG_CMD_DEST="$COMMANDS_DIR/tag.md"
cp "$SCRIPT_DIR/commands/tag.md" "$TAG_CMD_DEST"
echo "[ok] /tag command installed -> $TAG_CMD_DEST"

# ── 3. Install SessionStart hook ───────────────────────────────────

HOOK_DEST="$HOOKS_DIR/session-tag-reminder.sh"
# Symlink so updates to the repo are picked up automatically
if [ -L "$HOOK_DEST" ]; then
    rm "$HOOK_DEST"
elif [ -f "$HOOK_DEST" ]; then
    mv "$HOOK_DEST" "$HOOK_DEST.bak"
    echo "     backed up existing hook to $HOOK_DEST.bak"
fi
ln -s "$SCRIPT_DIR/hooks/session-tag-reminder.sh" "$HOOK_DEST"
chmod +x "$SCRIPT_DIR/hooks/session-tag-reminder.sh"
echo "[ok] SessionStart hook installed -> $HOOK_DEST (symlink)"

# ── 4. Merge hook into settings.json ──────────────────────────────

HOOK_ENTRY='{"type":"command","command":"bash ~/.claude/hooks/session-tag-reminder.sh","timeout":5,"statusMessage":"Checking session tag..."}'

if [ -f "$SETTINGS_FILE" ]; then
    # Check if hook is already configured
    if grep -q "session-tag-reminder" "$SETTINGS_FILE" 2>/dev/null; then
        echo "[ok] SessionStart hook already in settings.json (skipped)"
    else
        # Use Python to safely merge into settings.json
        python3 -c "
import json, sys

with open('$SETTINGS_FILE', 'r') as f:
    settings = json.load(f)

hook_entry = json.loads('$HOOK_ENTRY')

hooks = settings.setdefault('hooks', {})
session_start = hooks.setdefault('SessionStart', [])

# Find or create the 'startup' matcher block
startup_block = None
for block in session_start:
    if block.get('matcher') == 'startup':
        startup_block = block
        break

if startup_block is None:
    startup_block = {'matcher': 'startup', 'hooks': []}
    session_start.append(startup_block)

startup_block.setdefault('hooks', []).append(hook_entry)

with open('$SETTINGS_FILE', 'w') as f:
    json.dump(settings, f, indent=4)

print('[ok] SessionStart hook added to settings.json')
"
    fi
else
    # Create minimal settings.json with just the hook
    python3 -c "
import json
settings = {
    'hooks': {
        'SessionStart': [{
            'matcher': 'startup',
            'hooks': [json.loads('$HOOK_ENTRY')]
        }]
    }
}
with open('$SETTINGS_FILE', 'w') as f:
    json.dump(settings, f, indent=4)
print('[ok] Created settings.json with SessionStart hook')
"
fi

# ── 5. Initialize database ────────────────────────────────────────

echo ""
python3 "$SCRIPT_DIR/telemetry.py" init
echo "[ok] Database initialized"

# ── 6. Install background watcher (optional) ──────────────────────

echo ""
read -p "Install background watcher service (launchd)? [y/N] " -n 1 -r
echo ""

if [[ $REPLY =~ ^[Yy]$ ]]; then
    mkdir -p "$LOG_DIR"

    # Generate plist from template
    sed -e "s|__PYTHON_PATH__|$PYTHON_PATH|g" \
        -e "s|__TELEMETRY_DIR__|$SCRIPT_DIR|g" \
        -e "s|__HOME__|$HOME|g" \
        "$SCRIPT_DIR/com.claude.telemetry-watcher.plist.template" > "$PLIST_DEST"

    # Unload if already loaded
    launchctl unload "$PLIST_DEST" 2>/dev/null || true

    launchctl load "$PLIST_DEST"
    echo "[ok] Watcher service installed and started"
    echo "     Logs: $LOG_DIR/watcher.log"
    echo "     Check: launchctl list | grep claude.telemetry"
else
    echo "[skip] Background watcher not installed"
    echo "       You can run manually: python3 $SCRIPT_DIR/telemetry.py watch"
fi

# ── Done ──────────────────────────────────────────────────────────

echo ""
echo "================================"
echo "Installation complete!"
echo ""
echo "Usage:"
echo "  /tag feature auth rewrite    — tag a session in Claude Code"
echo "  python3 $SCRIPT_DIR/telemetry.py all      — ingest + compute metrics"
echo "  python3 $SCRIPT_DIR/telemetry.py summary   — view dashboard"
echo ""
echo "Restart Claude Code for the /tag command and hook to take effect."
