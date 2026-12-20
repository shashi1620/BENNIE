import asyncio
import uuid
import pytest

from backend.database.db import init_db
from backend.database.repository import TaskRepository
from backend.orchestration.task_runner import TaskRunner
from backend.schemas.enums import TaskStatus, TaskType


async def _run_real_work_task(instruction: str, target_url: str):
    await init_db()
    task_id = f"live_e2e_{uuid.uuid4().hex[:8]}"
    await TaskRepository.create_task(
        task_id=task_id,
        instruction=instruction,
        normalized_goal=instruction,
        task_type=TaskType.RESEARCH,
    )
    runner = TaskRunner(task_id=task_id, instruction=instruction, target_url=target_url, max_steps=6)
    await runner.run()
    task = await TaskRepository.get_task(task_id)
    return task, runner.metrics


@pytest.mark.asyncio
async def test_live_e2e_example_and_quotes():
    # 1. example.com
    t1, m1 = await _run_real_work_task(
        "Open https://example.com and extract its title.",
        "https://example.com",
    )
    print(f"\n[LIVE-1 example.com] status={t1.status.value} steps={len(t1.steps)} evidence={len(t1.evidence)} dur={m1['total_duration_ms']:.1f}ms summary={t1.result_summary[:140] if t1.result_summary else ''}")
    assert t1.status == TaskStatus.COMPLETED
    assert len(t1.steps) >= 2
    assert len(t1.evidence) >= 1
    assert t1.structured_result is not None
    assert t1.structured_result["status"] == "Success"

    # 2. quotes.toscrape.com
    t2, m2 = await _run_real_work_task(
        "Open https://quotes.toscrape.com/ and extract five quotes with their authors.",
        "https://quotes.toscrape.com/",
    )
    print(f"\n[LIVE-2 quotes.toscrape.com] status={t2.status.value} steps={len(t2.steps)} evidence={len(t2.evidence)} dur={m2['total_duration_ms']:.1f}ms summary={t2.result_summary[:180] if t2.result_summary else ''}")
    assert t2.status == TaskStatus.COMPLETED
    assert len(t2.steps) >= 2
    assert len(t2.evidence) >= 1
    assert t2.structured_result["status"] == "Success"

    # 3. Wikipedia Artificial Intelligence
    t3, m3 = await _run_real_work_task(
        "Open https://en.wikipedia.org/wiki/Artificial_intelligence and extract information about artificial intelligence.",
        "https://en.wikipedia.org/wiki/Artificial_intelligence",
    )
    print(f"\n[LIVE-3 wikipedia] status={t3.status.value} steps={len(t3.steps)} evidence={len(t3.evidence)} dur={m3['total_duration_ms']:.1f}ms summary={t3.result_summary[:180] if t3.result_summary else ''}")
    assert t3.status == TaskStatus.COMPLETED
    assert len(t3.steps) >= 2
    assert len(t3.evidence) >= 1
    assert t3.structured_result["status"] == "Success"
