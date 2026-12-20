import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import AsyncMock, patch
import pytest

from backend.schemas.task import (
    TaskStatus,
    TaskType,
    build_intent_contract,
    detect_entity_schema,
    validate_entity_record,
)
from backend.research.search_providers import SearchProviderManager


class _MixedFixtureHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/article-only":
            html = """<!doctype html>
<html><head><title>Top AI Trends 2026</title></head>
<body>
  <article>
    <h1>How AI Is Changing Everything in 2026</h1>
    <div class="meta">By Jane Doe</div>
    <div class="meta">Published on Jan 12, 2026</div>
    <div class="meta">7 min read</div>
    <p>Artificial intelligence is transforming industries across healthcare, finance, and software engineering.</p>
    <p>In this article we explore why machine learning skills are becoming essential for modern developers.</p>
    <p>However, choosing the right learning path requires understanding foundational mathematics and coding.</p>
    <p>Moreover, hands-on projects help learners build practical intuition faster than passive reading alone.</p>
    <p>When you start learning neural networks, focus on small reproducible experiments first.</p>
  </article>
</body></html>"""
        else:
            html = """<!doctype html>
<html><head><title>Free AI Courses Directory</title></head>
<body>
  <main>
    <h1>Curated Free AI Courses</h1>
    <ul class="course-list">
      <li class="course-card">
        <h3><a href="https://www.coursera.org/learn/ai-for-everyone">AI For Everyone</a></h3>
        <div class="meta">Coursera • 6 hours • Free to audit</div>
      </li>
      <li class="course-card">
        <h3><a href="https://www.coursera.org/learn/ai-for-everyone">AI For Everyone</a></h3>
        <div class="meta">Coursera • 6 hours • Free to audit (Duplicate)</div>
      </li>
      <li class="course-card">
        <h3><a href="https://www.edx.org/learn/artificial-intelligence/harvard-university-cs50-s-introduction-to-artificial-intelligence-with-python">CS50's Introduction to Artificial Intelligence with Python</a></h3>
        <div class="meta">edX / Harvard • 7 weeks • Free</div>
      </li>
      <li class="course-card">
        <h3><a href="https://www.kaggle.com/learn/intro-to-machine-learning">Intro to Machine Learning</a></h3>
        <div class="meta">Kaggle • 3 hours • Free</div>
      </li>
      <li class="course-card">
        <h3><a href="https://course.fast.ai/">Practical Deep Learning for Coders</a></h3>
        <div class="meta">fast.ai • 8 weeks • Free</div>
      </li>
      <li class="course-card">
        <h3><a href="https://developers.google.com/machine-learning/crash-course">Machine Learning Crash Course</a></h3>
        <div class="meta">Google • 15 hours • Free</div>
      </li>
      <li class="course-card">
        <h3>Incomplete Entry Without Link</h3>
        <div class="meta">Unknown • Free</div>
      </li>
    </ul>
  </main>
</body></html>"""
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(html.encode("utf-8"))

    def log_message(self, format, *args):
        return


def test_schema_entity_validation_rejects_noise_duplicates_and_incomplete():
    contract = build_intent_contract(
        "Find 5 free AI courses with course names, platforms, duration, free-access status and direct links."
    )
    schema = detect_entity_schema(contract)
    assert schema["entity_type"] == "course"
    assert set(["name", "platform", "duration", "free_status", "link"]).issubset(set(schema["mandatory_fields"]))

    # Author/metadata noise rejected
    ok_meta, _, _, _ = validate_entity_record(
        {"text": "By Jane Doe", "link": "https://example.com/post"},
        schema,
        contract,
    )
    assert not ok_meta

    # Incomplete record (missing duration & link) rejected
    ok_inc, _, missing, _ = validate_entity_record(
        {"text": "Some Random Course", "attribution": "Free"},
        schema,
        contract,
    )
    assert not ok_inc and "link" in missing and "duration" in missing

    # Valid course accepted with normalized fields
    ok_valid, norm, missing2, _ = validate_entity_record(
        {
            "text": "AI For Everyone",
            "attribution": "Coursera • 6 hours • Free to audit",
            "link": "https://www.coursera.org/learn/ai-for-everyone",
        },
        schema,
        contract,
    )
    assert ok_valid and not missing2
    assert norm["platform"] == "Coursera"
    assert norm["duration"] == "6 hours"
    assert "Free" in norm["free_status"]


@pytest.mark.asyncio
async def test_exa_triggers_tavily_fallback_when_insufficient():
    mgr = SearchProviderManager()
    SearchProviderManager._query_cache.clear()
    exa_res = {
        "success": True,
        "provider": "exa",
        "display_name": "Exa Search",
        "discovered_urls": ["https://www.coursera.org/learn/ai-for-everyone"],
        "discovered_items": [{"url": "https://www.coursera.org/learn/ai-for-everyone", "title": "AI For Everyone", "snippet": "Coursera 6 hours free"}],
    }
    tavily_res = {
        "success": True,
        "provider": "tavily",
        "display_name": "Tavily Search",
        "discovered_urls": [
            "https://www.kaggle.com/learn/intro-to-machine-learning",
            "https://course.fast.ai/",
            "https://www.edx.org/learn/artificial-intelligence",
            "https://developers.google.com/machine-learning/crash-course",
        ],
        "discovered_items": [
            {"url": "https://www.kaggle.com/learn/intro-to-machine-learning", "title": "Intro to ML", "snippet": "Kaggle 3 hours free"},
            {"url": "https://course.fast.ai/", "title": "Practical Deep Learning", "snippet": "fast.ai 8 weeks free"},
        ],
    }
    with patch.object(mgr, "_search_api_provider", new=AsyncMock(side_effect=[exa_res, tavily_res])) as mock_api:
        import time as _t_fb
        res = await mgr.search_and_discover_sources(None, f"free AI courses test offline fallback {_t_fb.time()}", desired_count=5)
        assert mock_api.call_count == 2, f"res={res}"
        assert len(res["discovered_urls"]) == 5


@pytest.mark.asyncio
async def test_offline_article_fails_and_valid_courses_succeed(tmp_path, monkeypatch):
    from backend.core.config import settings
    from backend.database.db import init_db
    from backend.database.repository import TaskRepository
    from backend.orchestration.task_runner import TaskRunner

    monkeypatch.setattr(settings, "db_path", str(tmp_path / "offline_entity.db"))
    await init_db()

    srv = HTTPServer(("127.0.0.1", 0), _MixedFixtureHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    try:
        # 1) Article-only page with 5 paragraphs + author metadata MUST FAIL (never 5/5 courses!)
        tid_art = "task_off_article_001"
        goal = "Find 5 free AI courses with course names, platforms, duration, free-access status and direct links."
        await TaskRepository.create_task(tid_art, goal, goal, TaskType.RESEARCH, user_id="local_user")
        ctx_art = await TaskRunner(task_id=tid_art, instruction=goal, target_url=f"http://127.0.0.1:{port}/article-only").run()
        assert ctx_art.status == TaskStatus.FAILED, f"Article-only page must FAIL, got {ctx_art.status}"

        # 2) Mixed directory with duplicate + incomplete + 5 valid distinct courses MUST SUCCEED with 5 entity_cards
        tid_ok = "task_off_courses_001"
        await TaskRepository.create_task(tid_ok, goal, goal, TaskType.RESEARCH, user_id="local_user")
        ctx_ok = await TaskRunner(task_id=tid_ok, instruction=goal, target_url=f"http://127.0.0.1:{port}/courses").run()
        assert ctx_ok.status == TaskStatus.COMPLETED, f"Expected COMPLETED, got {ctx_ok.status}: {ctx_ok.last_error}"
        deliv = ctx_ok.extracted_data.get("deliverable") or {}
        assert deliv.get("type") == "entity_cards"
        assert len(deliv.get("items") or []) == 5
        names = [it["name"] for it in deliv["items"]]
        assert len(set(names)) == 5
        assert all(it.get("platform") and it.get("duration") and it.get("free_status") and it.get("link") for it in deliv["items"])
    finally:
        srv.shutdown()
        srv.server_close()
