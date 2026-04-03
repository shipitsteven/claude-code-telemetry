---
description: "Tag the current session with a work category (e.g., /tag feature auth rewrite)"
---

The user wants to tag this session for telemetry tracking.

Run this command to set the tag:

```bash
python3 __TELEMETRY_DIR__/tag.py set "${CLAUDE_SESSION_ID}" $ARGUMENTS
```

After running, confirm the tag was set. If no arguments were provided, show the available categories:
- `feature` — Building new functionality
- `bug` — Fixing broken behavior
- `chore` — Maintenance, deps, config
- `refactoring` — Restructuring without behavior change
- `investigation` — Exploring, reading code, research
- `spec` — Writing specifications or contracts
- `doc` — Documentation
- `orchestration` — CI/CD, deployments, tooling
- `tools` — Building internal tools and utilities
- `learn` — Learning, experimenting, curiosity-driven exploration

Usage: `/tag <category> [description]`
Example: `/tag feature auth rewrite`

To retroactively tag from the beginning of the session: `/tag --backfill <category> [description]`

To switch tags mid-session, just run `/tag` again — it auto-closes the previous tag.
