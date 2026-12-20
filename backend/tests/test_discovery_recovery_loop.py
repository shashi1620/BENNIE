import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import AsyncMock, patch
import pytest

from backend.schemas.task import TaskStatus, TaskType
from backend.research.search_providers import SearchProviderManager


class _RecoveryFixtureHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        port = self.server.server_address[1]
        if self.path == "/roundup":
            html = f"""<!doctype html>
<html><head><title>Best AI Blogs</title></head>
<body>
  <article>
    <h1>Top AI Learning Links</h1>
    <p>By Jane Doe</p>
    <p>Here are two great official courses to check out:</p>
    <p><a href="http://127.0.0.1:{port}/course-a">AI For Everyone on Coursera</a></p>
    <p><a href="http://127.0.0.1:{port}/course-b">CS50 AI on edX</a></p>
  </article>
</body></html>"""
        elif self.path == "/course-a":
            html = """<!doctype html><html><head><title>AI For Everyone - Coursera</title></head>
<body><main><h1>AI For Everyone</h1><p>Platform: Coursera. Duration: 6 hours. Free to audit.</p></main></body></html>"""
        elif self.path == "/course-b":
            html = """<!doctype html><html><head><title>CS50 AI - edX</title></head>
<body><main><h1>CS50 Introduction to AI</h1><p>Platform: edX Harvard. Duration: 7 weeks. Free.</p></main></body></html>"""
        else:
            html = "<html><head><title>Empty</title></head><body><p>Nothing here.</p></body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(html.encode("utf-8"))

    def log_message(self, format, *args):
        return


def _course_item(url, title, snippet):
    return {"url": url, "title": title, "snippet": snippet, "description": snippet}


@pytest.mark.asyncio
async def test_all_7_discovery_recovery_cases(tmp_path, monkeypatch):
    from backend.core.config import settings
    from backend.database.db import init_db
    from backend.database.repository import TaskRepository
    from backend.orchestration.task_runner import TaskRunner

    monkeypatch.setattr(settings, "db_path", str(tmp_path / "recovery_loop.db"))
    monkeypatch.setattr(settings, "search_max_calls_per_task", 8)
    await init_db()

    srv = HTTPServer(("127.0.0.1", 0), _RecoveryFixtureHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    goal = "Find 5 free AI courses with course names, platforms, duration, free-access status and direct links."

    try:
        # Case 1 & 5: Primary returns 5 irrelevant candidates + duplicates across providers -> Tavily fallback recovers 5 distinct valid courses
        SearchProviderManager._query_cache.clear()
        irrelevant = {
            "success": True,
            "provider": "exa",
            "display_name": "Exa",
            "discovered_urls": [f"http://127.0.0.1:{port}/empty"],
            "discovered_items": [
                _course_item("https://example.com/blog1", "By Jane Doe", "Published on Jan 12, 2026 5 min read"),
                _course_item("https://example.com/blog2", "Table of contents", "Read more"),
            ],
        }
        valid_tavily = {
            "success": True,
            "provider": "tavily",
            "display_name": "Tavily",
            "discovered_urls": [
                "https://www.coursera.org/learn/ai-for-everyone",
                "https://www.edx.org/learn/ai/cs50",
                "https://www.kaggle.com/learn/intro-to-machine-learning",
                "https://course.fast.ai/",
                "https://developers.google.com/machine-learning/crash-course",
            ],
            "discovered_items": [
                _course_item("https://www.coursera.org/learn/ai-for-everyone", "AI For Everyone", "Coursera 6 hours Free to audit"),
                _course_item("https://www.coursera.org/learn/ai-for-everyone", "AI For Everyone", "Coursera 6 hours Free to audit"),  # duplicate
                _course_item("https://www.edx.org/learn/ai/cs50", "CS50 AI", "edX Harvard 7 weeks Free"),
                _course_item("https://www.kaggle.com/learn/intro-to-machine-learning", "Intro to ML", "Kaggle 3 hours Free"),
                _course_item("https://course.fast.ai/", "Practical Deep Learning", "fast.ai 8 weeks Free"),
                _course_item("https://developers.google.com/machine-learning/crash-course", "ML Crash Course", "Google 15 hours Free"),
            ],
        }
        tid1 = "task_rec_case1"
        await TaskRepository.create_task(tid1, goal, goal, TaskType.RESEARCH, user_id="local_user")
        with patch.object(SearchProviderManager, "search_and_discover_sources", new=AsyncMock(side_effect=[irrelevant, valid_tavily])) as mk1:
            ctx1 = await TaskRunner(task_id=tid1, instruction=goal).run()
        assert ctx1.status == TaskStatus.COMPLETED, f"status={ctx1.status} err={ctx1.last_error} calls={mk1.call_count} recs={len(ctx1.extracted_data.get('deliverable_records') or [])} rec_ev={ctx1.extracted_data.get('recovery_events')}"
        assert len(ctx1.extracted_data["deliverable"]["items"]) == 5
        assert ctx1.extracted_data.get("recovery_events"), "Expected Phoenix recovery event"

        # Case 2 & 6: Relevant but incomplete (missing duration) -> targeted follow-up recovers duration
        incomplete_first = {
            "success": True,
            "provider": "exa",
            "display_name": "Exa",
            "discovered_urls": [f"http://127.0.0.1:{port}/empty"],
            "discovered_items": [
                _course_item("https://www.coursera.org/learn/ai-for-everyone", "AI For Everyone", "Coursera Free to audit"),  # missing duration
                _course_item("https://www.edx.org/learn/ai/cs50", "CS50 AI", "edX Harvard 7 weeks Free"),
                _course_item("https://www.kaggle.com/learn/intro-to-machine-learning", "Intro to ML", "Kaggle 3 hours Free"),
                _course_item("https://course.fast.ai/", "Practical Deep Learning", "fast.ai 8 weeks Free"),
                _course_item("https://developers.google.com/machine-learning/crash-course", "ML Crash Course", "Google 15 hours Free"),
            ],
        }
        followup_duration = {
            "success": True,
            "provider": "tavily",
            "display_name": "Tavily",
            "discovered_urls": ["https://www.coursera.org/learn/ai-for-everyone"],
            "discovered_items": [_course_item("https://www.coursera.org/learn/ai-for-everyone", "AI For Everyone", "Takes approx. 6 hours to complete")],
        }
        tid2 = "task_rec_case2"
        await TaskRepository.create_task(tid2, goal, goal, TaskType.RESEARCH, user_id="local_user")
        with patch.object(SearchProviderManager, "search_and_discover_sources", new=AsyncMock(side_effect=[incomplete_first, followup_duration])):
            ctx2 = await TaskRunner(task_id=tid2, instruction=goal).run()
        assert ctx2.status == TaskStatus.COMPLETED
        assert len(ctx2.extracted_data["deliverable"]["items"]) == 5

        # Case 3 & 4: First website is a roundup with 0 direct records -> follows roundup entity_links + merges multi-source
        roundup_init = {
            "success": True,
            "provider": "exa",
            "display_name": "Exa",
            "discovered_urls": [f"http://127.0.0.1:{port}/roundup"],
            "discovered_items": [],
        }
        remaining_3 = {
            "success": True,
            "provider": "tavily",
            "display_name": "Tavily",
            "discovered_urls": [
                "https://www.kaggle.com/learn/intro-to-machine-learning",
                "https://course.fast.ai/",
                "https://developers.google.com/machine-learning/crash-course",
            ],
            "discovered_items": [
                _course_item("https://www.kaggle.com/learn/intro-to-machine-learning", "Intro to ML", "Kaggle 3 hours Free"),
                _course_item("https://course.fast.ai/", "Practical Deep Learning", "fast.ai 8 weeks Free"),
                _course_item("https://developers.google.com/machine-learning/crash-course", "ML Crash Course", "Google 15 hours Free"),
            ],
        }
        tid3 = "task_rec_case3"
        await TaskRepository.create_task(tid3, goal, goal, TaskType.RESEARCH, user_id="local_user")
        with patch.object(SearchProviderManager, "search_and_discover_sources", new=AsyncMock(side_effect=[roundup_init, remaining_3])):
            ctx3 = await TaskRunner(task_id=tid3, instruction=goal).run()
        assert ctx3.status == TaskStatus.COMPLETED, f"status={ctx3.status} recs={[(r.get('name'), r.get('source_url')) for r in (ctx3.extracted_data.get('deliverable_records') or [])]} items={[it.get('name') for it in ctx3.extracted_data.get('deliverable', {}).get('items', [])]}"
        assert len(ctx3.extracted_data["deliverable"]["items"]) == 5

        # Case 7: Budget exhaustion with only 2 valid entities -> honest PARTIALLY_COMPLETED (never fake 5/5)
        monkeypatch.setattr(settings, "search_max_calls_per_task", 2)
        only_two = {
            "success": True,
            "provider": "exa",
            "display_name": "Exa",
            "discovered_urls": [f"http://127.0.0.1:{port}/empty"],
            "discovered_items": [
                _course_item("https://www.kaggle.com/learn/intro-to-machine-learning", "Intro to ML", "Kaggle 3 hours Free"),
                _course_item("https://course.fast.ai/", "Practical Deep Learning", "fast.ai 8 weeks Free"),
            ],
        }
        tid4 = "task_rec_case7"
        await TaskRepository.create_task(tid4, goal, goal, TaskType.RESEARCH, user_id="local_user")
        with patch.object(SearchProviderManager, "search_and_discover_sources", new=AsyncMock(return_value=only_two)):
            ctx4 = await TaskRunner(task_id=tid4, instruction=goal).run()
        assert ctx4.status == TaskStatus.PARTIALLY_COMPLETED
        assert len(ctx4.extracted_data["deliverable"]["items"]) == 2
    finally:
        srv.shutdown()
        srv.server_close()
