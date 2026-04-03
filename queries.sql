-- ============================================================
-- Useful Queries for Claude Code Telemetry
-- ============================================================

-- 1. Time allocation breakdown per session
SELECT
    s.session_id,
    s.slug,
    sm.total_duration_seconds / 60.0 AS session_minutes,
    sm.total_human_time / 60.0 AS human_minutes,
    sm.total_ai_time / 60.0 AS ai_minutes,
    sm.total_error_loop_time / 60.0 AS error_loop_minutes,
    ROUND(sm.total_human_time * 100.0 / NULLIF(sm.total_human_time + sm.total_ai_time, 0), 1) AS human_pct,
    sm.dominant_category
FROM session_metrics sm
JOIN sessions s ON s.session_id = sm.session_id
ORDER BY s.started_at DESC;

-- 2. Average prompt formulation time vs AI execution time by category
SELECT
    task_category,
    COUNT(*) AS exchanges,
    ROUND(AVG(prompt_formulation_time), 1) AS avg_human_think_sec,
    ROUND(AVG(agent_execution_time), 1) AS avg_ai_exec_sec,
    ROUND(AVG(tool_calls_count), 1) AS avg_tools_per_exchange
FROM prompt_pairs
WHERE task_category IS NOT NULL
GROUP BY task_category
ORDER BY exchanges DESC;

-- 3. Error loops with details
SELECT
    el.id,
    s.slug AS session,
    el.started_at,
    el.duration_seconds,
    el.exchange_count,
    CASE WHEN el.resolved THEN 'YES' ELSE 'NO' END AS resolved
FROM error_loops el
JOIN sessions s ON s.session_id = el.session_id
ORDER BY el.duration_seconds DESC;

-- 4. Tool usage frequency
SELECT
    tool_name,
    COUNT(*) AS invocations,
    SUM(is_error) AS errors,
    ROUND(SUM(is_error) * 100.0 / COUNT(*), 1) AS error_pct
FROM tool_calls
GROUP BY tool_name
ORDER BY invocations DESC;

-- 5. Code churn per session
SELECT
    s.slug,
    sm.total_files_read,
    sm.total_files_written,
    sm.code_churn_ratio,
    sm.total_lines_added,
    sm.total_lines_removed,
    sm.total_lines_added - sm.total_lines_removed AS net_lines
FROM session_metrics sm
JOIN sessions s ON s.session_id = sm.session_id
ORDER BY s.started_at DESC;

-- 6. Most frequently edited files
SELECT
    file_path,
    COUNT(*) AS operations,
    SUM(lines_added) AS total_added,
    SUM(lines_removed) AS total_removed
FROM file_operations
GROUP BY file_path
ORDER BY operations DESC
LIMIT 20;

-- 7. Session-to-commit mapping
SELECT
    s.slug AS session,
    s.started_at,
    s.ended_at,
    gc.commit_hash,
    gc.branch,
    gc.message,
    gc.insertions,
    gc.deletions
FROM git_commits gc
JOIN sessions s ON s.session_id = gc.session_id
ORDER BY gc.commit_time DESC;

-- 8. Feature cycle time (first spec prompt to last commit per branch)
SELECT
    gc.branch,
    MIN(pp.created_at) AS first_spec_prompt,
    MAX(gc.commit_time) AS last_commit,
    ROUND((JULIANDAY(MAX(gc.commit_time)) - JULIANDAY(MIN(pp.created_at))) * 24, 1) AS cycle_hours,
    COUNT(DISTINCT gc.commit_hash) AS commits,
    COUNT(DISTINCT pp.session_id) AS sessions
FROM git_commits gc
JOIN sessions s ON s.session_id = gc.session_id
JOIN prompt_pairs pp ON pp.session_id = s.session_id
WHERE pp.task_category = 'spec_generation'
GROUP BY gc.branch;

-- 9. Daily activity summary
SELECT
    DATE(m.timestamp) AS day,
    COUNT(DISTINCT m.session_id) AS sessions,
    COUNT(CASE WHEN m.type = 'user' THEN 1 END) AS prompts,
    COUNT(CASE WHEN m.type = 'assistant' THEN 1 END) AS responses,
    SUM(CASE WHEN m.type = 'assistant' THEN m.output_tokens ELSE 0 END) AS output_tokens
FROM messages m
GROUP BY DATE(m.timestamp)
ORDER BY day DESC;

-- 10. Model usage distribution
SELECT
    model,
    COUNT(*) AS messages,
    SUM(input_tokens) AS total_input,
    SUM(output_tokens) AS total_output,
    SUM(cache_read_tokens) AS cache_reads,
    ROUND(SUM(cache_read_tokens) * 100.0 / NULLIF(SUM(input_tokens), 0), 1) AS cache_hit_pct
FROM messages
WHERE type = 'assistant' AND model IS NOT NULL
GROUP BY model;
