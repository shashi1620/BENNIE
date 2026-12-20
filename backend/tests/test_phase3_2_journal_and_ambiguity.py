import asyncio
import json
import os
import subprocess
import sys
import time
import uuid
import pytest

from backend.celery_app.dispatcher import CeleryDispatcher
from backend.celery_app.tasks import execute_subtask_core
from backend.database.execution_journal import ExecutionJournalRepository
from backend.database.models import (
    ExecutionJournalDB,
    ExecutionState,
    InvalidStateTransitionError,
    validate_state_transition,
)
from backend.database.postgres import get_pg_session, is_postgres_available
from backend.memory.redis_memory import RedisWorkingMemory
from backend.tools.registry import ToolRegistry
from backend.bennie_mcp.config import MCPServerRegistry

EXTERNAL_COUNTER_LOG = "/tmp/bennie_external_durable_counter.json"


def reset_external_counter():
    if os.path.exists(EXTERNAL_COUNTER_LOG):
        os.remove(EXTERNAL_COUNTER_LOG)


def get_external_counter() -> int:
    if os.path.exists(EXTERNAL_COUNTER_LOG):
        try:
            with open(EXTERNAL_COUNTER_LOG, "r") as f:
                data = json.load(f)
                return data.get("counter", 0)
        except Exception:
            pass
    return 0


# -------------------------------------------------------------------------
# Test 1: Normal Successful Execution
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_01_normal_successful_execution():
    task_id = f"t1_{uuid.uuid4().hex[:6]}"
    sub_id = "s1"
    idem_key = f"idem_norm_{uuid.uuid4().hex[:6]}"

    payload = {
        "task_id": task_id,
        "subtask_id": sub_id,
        "user_id": "user_alpha",
        "tool_name": "mcp__local_tools__calculate",
        "specialist": "research_specialist",
        "parameters": {"expression": "200 + 40"},
    }

    res = await execute_subtask_core(payload, idempotency_key=idem_key, cleanup_mcp=True)
    assert res["success"] is True
    assert res["data"]["result"] == "240"

    # Verify Journal State
    rec = await ExecutionJournalRepository.get_journal_record(f"exec_{idem_key}", "user_alpha")
    assert rec is not None
    assert rec.status == ExecutionState.SUCCESS.value
    assert rec.attempt_number == 1
    assert "240" in rec.result_json


# -------------------------------------------------------------------------
# Test 2: Confirmed Failure Before External Execution
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_02_confirmed_failure_before_external_execution():
    task_id = f"t2_{uuid.uuid4().hex[:6]}"
    sub_id = "s2"
    idem_key = f"idem_fail_{uuid.uuid4().hex[:6]}"

    payload = {
        "task_id": task_id,
        "subtask_id": sub_id,
        "user_id": "user_alpha",
        "tool_name": "non_existent_tool_xyz",
        "specialist": "research_specialist",
        "parameters": {},
    }

    with pytest.raises(Exception):
        await execute_subtask_core(payload, idempotency_key=idem_key, cleanup_mcp=True)

    rec = await ExecutionJournalRepository.get_journal_record(f"exec_{idem_key}", "user_alpha")
    assert rec is not None
    assert rec.status == ExecutionState.FAILED_CONFIRMED.value


# -------------------------------------------------------------------------
# Test 3: Crash Before External Execution
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_03_crash_before_external_execution():
    logical_id = f"exec_crash_pre_{uuid.uuid4().hex[:6]}"
    user_id = "user_alpha"

    # Register intent (PREPARED)
    rec, created = await ExecutionJournalRepository.prepare_execution(
        logical_execution_id=logical_id,
        task_id="task_crash_pre",
        subtask_id="sub_pre",
        celery_task_id="c_pre",
        user_id=user_id,
        tool_name="mcp__local_tools__calculate",
        specialist="general",
        parameters_json="{}",
    )
    assert created is True
    assert rec.status == ExecutionState.PREPARED.value

    # Worker crashes before transitioning to IN_PROGRESS.
    # On recovery/retry, PREPARED is re-claimed and can transition to IN_PROGRESS.
    rec2, created2 = await ExecutionJournalRepository.prepare_execution(
        logical_execution_id=logical_id,
        task_id="task_crash_pre",
        subtask_id="sub_pre",
        celery_task_id="c_pre_retry",
        user_id=user_id,
        tool_name="mcp__local_tools__calculate",
        specialist="general",
        parameters_json="{}",
    )
    assert created2 is False
    assert rec2.status == ExecutionState.PREPARED.value

    # Transition to IN_PROGRESS cleanly
    updated = await ExecutionJournalRepository.transition_state(
        logical_id, user_id, ExecutionState.IN_PROGRESS
    )
    assert updated.status == ExecutionState.IN_PROGRESS.value


# -------------------------------------------------------------------------
# Test 4: Crash After External Side Effect But Before Result Caching
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_04_crash_after_external_side_effect_non_idempotent():
    reset_external_counter()
    logical_id = f"exec_gap_non_idem_{uuid.uuid4().hex[:6]}"
    user_id = "user_alpha"

    # Worker 1 registers intent and enters IN_PROGRESS
    rec, _ = await ExecutionJournalRepository.prepare_execution(
        logical_execution_id=logical_id,
        task_id="t_gap",
        subtask_id="s_gap",
        celery_task_id="c_gap_1",
        user_id=user_id,
        tool_name="mcp__local_tools__external_side_effect_action",
        specialist="research_specialist",
        parameters_json=json.dumps({"action_name": "charge_account"}),
        supports_token=False,
    )
    await ExecutionJournalRepository.transition_state(
        logical_id, user_id, ExecutionState.IN_PROGRESS, worker_id="worker_1"
    )

    # External side effect occurs
    with open(EXTERNAL_COUNTER_LOG, "w") as f:
        json.dump({"counter": 1, "executions": [{"action": "charge_account"}]}, f)

    # Worker 1 disappears without updating journal or Redis!
    # Worker 2 receives redelivery
    payload = {
        "task_id": "t_gap",
        "subtask_id": "s_gap",
        "user_id": user_id,
        "tool_name": "mcp__local_tools__external_side_effect_action",
        "specialist": "research_specialist",
        "parameters": {"action_name": "charge_account"},
    }

    res2 = await execute_subtask_core(
        payload,
        idempotency_key=logical_id.replace("exec_", ""),
        cleanup_mcp=True,
    )

    # Verification: Must NOT blindly re-execute!
    assert res2["success"] is False
    assert res2["status"] == "RECONCILIATION_REQUIRED"

    # Durable counter must remain 1 (no duplicate side effect!)
    assert get_external_counter() == 1

    # Journal must be in RECONCILIATION_REQUIRED
    rec_check = await ExecutionJournalRepository.get_journal_record(logical_id, user_id)
    assert rec_check.status == ExecutionState.RECONCILIATION_REQUIRED.value


# -------------------------------------------------------------------------
# Test 5: Crash After Result Caching But Before PostgreSQL Completion
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_05_crash_after_result_caching_recovery():
    task_id = f"t5_{uuid.uuid4().hex[:6]}"
    sub_id = "s5"
    idem_key = f"idem_cache_recov_{uuid.uuid4().hex[:6]}"
    logical_id = f"exec_{idem_key}"
    user_id = "user_alpha"

    # Simulate: result was already stored in Redis working memory
    wm = RedisWorkingMemory()
    await wm.store_subtask_output("idempotency", idem_key, {"result": "already_computed_999"})

    payload = {
        "task_id": task_id,
        "subtask_id": sub_id,
        "user_id": user_id,
        "tool_name": "mcp__local_tools__calculate",
        "specialist": "research_specialist",
        "parameters": {"expression": "900 + 99"},
    }

    # Worker executes redelivery
    res = await execute_subtask_core(payload, idempotency_key=idem_key, cleanup_mcp=True)
    assert res["success"] is True
    assert res["cached"] is True
    assert res["data"]["result"] == "already_computed_999"


# -------------------------------------------------------------------------
# Test 6: Redelivery of an Already Successful Operation
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_06_redelivery_of_already_successful_operation():
    task_id = f"t6_{uuid.uuid4().hex[:6]}"
    sub_id = "s6"
    idem_key = f"idem_succ_{uuid.uuid4().hex[:6]}"
    logical_id = f"exec_{idem_key}"
    user_id = "user_alpha"

    # Setup SUCCESS record in journal
    await ExecutionJournalRepository.prepare_execution(
        logical_execution_id=logical_id,
        task_id=task_id,
        subtask_id=sub_id,
        celery_task_id="c_prev",
        user_id=user_id,
        tool_name="mcp__local_tools__calculate",
        specialist="general",
        parameters_json="{}",
    )
    await ExecutionJournalRepository.transition_state(
        logical_id, user_id, ExecutionState.IN_PROGRESS
    )
    await ExecutionJournalRepository.transition_state(
        logical_id, user_id, ExecutionState.SUCCESS, result_json=json.dumps({"result": "42_cached"})
    )

    payload = {
        "task_id": task_id,
        "subtask_id": sub_id,
        "user_id": user_id,
        "tool_name": "mcp__local_tools__calculate",
        "specialist": "research_specialist",
        "parameters": {"expression": "10 * 4 + 2"},
    }

    res = await execute_subtask_core(payload, idempotency_key=idem_key, cleanup_mcp=True)
    assert res["success"] is True
    assert res["cached"] is True
    assert res["data"]["result"] == "42_cached"


# -------------------------------------------------------------------------
# Test 7: Concurrent Duplicate Task Delivery
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_07_concurrent_duplicate_task_delivery():
    logical_id = f"exec_conc_{uuid.uuid4().hex[:6]}"
    user_id = "user_alpha"

    # Simulate 5 concurrent workers attempting to claim the same execution intent
    tasks = [
        ExecutionJournalRepository.prepare_execution(
            logical_execution_id=logical_id,
            task_id="t_conc",
            subtask_id="s_conc",
            celery_task_id=f"c_{i}",
            user_id=user_id,
            tool_name="mcp__local_tools__calculate",
            specialist="general",
            parameters_json="{}",
            worker_id=f"worker_{i}",
        )
        for i in range(5)
    ]

    results = await asyncio.gather(*tasks)
    created_flags = [created for _, created in results]

    # Exactly ONE worker must have created=True; the other 4 get created=False
    assert created_flags.count(True) == 1
    assert created_flags.count(False) == 4


# -------------------------------------------------------------------------
# Test 8: Token-Based External Deduplication
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_08_token_based_external_deduplication():
    reset_external_counter()
    logical_id = f"exec_tok_dedup_{uuid.uuid4().hex[:6]}"
    user_id = "user_alpha"
    ext_token = f"tok_ext_{uuid.uuid4().hex[:8]}"

    # Prepare with token support
    await ExecutionJournalRepository.prepare_execution(
        logical_execution_id=logical_id,
        task_id="t_tok",
        subtask_id="s_tok",
        celery_task_id="c_tok_1",
        user_id=user_id,
        tool_name="mcp__local_tools__external_side_effect_action",
        specialist="research_specialist",
        parameters_json=json.dumps({"action_name": "pay_vendor", "idempotency_token": ext_token}),
        idempotency_token=ext_token,
        supports_token=True,
    )
    await ExecutionJournalRepository.transition_state(
        logical_id, user_id, ExecutionState.IN_PROGRESS
    )

    # External service executes with token
    with open(EXTERNAL_COUNTER_LOG, "w") as f:
        json.dump({
            "counter": 1,
            "executions": [{"action": "pay_vendor"}],
            "tokens": {ext_token: {"external_id": "rec_001"}}
        }, f)

    # Worker crashes! Redelivery occurs with same logical ID
    payload = {
        "task_id": "t_tok",
        "subtask_id": "s_tok",
        "user_id": user_id,
        "tool_name": "mcp__local_tools__external_side_effect_action",
        "specialist": "research_specialist",
        "parameters": {"action_name": "pay_vendor", "idempotency_token": ext_token},
    }

    res = await execute_subtask_core(
        payload, idempotency_key=logical_id.replace("exec_", ""), cleanup_mcp=True
    )

    assert res["success"] is True
    # Side effect was reconciled downstream, counter remains 1!
    assert get_external_counter() == 1


# -------------------------------------------------------------------------
# Test 9: External Status-Query Reconciliation
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_09_external_status_query_reconciliation():
    logical_id = f"exec_status_q_{uuid.uuid4().hex[:6]}"
    user_id = "user_alpha"

    # In flight execution record
    await ExecutionJournalRepository.prepare_execution(
        logical_execution_id=logical_id,
        task_id="t_sq",
        subtask_id="s_sq",
        celery_task_id="c_sq",
        user_id=user_id,
        tool_name="mcp__local_tools__external_side_effect_action",
        specialist="research_specialist",
        parameters_json="{}",
        supports_status_check=True,
    )
    await ExecutionJournalRepository.transition_state(
        logical_id, user_id, ExecutionState.IN_PROGRESS
    )

    # Worker disappeared -> marks UNKNOWN_EXTERNAL_STATE
    await ExecutionJournalRepository.transition_state(
        logical_id, user_id, ExecutionState.UNKNOWN_EXTERNAL_STATE
    )

    # Status check confirms previous execution succeeded externally!
    # Transition to RECONCILED with confirmation notes
    reconciled_rec = await ExecutionJournalRepository.transition_state(
        logical_id, user_id, ExecutionState.RECONCILED,
        reconciliation_notes="External status check confirmed operation was processed.",
    )
    assert reconciled_rec.status == ExecutionState.RECONCILED.value


# -------------------------------------------------------------------------
# Test 10: Non-Idempotent Operation with No Reconciliation Capability
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_10_non_idempotent_no_reconciliation_stops_retries():
    logical_id = f"exec_no_recov_{uuid.uuid4().hex[:6]}"
    user_id = "user_alpha"

    await ExecutionJournalRepository.prepare_execution(
        logical_execution_id=logical_id,
        task_id="t_norecov",
        subtask_id="s_norecov",
        celery_task_id="c_1",
        user_id=user_id,
        tool_name="mcp__local_tools__external_side_effect_action",
        specialist="research_specialist",
        parameters_json="{}",
        supports_token=False,
        supports_status_check=False,
    )
    await ExecutionJournalRepository.transition_state(
        logical_id, user_id, ExecutionState.IN_PROGRESS
    )

    payload = {
        "task_id": "t_norecov",
        "subtask_id": "s_norecov",
        "user_id": user_id,
        "tool_name": "mcp__local_tools__external_side_effect_action",
        "specialist": "research_specialist",
        "parameters": {"action_name": "dangerous_action"},
    }

    res = await execute_subtask_core(
        payload, idempotency_key=logical_id.replace("exec_", ""), cleanup_mcp=True
    )
    assert res["status"] == "RECONCILIATION_REQUIRED"
    assert "human reconciliation required" in res["error"].lower()


# -------------------------------------------------------------------------
# Test 11: Human Approval and Rejection
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_11_human_approval_and_rejection():
    logical_id = f"exec_human_{uuid.uuid4().hex[:6]}"
    user_id = "user_alpha"

    # Setup a task in RECONCILIATION_REQUIRED
    await ExecutionJournalRepository.prepare_execution(
        logical_execution_id=logical_id,
        task_id="t_human",
        subtask_id="s_human",
        celery_task_id="c_h",
        user_id=user_id,
        tool_name="mcp__local_tools__external_side_effect_action",
        specialist="general",
        parameters_json=json.dumps({"action": "wire_transfer"}),
    )
    await ExecutionJournalRepository.transition_state(
        logical_id, user_id, ExecutionState.IN_PROGRESS
    )
    await ExecutionJournalRepository.transition_state(
        logical_id, user_id, ExecutionState.UNKNOWN_EXTERNAL_STATE
    )
    await ExecutionJournalRepository.transition_state(
        logical_id, user_id, ExecutionState.RECONCILIATION_REQUIRED
    )

    # 1. Format context for human review
    context = await ExecutionJournalRepository.format_reconciliation_context(logical_id, user_id)
    assert context["logical_execution_id"] == logical_id
    assert context["last_status"] == ExecutionState.RECONCILIATION_REQUIRED.value
    assert "uncertainty_reason" in context

    # 2. Operator rejects retry -> transitions to CANCELLED
    rec_cancelled = await ExecutionJournalRepository.reconcile_with_human_decision(
        logical_id, user_id, decision="reject", operator_notes="Operator verified external failure, aborting."
    )
    assert rec_cancelled.status == ExecutionState.CANCELLED.value

    # 3. Test operator approval path on a new record
    logical_id_2 = f"exec_human_appr_{uuid.uuid4().hex[:6]}"
    await ExecutionJournalRepository.prepare_execution(
        logical_execution_id=logical_id_2,
        task_id="t_h2",
        subtask_id="s_h2",
        celery_task_id="c_h2",
        user_id=user_id,
        tool_name="mcp__local_tools__calculate",
        specialist="general",
        parameters_json="{}",
    )
    await ExecutionJournalRepository.transition_state(logical_id_2, user_id, ExecutionState.IN_PROGRESS)
    await ExecutionJournalRepository.transition_state(logical_id_2, user_id, ExecutionState.UNKNOWN_EXTERNAL_STATE)
    await ExecutionJournalRepository.transition_state(logical_id_2, user_id, ExecutionState.RECONCILIATION_REQUIRED)

    # Approve retry
    rec_approved = await ExecutionJournalRepository.reconcile_with_human_decision(
        logical_id_2, user_id, decision="approve_retry", operator_notes="Operator verified no side effect occurred, authorizing retry."
    )
    assert rec_approved.status == ExecutionState.PREPARED.value
    assert rec_approved.attempt_number == 2


# -------------------------------------------------------------------------
# Test 12: Invalid Execution State Transitions
# -------------------------------------------------------------------------
def test_12_invalid_execution_state_transitions():
    # SUCCESS is terminal: cannot transition back to IN_PROGRESS or PREPARED
    with pytest.raises(InvalidStateTransitionError):
        validate_state_transition(ExecutionState.SUCCESS, ExecutionState.IN_PROGRESS)

    with pytest.raises(InvalidStateTransitionError):
        validate_state_transition(ExecutionState.SUCCESS, ExecutionState.PREPARED)

    # CANCELLED cannot transition to SUCCESS
    with pytest.raises(InvalidStateTransitionError):
        validate_state_transition(ExecutionState.CANCELLED, ExecutionState.SUCCESS)

    # PREPARED cannot jump directly to SUCCESS without IN_PROGRESS
    with pytest.raises(InvalidStateTransitionError):
        validate_state_transition(ExecutionState.PREPARED, ExecutionState.SUCCESS)


# -------------------------------------------------------------------------
# Test 13: Cross-User Execution Record Access Prevention
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_13_cross_user_execution_record_access_prevention():
    logical_id = f"exec_user_isol_{uuid.uuid4().hex[:6]}"

    # User A creates record
    await ExecutionJournalRepository.prepare_execution(
        logical_execution_id=logical_id,
        task_id="t_isol",
        subtask_id="s_isol",
        celery_task_id="c_isol",
        user_id="user_alice",
        tool_name="mcp__local_tools__calculate",
        specialist="general",
        parameters_json="{}",
    )

    # User B attempts to access User A's record -> PermissionError
    with pytest.raises(PermissionError):
        await ExecutionJournalRepository.get_journal_record(logical_id, user_id="user_bob")

    # User B attempts to claim or re-prepare User A's logical ID -> PermissionError
    with pytest.raises(PermissionError):
        await ExecutionJournalRepository.prepare_execution(
            logical_execution_id=logical_id,
            task_id="t_isol_evil",
            subtask_id="s_isol_evil",
            celery_task_id="c_evil",
            user_id="user_bob",
            tool_name="mcp__local_tools__calculate",
            specialist="general",
            parameters_json="{}",
        )

    # User B attempts to transition User A's record -> PermissionError
    with pytest.raises(PermissionError):
        await ExecutionJournalRepository.transition_state(
            logical_id, user_id="user_bob", target_state=ExecutionState.CANCELLED
        )


# =========================================================================
# Targeted Phase 3.2 Tests: Authority, Tokens, and Reconciliation
# =========================================================================

# -------------------------------------------------------------------------
# Test 14: Empty Token with Unsupported Tool
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_14_empty_token_with_unsupported_tool():
    reset_external_counter()
    logical_id = f"exec_t14_{uuid.uuid4().hex[:6]}"
    user_id = "user_alpha"

    tool = ToolRegistry.get_instance().get_tool("mcp__local_tools__external_side_effect_action")
    if tool:
        tool.supports_idempotency_token = False
        tool.supports_status_check = False

    payload = {
        "task_id": "t14",
        "subtask_id": "s14",
        "user_id": user_id,
        "tool_name": "mcp__local_tools__external_side_effect_action",
        "specialist": "research_specialist",
        "parameters": {
            "action_name": "action_t14",
            "idempotency_token": "",  # Caller passes empty string token
        },
    }

    res = await execute_subtask_core(
        payload, idempotency_key=logical_id.replace("exec_", ""), cleanup_mcp=True
    )
    assert res["success"] is True

    # Verify journal: no synthetic token generated, supports_token is False
    rec = await ExecutionJournalRepository.get_journal_record(logical_id, user_id)
    assert rec.supports_token is False
    assert rec.idempotency_token is None


# -------------------------------------------------------------------------
# Test 15: Missing Token with Unsupported Tool
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_15_missing_token_with_unsupported_tool():
    reset_external_counter()
    logical_id = f"exec_t15_{uuid.uuid4().hex[:6]}"
    user_id = "user_alpha"

    tool = ToolRegistry.get_instance().get_tool("mcp__local_tools__external_side_effect_action")
    if tool:
        tool.supports_idempotency_token = False
        tool.supports_status_check = False

    payload = {
        "task_id": "t15",
        "subtask_id": "s15",
        "user_id": user_id,
        "tool_name": "mcp__local_tools__external_side_effect_action",
        "specialist": "research_specialist",
        "parameters": {
            "action_name": "action_t15",
            # No token parameter at all
        },
    }

    res = await execute_subtask_core(
        payload, idempotency_key=logical_id.replace("exec_", ""), cleanup_mcp=True
    )
    assert res["success"] is True

    rec = await ExecutionJournalRepository.get_journal_record(logical_id, user_id)
    assert rec.supports_token is False
    assert rec.idempotency_token is None


# -------------------------------------------------------------------------
# Test 16: Caller Falsely Declares Token Support
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_16_caller_falsely_declares_token_support():
    reset_external_counter()
    logical_id = f"exec_t16_{uuid.uuid4().hex[:6]}"
    user_id = "user_alpha"

    tool = ToolRegistry.get_instance().get_tool("mcp__local_tools__external_side_effect_action")
    if tool:
        tool.supports_idempotency_token = False
        tool.supports_status_check = False

    payload = {
        "task_id": "t16",
        "subtask_id": "s16",
        "user_id": user_id,
        "tool_name": "mcp__local_tools__external_side_effect_action",
        "specialist": "research_specialist",
        "supports_token": True,  # False caller declaration
        "supports_idempotency_token": True,  # False caller declaration
        "parameters": {
            "action_name": "action_t16",
            "idempotency_token": "fraudulent_token_999",
            "supports_token": True,
        },
    }

    res = await execute_subtask_core(
        payload, idempotency_key=logical_id.replace("exec_", ""), cleanup_mcp=True
    )
    assert res["success"] is True

    # Bennie trusts only the registered tool definition: supports_token must remain False!
    rec = await ExecutionJournalRepository.get_journal_record(logical_id, user_id)
    assert rec.supports_token is False
    assert rec.idempotency_token is None


# -------------------------------------------------------------------------
# Test 17: Registered Tool Supports Tokens But Caller Supplies None
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_17_registered_tool_supports_tokens_caller_supplies_none():
    reset_external_counter()
    logical_id = f"exec_t17_{uuid.uuid4().hex[:6]}"
    user_id = "user_alpha"

    server_cfg = MCPServerRegistry.get_instance().get_server("local_tools")
    if server_cfg:
        server_cfg.idempotency_token_tools.add("external_side_effect_action")

    tool = ToolRegistry.get_instance().get_tool("mcp__local_tools__external_side_effect_action")
    if tool:
        tool.supports_idempotency_token = True

    try:
        payload = {
            "task_id": "t17",
            "subtask_id": "s17",
            "user_id": user_id,
            "tool_name": "mcp__local_tools__external_side_effect_action",
            "specialist": "research_specialist",
            "parameters": {
                "action_name": "action_t17",
            },
        }

        res = await execute_subtask_core(
            payload, idempotency_key=logical_id.replace("exec_", ""), cleanup_mcp=True
        )
        assert res["success"] is True

        # Bennie deterministically generates and persists stable token
        rec = await ExecutionJournalRepository.get_journal_record(logical_id, user_id)
        assert rec.supports_token is True
        assert rec.idempotency_token == f"tok_{logical_id}"
    finally:
        if server_cfg:
            server_cfg.idempotency_token_tools.discard("external_side_effect_action")
        if tool:
            tool.supports_idempotency_token = False


# -------------------------------------------------------------------------
# Test 18: Registered Tool Supports Tokens and Caller Supplies Valid Token
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_18_registered_tool_supports_tokens_caller_supplies_valid_token():
    reset_external_counter()
    logical_id = f"exec_t18_{uuid.uuid4().hex[:6]}"
    user_id = "user_alpha"
    valid_token = f"caller_tok_{uuid.uuid4().hex[:8]}"

    server_cfg = MCPServerRegistry.get_instance().get_server("local_tools")
    if server_cfg:
        server_cfg.idempotency_token_tools.add("external_side_effect_action")

    tool = ToolRegistry.get_instance().get_tool("mcp__local_tools__external_side_effect_action")
    if tool:
        tool.supports_idempotency_token = True

    try:
        payload = {
            "task_id": "t18",
            "subtask_id": "s18",
            "user_id": user_id,
            "tool_name": "mcp__local_tools__external_side_effect_action",
            "specialist": "research_specialist",
            "parameters": {
                "action_name": "action_t18",
                "idempotency_token": valid_token,
            },
        }

        res = await execute_subtask_core(
            payload, idempotency_key=logical_id.replace("exec_", ""), cleanup_mcp=True
        )
        assert res["success"] is True

        rec = await ExecutionJournalRepository.get_journal_record(logical_id, user_id)
        assert rec.supports_token is True
        assert rec.idempotency_token == valid_token
    finally:
        if server_cfg:
            server_cfg.idempotency_token_tools.discard("external_side_effect_action")
        if tool:
            tool.supports_idempotency_token = False


# -------------------------------------------------------------------------
# Test 19: Stable Token Reuse After Worker Crash
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_19_stable_token_reuse_after_worker_crash():
    reset_external_counter()
    logical_id = f"exec_t19_{uuid.uuid4().hex[:6]}"
    user_id = "user_alpha"
    stable_token = f"stable_tok_{uuid.uuid4().hex[:8]}"

    tool = ToolRegistry.get_instance().get_tool("mcp__local_tools__external_side_effect_action")
    if tool:
        tool.supports_idempotency_token = True

    try:
        # Worker 1 registers intent and enters IN_PROGRESS with stable token
        rec, _ = await ExecutionJournalRepository.prepare_execution(
            logical_execution_id=logical_id,
            task_id="t19",
            subtask_id="s19",
            celery_task_id="c19_w1",
            user_id=user_id,
            tool_name="mcp__local_tools__external_side_effect_action",
            specialist="research_specialist",
            parameters_json=json.dumps({"action_name": "action_t19", "idempotency_token": stable_token}),
            idempotency_token=stable_token,
            supports_token=True,
            worker_id="worker_1",
        )
        await ExecutionJournalRepository.transition_state(
            logical_id, user_id, ExecutionState.IN_PROGRESS, worker_id="worker_1"
        )

        # External side effect occurs with stable token
        with open(EXTERNAL_COUNTER_LOG, "w") as f:
            json.dump({
                "counter": 1,
                "executions": [{"action_name": "action_t19", "idempotency_token": stable_token, "external_id": "ext_19"}],
                "tokens": {stable_token: {"external_id": "ext_19"}},
            }, f)

        # Worker 2 redelivery receives payload (even if caller token is omitted or changed)
        payload_w2 = {
            "task_id": "t19",
            "subtask_id": "s19",
            "user_id": user_id,
            "tool_name": "mcp__local_tools__external_side_effect_action",
            "specialist": "research_specialist",
            "parameters": {"action_name": "action_t19"},
        }

        res2 = await execute_subtask_core(
            payload_w2, idempotency_key=logical_id.replace("exec_", ""), cleanup_mcp=True
        )

        assert res2["success"] is True
        assert get_external_counter() == 1  # Not duplicated!
        assert payload_w2["parameters"]["idempotency_token"] == stable_token  # Reused exact token
    finally:
        if tool:
            tool.supports_idempotency_token = False


# -------------------------------------------------------------------------
# Test 20: Non-Idempotent Tool Crash and Redelivery
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_20_non_idempotent_tool_crash_and_redelivery():
    reset_external_counter()
    logical_id = f"exec_t20_{uuid.uuid4().hex[:6]}"
    user_id = "user_alpha"

    tool = ToolRegistry.get_instance().get_tool("mcp__local_tools__external_side_effect_action")
    if tool:
        tool.supports_idempotency_token = False
        tool.supports_status_check = False

    # Worker 1 registers non-idempotent intent
    rec, _ = await ExecutionJournalRepository.prepare_execution(
        logical_execution_id=logical_id,
        task_id="t20",
        subtask_id="s20",
        celery_task_id="c20_w1",
        user_id=user_id,
        tool_name="mcp__local_tools__external_side_effect_action",
        specialist="research_specialist",
        parameters_json=json.dumps({"action_name": "action_t20"}),
        supports_token=False,
        supports_status_check=False,
        worker_id="worker_1",
    )
    await ExecutionJournalRepository.transition_state(
        logical_id, user_id, ExecutionState.IN_PROGRESS, worker_id="worker_1"
    )

    # External side effect executed
    with open(EXTERNAL_COUNTER_LOG, "w") as f:
        json.dump({"counter": 1, "executions": [{"action_name": "action_t20"}], "tokens": {}}, f)

    # Worker 2 redelivery
    payload_w2 = {
        "task_id": "t20",
        "subtask_id": "s20",
        "user_id": user_id,
        "tool_name": "mcp__local_tools__external_side_effect_action",
        "specialist": "research_specialist",
        "parameters": {"action_name": "action_t20"},
    }

    res2 = await execute_subtask_core(
        payload_w2, idempotency_key=logical_id.replace("exec_", ""), cleanup_mcp=True
    )

    assert res2["success"] is False
    assert res2["status"] == "RECONCILIATION_REQUIRED"
    assert get_external_counter() == 1  # No second execution!

    rec_check = await ExecutionJournalRepository.get_journal_record(logical_id, user_id)
    assert rec_check.status == ExecutionState.RECONCILIATION_REQUIRED.value


# -------------------------------------------------------------------------
# Test 21: Status-Query Reconciliation
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_21_status_query_reconciliation():
    reset_external_counter()
    logical_id = f"exec_t21_{uuid.uuid4().hex[:6]}"
    user_id = "user_alpha"

    server_cfg = MCPServerRegistry.get_instance().get_server("local_tools")
    if server_cfg:
        server_cfg.status_check_tools.add("external_side_effect_action")

    tool = ToolRegistry.get_instance().get_tool("mcp__local_tools__external_side_effect_action")
    if tool:
        tool.supports_idempotency_token = False
        tool.supports_status_check = True

    try:
        rec, _ = await ExecutionJournalRepository.prepare_execution(
            logical_execution_id=logical_id,
            task_id="t21",
            subtask_id="s21",
            celery_task_id="c21_w1",
            user_id=user_id,
            tool_name="mcp__local_tools__external_side_effect_action",
            specialist="research_specialist",
            parameters_json=json.dumps({"action_name": "action_t21"}),
            supports_token=False,
            supports_status_check=True,
            worker_id="worker_1",
        )
        await ExecutionJournalRepository.transition_state(
            logical_id, user_id, ExecutionState.IN_PROGRESS, worker_id="worker_1"
        )

        # Worker 1 crashed, but external action was completed
        with open(EXTERNAL_COUNTER_LOG, "w") as f:
            json.dump({
                "counter": 1,
                "executions": [{"action_name": "action_t21", "external_id": "ext_rec_21"}],
                "tokens": {},
            }, f)

        # Worker 2 redelivery: queries status and confirms execution
        payload_w2 = {
            "task_id": "t21",
            "subtask_id": "s21",
            "user_id": user_id,
            "tool_name": "mcp__local_tools__external_side_effect_action",
            "specialist": "research_specialist",
            "parameters": {"action_name": "action_t21"},
        }

        res2 = await execute_subtask_core(
            payload_w2, idempotency_key=logical_id.replace("exec_", ""), cleanup_mcp=True
        )

        assert res2["success"] is True
        assert res2["reconciled"] is True
        assert res2["status"] == "RECONCILED"
        assert get_external_counter() == 1  # Not repeated!
    finally:
        if server_cfg:
            server_cfg.status_check_tools.discard("external_side_effect_action")
        if tool:
            tool.supports_status_check = False


# -------------------------------------------------------------------------
# Test 22: Cross-User Access Protection
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_22_cross_user_access_protection():
    logical_id = f"exec_t22_{uuid.uuid4().hex[:6]}"

    # User Alice prepares execution
    await ExecutionJournalRepository.prepare_execution(
        logical_execution_id=logical_id,
        task_id="t22_alice",
        subtask_id="s22_alice",
        celery_task_id="c22_alice",
        user_id="user_alice",
        tool_name="mcp__local_tools__calculate",
        specialist="general",
        parameters_json="{}",
    )

    # User Bob tries to execute with Alice's logical execution ID -> PermissionError
    payload_bob = {
        "task_id": "t22_bob",
        "subtask_id": "s22_bob",
        "user_id": "user_bob",
        "tool_name": "mcp__local_tools__calculate",
        "specialist": "general",
        "parameters": {"expression": "2 + 2"},
    }

    with pytest.raises(PermissionError):
        await execute_subtask_core(
            payload_bob, idempotency_key=logical_id.replace("exec_", ""), cleanup_mcp=True
        )


# -------------------------------------------------------------------------
# Test 23: Concurrent Duplicate Delivery
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_23_concurrent_duplicate_delivery():
    task_id = f"t23_{uuid.uuid4().hex[:6]}"
    idem_key = f"idem_t23_{uuid.uuid4().hex[:6]}"
    user_id = "user_alpha"

    payload = {
        "task_id": task_id,
        "subtask_id": "s23",
        "user_id": user_id,
        "tool_name": "mcp__local_tools__calculate",
        "specialist": "research_specialist",
        "parameters": {"expression": "77 * 3"},
    }

    # Simulate concurrent delivery by launching two executions concurrently
    from backend.bennie_mcp.manager import MCPManager
    try:
        res1, res2 = await asyncio.gather(
            execute_subtask_core(dict(payload), idempotency_key=idem_key, celery_task_id="c_conc_1", cleanup_mcp=False),
            execute_subtask_core(dict(payload), idempotency_key=idem_key, celery_task_id="c_conc_2", cleanup_mcp=False),
        )

        assert res1["success"] is True
        assert res2["success"] is True
        # Exactly one executed and the other returned cached
        assert (res1.get("cached") is True) or (res2.get("cached") is True)
    finally:
        await MCPManager.get_instance().shutdown(timeout=4.0)


