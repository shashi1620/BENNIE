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
logger = logging.getLogger("stage_b_worker")


async def main():
    logger.info("=== STARTING STAGE B: REAL CELERY WORKER ACCEPTANCE ===")

    # 1. Start Celery Worker OS process
    env = os.environ.copy()
    env["PYTHONPATH"] = os.path.abspath(".")
    worker_nodename = f"stage_b_worker_{uuid.uuid4().hex[:4]}@localhost"
    worker_cmd = [
        sys.executable,
        "-m", "celery",
        "-A", "backend.celery_app.app",
        "worker",
        "--pool=threads",
        "--concurrency=1",
        "-l", "info",
        "-n", worker_nodename,
    ]
    logger.info(f"Starting Celery worker process: {' '.join(worker_cmd)}")
    log_file = open("/tmp/celery_stage_b.log", "w")
    proc = subprocess.Popen(worker_cmd, stdout=log_file, stderr=subprocess.STDOUT, text=True, env=env)
    logger.info(f"Worker PID: {proc.pid}")

    try:
        # 2. Wait for worker ping
        ready = False
        insp = celery_app.control.inspect(timeout=0.5)
        for _ in range(30):
            await asyncio.sleep(0.5)
            if proc.poll() is not None:
                break
            try:
                p = insp.ping()
                if p:
                    ready = True
                    break
            except Exception:
                pass

        logger.info(f"Worker ready: {ready}")
        assert ready is True, "Worker failed to become ready"

        # 3. Submit background task via CeleryDispatcher
        dispatcher = CeleryDispatcher()
        task_id = f"b_task_{uuid.uuid4().hex[:6]}"
        subtask_id = f"b_sub_{uuid.uuid4().hex[:6]}"
        idem_key = f"idem_b_{uuid.uuid4().hex[:6]}"

        payload = {
            "task_id": task_id,
            "subtask_id": subtask_id,
            "tool_name": "mcp__local_tools__calculate",
            "specialist": "research_specialist",
            "parameters": {"expression": "350 * 2 + 50"},
        }

        t0 = time.time()
        c_task_id = dispatcher.dispatch_subtask(payload, idempotency_key=idem_key)
        logger.info(f"Dispatched task: celery_task_id={c_task_id}")

        # 4. Wait for task result from Redis result backend (DB 3)
        res = await dispatcher.wait_for_subtask(c_task_id, timeout=15.0)
        elapsed = time.time() - t0
        logger.info(f"Task finished in {elapsed:.3f}s: result={res}")

        assert res["success"] is True, f"Execution failed: {res}"
        assert res["data"]["result"] == "750", f"Unexpected calculation result: {res['data']}"
        assert res["status"] == "SUCCESS"

        # 5. Verify result is in Redis result backend DB 3
        r3 = redis.Redis.from_url("redis://localhost:6379/3")
        meta = r3.get(f"celery-task-meta-{c_task_id}")
        assert meta is not None, "Task meta missing from Redis result backend DB 3"
        meta_dict = json.loads(meta)
        assert meta_dict["status"] == "SUCCESS"
        logger.info(f"Redis DB 3 verified: task status={meta_dict['status']}")

        # 6. Verify task was acknowledged (not unacked in broker DB 2)
        r2 = redis.Redis.from_url("redis://localhost:6379/2")
        unacked = r2.hgetall("unacked")
        # Check that c_task_id is not lingering in unacked
        found_in_unacked = False
        for tag, raw_msg in unacked.items():
            if c_task_id in str(raw_msg):
                found_in_unacked = True
                break
        logger.info(f"Broker acknowledgement verified: task in unacked={found_in_unacked}")
        assert not found_in_unacked, "Task remained unacknowledged in broker DB 2!"

        # 7. Verify PostgreSQL execution record
        if await is_postgres_available():
            async with get_pg_session() as session:
                stmt = select(ToolExecutionDB).where(ToolExecutionDB.celery_task_id == c_task_id)
                db_res = await session.execute(stmt)
                record = db_res.scalar_one_or_none()
                assert record is not None, "PostgreSQL execution record missing!"
                assert record.success is True
                assert record.tool_name == "mcp__local_tools__calculate"
                logger.info(f"PostgreSQL verified: id={record.id}, tool={record.tool_name}, success={record.success}")

        logger.info("=== STAGE B PASSED CLEANLY ===")

    finally:
        # Graceful worker shutdown
        logger.info("Sending SIGTERM to worker...")
        proc.terminate()
        try:
            proc.wait(timeout=5.0)
            logger.info("Worker cleanly shut down.")
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        log_file.close()


if __name__ == "__main__":
    asyncio.run(main())

