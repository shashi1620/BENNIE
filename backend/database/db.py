import aiosqlite
from pathlib import Path
from backend.core.config import settings

MEMORY_MIGRATIONS = [
    ("summary", "TEXT"),
    ("provenance_type", "TEXT NOT NULL DEFAULT 'inferred'"),
    ("source_url", "TEXT"),
    ("domain", "TEXT"),
    ("verified", "INTEGER DEFAULT 0"),
    ("freshness_ttl_hours", "INTEGER"),
    ("expires_at", "TEXT"),
    ("embedding_json", "TEXT"),
    ("embedding_model", "TEXT"),
    ("metadata_json", "TEXT"),
]

AUTOMATION_MIGRATIONS = [
    ("owner_id", "TEXT NOT NULL DEFAULT 'local_user'"),
    ("condition_config", "TEXT"),
    ("target_url", "TEXT"),
    ("run_count", "INTEGER DEFAULT 0"),
    ("max_runs", "INTEGER"),
    ("cooldown_seconds", "INTEGER DEFAULT 60"),
    ("timezone", "TEXT NOT NULL DEFAULT 'UTC'"),
    ("missed_policy", "TEXT NOT NULL DEFAULT 'catch_up_once'"),
    ("lease_owner", "TEXT"),
    ("lease_expires_at", "TEXT"),
    ("last_slot_key", "TEXT"),
    ("last_status", "TEXT"),
    ("last_task_id", "TEXT"),
    ("created_at", "TEXT"),
]

AUTOMATION_RUN_MIGRATIONS = [
    ("execution_key", "TEXT"),
]

async def init_db():
    schema_path = Path(__file__).parent / "schema.sql"
    with open(schema_path, "r", encoding="utf-8") as f:
        schema_sql = f.read()

    async with aiosqlite.connect(settings.db_path) as db:
        # Ensure base tables exist, then safely migrate memories columns before indexes
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS memories (
                id TEXT PRIMARY KEY,
                memory_type TEXT NOT NULL,
                content TEXT NOT NULL,
                source_task_id TEXT,
                confidence REAL DEFAULT 1.0,
                sensitivity TEXT DEFAULT 'normal',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        async with db.execute("PRAGMA table_info(memories)") as cursor:
            existing_cols = {row[1] for row in await cursor.fetchall()}

        for col_name, col_def in MEMORY_MIGRATIONS:
            if col_name not in existing_cols:
                await db.execute(f"ALTER TABLE memories ADD COLUMN {col_name} {col_def}")

        await db.executescript(schema_sql)

        # Migration for tool_executions: make task_id nullable (SQLite doesn't support ALTER COLUMN DROP NOT NULL)
        async with db.execute("PRAGMA table_info(tool_executions)") as tool_cur:
            tool_cols = {row[1]: row for row in await tool_cur.fetchall()}
            # Check if task_id is NOT NULL (row[3] == 1 means NOT NULL)
            task_id_col = tool_cols.get("task_id")
            if task_id_col and task_id_col[3] == 1:
                # Recreate table with nullable task_id
                await db.execute("""
                    CREATE TABLE tool_executions_new (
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
                    )
                """)
                await db.execute("""
                    INSERT INTO tool_executions_new
                    SELECT id, execution_id, task_id, tool_name, specialist, parameters_json,
                           success, latency_ms, error, started_at, completed_at,
                           celery_task_id, worker_id, mcp_server, retry_count, status
                    FROM tool_executions
                """)
                await db.execute("DROP TABLE tool_executions")
                await db.execute("ALTER TABLE tool_executions_new RENAME TO tool_executions")
                await db.execute("CREATE INDEX IF NOT EXISTS idx_tool_executions_task ON tool_executions(task_id)")
                await db.execute("CREATE INDEX IF NOT EXISTS idx_tool_executions_celery ON tool_executions(celery_task_id)")

        async with db.execute("PRAGMA table_info(automations)") as auto_cur:
            auto_cols = {row[1] for row in await auto_cur.fetchall()}
        for col_name, col_def in AUTOMATION_MIGRATIONS:
            if col_name not in auto_cols:
                await db.execute(f"ALTER TABLE automations ADD COLUMN {col_name} {col_def}")

        async with db.execute("PRAGMA table_info(automation_runs)") as run_cur:
            run_cols = {row[1] for row in await run_cur.fetchall()}
        for col_name, col_def in AUTOMATION_RUN_MIGRATIONS:
            if col_name not in run_cols:
                await db.execute(f"ALTER TABLE automation_runs ADD COLUMN {col_name} {col_def}")

        async with db.execute("PRAGMA table_info(users)") as user_cur:
            user_cols = {row[1] for row in await user_cur.fetchall()}
        if "organization" not in user_cols:
            await db.execute("ALTER TABLE users ADD COLUMN organization TEXT")

        await db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_automation_runs_exec_key ON automation_runs(execution_key) WHERE execution_key IS NOT NULL"
        )
        await db.commit()

def get_db_connection():
    return aiosqlite.connect(settings.db_path)
