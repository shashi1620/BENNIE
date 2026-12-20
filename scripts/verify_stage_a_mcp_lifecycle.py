import asyncio
import os
import subprocess
import sys
import time

from backend.celery_app.tasks import execute_subtask_core
from backend.mcp.client import SecureMCPClient
from backend.mcp.config import MCPServerRegistry
from backend.mcp.manager import MCPManager
from backend.memory.redis_memory import RedisWorkingMemory


def check_mcp_child_processes() -> int:
    """Returns the number of running MCP local_server processes."""
    res = subprocess.run(
        ["pgrep", "-f", "backend.mcp.local_server"],
        capture_output=True,
        text=True,
    )
    pids = [p for p in res.stdout.strip().split("\n") if p]
    return len(pids)


def run_stage_a_success():
    """Test 1: Success path under asyncio.run with cleanup_mcp=True."""
    print("--- Stage A.1: Success Path ---")
    payload = {
        "task_id": "stage_a_task_1",
        "subtask_id": "stage_a_sub_1",
        "tool_name": "mcp__local_tools__calculate",
        "specialist": "research_specialist",
        "parameters": {"expression": "250 * 4"},
    }

    t0 = time.time()
    res = asyncio.run(execute_subtask_core(payload, cleanup_mcp=True))
    duration = time.time() - t0
    print(f"Success path completed in {duration:.3f}s: success={res['success']}, result={res.get('data')}")
    assert res["success"] is True
    assert res["data"]["result"] == "1000"
    assert duration < 5.0, f"Duration {duration}s exceeded 5.0s limit"


def run_stage_a_exception():
    """Test 2: Exception path under asyncio.run with cleanup_mcp=True."""
    print("--- Stage A.2: Exception Path ---")
    payload = {
        "task_id": "stage_a_task_2",
        "subtask_id": "stage_a_sub_2",
        "tool_name": "mcp__local_tools__calculate",
        "specialist": "research_specialist",
        "parameters": {"invalid_arg": 123},
    }

    t0 = time.time()
    res = asyncio.run(execute_subtask_core(payload, cleanup_mcp=True))
    duration = time.time() - t0
    print(f"Exception path completed in {duration:.3f}s: success={res['success']}, error={res.get('error')}")
    assert res["success"] is False
    assert duration < 5.0, f"Duration {duration}s exceeded 5.0s limit"


def run_stage_a_cancellation():
    """Test 3: Cancellation path under asyncio.run with cleanup_mcp=True."""
    print("--- Stage A.3: Cancellation Path ---")
    task_id = "stage_a_task_3"

    # Pre-set cancellation signal in Redis working memory
    async def set_cancel():
        wm = RedisWorkingMemory()
        await wm.set_cancellation_signal(task_id)

    asyncio.run(set_cancel())

    payload = {
        "task_id": task_id,
        "subtask_id": "stage_a_sub_3",
        "tool_name": "mcp__local_tools__calculate",
        "specialist": "research_specialist",
        "parameters": {"expression": "100 + 200"},
    }

    t0 = time.time()
    res = asyncio.run(execute_subtask_core(payload, cleanup_mcp=True))
    duration = time.time() - t0
    print(f"Cancellation path completed in {duration:.3f}s: status={res.get('status')}")
    assert res["status"] == "CANCELLED"
    assert res["success"] is False
    assert duration < 5.0, f"Duration {duration}s exceeded 5.0s limit"


def main():
    print("=== STARTING STAGE A: MCP LIFECYCLE VERIFICATION ===")
    initial_procs = check_mcp_child_processes()
    print(f"Initial MCP subprocesses: {initial_procs}")

    run_stage_a_success()
    run_stage_a_exception()
    run_stage_a_cancellation()

    # Short delay to allow OS process table reap
    time.sleep(0.5)
    final_procs = check_mcp_child_processes()
    print(f"Final MCP subprocesses surviving: {final_procs}")
    assert final_procs == 0, f"Found {final_procs} surviving MCP child processes!"

    print("=== STAGE A PASSED WITH 0 SURVIVING SUBPROCESSES ===")


if __name__ == "__main__":
    main()

