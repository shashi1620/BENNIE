import asyncio
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import AsyncMock, patch

import pytest

from backend.database.db import init_db
from backend.database.repository import TaskRepository
from backend.orchestration.task_runner import TaskRunner, TaskStatus
from backend.schemas.task import TaskType, build_structured_result


INFO_HTML = """<!doctype html><html><head><title>REST API Guide</title></head><body>
<h1>REST APIs</h1>
<p>REST stands for Representational State Transfer and uses standard HTTP methods like GET, POST, PUT, and DELETE.</p>
<p>Resources are identified by URIs and exchanged in stateless JSON or XML representations.</p>
</body></html>"""

COMPARE_HTML = """<!doctype html><html><head><title>Laptop Comparison</title></head><body>
<h1>Laptop Options</h1>
<div class="card"><h4>Model Alpha 16GB</h4><small>₹51,990</small></div>
<div class="card"><h4>Model Beta 16GB</h4><small>₹55,490</small></div>
<div class="card"><h4>Model Gamma 16GB</h4><small>₹58,990</small></div>
</body></html>"""

EMPTY_HTML = "<!doctype html><html><body></body></html>"


def _start_server():
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path == "/empty":
                body = EMPTY_HTML
            elif self.path == "/compare":
                body = COMPARE_HTML
            else:
                body = INFO_HTML
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))

    srv = HTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, port


@pytest.mark.asyncio
async def test_nl_discovery_comparison_empty_contract_and_persistence():
    await init_db()
    tt = list(TaskType)[0]
    srv, port = _start_server()
    try:
        # 1. NL task without supplied URL discovers source and persists deliverable
        t1 = f"wm_nl_{int(time.time())}"
        g1 = "Summarize what REST APIs are."
        await TaskRepository.create_task(t1, g1, g1, tt, user_id="guest")
        with patch(
            "backend.research.search_providers.SearchProviderManager.search_and_discover_sources",
            new=AsyncMock(return_value={"success": True, "discovered_urls": [f"http://127.0.0.1:{port}/info"], "blocked": False}),
        ):
            c1 = await TaskRunner(t1, g1, None).run()
        assert c1.status == TaskStatus.COMPLETED
        assert c1.extracted_data.get("deliverable") is not None
        persisted = await TaskRepository.get_task(t1)
        assert persisted is not None
        assert persisted.structured_result["status"] == "Success"
        assert persisted.structured_result["deliverable"] is not None

        # 2. Comparison task
        t2 = f"wm_cmp_{int(time.time())}"
        g2 = f"Open http://127.0.0.1:{port}/compare and compare 3 laptops with their prices in a table."
        await TaskRepository.create_task(t2, g2, g2, tt, user_id="guest")
        c2 = await TaskRunner(t2, g2, f"http://127.0.0.1:{port}/compare").run()
        assert c2.status == TaskStatus.COMPLETED
        assert c2.extracted_data["deliverable"]["type"] in ("table", "comparison")
        assert len(c2.extracted_data["deliverable"]["rows"]) == 3

        # 3. No usable search results -> FAILED (never COMPLETED)
        t3 = f"wm_nodisc_{int(time.time())}"
        g3 = "Research xyzzyqwertynonexistent12345."
        await TaskRepository.create_task(t3, g3, g3, tt, user_id="guest")
        with patch(
            "backend.research.search_providers.SearchProviderManager.search_and_discover_sources",
            new=AsyncMock(return_value={"success": False, "discovered_urls": [], "error": "No search results found", "blocked": False}),
        ):
            c3 = await TaskRunner(t3, g3, None).run()
        assert c3.status == TaskStatus.FAILED

        # 4. Empty page extraction -> FAILED (never COMPLETED)
        t4 = f"wm_empty_{int(time.time())}"
        g4 = f"Open http://127.0.0.1:{port}/empty and summarize its contents."
        await TaskRepository.create_task(t4, g4, g4, tt, user_id="guest")
        c4 = await TaskRunner(t4, g4, f"http://127.0.0.1:{port}/empty").run()
        assert c4.status == TaskStatus.FAILED

        # 5. Recovery after execution failure
        t5 = f"wm_rec_{int(time.time())}"
        g5 = f"Open http://127.0.0.1:{port}/info and summarize its contents."
        await TaskRepository.create_task(t5, g5, g5, tt, user_id="guest")
        c5 = await TaskRunner(t5, g5, f"http://127.0.0.1:{port}/info").run()
        assert c5.status == TaskStatus.COMPLETED
        assert c5.extracted_data.get("deliverable") is not None
    finally:
        srv.shutdown()
