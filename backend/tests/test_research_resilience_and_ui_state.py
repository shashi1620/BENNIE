import asyncio
import os
import tempfile
import uuid
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import patch

import pytest

from backend.core.config import settings
from backend.database.db import init_db
from backend.database.repository import TaskRepository
from backend.execution.browser import BrowserManager
from backend.execution.primitives import BrowserPrimitives
from backend.orchestration.task_runner import TaskRunner
from backend.research.pipeline import ResearchPipeline
from backend.research.search_providers import (
    SearchProviderConfig,
    SearchProviderManager,
    clean_research_query,
    extract_requested_source_count,
    is_search_engine_url,
)
from backend.safety.security import SecurityGuard
from backend.schemas.enums import TaskStatus, TaskType


@pytest.fixture(autouse=True)
async def setup_db():
    await init_db()


@pytest.mark.asyncio
async def test_1_google_429_fallback_provider_succeeds():
    """Scenario 1: Google returns HTTP 429 -> fallback provider succeeds."""
    tag = uuid.uuid4().hex[:6]
    bing_file = Path(f"/tmp/mock_bing_{tag}.html")
    bing_file.write_text("""
    <!DOCTYPE html>
    <html>
    <head><title>Bing AI Search</title></head>
    <body>
        <ol id="b_results">
            <li class="b_algo">
                <h2><a href="https://en.wikipedia.org/wiki/Artificial_intelligence">Artificial Intelligence - Wikipedia</a></h2>
            </li>
            <li class="b_algo">
                <h2><a href="https://www.ibm.com/topics/artificial-intelligence">What is AI? - IBM</a></h2>
            </li>
            <li class="b_algo">
                <h2><a href="https://www.britannica.com/technology/artificial-intelligence">Artificial Intelligence | Britannica</a></h2>
            </li>
        </ol>
    </body>
    </html>
    """, encoding="utf-8")

    providers = [
        SearchProviderConfig(
            name="google",
            display_name="Google Search",
            url_template="https://www.google.com/search?q={query}",
        ),
        SearchProviderConfig(
            name="bing",
            display_name="Bing Search",
            url_template=f"file://{bing_file}",
        ),
    ]
    mgr = SearchProviderManager(providers=providers)

    emitted_events = []
    async def capture_emit(event_type, data):
        emitted_events.append((event_type, data))

    bm = BrowserManager.get_instance()
    session_id = f"test_fb_succ_{tag}"
    page = await bm.get_page(session_id)

    orig_navigate = BrowserPrimitives.navigate
    async def mock_navigate(p, url):
        if "google.com" in url:
            return {
                "success": False,
                "status_code": 429,
                "error": "HTTP 429 loading https://www.google.com/search?q=AI",
                "url": "https://www.google.com/sorry/index",
            }
        return await orig_navigate(p, url)

    try:
        with patch.object(BrowserPrimitives, "navigate", side_effect=mock_navigate):
            res = await mgr.search_and_discover_sources(
                page=page,
                query="AI",
                desired_count=3,
                emit_fn=capture_emit,
            )

        assert res["success"] is True
        assert res["provider"] == "bing"
        assert len(res["discovered_urls"]) >= 3
        assert "https://en.wikipedia.org/wiki/Artificial_intelligence" in res["discovered_urls"]
        assert "https://www.ibm.com/topics/artificial-intelligence" in res["discovered_urls"]
        assert "https://www.britannica.com/technology/artificial-intelligence" in res["discovered_urls"]

        # Check fallback event was emitted
        fallback_events = [data for et, data in emitted_events if et == "research.provider_fallback"]
        assert len(fallback_events) >= 1
        assert "HTTP 429" in fallback_events[0]["error"]
        assert "Google Search" in fallback_events[0]["message"]
    finally:
        await bm.close_session(session_id)
        bing_file.unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_2_google_429_fallback_provider_also_fails():
    """Scenario 2: Google returns HTTP 429 -> fallback provider also fails (HTTP 500)."""
    providers = [
        SearchProviderConfig(
            name="google",
            display_name="Google Search",
            url_template="https://www.google.com/search?q={query}",
        ),
        SearchProviderConfig(
            name="bing",
            display_name="Bing Search",
            url_template="https://www.bing.com/search?q={query}",
        ),
    ]
    mgr = SearchProviderManager(providers=providers)

    bm = BrowserManager.get_instance()
    session_id = f"test_fb_fail_{uuid.uuid4().hex[:6]}"
    page = await bm.get_page(session_id)

    async def mock_navigate(p, url):
        if "google.com" in url:
            return {"success": False, "status_code": 429, "error": "HTTP 429 Rate Limited"}
        return {"success": False, "status_code": 500, "error": "HTTP 500 Internal Error"}

    try:
        with patch.object(BrowserPrimitives, "navigate", side_effect=mock_navigate):
            res = await mgr.search_and_discover_sources(
                page=page,
                query="AI",
                desired_count=3,
            )

        assert res["success"] is False
        assert res["blocked"] is True
        assert "could not retrieve results" in res["error"]
        assert "Provide direct website URLs" in res["suggestion"]
    finally:
        await bm.close_session(session_id)


@pytest.mark.asyncio
async def test_3_all_providers_unavailable_task_blocked():
    """Scenario 3: All providers unavailable -> task becomes BLOCKED with explanation & suggestion."""
    task_id = f"test_blocked_{uuid.uuid4().hex[:8]}"
    instruction = "Research about AI using three different websites."
    await TaskRepository.create_task(
        task_id=task_id,
        instruction=instruction,
        normalized_goal=instruction,
        task_type=TaskType.RESEARCH,
    )

    emitted_events = []
    async def capture_emit(event_type, data):
        emitted_events.append((event_type, data))

    runner = TaskRunner(task_id, instruction)
    runner.emit = capture_emit

    # Mock SearchProviderManager to report all search providers blocked
    async def mock_discover(page, query, desired_count, emit_fn=None):
        if emit_fn:
            await emit_fn("research.provider_blocked", {
                "message": "Research blocked: available search providers could not retrieve results. No sources were verified.",
                "suggestion": "Provide direct website URLs or check network connectivity.",
            })
        return {
            "success": False,
            "blocked": True,
            "error": "Research blocked: available search providers could not retrieve results. No sources were verified.",
            "suggestion": "Provide direct website URLs or check network connectivity.",
            "discovered_urls": [],
        }

    with patch.object(SearchProviderManager, "search_and_discover_sources", side_effect=mock_discover):
        await runner.run()

    saved = await TaskRepository.get_task(task_id)
    assert saved.status == TaskStatus.BLOCKED
    assert "blocked" in (saved.error_message or "").lower()
    assert "direct" in (saved.error_message or "").lower()

    # Check emitted task.status_changed is BLOCKED
    status_events = [d for e, d in emitted_events if e == "task.status_changed" and d.get("status") == "BLOCKED"]
    assert len(status_events) >= 1

    # Check emitted browser.state_changed has closed
    closed_events = [d for e, d in emitted_events if e == "browser.state_changed" and d.get("state") == "closed"]
    assert len(closed_events) >= 1


@pytest.mark.asyncio
async def test_4_three_distinct_websites_completed():
    """Scenario 4: Three distinct websites inspected -> task becomes COMPLETED."""
    tag = uuid.uuid4().hex[:6]
    f1 = Path(f"/tmp/site1_{tag}.html")
    f2 = Path(f"/tmp/site2_{tag}.html")
    f3 = Path(f"/tmp/site3_{tag}.html")

    f1.write_text("<html><head><title>Site 1 AI Research</title></head><body><p>AI transforms computational perception and machine learning.</p></body></html>", encoding="utf-8")
    f2.write_text("<html><head><title>Site 2 Robotics News</title></head><body><p>Robotics leverages AI for autonomous spatial reasoning.</p></body></html>", encoding="utf-8")
    f3.write_text("<html><head><title>Site 3 Brain Sciences</title></head><body><p>Neural networks draw inspiration from mammalian biological brains.</p></body></html>", encoding="utf-8")

    urls = [f"file://{f1}", f"file://{f2}", f"file://{f3}"]
    task_id = f"test_comp_{tag}"
    instruction = "Research about AI using three different websites."
    await TaskRepository.create_task(
        task_id=task_id,
        instruction=instruction,
        normalized_goal=instruction,
        task_type=TaskType.RESEARCH,
    )

    runner = TaskRunner(task_id, instruction, research_urls=urls)
    await runner.run()

    saved = await TaskRepository.get_task(task_id)
    assert saved.status == TaskStatus.COMPLETED
    assert "Research report generated" in (saved.result_summary or "")

    for f in [f1, f2, f3]:
        f.unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_5_only_two_websites_partially_completed():
    """Scenario 5: Only two websites inspected when 3 requested -> task becomes PARTIALLY_COMPLETED."""
    tag = uuid.uuid4().hex[:6]
    f1 = Path(f"/tmp/p_site1_{tag}.html")
    f2 = Path(f"/tmp/p_site2_{tag}.html")

    f1.write_text("<html><head><title>Site 1 AI</title></head><body><p>AI improves scientific automation.</p></body></html>", encoding="utf-8")
    f2.write_text("<html><head><title>Site 2 Machine Learning</title></head><body><p>Machine learning models require robust validation.</p></body></html>", encoding="utf-8")

    urls = [f"file://{f1}", f"file://{f2}"]
    task_id = f"test_part_{tag}"
    instruction = "Research about AI using three different websites."
    await TaskRepository.create_task(
        task_id=task_id,
        instruction=instruction,
        normalized_goal=instruction,
        task_type=TaskType.RESEARCH,
    )

    runner = TaskRunner(task_id, instruction, research_urls=urls)
    await runner.run()

    saved = await TaskRepository.get_task(task_id)
    assert saved.status == TaskStatus.PARTIALLY_COMPLETED
    assert "inspected 2 of 3 requested distinct websites" in (saved.result_summary or "")

    for f in [f1, f2]:
        f.unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_6_browser_initialization_fails_terminal_state():
    """Scenario 6: Browser initialization fails -> UI / event receives terminal state (failed)."""
    task_id = f"test_b_init_fail_{uuid.uuid4().hex[:6]}"
    instruction = "Open https://example.com"
    await TaskRepository.create_task(
        task_id=task_id,
        instruction=instruction,
        normalized_goal=instruction,
        task_type=TaskType.ACTION,
    )

    emitted_events = []
    async def capture_emit(event_type, data):
        emitted_events.append((event_type, data))

    runner = TaskRunner(task_id, instruction, target_url="https://example.com")
    runner.emit = capture_emit

    bm = BrowserManager.get_instance()
    orig_get_page = bm.get_page
    async def failing_get_page(session_id="default", *args, **kwargs):
        raise RuntimeError("Playwright CDP connection refused: browser crashed")
    bm.get_page = failing_get_page

    try:
        await runner.run()

        saved = await TaskRepository.get_task(task_id)
        assert saved.status == TaskStatus.FAILED

        # Check emitted browser.state_changed with state='failed'
        failed_events = [d for e, d in emitted_events if e == "browser.state_changed" and d.get("state") == "failed"]
        assert len(failed_events) >= 1
        assert "CDP connection refused" in failed_events[0]["error"]
    finally:
        bm.get_page = orig_get_page


@pytest.mark.asyncio
async def test_7_task_fails_after_browser_init_emits_closed():
    """Scenario 7: Task fails after browser initialization -> no permanent Initializing state (emits closed)."""
    task_id = f"test_fail_after_init_{uuid.uuid4().hex[:6]}"
    instruction = "Open an invalid page"
    await TaskRepository.create_task(
        task_id=task_id,
        instruction=instruction,
        normalized_goal=instruction,
        task_type=TaskType.ACTION,
    )

    emitted_events = []
    async def capture_emit(event_type, data):
        emitted_events.append((event_type, data))

    # A non-existent file URL will fail initial navigation
    runner = TaskRunner(task_id, instruction, target_url="file:///tmp/nonexistent_file_abc123.html")
    runner.emit = capture_emit

    await runner.run()

    saved = await TaskRepository.get_task(task_id)
    assert saved.status == TaskStatus.FAILED

    # Verify browser.state_changed emitted 'closed'
    closed_events = [d for e, d in emitted_events if e == "browser.state_changed" and d.get("state") == "closed"]
    assert len(closed_events) >= 1


@pytest.mark.asyncio
async def test_8_stop_cancellation_correctly_updates_browser_and_task_state():
    """Scenario 8: Stop / cancellation correctly update browser and task state."""
    task_id = f"test_cancel_{uuid.uuid4().hex[:6]}"
    instruction = "Navigate through multi-step form"
    await TaskRepository.create_task(
        task_id=task_id,
        instruction=instruction,
        normalized_goal=instruction,
        task_type=TaskType.ACTION,
    )

    emitted_events = []
    async def capture_emit(event_type, data):
        emitted_events.append((event_type, data))

    runner = TaskRunner(task_id, instruction, target_url="about:blank")
    runner.emit = capture_emit
    await runner.cancel()  # Cancel task immediately

    await runner.run()

    saved = await TaskRepository.get_task(task_id)
    assert saved.status == TaskStatus.CANCELLED

    # Check browser closed event emitted
    closed_events = [d for e, d in emitted_events if e == "browser.state_changed" and d.get("state") == "closed"]
    assert len(closed_events) >= 1
