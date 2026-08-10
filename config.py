"""Configuration for Claude Code telemetry pipeline."""

from datetime import datetime, timezone
from pathlib import Path

# Paths
CLAUDE_DIR = Path.home() / ".claude"
PROJECTS_DIR = CLAUDE_DIR / "projects"
SESSIONS_DIR = CLAUDE_DIR / "sessions"
HISTORY_FILE = CLAUDE_DIR / "history.jsonl"
DB_PATH = CLAUDE_DIR / "telemetry.db"
SCHEMA_PATH = Path(__file__).parent / "schema.sql"


def _get_tracking_start() -> str:
    """Get tracking start date from DB config, or default to today on first run."""
    db_file = DB_PATH
    if db_file.exists():
        import sqlite3
        try:
            conn = sqlite3.connect(str(db_file))
            row = conn.execute(
                "SELECT value FROM config WHERE key = 'tracking_start_date'"
            ).fetchone()
            conn.close()
            if row:
                return row[0]
        except sqlite3.OperationalError:
            pass  # Table doesn't exist yet — first run
    # Default: start of today (UTC)
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT00:00:00Z")


TRACKING_START = _get_tracking_start()

# Categorization keywords (order matters — first match wins)
CATEGORY_PATTERNS = {
    "debugging": [
        r"(?i)\b(fix|debug|error|fail|crash|bug|broken|issue|stacktrace|traceback)\b",
        r"(?i)\b(compile|compilation)\s*(error|fail)",
        r"(?i)(doesn.t work|not working|still failing)",
        r"(?i)\b(xctest|test.*fail|assert.*fail)",
    ],
    "spec_generation": [
        r"(?i)\b(spec|specification|contract|interface|protocol|udf|viewmodel)\b",
        r"(?i)\b(design|architect|plan|define|schema|api)\b.*\b(for|the|a|an)\b",
        r"(?i)\b(what should|how should|propose|draft)\b",
    ],
    "refactoring": [
        r"(?i)\b(refactor|restructure|reorganize|rename|extract|move|clean\s*up)\b",
        r"(?i)\b(simplify|consolidate|dedup|deduplicate)\b",
    ],
    "implementation": [
        r"(?i)\b(implement|create|build|write|add|generate)\b.*\b(function|class|struct|view|component|test|feature)\b",
        r"(?i)\b(code|implement|build)\s+(this|that|it|the)\b",
        r"(?i)\b(swiftui|swift|python|typescript)\b.*\b(implement|create|build)\b",
    ],
    "orchestration": [
        r"(?i)\b(run|execute|bash|terminal|command|shell|git|npm|pip|brew|cargo)\b",
        r"(?i)\b(install|deploy|push|pull|merge|rebase|commit)\b",
        r"(?i)\b(check|status|log|diff|ls|find|grep)\b",
    ],
}

# ── Action-based classification (backbone) ──────────────────────
# What ran in a turn is a stronger signal than what the prompt said. Each turn's
# tool calls are scored against these; the winning category beats text regex.
# Ordered by specificity: earlier keys win ties (see reclassify.score_tools).
TOOL_CATEGORY_RULES = {
    "code_review": {
        "tools": {"mcp__builder-mcp__CRRevisionCreator", "mcp__builder-mcp__CRAddComment",
                  "mcp__builder-mcp__CrCheckout", "mcp__builder-mcp__CodeReviewWriteActions",
                  "mcp__builder-mcp__CodeReviewReadActions"},
        "bash": [r"\bcr\b"],
    },
    "version_control": {
        "bash": [r"\bgit\s+(commit|push|rebase|merge|cherry-pick|reset|revert|diff|log|show|blame|status|add|checkout|branch|stash)\b"],
    },
    "testing": {
        "tools": {"mcp__builder-mcp__RunIntegrationTest", "mcp__builder-mcp__ReadRemoteTestRun",
                  "mcp__builder-mcp__TestCoverage", "mcp__builder-mcp__MutationTestTool"},
        "bash": [r"\b(xcodebuild.*test|swift test|pytest|jest|npm test|brazil-build test)\b"],
        "file": [r"(?i)(test|spec)s?\b", r"Tests?\.\w+$"],
    },
    "infra_ops": {
        "tools": {"mcp__builder-mcp__GetPipelineDetails", "mcp__builder-mcp__GetPipelineHealth",
                  "mcp__builder-mcp__ApolloReadActions", "mcp__builder-mcp__BrazilWorkspace"},
        "bash": [r"\b(brazil|apollo|ada credentials|aws\s|kubectl|deploy)\b"],
    },
    "research_docs": {
        "tools": {"mcp__builder-mcp__InternalSearch", "mcp__builder-mcp__ReadInternalWebsites",
                  "WebFetch", "WebSearch", "mcp__builder-mcp__SearchAcronymCentral"},
    },
    "investigation": {
        "tools": {"Grep", "Glob", "mcp__builder-mcp__InternalCodeSearch"},
        "read_heavy": True,  # Read-dominated turns with no Edit/Write
    },
    "implementation": {
        "tools": {"Write", "Edit", "NotebookEdit"},
    },
}

# Priority when a turn matches several categories (index 0 wins).
CATEGORY_PRIORITY = [
    "code_review", "testing", "version_control", "infra_ops",
    "implementation", "investigation", "research_docs",
    "debugging", "refactoring", "spec_generation", "config_tooling",
    "communication", "orchestration",
]

# Error detection patterns (for error loop identification)
ERROR_PATTERNS = [
    r"(?i)(error|fail|exception|traceback|panic|fatal|abort)",
    r"(?i)(command failed|exit code [1-9]|non-zero)",
    r"(?i)(cannot find|not found|no such|undefined|unresolved)",
    r"(?i)(type.?check|syntax error|parse error|compile error)",
    r"(?i)(Build Failed|xcodebuild.*error|swift.*error)",
]

# Error loop threshold — max seconds between exchanges to count as same loop
ERROR_LOOP_GAP_THRESHOLD = 120  # 2 minutes

# Tool name normalization
TOOL_CATEGORIES = {
    "read": ["Read", "Glob", "Grep", "WebFetch", "WebSearch"],
    "write": ["Write", "Edit", "NotebookEdit"],
    "execute": ["Bash"],
    "agent": ["Agent"],
    "other": ["Skill", "TaskCreate", "TaskUpdate", "TaskList"],
}
