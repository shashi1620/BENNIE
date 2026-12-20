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
from backend.database.models import ToolExecutionDB, ExecutionJournalDB
from backend.database.execution_journal import ExecutionJournalRepository
from backend.mcp.config import MCPServerRegistry
from backend.tools.registry import ToolRegistry
from sqlalchemy import select

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("gap_test")

EXTERNAL_LOG = "/tmp/bennie_external_durable_counter.json"


def reset_external_state():
    if os.path.exists(EXTERNAL_LOG):
        os.remove(EXTERNAL_LOG)


def read_external_state() -> dict:
    if os.path.exists(EXTERNAL_LOG):
        with open(EXTERNAL_LOG, "r") as f:
            return json.load(f)
    return {"counter": 0, "executions": [], "tokens": {}}


async def run_gap_test_without_token():
    logger.info("=== GAP TEST A: NON-IDEMPOTENT OPERATION (NO EXTERNAL TOKEN) ===")
    reset_external_state()

    env = os.environ.copy()
    env["PYTHONPATH"] = os.path.abspath(".")
    env["BENNIE_TOKEN_TOOLS"] = ""
    env["BENNIE_STATUS_CHECK_TOOLS"] = ""

    server_cfg = MCPServerRegistry.get_instance().get_server("local_tools")
    if server_cfg:
        server_cfg.idempotency_token_tools.clear()
        server_cfg.status_check_tools.clear()
    tool = ToolRegistry.get_instance().get_tool("mcp__local_tools__external_side_effect_action")
    if tool:
        tool.supports_idempotency_token = False
        tool.supports_status_check = False

    w1_name = f"gap_w1_{uuid.uuid4().hex[:4]}@localhost"
    w1_log = open("/tmp/gap_w1.log", "w")
    w1 = subprocess.Popen(
        [sys.executable, "-m", "celery", "-A", "backend.celery_app.app", "worker", "--pool=threads", "--concurrency=1", "-l", "info", "-n", w1_name],
        stdout=w1_log, stderr=subprocess.STDOUT, text=True, env=env,
    )
    logger.info(f"Worker 1 started with PID={w1.pid}")

    try:
        insp = celery_app.control.inspect(timeout=0.5)
        for _ in range(30):
            await asyncio.sleep(0.3)
            if insp.ping():
                break

        dispatcher = CeleryDispatcher()
        task_id = f"gap_task_{uuid.uuid4().hex[:6]}"
        subtask_id = "gap_sub_1"
        bennie_idem_key = f"bennie_key_{uuid.uuid4().hex[:6]}"

        # Scenario A payload: genuinely non-idempotent operation.
        # No idempotency_token parameter is supplied.
        payload = {
            "task_id": task_id,
            "subtask_id": subtask_id,
            "tool_name": "mcp__local_tools__external_side_effect_action",
            "specialist": "research_specialist",
            "parameters": {
                "action_name": "transfer_funds",
                "crash_worker_after_side_effect": True,  # Injected crash immediately after external execution
                "worker_pid": w1.pid,
            },
        }

        # 1. Dispatch through real Celery worker
        c_task_id = dispatcher.dispatch_subtask(payload, idempotency_key=bennie_idem_key)
        logger.info(f"Dispatched task: {c_task_id}")

        # 2. Wait for Worker 1 to crash from injected crash point
        w1_exit = None
        for _ in range(30):
            await asyncio.sleep(0.2)
            if w1.poll() is not None:
                w1_exit = w1.returncode
                break

        logger.info(f"Worker 1 terminated by injected crash: exit_code={w1_exit}")
        assert w1_exit is not None, "Worker 1 did not crash as expected"

        # 3. Inspect durable state immediately after crash
        ext_state_after_crash = read_external_state()
        count_after_crash = ext_state_after_crash.get("counter", 0)
        logger.info(f"Durable external execution count immediately after crash: {count_after_crash}")
        assert count_after_crash == 1, "Expected external side effect to have executed exactly once before crash"

        # Check Redis idempotency state: Bennie never received it
        r0 = redis.Redis.from_url("redis://localhost:6379/0")
        redis_cached = r0.get(f"bennie:task:idempotency:subtask:{bennie_idem_key}")
        logger.info(f"Redis idempotency key state after crash: {redis_cached}")

        # Check PostgreSQL state: Bennie never recorded it
        pg_records_count = 0
        if await is_postgres_available():
            async with get_pg_session() as session:
                stmt = select(ToolExecutionDB).where(ToolExecutionDB.celery_task_id == c_task_id)
                db_res = await session.execute(stmt)
                pg_records = list(db_res.scalars().all())
                pg_records_count = len(pg_records)
        logger.info(f"PostgreSQL tool_executions records after crash: {pg_records_count}")

        # 4. Start Worker 2 to demonstrate Celery redelivery
        logger.info("Starting Worker 2 to process Celery redelivery...")
        w2_name = f"gap_w2_{uuid.uuid4().hex[:4]}@localhost"
        w2_log = open("/tmp/gap_w2.log", "w")
        w2 = subprocess.Popen(
            [sys.executable, "-m", "celery", "-A", "backend.celery_app.app", "worker", "--pool=threads", "--concurrency=1", "-l", "info", "-n", w2_name],
            stdout=w2_log, stderr=subprocess.STDOUT, text=True, env=env,
        )

        insp2 = celery_app.control.inspect(timeout=0.5)
        for _ in range(30):
            await asyncio.sleep(0.3)
            if insp2.ping():
                break

        # Redeliver task (Celery acks_late redelivery / retry)
        payload_redeliv = {
            "task_id": task_id,
            "subtask_id": subtask_id,
            "tool_name": "mcp__local_tools__external_side_effect_action",
            "specialist": "research_specialist",
            "parameters": {
                "action_name": "transfer_funds",
                "crash_worker_after_side_effect": False,
                "worker_pid": 0,
            },
        }
        c_redeliv_id = dispatcher.dispatch_subtask(payload_redeliv, idempotency_key=bennie_idem_key)
        res2 = await dispatcher.wait_for_subtask(c_redeliv_id, timeout=15.0)
        logger.info(f"Worker 2 result on redelivery: {res2}")

        # 5. Inspect external durable counter after Worker 2 completion
        ext_state_final = read_external_state()
        count_final = ext_state_final.get("counter", 0)
        logger.info(f"Durable external execution count after Worker 2: {count_final}")

        w2.terminate()
        try:
            w2.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            w2.kill()
            w2.wait()
        w2_log.close()

        # Strict Scenario A Assertions
        assert count_final == 1, f"Expected counter to remain exactly 1, but got {count_final}!"
        assert res2.get("status") == "RECONCILIATION_REQUIRED", f"Expected RECONCILIATION_REQUIRED, got {res2.get('status')}"
        assert res2.get("success") is False, "Expected success=False on halted redelivery"
        assert ext_state_final.get("tokens") == {}, f"Expected no tokens recorded, but found {ext_state_final.get('tokens')}"

        journal_status = None
        if await is_postgres_available():
            rec_a = await ExecutionJournalRepository.get_journal_record(f"exec_{bennie_idem_key}", "local_user")
            if rec_a:
                journal_status = rec_a.status
                assert rec_a.status == "RECONCILIATION_REQUIRED", f"Expected journal status RECONCILIATION_REQUIRED, got {rec_a.status}"
                assert rec_a.supports_token is False, "Expected supports_token=False in journal"
                assert rec_a.idempotency_token is None, f"Expected idempotency_token=None, got {rec_a.idempotency_token}"

        return {
            "test": "GAP_TEST_A_WITHOUT_TOKEN",
            "crash_point": "Immediate SIGKILL in MCP subprocess after writing external durable record, before worker loop receives result",
            "count_after_crash": count_after_crash,
            "count_after_redelivery": count_final,
            "duplicate_executed": (count_final > count_after_crash),
            "redis_cached_after_crash": bool(redis_cached),
            "pg_records_after_crash": pg_records_count,
            "final_status": res2.get("status"),
            "journal_status": journal_status,
            "tokens_recorded": ext_state_final.get("tokens"),
        }

    finally:
        w1_log.close()
        try:
            w1.kill()
        except Exception:
            pass
            pass


async def run_gap_test_with_token():
    logger.info("=== GAP TEST B: TOKEN-IDEMPOTENT OPERATION (WITH EXTERNAL TOKEN) ===")
    reset_external_state()

    env = os.environ.copy()
    env["PYTHONPATH"] = os.path.abspath(".")
    env["BENNIE_TOKEN_TOOLS"] = "external_side_effect_action"

    server_cfg = MCPServerRegistry.get_instance().get_server("local_tools")
    if server_cfg:
        server_cfg.idempotency_token_tools.add("external_side_effect_action")
    tool = ToolRegistry.get_instance().get_tool("mcp__local_tools__external_side_effect_action")
    if tool:
        tool.supports_idempotency_token = True

    w1_name = f"gap_b_w1_{uuid.uuid4().hex[:4]}@localhost"
    w1_log = open("/tmp/gap_b_w1.log", "w")
    w1 = subprocess.Popen(
        [sys.executable, "-m", "celery", "-A", "backend.celery_app.app", "worker", "--pool=threads", "--concurrency=1", "-l", "info", "-n", w1_name],
        stdout=w1_log, stderr=subprocess.STDOUT, text=True, env=env,
    )
    logger.info(f"Worker 1 started with PID={w1.pid}")

    try:
        insp = celery_app.control.inspect(timeout=0.5)
        for _ in range(30):
            await asyncio.sleep(0.3)
            if insp.ping():
                break

        dispatcher = CeleryDispatcher()
        task_id = f"gap_b_task_{uuid.uuid4().hex[:6]}"
        subtask_id = "gap_b_sub_1"
        bennie_idem_key = f"bennie_b_key_{uuid.uuid4().hex[:6]}"
        external_token = f"ext_tok_{uuid.uuid4().hex[:8]}"

        payload = {
            "task_id": task_id,
            "subtask_id": subtask_id,
            "tool_name": "mcp__local_tools__external_side_effect_action",
            "specialist": "research_specialist",
            "parameters": {
                "action_name": "payout_partner",
                "idempotency_token": external_token,  # External idempotency token provided!
                "crash_worker_after_side_effect": True,
                "worker_pid": w1.pid,
            },
        }

        # 1. Dispatch
        c_task_id = dispatcher.dispatch_subtask(payload, idempotency_key=bennie_idem_key)
        logger.info(f"Dispatched task: {c_task_id} with external_token: {external_token}")

        # 2. Wait for Worker 1 to crash from injected crash point
        w1_exit = None
        for _ in range(30):
            await asyncio.sleep(0.2)
            if w1.poll() is not None:
                w1_exit = w1.returncode
                break

        logger.info(f"Worker 1 terminated by injected crash: exit_code={w1_exit}")
        assert w1_exit is not None, "Worker 1 did not crash as expected"

        # 3. Inspect durable state immediately after crash
        ext_state_after_crash = read_external_state()
        count_after_crash = ext_state_after_crash.get("counter", 0)
        logger.info(f"Durable external execution count immediately after crash: {count_after_crash}")
        assert count_after_crash == 1

        # 4. Start Worker 2 for redelivery with same external token
        w2_name = f"gap_b_w2_{uuid.uuid4().hex[:4]}@localhost"
        w2_log = open("/tmp/gap_b_w2.log", "w")
        w2 = subprocess.Popen(
            [sys.executable, "-m", "celery", "-A", "backend.celery_app.app", "worker", "--pool=threads", "--concurrency=1", "-l", "info", "-n", w2_name],
            stdout=w2_log, stderr=subprocess.STDOUT, text=True, env=env,
        )

        insp2 = celery_app.control.inspect(timeout=0.5)
        for _ in range(30):
            await asyncio.sleep(0.3)
            if insp2.ping():
                break

        payload_redeliv = {
            "task_id": task_id,
            "subtask_id": subtask_id,
            "tool_name": "mcp__local_tools__external_side_effect_action",
            "specialist": "research_specialist",
            "parameters": {
                "action_name": "payout_partner",
                "idempotency_token": external_token,  # Same external token
                "crash_worker_after_side_effect": False,
                "worker_pid": 0,
            },
        }
        c_redeliv_id = dispatcher.dispatch_subtask(payload_redeliv, idempotency_key=bennie_idem_key)
        res2 = await dispatcher.wait_for_subtask(c_redeliv_id, timeout=15.0)
        logger.info(f"Worker 2 result with external token: {res2}")

        ext_state_final = read_external_state()
        count_final = ext_state_final.get("counter", 0)
        logger.info(f"Durable external execution count after Worker 2: {count_final}")

        w2.terminate()
        try:
            w2.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            w2.kill()
            w2.wait()
        w2_log.close()

        # Strict Scenario B Assertions
        assert count_final == 1, f"Expected counter to remain 1, got {count_final}!"
        assert res2.get("success") is True, f"Expected success=True on redelivery, got {res2}"
        downstream_data = res2.get("data", {})
        if isinstance(downstream_data, dict) and isinstance(downstream_data.get("result"), str):
            try:
                downstream_data = json.loads(downstream_data["result"])
            except Exception:
                pass
        downstream_status = downstream_data.get("status") if isinstance(downstream_data, dict) else None
        assert downstream_status == "RECONCILED", f"Expected downstream RECONCILED, got {downstream_status}"

        journal_status = None
        if await is_postgres_available():
            rec_b = await ExecutionJournalRepository.get_journal_record(f"exec_{bennie_idem_key}", "local_user")
            if rec_b:
                journal_status = rec_b.status
                assert rec_b.status in ("SUCCESS", "RECONCILED"), f"Expected SUCCESS or RECONCILED, got {rec_b.status}"
                assert rec_b.supports_token is True, "Expected supports_token=True in journal"
                assert rec_b.idempotency_token == external_token, f"Expected token {external_token}, got {rec_b.idempotency_token}"

        return {
            "test": "GAP_TEST_B_WITH_TOKEN",
            "crash_point": "Immediate SIGKILL in MCP subprocess after writing external durable record, before worker loop receives result",
            "count_after_crash": count_after_crash,
            "count_after_redelivery": count_final,
            "duplicate_executed": (count_final > count_after_crash),
            "reconciliation_status": downstream_status,
            "final_status": res2.get("status"),
            "journal_status": journal_status,
        }

    finally:
        w1_log.close()
        try:
            w1.kill()
        except Exception:
            pass
            pass


async def main():
    logger.info("STARTING PHASE 3.1 FINAL IDEMPOTENCY GAP TEST SUITE")
    res_a = await run_gap_test_without_token()
    res_b = await run_gap_test_with_token()

    print("\n================== GAP TEST RESULTS ==================")
    print(json.dumps({"test_a_non_idempotent": res_a, "test_b_token_idempotent": res_b}, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
