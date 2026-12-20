import asyncio
from unittest.mock import AsyncMock, patch
import pytest


def test_research_intent_hinglish_comparison_and_sources():
    from backend.schemas.task import build_intent_contract

    ic_hi = build_intent_contract("Quantum computing kya hai aur iske fayde aur nuksan batao.")
    assert ic_hi["objective_type"] in ("research", "comparison")
    assert "advantages" in ic_hi["required_topics"]
    assert "disadvantages" in ic_hi["required_topics"]
    assert "quantum computing" in ic_hi["search_query"].lower()

    ic_cmp = build_intent_contract("Compare PostgreSQL and SQLite based on concurrency, deployment and use cases.")
    assert ic_cmp["objective_type"] == "comparison"
    assert ic_cmp["subjects"] == ["postgresql", "sqlite"]
    assert ic_cmp["required_topics"] == ["concurrency", "deployment", "use cases"]

    ic_src = build_intent_contract("Research WebAssembly using three reliable sources.")
    assert ic_src["required_sources"] == 3


@pytest.mark.asyncio
async def test_research_multisource_synthesis_fallback_and_failure(tmp_path, monkeypatch):
    from backend.core.config import settings
    from backend.database.db import init_db
    from backend.database.repository import TaskRepository
    from backend.execution.universal_navigator import UniversalNavigator
    from backend.orchestration.task_runner import TaskRunner
    from backend.research.search_providers import SearchProviderManager
    from backend.schemas.task import TaskStatus, TaskType, build_structured_result

    monkeypatch.setattr(settings, "db_path", str(tmp_path / "research_e2e.db"))
    await init_db()

    goal = "Research WebAssembly using two reliable sources and explain its advantages and use cases."
    tid = "task_res_wasm_001"
    await TaskRepository.create_task(tid, goal, goal, TaskType.RESEARCH, user_id="local_user")

    exa_res = {
        "discovered_urls": ["https://webassembly.org/"],
        "discovered_items": [
            {"url": "https://www.dictionary.com/browse/webassembly", "title": "WebAssembly Definition", "snippet": "Dictionary meaning of WebAssembly."},
            {"url": "https://webassembly.org/", "title": "WebAssembly Official", "snippet": "WebAssembly (Wasm) is a binary instruction format for a stack-based virtual machine, enabling near-native performance and portable deployment across web and cloud environments."},
        ],
    }
    tav_res = {
        "discovered_urls": ["https://developer.mozilla.org/en-US/docs/WebAssembly"],
        "discovered_items": [
            {"url": "https://developer.mozilla.org/en-US/docs/WebAssembly", "title": "MDN WebAssembly", "snippet": "WebAssembly advantages include near-native speed, sandboxing security, and use cases such as browser video editing, gaming, and serverless edge computing."},
        ],
    }

    async def fake_nav(self, url, *args, **kwargs):
        raise RuntimeError(f"Page.goto: net::ERR_CONNECTION_RESET at {url}")

    with patch.object(SearchProviderManager, "search_and_discover_sources", new=AsyncMock(side_effect=[exa_res, tav_res, tav_res, tav_res])), \
         patch.object(UniversalNavigator, "navigate_to", new=fake_nav):
        ctx = await asyncio.wait_for(TaskRunner(task_id=tid, instruction=goal).run(), timeout=55.0)

    assert ctx.status == TaskStatus.COMPLETED
    deliv = ctx.extracted_data["deliverable"]
    assert deliv["type"] == "research_report"
    assert len(deliv["citations"]) >= 2
    assert not any("dictionary.com" in c["url"] for c in deliv["citations"])

    sr = build_structured_result(
        task_id=tid,
        status=ctx.status,
        title=goal,
        summary=deliv["executive_summary"],
        deliverable=deliv,
    )
    assert len(sr["sources"]) >= 2

    # Missing evidence must fail honestly
    tid_fail = "task_res_empty_001"
    await TaskRepository.create_task(tid_fail, "Research Zyxwvut999", "Research Zyxwvut999", TaskType.RESEARCH, user_id="local_user")
    empty_res = {"discovered_urls": [], "discovered_items": []}
    with patch.object(SearchProviderManager, "search_and_discover_sources", new=AsyncMock(return_value=empty_res)), \
         patch.object(UniversalNavigator, "navigate_to", new=fake_nav):
        ctx_fail = await asyncio.wait_for(TaskRunner(task_id=tid_fail, instruction="Research Zyxwvut999").run(), timeout=30.0)
    assert ctx_fail.status == TaskStatus.FAILED
