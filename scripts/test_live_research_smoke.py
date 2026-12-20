import asyncio
import json
import time
import uuid
from backend.core.config import settings
from backend.database.db import init_db
from backend.database.repository import TaskRepository
from backend.orchestration.task_runner import TaskRunner
from backend.schemas.enums import TaskStatus, TaskType


async def main():
    await init_db()
    task_id = f"smoke_ai_res_{uuid.uuid4().hex[:6]}"
    instruction = "Research about AI using three different websites."

    print(f"Creating task {task_id}: '{instruction}'")
    await TaskRepository.create_task(
        task_id=task_id,
        instruction=instruction,
        normalized_goal=instruction,
        task_type=TaskType.RESEARCH,
    )

    events_captured = []
    async def log_emit(event_type, data):
        events_captured.append({"event": event_type, "timestamp": time.time(), "data": data})
        if event_type in ("task.status_changed", "browser.state_changed", "research.provider_fallback", "research.provider_blocked", "research.report_generated"):
            print(f"  -> EVENT [{event_type}]: {data.get('status') or data.get('state') or data.get('message') or data}")

    runner = TaskRunner(task_id, instruction)
    runner.emit = log_emit

    t0 = time.time()
    await runner.run()
    elapsed = time.time() - t0

    saved_task = await TaskRepository.get_task(task_id)
    print("\n" + "=" * 60)
    print(f"TASK RESULT: status={saved_task.status.value}, elapsed={elapsed:.2f}s")
    print(f"RESULT SUMMARY: {saved_task.result_summary}")
    print(f"ERROR: {saved_task.error_message}")
    print("=" * 60)

    # Output detailed summary
    result_data = {
        "task_id": task_id,
        "instruction": instruction,
        "status": saved_task.status.value,
        "result_summary": saved_task.result_summary,
        "error_message": saved_task.error_message,
        "elapsed_seconds": round(elapsed, 2),
        "events": events_captured,
    }

    with open("/tmp/live_research_smoke_output.json", "w", encoding="utf-8") as f:
        json.dump(result_data, f, indent=2, default=str)
    print("Full event trace written to /tmp/live_research_smoke_output.json")


if __name__ == "__main__":
    asyncio.run(main())

