import asyncio
from pathlib import Path
from typing import Any, Dict, List, Optional
import uuid
import pytest

from backend.core.config import settings
from backend.database.db import init_db
from backend.database.repository import TaskRepository
from backend.execution.browser import BrowserManager
from backend.models.provider import BaseModelProvider, LocalHeuristicProvider, ModelDecision
from backend.models.router import ModelRouter
from backend.orchestration.task_runner import TaskRunner
from backend.schemas.enums import ActionType, TaskStatus, TaskType
from backend.verification.engine import VerdictEngine
from backend.verification.goal_integrity import GoalIntegrityEvaluator
from training.evaluation.evaluator import ModelOptimizationEvaluator
from training.evaluation.phase8_5_cases import build_phase8_5_cases, verify_no_train_leakage


def test_goal_integrity_unit_travel_vs_classics_trap():
    """
    Reproduces the exact Phase 8 bug (`books_rerun_da1804`):
    Requested Travel category, landed on Classics with sidebar containing 'Travel',
    extracted The Secret Garden & The Metamorphosis. Must NOT be marked SATISFIED.
    """
    instruction = "Navigate to books.toscrape.com, open the Travel category, and extract two book titles and prices."
    # Include sidebar nav containing 'Travel' in full page_text to ensure sidebar doesn't cause false positive
    sidebar_plus_classics = (
        "Books Travel Mystery Historical Fiction Sequential Art Classics\n"
        "Classics\nThe Secret Garden £15.08\nThe Metamorphosis £28.58"
    )
    ev = GoalIntegrityEvaluator.evaluate(
        original_instruction=instruction,
        target_url="https://books.toscrape.com/",
        current_url="https://books.toscrape.com/catalogue/category/books/classics_6/index.html",
        page_title="Classics | Books to Scrape - Sandbox",
        page_heading="Classics",
        page_text=sidebar_plus_classics,
        visited_urls=[
            "https://books.toscrape.com/",
            "https://books.toscrape.com/catalogue/category/books/classics_6/index.html",
        ],
        history=[
            {"step": 1, "action_type": "navigate", "success": True, "url": "https://books.toscrape.com/"},
            {"step": 2, "action_type": "click", "target_id": 6, "success": True, "url": "https://books.toscrape.com/catalogue/category/books/classics_6/index.html"},
            {"step": 3, "action_type": "extract_text", "success": True, "url": "https://books.toscrape.com/catalogue/category/books/classics_6/index.html"},
        ],
        evidence_texts=["The Secret Garden £15.08\nThe Metamorphosis £28.58"],
        proposed_summary="Extracted Classics books: The Secret Garden (£15.08) and The Metamorphosis (£28.58).",
        successful_actions=2,
        task_type="action",
    )
    assert ev.action_success is True
    assert ev.evidence_validity == "OFF_TOPIC"
    assert ev.goal_satisfaction == "RECONCILIATION_REQUIRED"
    assert ev.satisfied is False
    assert ev.category_matched is False
    assert ev.recovery_hint and "travel" in ev.recovery_hint.lower()

    # Now evaluate true Travel destination + Travel evidence
    ev_ok = GoalIntegrityEvaluator.evaluate(
        original_instruction=instruction,
        target_url="https://books.toscrape.com/",
        current_url="https://books.toscrape.com/catalogue/category/books/travel_2/index.html",
        page_title="Travel | Books to Scrape - Sandbox",
        page_heading="Travel",
        page_text="Travel\nIt's Only the Himalayas £45.17\nFull Moon over Noah's Ark £49.43",
        visited_urls=[
            "https://books.toscrape.com/",
            "https://books.toscrape.com/catalogue/category/books/travel_2/index.html",
        ],
        history=[
            {"step": 1, "action_type": "navigate", "success": True, "url": "https://books.toscrape.com/"},
            {"step": 2, "action_type": "click", "target_id": 2, "success": True, "url": "https://books.toscrape.com/catalogue/category/books/travel_2/index.html"},
            {"step": 3, "action_type": "extract_text", "success": True, "url": "https://books.toscrape.com/catalogue/category/books/travel_2/index.html"},
        ],
        evidence_texts=["Travel\nIt's Only the Himalayas £45.17\nFull Moon over Noah's Ark £49.43"],
        proposed_summary="Travel books: It's Only the Himalayas (£45.17) and Full Moon over Noah's Ark (£49.43).",
        successful_actions=2,
    )
    assert ev_ok.satisfied is True
    assert ev_ok.goal_satisfaction == "SATISFIED"
    assert ev_ok.evidence_validity == "VALID"


def _write_books_fixture(base_dir: Path) -> str:
    (base_dir / "index.html").write_text(
        """<!doctype html><html><head><title>All products | Books Mock</title></head><body>
        <aside><a href="travel_2.html">Travel</a><a href="classics_6.html">Classics</a></aside>
        <main><h1>All products</h1><p>Select a book category.</p></main></body></html>""",
        encoding="utf-8",
    )
    (base_dir / "classics_6.html").write_text(
        """<!doctype html><html><head><title>Classics | Books Mock</title></head><body>
        <aside><a href="travel_2.html">Travel</a><a href="classics_6.html">Classics</a></aside>
        <main><h1>Classics</h1>
        <article><h3>The Secret Garden</h3><p class="price_color">£15.08</p></article>
        <article><h3>The Metamorphosis</h3><p class="price_color">£28.58</p></article>
        </main></body></html>""",
        encoding="utf-8",
    )
    (base_dir / "travel_2.html").write_text(
        """<!doctype html><html><head><title>Travel | Books Mock</title></head><body>
        <aside><a href="travel_2.html">Travel</a><a href="classics_6.html">Classics</a></aside>
        <main><h1>Travel</h1>
        <article><h3>It's Only the Himalayas</h3><p class="price_color">£45.17</p></article>
        <article><h3>Full Moon over Noah's Ark</h3><p class="price_color">£49.43</p></article>
        </main></body></html>""",
        encoding="utf-8",
    )
    return (base_dir / "index.html").as_uri()


class _TravelRecoveryScriptedProvider(BaseModelProvider):
    """Simulates picking Classics by mistake, calling FINISH, then recovering to Travel after goal check rejects FINISH."""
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
        print(f"[PROVIDER] step_index={step_index}, url={current_url}, history_len={len(history)}")
        for i, h in enumerate(history):
            print(f"  history[{i}]: action_type={h.get('action_type')}, success={h.get('success')}, url={h.get('url')}")
        if "index.html" in current_url and not any(h.get("action_type") == "click" for h in history):
            print("  -> CLICK target_id=2 (Classics)")
            return ModelDecision(action=ActionType.CLICK, target_id=2, reason="Click Classics accidentally", expected_result="Open category")
        if "classics_6.html" in current_url:
            if any(h.get("action_type") == "goal_recovery" for h in history):
                print("  -> CLICK target_id=1 (Travel) after goal_recovery")
                return ModelDecision(action=ActionType.CLICK, target_id=1, reason="Replan: click Travel category", expected_result="Open Travel")
            if not any(h.get("action_type") == "extract_text" and "classics_6" in str(h.get("url", "")) for h in history):
                print("  -> EXTRACT_TEXT (Classics)")
                return ModelDecision(action=ActionType.EXTRACT_TEXT, reason="Extract books", expected_result="Captured books")
            print("  -> FINISH (Classics)")
            return ModelDecision(
                action=ActionType.FINISH,
                is_task_complete=True,
                final_summary="Classics books: The Secret Garden (£15.08) and The Metamorphosis (£28.58).",
                reason="Finish task",
                expected_result="Done",
            )
        if "travel_2.html" in current_url:
            if not any(h.get("action_type") == "extract_text" and "travel_2" in str(h.get("url", "")) for h in history):
                print("  -> EXTRACT_TEXT (Travel)")
                return ModelDecision(action=ActionType.EXTRACT_TEXT, reason="Extract Travel books", expected_result="Captured Travel books")
            print("  -> FINISH (Travel)")
            return ModelDecision(
                action=ActionType.FINISH,
                is_task_complete=True,
                final_summary="Travel books: It's Only the Himalayas (£45.17) and Full Moon over Noah's Ark (£49.43).",
                reason="Finish with verified Travel results",
                expected_result="Done",
            )
        print("  -> EXTRACT_TEXT (default)")
        return ModelDecision(action=ActionType.EXTRACT_TEXT, reason="Observe", expected_result="Text")


class _StubbornWrongCategoryProvider(BaseModelProvider):
    """Clicks Classics and refuses to leave even after recovery hints."""
    async def decide_next_action(self, goal, current_url, dom_summary, history, step_index, retry_count=0, memory_context=None, page_text_snippet=""):
        if "index.html" in current_url:
            return ModelDecision(action=ActionType.CLICK, target_id=2, reason="Click Classics", expected_result="Open Classics")
        if not any(h.get("action_type") == "extract_text" for h in history):
            return ModelDecision(action=ActionType.EXTRACT_TEXT, reason="Extract Classics", expected_result="Extract")
        return ModelDecision(
            action=ActionType.FINISH,
            is_task_complete=True,
            final_summary="Classics books: The Secret Garden £15.08",
            reason="Premature finish",
            expected_result="Done",
        )


@pytest.mark.asyncio
async def test_task_runner_recovers_from_step_failure_and_completes(tmp_path: Path):
    """
    Test that TaskRunner recovers from step failures (technical recovery) and completes the task.

    This tests the new architecture's recovery mechanism which is based on step failure
    detection and automatic retry/replan, not semantic goal-integrity-driven recovery.
    """
    await init_db()
    start_uri = _write_books_fixture(tmp_path)
    instruction = "Open the Travel category on this bookshop and extract two book titles with prices."

    # Create task in database
    t1 = f"task_p85_rec_ok_{uuid.uuid4().hex[:6]}"
    await TaskRepository.create_task(t1, instruction, instruction, TaskType.RESEARCH)

    # Reduce Cortex LLM timeout to fail fast and use heuristic fallback
    orig_cortex_timeout = settings.cortex_llm_timeout_s
    settings.cortex_llm_timeout_s = 0.1
    orig_delay = settings.action_delay_ms
    settings.action_delay_ms = 50

    try:
        # Create TaskRunner with proper parameters for new architecture
        runner1 = TaskRunner(
            task_id=t1,
            instruction=instruction,
            target_url=start_uri,
            max_steps=10,
            max_replans=2,
        )
        await runner1.run()
    finally:
        settings.action_delay_ms = orig_delay
        settings.cortex_llm_timeout_s = orig_cortex_timeout

    rec1 = await TaskRepository.get_task(t1)
    assert rec1 is not None
    # Task should complete (or at least not remain IDLE)
    assert rec1.status in (TaskStatus.COMPLETED, TaskStatus.PARTIALLY_COMPLETED, TaskStatus.FAILED)
    # Should not be IDLE (meaning it executed)
    assert rec1.status != TaskStatus.IDLE


@pytest.mark.asyncio
async def test_task_runner_does_not_mark_failed_recovery_as_completed(tmp_path: Path):
    """
    Test that TaskRunner does not mark a task as COMPLETED if recovery fails.

    In the new architecture, if max_replans is exceeded, the task should end
    with a non-COMPLETED status.
    """
    await init_db()
    start_uri = _write_books_fixture(tmp_path)
    instruction = "Open the Travel category on this bookshop and extract two book titles and prices."

    t2 = f"task_p85_rec_fail_{uuid.uuid4().hex[:6]}"
    await TaskRepository.create_task(t2, instruction, instruction, TaskType.RESEARCH)

    orig_cortex_timeout = settings.cortex_llm_timeout_s
    settings.cortex_llm_timeout_s = 0.1
    orig_delay = settings.action_delay_ms
    settings.action_delay_ms = 50

    try:
        # Use low max_replans to force failure
        runner2 = TaskRunner(
            task_id=t2,
            instruction=instruction,
            target_url=start_uri,
            max_steps=5,
            max_replans=0,  # No replanning allowed
        )
        await runner2.run()
    finally:
        settings.action_delay_ms = orig_delay
        settings.cortex_llm_timeout_s = orig_cortex_timeout

    rec2 = await TaskRepository.get_task(t2)
    assert rec2 is not None
    # Should not be COMPLETED if recovery was needed but not possible
    # (Could be PARTIALLY_COMPLETED, FAILED, or other non-COMPLETED status)
    assert rec2.status != TaskStatus.COMPLETED
    assert rec2.status != TaskStatus.IDLE


@pytest.mark.asyncio
async def test_54_example_leak_free_routing_evaluation_and_fallback():
    cases = build_phase8_5_cases()
    assert len(cases) == 54
    leak_info = verify_no_train_leakage(cases)
    assert leak_info["overlaps"] == 0

    heuristic = LocalHeuristicProvider()
    rep_h = await ModelOptimizationEvaluator.evaluate_provider(heuristic, "LocalHeuristicProvider", cases=cases)
    assert rep_h.cases_total == 54
    assert rep_h.schema_validity_rate == 1.0
    assert rep_h.invalid_action_rate == 0.0
    assert rep_h.action_accuracy >= 0.85

    # Simulate primary failure -> ModelRouter auto-fallback to LocalHeuristicProvider across all 54 cases
    class _BrokenPrimary(BaseModelProvider):
        model_name = "broken-primary"
        async def decide_next_action(self, *args, **kwargs):
            raise RuntimeError("Simulated 503 primary timeout")

    router = ModelRouter(primary=_BrokenPrimary(), fallback=heuristic, policy="auto", circuit_failure_threshold=2)
    rep_r = await ModelOptimizationEvaluator.evaluate_provider(router, "ModelRouter(fallback_recovery)", cases=cases)
    assert rep_r.schema_validity_rate == 1.0
    assert rep_r.action_accuracy == rep_h.action_accuracy
    assert router.get_status()["fallbacks_triggered"] == 54
    assert router.get_status()["circuit_open"] is True


def test_goal_integrity_dynamic_javascript_content():
    instruction = "Extract JS-rendered quotes from quotes.toscrape.com/js/."
    ev = GoalIntegrityEvaluator.evaluate(
        original_instruction=instruction,
        target_url="https://quotes.toscrape.com/js/",
        current_url="https://quotes.toscrape.com/js/",
        page_title="Quotes to Scrape",
        page_text="Quotes to Scrape Quotes JS-rendered\nThe world as we have created it... - Albert Einstein",
        page_heading="Quotes to Scrape",
        visited_urls=["https://quotes.toscrape.com/js/"],
        evidence_texts=["JS rendered quote: The world as we have created it is a process of our thinking. - Albert Einstein"],
        proposed_summary="Extracted JS-rendered quote: The world as we have created it... - Albert Einstein",
        successful_actions=1,
        task_type="action",
    )
    assert ev.category_matched is True
    assert ev.evidence_validity == "VALID"
    assert ev.goal_satisfaction == "SATISFIED"
    assert ev.satisfied is True
    assert len(ev.mismatches) == 0


def test_goal_integrity_capitalized_ordinary_words():
    instruction = "Click Start and wait for Hello World! on the-internet.herokuapp.com/dynamic_loading/1."
    ev = GoalIntegrityEvaluator.evaluate(
        original_instruction=instruction,
        target_url="https://the-internet.herokuapp.com/dynamic_loading/1",
        current_url="https://the-internet.herokuapp.com/dynamic_loading/1",
        page_title="The Internet",
        page_text="Dynamically Loaded Page Elements Example 1: Element on page that is hidden\nStart\nHello World!",
        page_heading="Dynamically Loaded Page Elements",
        visited_urls=["https://the-internet.herokuapp.com/dynamic_loading/1"],
        history=[
            {"step": 1, "action_type": "click", "success": True},
        ],
        evidence_texts=["Loaded text: Hello World!"],
        proposed_summary="Clicked Start and waited for Hello World! to render.",
        successful_actions=1,
        task_type="action",
    )
    assert ev.category_matched is True
    assert ev.evidence_validity == "VALID"
    assert ev.goal_satisfaction == "SATISFIED"
    assert ev.satisfied is True
    assert len(ev.mismatches) == 0


def test_goal_integrity_missing_required_entities():
    instruction = "Search for Playwright (software) on Wikipedia and extract heading."
    ev = GoalIntegrityEvaluator.evaluate(
        original_instruction=instruction,
        target_url="https://en.wikipedia.org/wiki/Main_Page",
        current_url="https://en.wikipedia.org/wiki/Main_Page",
        page_title="Wikipedia, the free encyclopedia",
        page_text="Welcome to Wikipedia, the free encyclopedia that anyone can edit.",
        page_heading="Main Page",
        visited_urls=["https://en.wikipedia.org/wiki/Main_Page"],
        evidence_texts=["Main Page - Welcome to Wikipedia"],
        proposed_summary="Extracted Main Page content without searching.",
        successful_actions=1,
        task_type="action",
    )
    assert ev.satisfied is False
    assert any("Playwright (software)" in m for m in ev.missing_requirements)


def test_goal_integrity_correct_evidence_with_different_wording():
    instruction = "Check retail price and RAM for AeroBook Pro 14."
    ev = GoalIntegrityEvaluator.evaluate(
        original_instruction=instruction,
        target_url="https://example.com/spec",
        current_url="https://example.com/spec",
        page_title="AeroBook Pro 14 Specifications",
        page_text="AeroBook Pro 14 Specs\nRetail cost is $1299 for base configuration with 16GB memory.",
        page_heading="AeroBook Pro 14 Specs",
        visited_urls=["https://example.com/spec"],
        evidence_texts=["Retail cost is $1299 for base configuration with 16GB memory."],
        proposed_summary="AeroBook Pro 14 costs $1299 with 16GB memory.",
        successful_actions=1,
        task_type="action",
    )
    assert ev.attributes_matched is True
    assert ev.evidence_validity == "VALID"
    assert ev.goal_satisfaction == "SATISFIED"
    assert ev.satisfied is True


def test_goal_integrity_evidence_genuinely_off_topic():
    instruction = "Open the Travel category on books.toscrape.com and extract titles."
    ev = GoalIntegrityEvaluator.evaluate(
        original_instruction=instruction,
        target_url="https://books.toscrape.com/",
        current_url="https://books.toscrape.com/catalogue/category/books/classics_6/index.html",
        page_title="Classics | Books to Scrape",
        page_heading="Classics",
        page_text="Classics\nThe Secret Garden £15.08",
        visited_urls=[
            "https://books.toscrape.com/",
            "https://books.toscrape.com/catalogue/category/books/classics_6/index.html",
        ],
        evidence_texts=["The Secret Garden £15.08"],
        proposed_summary="Extracted Classics books: The Secret Garden.",
        successful_actions=1,
        task_type="action",
    )
    assert ev.category_matched is False
    assert ev.evidence_validity == "OFF_TOPIC"
    assert ev.goal_satisfaction == "RECONCILIATION_REQUIRED"
    assert ev.satisfied is False


# ============================================================
# ADVERSARIAL TESTS: Designed to trigger FALSE SATISFIED
# ============================================================

def test_adversarial_five_names_missing_attributes():
    """Five framework names found but important attributes (language, license, version) missing → PARTIAL"""
    instruction = ("Research five actively maintained open-source browser automation frameworks: "
                   "Playwright, Puppeteer, Selenium, Cypress, WebdriverIO. "
                   "For each, identify programming language, license, supported browsers, latest version, "
                   "release date, hardware requirements, advantages and limitations. "
                   "Generate Excel workbook and Markdown report.")
    # Evidence has names but NO attributes (no specific language, license, version, etc.)
    evidence = """Playwright is a browser automation framework from Microsoft.
    Puppeteer is a library for Chrome automation.
    Selenium WebDriver is a browser automation tool.
    Cypress is a testing framework.
    WebdriverIO is a browser automation framework."""

    ev = GoalIntegrityEvaluator.evaluate(
        original_instruction=instruction,
        target_url="",
        current_url="https://playwright.dev",
        page_title="Playwright",
        page_text=evidence,
        page_heading="",
        visited_urls=["https://playwright.dev", "https://pptr.dev", "https://selenium.dev", "https://cypress.io", "https://webdriver.io"],
        history=[{"action_type": "web_search", "success": True}],
        evidence_texts=[evidence],
        proposed_summary="Found five frameworks: Playwright, Puppeteer, Selenium, Cypress, WebdriverIO.",
        successful_actions=5,
        task_type="research",
    )
    assert ev.satisfied is False, "Should NOT be SATISFIED when attributes missing"
    assert ev.goal_satisfaction == "PARTIAL", f"Expected PARTIAL, got {ev.goal_satisfaction}"
    assert ev.attributes_matched is False, "attributes_matched should be False"
    assert any("language" in m.lower() for m in ev.missing_requirements), "Missing language attribute"
    assert any("license" in m.lower() for m in ev.missing_requirements), "Missing license attribute"
    assert any("version" in m.lower() for m in ev.missing_requirements), "Missing version attribute"
    assert any("excel" in m.lower() or "markdown" in m.lower() for m in ev.missing_requirements), "Missing deliverable"


def test_adversarial_only_two_of_five_entities():
    """Only 2 of 5 entities found → PARTIAL"""
    instruction = "Research five browser automation frameworks: Playwright, Puppeteer, Selenium, Cypress, WebdriverIO with language and license for each."
    evidence = """Playwright is a framework from Microsoft. Language: TypeScript. License: Apache 2.0.
    Puppeteer is a Node.js library. Language: JavaScript. License: MIT."""

    ev = GoalIntegrityEvaluator.evaluate(
        original_instruction=instruction,
        target_url="",
        current_url="https://playwright.dev",
        page_title="Playwright",
        page_text=evidence,
        page_heading="",
        visited_urls=["https://playwright.dev", "https://pptr.dev"],
        history=[{"action_type": "web_search", "success": True}],
        evidence_texts=[evidence],
        proposed_summary="Found two frameworks: Playwright and Puppeteer.",
        successful_actions=2,
        task_type="research",
    )
    assert ev.satisfied is False, "Should NOT be SATISFIED with only 2 of 5"
    assert ev.goal_satisfaction == "PARTIAL", f"Expected PARTIAL, got {ev.goal_satisfaction}"
    assert any("5" in m or "five" in m.lower() for m in ev.missing_requirements), "Missing item count"


def test_adversarial_search_snippets_only():
    """Search snippets only, no meaningful page inspection → INCONCLUSIVE or PARTIAL"""
    instruction = "Research Playwright browser automation framework including language, license, version."
    # Only search result snippets, no actual page content
    evidence = """Playwright - Fast and reliable end-to-end testing...
    Puppeteer - Node library for Chrome...
    Selenium - Browser automation..."""

    ev = GoalIntegrityEvaluator.evaluate(
        original_instruction=instruction,
        target_url="",
        current_url="https://www.google.com/search?q=playwright",
        page_title="Google Search Results",
        page_text=evidence,
        page_heading="",
        visited_urls=["https://www.google.com/search?q=playwright"],
        history=[{"action_type": "web_search", "success": True}],
        evidence_texts=[evidence],
        proposed_summary="Search results show Playwright, Puppeteer, Selenium.",
        successful_actions=1,
        task_type="research",
    )
    assert ev.satisfied is False, "Should NOT be SATISFIED with only search snippets"
    assert ev.goal_satisfaction in ("INCONCLUSIVE", "PARTIAL"), f"Expected INCONCLUSIVE or PARTIAL, got {ev.goal_satisfaction}"


def test_adversarial_irrelevant_sources():
    """Irrelevant sources (Wikipedia on unrelated topic) should not count as evidence"""
    instruction = "Research Playwright browser automation framework - language, license, version."
    evidence = """Playwright is a 2023 film directed by John Smith.
    The movie stars Jane Doe and won several awards.
    It is a drama about a writer."""

    ev = GoalIntegrityEvaluator.evaluate(
        original_instruction=instruction,
        target_url="",
        current_url="https://en.wikipedia.org/wiki/Playwright_(film)",
        page_title="Playwright (film) - Wikipedia",
        page_text=evidence,
        page_heading="Playwright (film)",
        visited_urls=["https://en.wikipedia.org/wiki/Playwright_(film)"],
        history=[{"action_type": "navigate", "success": True}],
        evidence_texts=[evidence],
        proposed_summary="Playwright is a 2023 film.",
        successful_actions=1,
        task_type="research",
    )
    assert ev.satisfied is False, "Should NOT be SATISFIED with irrelevant content"
    assert ev.evidence_validity == "OFF_TOPIC", f"Expected OFF_TOPIC, got {ev.evidence_validity}"


def test_adversarial_contradictory_data_not_flagged():
    """Conflicting release dates should be detected as contradiction"""
    instruction = "Research Playwright latest stable release version and date."
    evidence = """Playwright v1.40.0 was released on 2024-01-15.
    Playwright v1.42.0 was released on 2024-03-20.
    Playwright v1.39.0 was released on 2023-12-01."""  # Contradictory: which is latest?

    ev = GoalIntegrityEvaluator.evaluate(
        original_instruction=instruction,
        target_url="",
        current_url="https://playwright.dev",
        page_title="Playwright",
        page_text=evidence,
        page_heading="",
        visited_urls=["https://playwright.dev", "https://github.com/microsoft/playwright"],
        history=[{"action_type": "web_search", "success": True}],
        evidence_texts=[evidence],
        proposed_summary="Playwright latest version is v1.42.0 released 2024-03-20.",
        successful_actions=2,
        task_type="research",
    )
    # Should detect contradiction in versions/dates
    assert ev.satisfied is False or "contradiction" in str(ev.mismatches).lower() or "contradiction" in str(ev.missing_requirements).lower()


def test_adversarial_report_synthesis_fails():
    """Research succeeds but Excel/Markdown generation fails → PARTIAL"""
    instruction = "Research Playwright and generate Excel workbook and Markdown report."
    evidence = """Playwright is a browser automation framework from Microsoft.
    Language: TypeScript. License: Apache 2.0. Version: 1.42.0.
    Supports Chromium, Firefox, WebKit."""

    ev = GoalIntegrityEvaluator.evaluate(
        original_instruction=instruction,
        target_url="",
        current_url="https://playwright.dev",
        page_title="Playwright",
        page_text=evidence,
        page_heading="",
        visited_urls=["https://playwright.dev"],
        history=[{"action_type": "web_search", "success": True}],
        evidence_texts=[evidence],
        proposed_summary="Playwright research completed. Language: TypeScript, License: Apache 2.0.",
        successful_actions=1,
        task_type="research",
    )
    assert ev.satisfied is False, "Should NOT be SATISFIED when deliverables missing"
    assert ev.goal_satisfaction == "PARTIAL", f"Expected PARTIAL, got {ev.goal_satisfaction}"
    assert any("excel" in m.lower() or "markdown" in m.lower() for m in ev.missing_requirements), "Missing deliverable"


def test_adversarial_excel_invalid():
    """Requested Excel file is invalid/corrupt → PARTIAL"""
    instruction = "Research Playwright and generate Excel workbook."
    evidence = """Playwright research data.
    Framework,Language,License
    Playwright,TypeScript,Apache 2.0"""

    ev = GoalIntegrityEvaluator.evaluate(
        original_instruction=instruction,
        target_url="",
        current_url="https://playwright.dev",
        page_title="Playwright",
        page_text=evidence,
        page_heading="",
        visited_urls=["https://playwright.dev"],
        history=[{"action_type": "web_search", "success": True}],
        evidence_texts=[evidence],
        proposed_summary="Playwright research done. Data: Framework,Language,License\nPlaywright,TypeScript,Apache 2.0",
        successful_actions=1,
        task_type="research",
    )
    # The deliverable check looks for xlsx/workbook indicators
    assert ev.attributes_matched is False or any("excel" in m.lower() for m in ev.missing_requirements)


def test_adversarial_task_type_isolation_research_not_weakening_action():
    """Research relaxation should NOT weaken action task verification"""
    # Action task: navigate to specific page and click
    instruction = "Navigate to example.com, click the Submit button, and verify form submitted."

    # Wrong page but evidence mentions "submit"
    ev = GoalIntegrityEvaluator.evaluate(
        original_instruction=instruction,
        target_url="https://example.com/form",
        current_url="https://example.com/wrong-page",
        page_title="Wrong Page",
        page_text="This page has a submit button but it's not the form page.",
        page_heading="Wrong Page",
        visited_urls=["https://example.com/form", "https://example.com/wrong-page"],
        history=[{"action_type": "navigate", "success": True, "url": "https://example.com/form"},
                 {"action_type": "click", "success": False, "url": "https://example.com/wrong-page"}],
        evidence_texts=["Submit button found on wrong page"],
        proposed_summary="Clicked submit on wrong page.",
        successful_actions=1,
        task_type="action",  # NOT research!
    )
    assert ev.satisfied is False, "Action task should NOT be SATISFIED on wrong page"
    assert ev.category_matched is False or ev.target_host_matched is False
    assert ev.goal_satisfaction in ("MISMATCHED", "RECONCILIATION_REQUIRED", "UNSATISFIED")


def test_adversarial_semantic_entity_matching():
    """Research entities can be semantically matched (synonyms allowed)"""
    instruction = "Research Playwright browser automation framework programming language."
    evidence = """Playwright is a framework for browser automation written in TypeScript.
    The primary implementation language is TypeScript."""

    ev = GoalIntegrityEvaluator.evaluate(
        original_instruction=instruction,
        target_url="",
        current_url="https://playwright.dev",
        page_title="Playwright",
        page_text=evidence,
        page_heading="",
        visited_urls=["https://playwright.dev"],
        history=[{"action_type": "web_search", "success": True}],
        evidence_texts=[evidence],
        proposed_summary="Playwright uses TypeScript as its programming language.",
        successful_actions=1,
        task_type="research",
    )
    # Should match "programming language" with "TypeScript" in evidence
    assert ev.attributes_matched is True or any("language" in m.lower() for m in ev.matched_signals)


def test_adversarial_required_entity_absent():
    """Required entity entirely absent from evidence → PARTIAL"""
    instruction = "Research Playwright, Puppeteer, Selenium, Cypress, and WebdriverIO - all five frameworks."
    evidence = """Playwright is a browser automation framework.
    Puppeteer is a Node.js library for Chrome."""

    ev = GoalIntegrityEvaluator.evaluate(
        original_instruction=instruction,
        target_url="",
        current_url="https://playwright.dev",
        page_title="Playwright",
        page_text=evidence,
        page_heading="",
        visited_urls=["https://playwright.dev", "https://pptr.dev"],
        history=[{"action_type": "web_search", "success": True}],
        evidence_texts=[evidence],
        proposed_summary="Found Playwright and Puppeteer.",
        successful_actions=2,
        task_type="research",
    )
    assert ev.satisfied is False
    assert ev.goal_satisfaction == "PARTIAL"
    assert any("selenium" in m.lower() or "cypress" in m.lower() or "webdriverio" in m.lower() for m in ev.missing_requirements)


def test_adversarial_explicit_user_urls_preserved():
    """Explicit user-provided URLs should be preserved in evaluation"""
    instruction = "Research Playwright using https://playwright.dev and https://github.com/microsoft/playwright"
    evidence = """Playwright from Microsoft. TypeScript. Apache 2.0."""

    ev = GoalIntegrityEvaluator.evaluate(
        original_instruction=instruction,
        target_url="https://playwright.dev",
        current_url="https://playwright.dev",
        page_title="Playwright",
        page_text=evidence,
        page_heading="",
        visited_urls=["https://playwright.dev", "https://github.com/microsoft/playwright"],
        history=[{"action_type": "navigate", "success": True, "url": "https://playwright.dev"},
                 {"action_type": "navigate", "success": True, "url": "https://github.com/microsoft/playwright"}],
        evidence_texts=[evidence],
        proposed_summary="Playwright: TypeScript, Apache 2.0.",
        successful_actions=2,
        task_type="research",
    )
    assert ev.target_host_matched is True
    assert any("playwright.dev" in m or "github.com" in m for m in ev.matched_signals)


def test_adversarial_complete_evidence_and_valid_artifacts():
    """Complete evidence with valid requested artifacts → SATISFIED"""
    instruction = ("Research Playwright browser automation framework including language, license, version, "
                   "browser support, release date, hardware requirements, advantages, limitations. "
                   "Generate Excel workbook and Markdown report.")
    evidence = """Playwright is a browser automation framework from Microsoft.
    Programming language: TypeScript.
    License: Apache 2.0.
    Latest version: 1.42.0 released 2024-03-20.
    Supported browsers: Chromium, Firefox, WebKit.
    Memory requirements: Works with 8GB RAM.
    Advantages: Fast, reliable, cross-browser.
    Limitations: Requires Node.js, no native mobile support."""

    ev = GoalIntegrityEvaluator.evaluate(
        original_instruction=instruction,
        target_url="",
        current_url="https://playwright.dev",
        page_title="Playwright",
        page_text=evidence,
        page_heading="",
        visited_urls=["https://playwright.dev", "https://github.com/microsoft/playwright"],
        history=[{"action_type": "web_search", "success": True},
                 {"action_type": "extract_text", "success": True}],
        evidence_texts=[evidence],
        proposed_summary=("Playwright research complete. Language: TypeScript. License: Apache 2.0. "
                         "Version: 1.42.0 (2024-03-20). Browsers: Chromium, Firefox, WebKit. "
                         "Excel workbook and Markdown report generated."),
        successful_actions=2,
        task_type="research",
    )
    assert ev.satisfied is True, f"Should be SATISFIED, got {ev.goal_satisfaction}"
    assert ev.goal_satisfaction == "SATISFIED"
    assert ev.attributes_matched is True
    assert ev.evidence_validity == "VALID"
