import pytest
import asyncio
from backend.execution.browser import close_browser_manager, BrowserManager, _global_browser_manager
from backend.database.db import get_db_connection, init_db
from backend.orchestration.task_runner import _global_task_runner
from backend.api.websocket import ws_manager, _ws_sequence_counter, _recent_event_sequences
from backend.execution.universal_navigator import _global_navigator

@pytest.fixture(scope="session")
def event_loop():
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()

@pytest.fixture(autouse=True)
async def cleanup_browser():
    yield
    # reset browser manager between tests
    await close_browser_manager()
    # Reset class-level singleton
    BrowserManager._instance = None
    # Reset module-level global
    import backend.execution.browser as browser_module
    browser_module._global_browser_manager = None

@pytest.fixture(autouse=True)
async def cleanup_task_runner():
    yield
    # Reset global task runner singleton
    import backend.orchestration.task_runner as tr_module
    tr_module._global_task_runner = None

@pytest.fixture(autouse=True)
async def cleanup_universal_navigator():
    yield
    # Reset universal navigator singleton
    import backend.execution.universal_navigator as un_module
    un_module._global_navigator = None

@pytest.fixture(autouse=True)
async def cleanup_websocket():
    yield
    # Reset WebSocket manager state
    ws_manager._task_owners.clear()
    ws_manager._event_store.clear()
    ws_manager.active_connections.clear()
    ws_manager.global_connections.clear()
    # Reset module-level globals
    import backend.api.websocket as ws_module
    ws_module._ws_sequence_counter = 0
    ws_module._recent_event_sequences.clear()

@pytest.fixture(autouse=True)
async def cleanup_database():
    await init_db()
    yield
    # Clear database tables between tests to ensure isolation
    async with get_db_connection() as db:
        tables = [
            "steps", "subtasks", "evidence", "observations",
            "tasks", "plans", "tool_executions", "memories"
        ]
        for table in tables:
            try:
                await db.execute(f"DELETE FROM {table}")
            except Exception:
                pass  # Table might not exist
        await db.commit()

