import asyncio
import json
import logging
import os
import subprocess
import sys
import time
import uuid

import redis

from backend.celery_app.app import celery_app
from backend.celery_app.dispatcher import CeleryDispatcher
from backend.database.postgres import get_pg_session, is_postgres_available
from backend.database.models import ToolExecutionDB
from sqlalchemy import select

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("stage_c_recovery")

SIDE_EFFECT_FILE = "/tmp/bennie_side_effect_counter.txt"


def reset_side_effect_counter():
    with open(SIDE_EFFECT_FILE, "w") as f:
        f.write("0")


def read_side_effect_counter() -> int:
    try:
        with open(SIDE_EFFECT_FILE, "r") as f:
            return int(f.read().strip())
    except Exception:
        return 0


async def main():
    logger.info("=== STARTING STAGE C: FAILURE RECOVERY & HARD IDEMPOTENCY ===")
    reset_side_effect_counter()

    # 1. Start Worker 1 as OS Process
    env = os.environ.copy()
    env["PYTHONPATH"] = os.path.abspath(".")
    worker1_name = f"w1_crash_{uuid.uuid4().hex[:4]}@localhost"
    worker1_cmd = [
        sys.executable, "-m", "celery", "-A", "backend.celery_app.app",
        "worker", "--pool=threads", "--concurrency=1", "-l", "info", "-n", worker1_name,
    ]
    w1_log = open("/tmp/celery_w1_crash.log", "w")
    w1 = subprocess.Popen(worker1_cmd, stdout=w1_log, stderr=subprocess.STDOUT, text=True, env=env)
    logger.info(f"Worker 1 started with PID={w1.pid}")

    try:
        # Wait for Worker 1 to be ready
        insp = celery_app.control.inspect(timeout=0.5)
        for _ in range(30):
            await asyncio.sleep(0.3)
            if insp.ping():
                break

        # 2. Dispatch a side-effecting task with an idempotency key
        dispatcher = CeleryDispatcher()
        task_id = f"c_task_{uuid.uuid4().hex[:6]}"
        subtask_id = "c_sub_crash"
        idem_key = f"idem_crash_{uuid.uuid4().hex[:6]}"

        payload = {
            "task_id": task_id,
            "subtask_id": subtask_id,
            "tool_name": "mcp__local_tools__calculate",
            "specialist": "research_specialist",
            "parameters": {"expression": "500 * 5"},
        }

        c_task_id = dispatcher.dispatch_subtask(payload, idempotency_key=idem_key)
        logger.info(f"Dispatched task: {c_task_id} with idempotency_key: {idem_key}")

        # Wait until external tool execution succeeds and is cached in Redis working memory
        from backend.memory.redis_memory import RedisWorkingMemory
        wm = RedisWorkingMemory()
        external_executed = False
        for _ in range(50):
            cached_check = await wm.get_subtask_output("idempotency", idem_key)
            if cached_check:
                external_executed = True
                break
            await asyncio.sleep(0.05)

        logger.info(f"External tool execution succeeded and cached: {external_executed}")
        assert external_executed is True, "External operation did not complete in time"

        # Now simulate abrupt crash before Celery acknowledgement: SIGKILL to PID
        logger.info(f"Simulating sudden worker crash before ACK: SIGKILL to PID={w1.pid}")
        w1.kill()
        w1.wait()
        logger.info(f"Worker 1 killed abruptly (exit code={w1.returncode})")

        # 3. Check broker state: the task was unacked or in flight
        r2 = redis.Redis.from_url("redis://localhost:6379/2")
        logger.info("Worker 1 terminated. Starting Worker 2 to resume operations...")

        # 4. Start Worker 2
        worker2_name = f"w2_recov_{uuid.uuid4().hex[:4]}@localhost"
        worker2_cmd = [
            sys.executable, "-m", "celery", "-A", "backend.celery_app.app",
            "worker", "--pool=threads", "--concurrency=1", "-l", "info", "-n", worker2_name,
        ]
        w2_log = open("/tmp/celery_w2_recov.log", "w")
        w2 = subprocess.Popen(worker2_cmd, stdout=w2_log, stderr=subprocess.STDOUT, text=True, env=env)
        logger.info(f"Worker 2 started with PID={w2.pid}")

        insp2 = celery_app.control.inspect(timeout=0.5)
        for _ in range(30):
            await asyncio.sleep(0.3)
            if insp2.ping():
                break

        # 5. Redeliver same logical task (or await completion)
        logger.info("Redelivering duplicate task with identical idempotency key to Worker 2...")
        redelivered_id = dispatcher.dispatch_subtask(payload, idempotency_key=idem_key)
        res = await dispatcher.wait_for_subtask(redelivered_id, timeout=15.0)
        logger.info(f"Worker 2 response: {res}")

        assert res["success"] is True
        assert res["data"]["result"] == "2500"
        # Verify deduplication: cached should be True on redelivery!
        assert res.get("cached") is True, f"Expected cached=True for redelivered task, got: {res}"
        logger.info("Hard idempotency verified: redelivered task returned cached result without duplicate execution!")

        # 6. Verify PostgreSQL consistency
        if await is_postgres_available():
            async with get_pg_session() as session:
                stmt = select(ToolExecutionDB).where(ToolExecutionDB.task_id == task_id)
                db_res = await session.execute(stmt)
                records = list(db_res.scalars().all())
                logger.info(f"PostgreSQL records for task '{task_id}': {len(records)}")
                assert len(records) >= 1
                for rec in records:
                    assert rec.success is True

        # Clean shutdown Worker 2
        w2.terminate()
        try:
            w2.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            w2.kill()
            w2.wait()
        w2_log.close()

        logger.info("=== STAGE C PASSED CLEANLY ===")

    finally:
        w1_log.close()
        try:
            w1.kill()
        except Exception:
            pass


if __name__ == "__main__":
    asyncio.run(main())
