import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from backend.database.db import init_db
from backend.database.repository import TaskRepository
from backend.execution.browser import BrowserManager
from backend.models.provider import BaseModelProvider, ModelDecision
from backend.orchestration.task_runner import TaskRunner
from backend.research.pipeline import ResearchPipeline
from backend.safety.security import SecurityGuard
from backend.schemas.action import ActionTarget
from backend.schemas.enums import ActionType, TaskStatus, TaskType, VerificationStatus
from backend.schemas.research import ClaimStatus, EvidenceSupportType, ResearchSource, ResearchSourceStatus


def test_phase6_7_action_dispatch_registry_is_complete_and_explicit():
    task_id = f"reg_{uuid.uuid4().hex[:6]}"
    runner = TaskRunner(task_id=task_id, instruction="Inspect page", target_url="about:blank")

    # Every ActionType enum member must have an explicit registered handler
    assert set(ActionType) == set(runner._action_handlers.keys())

    # URL validation rejects unsafe schemes cleanly
    ok_js, _, err_js = SecurityGuard.validate_navigation_url("javascript:alert(1)")
    assert ok_js is False
    assert "Disallowed URL scheme" in (err_js or "")

    ok_http, norm_http, _ = SecurityGuard.validate_navigation_url("example.com/docs")
    assert ok_http is True
    assert norm_http == "https://example.com/docs"


@pytest.mark.asyncio
async def test_phase6_7_midloop_navigate_regression_and_unsupported_action():
    await init_db()
    tag = uuid.uuid4().hex[:6]
    page_a = Path(f"/tmp/bennie_nav_a_{tag}.html")
    page_b = Path(f"/tmp/bennie_nav_b_{tag}.html")
    page_a.write_text("<html><head><title>Start Page A</title></head><body><h1>Landing Portal A</h1></body></html>")
    page_b.write_text(
        "<html><head><title>Target Page B</title></head><body>"
        "<p>Target B Quote: Reliable execution requires closed-loop verification.</p>"
        "</body></html>"
    )

    url_a = f"file://{page_a}"
    url_b = f"file://{page_b}"

    class _MidLoopNavigateModel(BaseModelProvider):
        def __init__(self):
            self.calls = 0

        async def decide_next_action(
            self,
            goal: str,
            current_url: str,
            dom_summary: str,
            history: List[Dict[str, Any]],
            step_index: int,
            retry_count: int = 0,
            memory_context: Optional[List[str]] = None,
            page_text_snippet: str = "",
        ) -> ModelDecision:
            self.calls += 1
            if self.calls == 1:
                # Reproduces Phase 6.5 scenario where LLM chooses ActionType.NAVIGATE mid-loop
                return ModelDecision(
                    action=ActionType.NAVIGATE,
                    parameters={"url": url_b},
                    reason="Navigate to Target Page B mid-loop",
                    expected_result="Loaded Target Page B",
                )
            if self.calls == 2:
                assert url_b.split("/")[-1] in current_url
                return ModelDecision(
                    action=ActionType.EXTRACT_TEXT,
                    reason="Extract Target B quote text",
                    expected_result="Page text extracted",
                )
            return ModelDecision(
                action=ActionType.FINISH,
                reason="Captured Target B quote after mid-loop navigation",
                expected_result="Task complete",
                is_task_complete=True,
                final_summary="Navigated from Page A to Page B and extracted quote text.",
            )

    task_id = f"nav_mid_{tag}"
    await TaskRepository.create_task(
        task_id,
        "Go to Page B and extract quote",
        "Go to Page B and extract quote",
        TaskType.RESEARCH,
    )
    runner = TaskRunner(task_id=task_id, instruction="Go to Page B and extract quote", target_url=url_a)
    runner.model_provider = _MidLoopNavigateModel()

    try:
        await runner.run()
        task = await TaskRepository.get_task(task_id)
        assert task is not None
        assert task.status == TaskStatus.COMPLETED
        assert any(s.action_type == "navigate" and s.sequence == 2 and s.status == "COMPLETED" for s in task.steps)
        assert any("Reliable execution requires closed-loop verification" in e.content for e in task.evidence)
        assert runner.metrics["observation_reuses"] >= 1
        assert runner.metrics["total_duration_ms"] > 0

        # Unsupported / invalid action parameter dispatch returns explicit honest failure without silent fallthrough
        browser = BrowserManager.get_instance()
        page = await browser.get_page()
        bad_res, _ = await runner.dispatch_action(
            page=page,
            step_id="s_invalid",
            action="nonexistent_action",
            selector="",
            parameters={},
            target=None,
            decision=ModelDecision(action=ActionType.FINISH, reason="test", expected_result="fail"),
        )
        assert bad_res["success"] is False
        assert bad_res.get("unsupported") is True

        blocked_nav, _ = await runner.dispatch_action(
            page=page,
            step_id="s_blocked_nav",
            action=ActionType.NAVIGATE,
            selector="",
            parameters={"url": "javascript:alert(1)"},
            target=None,
            decision=ModelDecision(action=ActionType.NAVIGATE, reason="unsafe nav", expected_result="blocked"),
        )
        assert blocked_nav["success"] is False
        assert "Disallowed URL scheme" in blocked_nav["error"]
    finally:
        page_a.unlink(missing_ok=True)
        page_b.unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_phase6_7_all_action_handlers_and_validation_work_end_to_end():
    await init_db()
    tag = uuid.uuid4().hex[:6]
    fixture = Path(f"/tmp/bennie_actions_{tag}.html")
    fixture.write_text(
        """
        <html><head><title>Action Suite</title></head><body>
            <h1 id="hdr">Interactive Lab</h1>
            <button id="btn" onmouseenter="document.getElementById('hover-out').innerText='Hovered'" onclick="document.getElementById('click-out').innerText='Clicked'">Act</button>
            <input id="inp1" type="text" />
            <input id="inp2" type="text" />
            <select id="sel"><option value="a">Alpha</option><option value="b">Beta</option></select>
            <div id="hover-out">None</div>
            <div id="click-out">None</div>
            <p>Action suite fixture contains detailed verifiable sample text over fifty characters long.</p>
        </body></html>
        """
    )

    task_id = f"acts_{tag}"
    runner = TaskRunner(task_id=task_id, instruction="Run actions", target_url=f"file://{fixture}")
    await TaskRepository.create_task(task_id, "Run actions", "Run actions", TaskType.ACTION)
    browser = BrowserManager.get_instance()
    page = await browser.get_page()
    await page.goto(f"file://{fixture}")
    dummy_dec = ModelDecision(action=ActionType.CLICK, reason="test", expected_result="ok")

    try:
        # Parameter validation catches missing selector / missing tab index / invalid direction
        bad_fill, _ = await runner.dispatch_action(page, "st0", ActionType.FILL, "#inp1", {"value": ""}, None, dummy_dec)
        assert bad_fill["success"] is False

        bad_tab, _ = await runner.dispatch_action(page, "st0b", ActionType.SWITCH_TAB, "", {"tab_index": -1}, None, dummy_dec)
        assert bad_tab["success"] is False

        # Valid dispatch across TYPE, HOVER, WAIT_FOR_ELEMENT, SELECT, SCROLL, SCREENSHOT, EXTRACT_TEXT, PRESS_KEY
        hover_res, _ = await runner.dispatch_action(page, "st1", ActionType.HOVER, "#btn", {}, None, dummy_dec)
        assert hover_res["success"] is True
        assert await page.locator("#hover-out").inner_text() == "Hovered"

        click_res, _ = await runner.dispatch_action(page, "st2", ActionType.CLICK, "#btn", {}, ActionTarget(selector="#btn"), dummy_dec)
        assert click_res["success"] is True
        assert await page.locator("#click-out").inner_text() == "Clicked"

        type_res, _ = await runner.dispatch_action(page, "st3", ActionType.TYPE, "#inp2", {"value": "hello"}, None, dummy_dec)
        assert type_res["success"] is True
        assert await page.locator("#inp2").input_value() == "hello"

        sel_res, _ = await runner.dispatch_action(page, "st4", ActionType.SELECT, "#sel", {"value": "b"}, None, dummy_dec)
        assert sel_res["success"] is True
        assert await page.locator("#sel").input_value() == "b"

        wait_res, _ = await runner.dispatch_action(page, "st5", ActionType.WAIT_FOR_ELEMENT, "#hdr", {}, None, dummy_dec)
        assert wait_res["success"] is True

        scroll_res, _ = await runner.dispatch_action(page, "st6", ActionType.SCROLL, "", {"direction": "down"}, None, dummy_dec)
        assert scroll_res["success"] is True

        key_res, _ = await runner.dispatch_action(page, "st7", ActionType.PRESS_KEY, "", {"key": "Tab"}, None, dummy_dec)
        assert key_res["success"] is True

        shot_res, _ = await runner.dispatch_action(page, "st8", ActionType.SCREENSHOT, "", {}, None, dummy_dec)
        assert shot_res["success"] is True and Path(shot_res["path"]).exists()

        ext_res, _ = await runner.dispatch_action(page, "st9", ActionType.EXTRACT_TEXT, "", {}, None, dummy_dec)
        assert ext_res["success"] is True and ext_res["text_length"] > 20

        tab_res, _ = await runner.dispatch_action(page, "st10", ActionType.SWITCH_TAB, "", {"tab_index": 0}, None, dummy_dec)
        assert tab_res["success"] is True
    finally:
        fixture.unlink(missing_ok=True)


def test_phase6_7_research_topic_similarity_vs_evidence_and_inference():
    pipeline = ResearchPipeline()
    task_id = "eval_topic_vs_evidence"
    now_iso = "2026-11-12T00:00:00+00:00"

    sources = [
        ResearchSource(
            id="s1",
            task_id=task_id,
            url="https://lab.example.com/review",
            title="Lab Review",
            status=ResearchSourceStatus.RETRIEVED,
            raw_excerpt=(
                "NovaBook Pro ships with 32GB unified memory.\n"
                "NovaBook Pro weighs 1.55 kg.\n"
                "NovaBook Pro keyboard travel and fan acoustics were measured in an anechoic chamber."
            ),
            retrieved_at=now_iso,
        ),
        ResearchSource(
            id="s2",
            task_id=task_id,
            url="https://official.example.com/specs",
            title="Official Specs",
            status=ResearchSourceStatus.RETRIEVED,
            raw_excerpt="NovaBook Pro ships with 32GB unified memory.",
            retrieved_at=now_iso,
        ),
    ]

    claims_to_test = [
        # Direct corroboration across 2 sources -> VERIFIED
        "NovaBook Pro ships with 32GB unified memory.",
        # Topic similarity ONLY (shares NovaBook Pro + anechoic chamber, zero assertion overlap) -> MUST BE UNVERIFIED
        "NovaBook Pro anechoic chamber review rated battery as modular.",
        # Valid quantitative logical inference (1.55 kg < 2 kg) -> PARTIALLY_SUPPORTED + INFERENCE
        "NovaBook Pro weighs under 2 kg.",
    ]
    claims, _ = pipeline.extract_associate_and_verify(
        task_id=task_id,
        question="NovaBook Pro review",
        sources=sources,
        candidate_claims=claims_to_test,
    )
    by_text = {c.claim_text: c for c in claims}

    assert by_text[claims_to_test[0]].verification_status == ClaimStatus.VERIFIED
    assert by_text[claims_to_test[0]].support_type == EvidenceSupportType.DIRECT_EVIDENCE

    assert by_text[claims_to_test[1]].verification_status == ClaimStatus.UNVERIFIED
    assert by_text[claims_to_test[1]].support_type == EvidenceSupportType.UNSUPPORTED

    assert by_text[claims_to_test[2]].verification_status == ClaimStatus.PARTIALLY_SUPPORTED
    assert by_text[claims_to_test[2]].support_type == EvidenceSupportType.INFERENCE


@pytest.mark.asyncio
async def test_phase6_7_dom_dedup_and_main_text_landmark_priority():
    from backend.perception.dom_extractor import DOMExtractor
    from backend.execution.primitives import BrowserPrimitives
    from backend.execution.browser import BrowserManager
    from backend.schemas.observation import DOMElement

    elements = [
        DOMElement(id=i, tag="button", role="button", text="Add to basket", selector=f"[data-bennie-id='{i}']")
        for i in range(1, 21)
    ] + [
        DOMElement(id=21, tag="a", role="a", text="Books", href="index.html", selector="[data-bennie-id='21']"),
        DOMElement(id=22, tag="a", role="a", text="Travel", href="category/books/travel_2/index.html", selector="[data-bennie-id='22']"),
        DOMElement(id=23, tag="a", role="a", text="It's Only the Himalayas", href="catalogue/its-only-the-himalayas/index.html", selector="[data-bennie-id='23']"),
    ]
    summary = DOMExtractor.format_dom_summary(
        elements, goal="Navigate into Travel category and extract book titles and prices"
    )
    assert summary.count("Add to basket") <= 2
    assert "Travel" in summary
    assert "It's Only the Himalayas" in summary

    fixture = Path("/tmp/test_phase6_7_sidebar_main.html")
    fixture.write_text(
        "<!doctype html><html><body>"
        "<aside><a href='#a'>Cat1</a><a href='#b'>Cat2</a>"
        + "".join(f"<div>Category {i}</div>" for i in range(40))
        + "</aside>"
        "<main><h1>Travel Books</h1><article><h3>It's Only the Himalayas</h3><p>£45.17</p></article></main>"
        "</body></html>"
    )
    browser = BrowserManager.get_instance()
    page = await browser.get_page()
    await page.goto(f"file://{fixture}")
    try:
        txt = await BrowserPrimitives.extract_text(page)
        assert "Travel Books" in txt
        assert "£45.17" in txt
        assert not txt.startswith("Cat1")
    finally:
        fixture.unlink(missing_ok=True)


