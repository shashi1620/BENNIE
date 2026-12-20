import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
import aiosqlite
import pytest
from httpx import AsyncClient, ASGITransport

from backend.automations.conditions import ConditionEvaluator
from backend.automations.repository import AutomationRepository, NotificationRepository
from backend.automations.scheduler import AutomationScheduler
from backend.core.config import settings
from backend.database.db import init_db
from backend.database.repository import TaskRepository
from backend.execution.browser import BrowserManager
from backend.execution.primitives import BrowserPrimitives
from backend.grounding.grounder import GroundingResolver
from backend.main import app
from backend.models.provider import BaseModelProvider, LocalHeuristicProvider, ModelDecision
from backend.models.router import ModelRouter
from backend.perception.dom_extractor import DOMExtractor
from backend.schemas.action import ActionTarget
from backend.schemas.enums import ActionType, TaskStatus
from backend.schemas.observation import DOMElement


class _FailingPrimaryProvider(BaseModelProvider):
    model_name = "broken_primary_test"

    async def decide_next_action(self, **kwargs) -> ModelDecision:
        raise RuntimeError("Simulated primary timeout")


@pytest.mark.asyncio
async def test_phase8_model_router_fallback_and_circuit_breaker():
    router = ModelRouter(primary=_FailingPrimaryProvider(), fallback=LocalHeuristicProvider(), circuit_failure_threshold=2)
    assert router.circuit_open is False

    # First two failures trigger fallback AND open circuit breaker
    dec1 = await router.decide_next_action("Extract page", "https://example.com", "", [], step_index=1)
    assert dec1.action == ActionType.EXTRACT_TEXT
    assert router.consecutive_primary_failures == 1

    dec2 = await router.decide_next_action("Extract page", "https://example.com", "", [], step_index=1)
    assert dec2.action == ActionType.EXTRACT_TEXT
    assert router.circuit_open is True
    assert router.stats["fallbacks_triggered"] == 2

    # Policy switching keeps original primary & fallback selectable
    st = router.configure(policy="fallback_only")
    assert st["policy"] == "fallback_only"
    st2 = router.configure(policy="auto", reset_circuit=True)
    assert st2["circuit_open"] is False


def test_phase8_condition_evaluator_rules():
    ok, _ = ConditionEvaluator.evaluate({"type": "text_contains", "value": "In Stock"}, "Book In Stock at £12.50")
    assert ok is True

    bad, _ = ConditionEvaluator.evaluate({"type": "text_not_contains", "value": "Out of stock"}, "Item Out of stock")
    assert bad is False

    chg1, _ = ConditionEvaluator.evaluate({"type": "changed_from_previous"}, "Price £25.00", "Price £30.00")
    assert chg1 is True
    chg2, _ = ConditionEvaluator.evaluate({"type": "changed_from_previous"}, "Price £25.00", "Price £25.00")
    assert chg2 is False

    low_ok, _ = ConditionEvaluator.evaluate({"type": "number_below", "threshold": 40}, "Travel Book £36.94 in stock")
    assert low_ok is True
    high_bad, _ = ConditionEvaluator.evaluate({"type": "number_above", "threshold": 100}, "Travel Book £36.94 in stock")
    assert high_bad is False


@pytest.mark.asyncio
async def test_phase8_safe_recurring_scheduler_and_notifications():
    await init_db()
    scheduler = AutomationScheduler()
    tag = uuid.uuid4().hex[:6]

    # 1. High-risk recurring instruction must be blocked unless allow_high_risk=True
    unsafe_auto = await AutomationRepository.create(
        name=f"Unsafe_{tag}",
        task_instruction="Purchase item and confirm payment automatically",
        trigger={"mode": "interval", "interval_seconds": 60},
        condition={"type": "always"},
        automation_id=f"auto_unsafe_{tag}",
    )
    try:
        res_unsafe = await scheduler.execute_automation(unsafe_auto["id"], trigger_reason="scheduled")
        assert res_unsafe["status"] == "BLOCKED_SAFETY"

        # 2. Safe conditional workflow runs on due schedule, generates persistent notification, respects max_runs
        safe_auto = await AutomationRepository.create(
            name=f"PriceWatch_{tag}",
            task_instruction="Check price of book",
            trigger={"mode": "interval", "interval_seconds": 60},
            condition={"type": "number_below", "threshold": 50.0},
            max_runs=1,
            cooldown_seconds=0,
            automation_id=f"auto_safe_{tag}",
        )
        # Force next_run_at into past so scheduler.tick() picks it up
        past_iso = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
        async with aiosqlite.connect(settings.db_path) as db:
            await db.execute("UPDATE automations SET next_run_at = ? WHERE id = ?", (past_iso, safe_auto["id"]))
            await db.commit()

        async def _fake_runner(runner):
            await TaskRepository.update_task_status(
                runner.task_id,
                TaskStatus.COMPLETED,
                result_summary="It's Only the Himalayas £45.17 in stock",
            )

        res_safe = await scheduler.execute_automation(safe_auto["id"], trigger_reason="scheduled", runner_fn=_fake_runner)
        assert res_safe["status"] == "COMPLETED"
        assert res_safe["condition_matched"] is True

        # Max runs=1 disabled the automation automatically
        updated = await AutomationRepository.get(safe_auto["id"])
        assert updated is not None and updated["enabled"] is False
        notifs = await NotificationRepository.list_all(limit=20)
        assert any(n["automation_id"] == safe_auto["id"] for n in notifs)
    finally:
        await AutomationRepository.delete(unsafe_auto["id"])
        await AutomationRepository.delete(f"auto_safe_{tag}")


@pytest.mark.asyncio
async def test_phase8_visual_bbox_grounding_and_coordinate_click():
    fixture = Path("/tmp/test_phase8_visual_grounding.html")
    fixture.write_text(
        """
        <html><body>
          <button id="real-btn" onclick="document.getElementById('out').innerText='VisualClicked'">Buy Info</button>
          <div id="out">Waiting</div>
        </body></html>
        """
    )
    browser = BrowserManager.get_instance()
    page = await browser.get_page()
    await page.goto(f"file://{fixture}")
    try:
        elements = await DOMExtractor.extract_interactive_elements(page)
        assert len(elements) >= 1
        btn = elements[0]
        assert btn.bbox is not None and btn.bbox["width"] > 0 and btn.bbox["height"] > 0

        # Mismatched target.text cross-check rejects wrong id and resolves cleanly by coordinate/text
        coords = GroundingResolver.get_visual_coordinates(btn)
        assert coords is not None
        resolved_el, sel, conf = GroundingResolver.resolve_target(
            ActionTarget(element_id=999, coordinates=coords),
            elements,
        )
        assert resolved_el is not None and resolved_el.id == btn.id and conf >= 0.7

        click_res = await BrowserPrimitives.click_coordinates(page, coords["x"], coords["y"])
        assert click_res["success"] is True
        assert await page.locator("#out").inner_text() == "VisualClicked"
    finally:
        fixture.unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_phase8_api_routes_automations_notifications_routing_and_extension():
    await init_db()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Provider routing & optimization endpoints
        opt = await client.get("/api/optimization/status")
        assert opt.status_code == 200
        assert "hardware" in opt.json()

        r_set = await client.post("/api/providers/routing", json={"policy": "fallback_only"})
        assert r_set.status_code == 200
        assert r_set.json()["routing"]["policy"] == "fallback_only"
        await client.post("/api/providers/routing", json={"policy": "auto", "reset_circuit": True})

        # Extension bridge rejects dangerous schemes and accepts safe HTTP handover
        bad_ext = await client.post("/api/extension/handover", json={"url": "javascript:alert(1)", "auto_start": False})
        assert bad_ext.status_code == 400
        good_ext = await client.post(
            "/api/extension/handover",
            json={"url": "https://example.com", "instruction": "Inspect example domain", "auto_start": False},
        )
        assert good_ext.status_code == 200
        assert good_ext.json()["url"] == "https://example.com"

        # Notifications API
        notifs = await client.get("/api/notifications")
        assert notifs.status_code == 200
        assert "items" in notifs.json()
