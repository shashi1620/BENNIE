import pytest
import os
import uuid
from pathlib import Path
from backend.database.db import init_db
from backend.database.repository import TaskRepository
from backend.orchestration.task_runner import TaskRunner
from backend.schemas.enums import TaskStatus, TaskType

@pytest.mark.asyncio
async def test_task_runner_full_lifecycle():
    await init_db()

    # Create local fixture
    fixture_path = Path("/tmp/bennie_e2e_fixture.html")
    with open(fixture_path, "w", encoding="utf-8") as f:
        f.write("""
        <!DOCTYPE html>
        <html>
        <head><title>Bennie Knowledge Base</title></head>
        <body>
            <h1>Bennie Autonomous Browser Agent Knowledge Base</h1>
            <p>Bennie is a trustworthy, local-first autonomous browser agent following a strict closed loop.</p>
            <button id="search-btn">Search</button>
            <input id="search-box" placeholder="Search knowledge..." />
            <div id="results">
                <h2>Verified Research Evidence</h2>
                <p>Based on 22 empirical research papers spanning web automation, GUI grounding, and security.</p>
            </div>
        </body>
        </html>
        """)

    task_id = f"test_e2e_{uuid.uuid4().hex[:8]}"
    instruction = "Search and summarize Bennie knowledge base"
    target_url = f"file://{fixture_path}"
    
    # 1. Create task record
    await TaskRepository.create_task(
        task_id=task_id,
        instruction=instruction,
        normalized_goal=instruction,
        task_type=TaskType.RESEARCH
    )

    # 2. Run TaskRunner with local fixture
    # Reduce Cortex LLM timeout to fail fast and use heuristic fallback (no Ollama in test env)
    from backend.core.config import settings
    orig_cortex_timeout = settings.cortex_llm_timeout_s
    settings.cortex_llm_timeout_s = 0.1

    # Wrap model provider to debug
    from backend.models.router import get_routed_model_provider
    router = get_routed_model_provider()
    original_decide = router.decide_next_action

    async def debug_decide(*args, **kwargs):
        result = await original_decide(*args, **kwargs)
        print(f"[MODEL] step_index={kwargs.get('step_index')}, action={result.action}, target_id={result.target_id}, reason={result.reason}")
        return result

    router.decide_next_action = debug_decide

    runner = TaskRunner(task_id=task_id, instruction=instruction, target_url=target_url)
    try:
        await runner.run()
    finally:
        settings.cortex_llm_timeout_s = orig_cortex_timeout
        router.decide_next_action = original_decide

    # Debug: print metrics
    print(f"Runner metrics: {runner.metrics}")

    # 3. Verify task completed
    task = await TaskRepository.get_task(task_id)
    assert task is not None
    assert task.status == TaskStatus.COMPLETED
    assert task.plan is not None
    assert len(task.plan.subtasks) >= 2
    assert len(task.steps) >= 4
    assert len(task.evidence) >= 1
    assert task.result_summary is not None
    print(f"\nTask {task_id} completed successfully with {len(task.steps)} steps and {len(task.evidence)} evidence items!")

    # Cleanup
    if os.path.exists(fixture_path):
        os.remove(fixture_path)
