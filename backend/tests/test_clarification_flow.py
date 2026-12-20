"""Regression tests for universal clarification detection, zero-browser/zero-search pause, and same-task resumption."""
from __future__ import annotations

import asyncio
from unittest.mock import patch, AsyncMock
import pytest

from backend.schemas.task import build_intent_contract, TaskType
from backend.orchestration.task_runner import TaskRunner, TaskStatus
from backend.database.repository import TaskRepository
from backend.database.db import init_db
from backend.core.config import settings


@pytest.mark.parametrize("prompt,exp_type", [
    ("Find flights.", "travel_search"),
    ("Find hotels.", "hotel_search"),
    ("Find me a laptop.", "shopping"),
    ("What's the weather?", "weather"),
    ("Compare these.", "comparison"),
    ("Research something for me.", "research"),
    ("Mujhe ticket chahiye.", "travel_search"),
    ("Kal ka weather batao.", "weather"),
])
def test_all_eight_incomplete_prompts_require_clarification(prompt, exp_type):
    c = build_intent_contract(prompt)
    assert c["objective_type"] == exp_type
    assert c["needs_clarification"] is True
    assert c["clarification_question"]


@pytest.mark.asyncio
async def test_task_runner_clarification_zero_browser_zero_search(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "db_path", str(tmp_path / "clarify.db"))
    await init_db()

    tid = "task_clarify_001"
    goal = "Find flights."
    await TaskRepository.create_task(tid, goal, goal, TaskType.RESEARCH, user_id="local_user")

    with patch("backend.orchestration.task_runner.get_browser_manager") as mock_bm, \
         patch("backend.research.search_providers.SearchProviderManager.search_and_discover_sources", new=AsyncMock()) as mock_search:
        ctx = await asyncio.wait_for(TaskRunner(task_id=tid, instruction=goal).run(task_id=tid, goal=goal), timeout=15.0)

    mock_bm.assert_not_called()
    mock_search.assert_not_called()
    assert ctx.status == TaskStatus.AWAITING_CLARIFICATION
    assert ctx.extracted_data["deliverable"]["type"] == "clarification"
    assert "departure and destination" in ctx.extracted_data["deliverable"]["question"].lower()
    db_t = await TaskRepository.get_task(tid)
    assert db_t is not None
    assert db_t.status.value == "AWAITING_CLARIFICATION"
