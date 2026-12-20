-- Bennie Persistent Database Schema

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    user_id TEXT DEFAULT 'local_user',
    title TEXT NOT NULL,
    original_instruction TEXT NOT NULL,
    normalized_goal TEXT NOT NULL,
    task_type TEXT NOT NULL,
    status TEXT NOT NULL,
    result_summary TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT
);

CREATE TABLE IF NOT EXISTS plans (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    plan_version INTEGER DEFAULT 1,
    plan_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS subtasks (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    description TEXT NOT NULL,
    target_site TEXT,
    status TEXT NOT NULL,
    success_criteria TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS steps (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    subtask_id TEXT,
    sequence INTEGER NOT NULL,
    action_type TEXT NOT NULL,
    action_input TEXT NOT NULL,
    expected_result TEXT NOT NULL,
    actual_result TEXT,
    status TEXT NOT NULL,
    verification_status TEXT,
    screenshot_path TEXT,
    retry_count INTEGER DEFAULT 0,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS observations (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    step_id TEXT,
    browser_tab_id TEXT,
    url TEXT NOT NULL,
    title TEXT NOT NULL,
    text_summary TEXT,
    dom_summary TEXT,
    screenshot_reference TEXT,
    timestamp TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS evidence (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    step_id TEXT,
    evidence_type TEXT NOT NULL,
    source_url TEXT NOT NULL,
    source_title TEXT NOT NULL,
    content_reference TEXT NOT NULL,
    integrity_hash TEXT,
    timestamp TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    step_id TEXT,
    requested_action TEXT NOT NULL,
    risk_level TEXT NOT NULL,
    status TEXT NOT NULL,
    user_decision TEXT,
    timestamp TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS memories (
    id TEXT PRIMARY KEY,
    memory_type TEXT NOT NULL,
    content TEXT NOT NULL,
    summary TEXT,
    source_task_id TEXT,
    provenance_type TEXT NOT NULL DEFAULT 'inferred',
    source_url TEXT,
    domain TEXT,
    confidence REAL DEFAULT 1.0,
    sensitivity TEXT DEFAULT 'normal',
    verified INTEGER DEFAULT 0,
    freshness_ttl_hours INTEGER,
    expires_at TEXT,
    embedding_json TEXT,
    embedding_model TEXT,
    metadata_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS research_sources (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    url TEXT NOT NULL,
    title TEXT NOT NULL,
    domain TEXT,
    status TEXT NOT NULL,
    error_message TEXT,
    raw_excerpt TEXT,
    content_hash TEXT,
    retrieved_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS research_claims (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    claim_text TEXT NOT NULL,
    topic_key TEXT,
    support_type TEXT NOT NULL,
    verification_status TEXT NOT NULL,
    supporting_source_ids_json TEXT NOT NULL,
    contradicting_source_ids_json TEXT NOT NULL,
    excerpts_json TEXT NOT NULL,
    verification_note TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS research_reports (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    research_question TEXT NOT NULL,
    search_queries_json TEXT NOT NULL,
    contradictions_json TEXT NOT NULL,
    limitations_json TEXT NOT NULL,
    summary_markdown TEXT NOT NULL,
    metrics_json TEXT NOT NULL,
    generated_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_memories_type ON memories(memory_type);
CREATE INDEX IF NOT EXISTS idx_memories_domain ON memories(domain);
CREATE INDEX IF NOT EXISTS idx_research_sources_task ON research_sources(task_id);
CREATE INDEX IF NOT EXISTS idx_research_claims_task ON research_claims(task_id);

CREATE TABLE IF NOT EXISTS automations (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL DEFAULT 'local_user',
    name TEXT NOT NULL,
    trigger_config TEXT NOT NULL,
    condition_config TEXT,
    task_instruction TEXT NOT NULL,
    target_url TEXT,
    permission_config TEXT,
    enabled INTEGER DEFAULT 1,
    run_count INTEGER DEFAULT 0,
    max_runs INTEGER,
    cooldown_seconds INTEGER DEFAULT 60,
    timezone TEXT NOT NULL DEFAULT 'UTC',
    missed_policy TEXT NOT NULL DEFAULT 'catch_up_once',
    lease_owner TEXT,
    lease_expires_at TEXT,
    last_slot_key TEXT,
    last_status TEXT,
    last_task_id TEXT,
    next_run_at TEXT,
    last_run_at TEXT,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS automation_runs (
    id TEXT PRIMARY KEY,
    automation_id TEXT NOT NULL,
    task_id TEXT,
    execution_key TEXT,
    trigger_reason TEXT NOT NULL,
    condition_matched INTEGER DEFAULT 1,
    status TEXT NOT NULL,
    summary TEXT,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    FOREIGN KEY (automation_id) REFERENCES automations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS system_control (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notifications (
    id TEXT PRIMARY KEY,
    task_id TEXT,
    automation_id TEXT,
    level TEXT NOT NULL DEFAULT 'info',
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    read INTEGER DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_events (
    id TEXT PRIMARY KEY,
    task_id TEXT,
    event_type TEXT NOT NULL,
    actor TEXT NOT NULL,
    details TEXT,
    timestamp TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task_checkpoints (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    user_id TEXT NOT NULL DEFAULT 'local_user',
    step_sequence INTEGER DEFAULT 0,
    action_count INTEGER DEFAULT 0,
    plan_version INTEGER DEFAULT 1,
    current_url TEXT,
    current_title TEXT,
    history_json TEXT,
    evidence_json TEXT,
    understanding_json TEXT,
    plan_json TEXT,
    metrics_json TEXT,
    phoenix_state_json TEXT,
    step_seq INTEGER DEFAULT 0,
    duplicate_counter INTEGER DEFAULT 0,
    last_action_signature TEXT,
    goal_recovery_attempts INTEGER DEFAULT 0,
    is_paused INTEGER DEFAULT 0,
    is_cancelled INTEGER DEFAULT 0,
    approval_decision TEXT,
    clarification_response TEXT,
    plan_confirmed INTEGER DEFAULT 0,
    require_plan_confirmation INTEGER DEFAULT 0,
    retrieved_memory_notes_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_checkpoints_task_user ON task_checkpoints(task_id, user_id);
CREATE INDEX IF NOT EXISTS idx_checkpoints_task_updated ON task_checkpoints(task_id, updated_at);

CREATE TABLE IF NOT EXISTS execution_spans (
    span_id TEXT PRIMARY KEY,
    trace_id TEXT NOT NULL,
    parent_span_id TEXT,
    logical_execution_id TEXT,
    task_id TEXT NOT NULL,
    user_id TEXT NOT NULL DEFAULT 'local_user',
    component_name TEXT NOT NULL,
    operation_name TEXT NOT NULL,
    status TEXT NOT NULL,
    start_time TIMESTAMP NOT NULL,
    end_time TIMESTAMP NOT NULL,
    duration_ms REAL NOT NULL,
    attempt_number INTEGER NOT NULL DEFAULT 1,
    error_category TEXT,
    error_details TEXT,
    attributes TEXT,
    created_at TIMESTAMP NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_spans_trace_chronological ON execution_spans(trace_id, start_time, attempt_number, span_id);
CREATE INDEX IF NOT EXISTS idx_spans_task_created ON execution_spans(task_id, created_at);

CREATE TABLE IF NOT EXISTS tool_executions (
    id TEXT PRIMARY KEY,
    execution_id TEXT NOT NULL,
    task_id TEXT,
    tool_name TEXT NOT NULL,
    specialist TEXT,
    parameters_json TEXT,
    success INTEGER NOT NULL,
    latency_ms INTEGER,
    error TEXT,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    celery_task_id TEXT,
    worker_id TEXT,
    mcp_server TEXT,
    retry_count INTEGER DEFAULT 0,
    status TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tool_executions_task ON tool_executions(task_id);
CREATE INDEX IF NOT EXISTS idx_tool_executions_celery ON tool_executions(celery_task_id);

CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_steps_task ON steps(task_id);
CREATE INDEX IF NOT EXISTS idx_evidence_task ON evidence(task_id);


CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT UNIQUE,
    organization TEXT,
    password_hash TEXT,
    is_guest INTEGER NOT NULL DEFAULT 0,
    preferred_mode TEXT NOT NULL DEFAULT 'work',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS auth_sessions (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    is_guest INTEGER NOT NULL DEFAULT 0,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_auth_sessions_user ON auth_sessions(user_id);

CREATE TABLE IF NOT EXISTS chat_sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    title TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_messages (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    metadata_json TEXT,
    timestamp TEXT NOT NULL,
    FOREIGN KEY (session_id) REFERENCES chat_sessions(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_chat_sessions_user ON chat_sessions(user_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_chat_messages_session ON chat_messages(session_id, timestamp);
