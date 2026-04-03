# Claude Code Telemetry — TODO

## 1. Watcher as launchd Service (Continuous Tracking)
**Status:** Done
**Why:** Currently `python telemetry.py watch` must be manually started each time. A launchd plist would auto-start on login and restart on crash.

**Steps:**
- [ ] Create `com.claude.telemetry-watcher.plist` in `~/Library/LaunchAgents/`
- [ ] Configure to run `python3 ~/claude-repos/tools/claude-telemetry/telemetry.py watch`
- [ ] Set `KeepAlive: true` and `RunAtLoad: true`
- [ ] Add stdout/stderr log paths to `~/Library/Logs/claude-telemetry/`
- [ ] Add `telemetry.py service install` and `service uninstall` commands
- [ ] Test: `launchctl load ~/Library/LaunchAgents/com.claude.telemetry-watcher.plist`

**Draft plist:**
```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.claude.telemetry-watcher</string>
    <key>ProgramArguments</key>
    <array>
        <string>/usr/bin/python3</string>
        <string>~/claude-repos/tools/claude-telemetry/telemetry.py</string>
        <string>watch</string>
    </array>
    <key>KeepAlive</key>
    <true/>
    <key>RunAtLoad</key>
    <true/>
    <key>StandardOutPath</key>
    <string>~/Library/Logs/claude-telemetry/watcher.log</string>
    <key>StandardErrorPath</key>
    <string>~/Library/Logs/claude-telemetry/watcher.err</string>
</dict>
</plist>
```

---

## 2. Git Correlation in Real Repos
**Status:** Done (2026-04-03)
**Why:** `git_correlator.py` maps commits to sessions by timestamp overlap.

**Completed:**
- [x] Test with real projects (multiple iOS apps)
- [x] Fixed ingestion UPDATE path to backfill `cwd` from later records
- [x] Fixed shortstat parsing to skip blank lines between format and stat output
- [x] Verified commit-to-session matching: direct window match + 5-minute fallback both work
- [x] Commits outside sessions correctly get `session_id = NULL`

**Remaining:**
- [ ] Add support for scanning multiple repo paths beyond just `cwd` from sessions
- [ ] Consider adding a `--repo` flag to `telemetry.py git` for explicit repo paths

---

## 3. Feature Cycle Time on Branches
**Status:** Done (2026-04-03)
**Why:** Measures elapsed time from first session activity to last commit per branch.

**Completed:**
- [x] Added `feature_cycles` table to `schema.sql`
- [x] Implemented `compute_feature_cycles()` in `metrics.py`
- [x] Integrated into `compute_all()` pipeline and `telemetry.py summary`
- [x] Links to session tags when available

**Remaining:**
- [ ] Branch-to-tag auto-correlation: match `/tag feature auth-rewrite` to `feature/auth-rewrite` branches
- [ ] Auto-detect branch creation during a session as cycle start
