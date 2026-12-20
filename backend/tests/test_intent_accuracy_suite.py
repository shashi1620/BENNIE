import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import AsyncMock, patch

import pytest

from backend.agents.chat_agent import ChatAgent
from backend.database.db import init_db
from backend.database.repository import TaskRepository
from backend.orchestration.task_runner import TaskRunner, TaskStatus
from backend.domain.cortex_integration import get_domain_aware_cortex
from backend.planning.cortex import IntentType
from backend.schemas.task import TaskType, build_intent_contract


PAGES = {
    "/python": """<!doctype html><html><head><title>Python Programming Language</title></head><body>
        <h1>Python</h1>
        <p>Python is a high-level, interpreted programming language known for readability, dynamic typing, and rich standard libraries.</p>
        <p>Main features include cross-platform portability, automatic memory management, and extensive ecosystem support.</p>
    </body></html>""",
    "/compare_full": """<!doctype html><html><head><title>Python vs Go</title></head><body>
        <h1>Python and Go Comparison</h1>
        <p>Performance: Go compiles to native machine code for fast execution, while Python is interpreted and slower in raw CPU loops.</p>
        <p>Syntax: Python emphasizes concise, indentation-based syntax, whereas Go uses C-like curly-brace syntax with static typing.</p>
        <p>Concurrency: Go provides built-in goroutines and channels for lightweight concurrency, while Python uses asyncio and threading constrained by the GIL.</p>
    </body></html>""",
    "/compare_missing_conc": """<!doctype html><html><head><title>Python vs Go</title></head><body>
        <h1>Python and Go Overview</h1>
        <p>Performance: Go is compiled and fast, whereas Python is interpreted.</p>
        <p>Syntax: Python uses clean indentation, while Go uses explicit braces.</p>
    </body></html>""",
    "/rest": """<!doctype html><html><head><title>REST APIs Overview</title></head><body>
        <h1>REST APIs</h1>
        <p>REST APIs expose resources over HTTP methods such as GET, POST, PUT, and DELETE.</p>
        <p>Responses use standard HTTP status codes including 200 OK, 201 Created, 400 Bad Request, and 404 Not Found.</p>
    </body></html>""",
    "/quotes10": "<!doctype html><html><head><title>Quotes</title></head><body>" + "".join(
        f'<div class="quote"><span class="text">Quote number {i} on engineering discipline.</span><small class="author">Author {i}</small><span class="tags">tag{i}</span></div>'
        for i in range(1, 11)
    ) + "</body></html>",
    "/irrelevant": """<!doctype html><html><head><title>Sourdough Bread Recipe</title></head><body>
        <h1>Baking Sourdough</h1>
        <p>Mix flour, water, salt, and starter dough, then knead and bake at 230C for 40 minutes.</p>
    </body></html>""",
    "/crispr": """<!doctype html><html><head><title>CRISPR Gene Editing</title></head><body>
        <h1>CRISPR Gene Editing</h1>
        <p>CRISPR is a genome-editing technology derived from bacterial defense systems using Cas9 nucleases.</p>
        <p>Key applications include correcting genetic disorders, developing disease-resistant crops, and functional genomics research.</p>
    </body></html>""",
}


def _start_server():
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = PAGES.get(self.path, PAGES["/python"])
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))

    srv = HTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, port


@pytest.mark.asyncio
async def test_intent_accuracy_tests_a_through_i():
    await init_db()
    tt = list(TaskType)[0]
    srv, port = _start_server()
    try:
        # Test A: Research
        t_a = f"ia_a_{int(time.time())}"
        g_a = "Research Python programming language and explain its main features."
        await TaskRepository.create_task(t_a, g_a, g_a, tt, user_id="guest")
        with patch(
            "backend.research.search_providers.SearchProviderManager.search_and_discover_sources",
            new=AsyncMock(return_value={"success": True, "discovered_urls": [f"http://127.0.0.1:{port}/python"], "blocked": False}),
        ):
            c_a = await TaskRunner(t_a, g_a, None).run()
        assert c_a.status == TaskStatus.COMPLETED
        assert "python" in str(c_a.extracted_data.get("deliverable")).lower()

        # Test B: Comparison (both subjects + all 3 dimensions)
        t_b = f"ia_b_{int(time.time())}"
        g_b = "Compare Python and Go based on performance, syntax and concurrency."
        await TaskRepository.create_task(t_b, g_b, g_b, tt, user_id="guest")
        with patch(
            "backend.research.search_providers.SearchProviderManager.search_and_discover_sources",
            new=AsyncMock(return_value={"success": True, "discovered_urls": [f"http://127.0.0.1:{port}/compare_full"], "blocked": False}),
        ):
            c_b = await TaskRunner(t_b, g_b, None).run()
        assert c_b.status == TaskStatus.COMPLETED
        assert c_b.extracted_data["deliverable"]["type"] == "comparison"
        assert len(c_b.extracted_data["deliverable"]["rows"]) == 3

        # Test C: Summarization with required topics
        t_c = f"ia_c_{int(time.time())}"
        g_c = "Summarize what REST APIs are, including HTTP methods and status codes."
        await TaskRepository.create_task(t_c, g_c, g_c, tt, user_id="guest")
        with patch(
            "backend.research.search_providers.SearchProviderManager.search_and_discover_sources",
            new=AsyncMock(return_value={"success": True, "discovered_urls": [f"http://127.0.0.1:{port}/rest"], "blocked": False}),
        ):
            c_c = await TaskRunner(t_c, g_c, None).run()
        assert c_c.status == TaskStatus.COMPLETED
        deliv_c = str(c_c.extracted_data["deliverable"]).lower()
        assert "http" in deliv_c and "status" in deliv_c

        # Test D: Exact record count (10 quotes with authors and tags)
        t_d = f"ia_d_{int(time.time())}"
        g_d = f"Open http://127.0.0.1:{port}/quotes10 and extract 10 quotes with authors and tags."
        await TaskRepository.create_task(t_d, g_d, g_d, tt, user_id="guest")
        c_d = await TaskRunner(t_d, g_d, f"http://127.0.0.1:{port}/quotes10").run()
        assert c_d.status == TaskStatus.COMPLETED
        assert len(c_d.extracted_data["deliverable"]["items"]) == 10

        # Test E: Irrelevant source rejected
        t_e = f"ia_e_{int(time.time())}"
        g_e = "Research Python programming language and explain its main features."
        await TaskRepository.create_task(t_e, g_e, g_e, tt, user_id="guest")
        c_e = await TaskRunner(t_e, g_e, f"http://127.0.0.1:{port}/irrelevant").run()
        assert c_e.status == TaskStatus.FAILED
        assert c_e.extracted_data.get("deliverable") is None

        # Test F: Missing requested dimension -> PARTIALLY_COMPLETED
        t_f = f"ia_f_{int(time.time())}"
        g_f = "Compare Python and Go based on performance, syntax and concurrency."
        await TaskRepository.create_task(t_f, g_f, g_f, tt, user_id="guest")
        c_f = await TaskRunner(t_f, g_f, f"http://127.0.0.1:{port}/compare_missing_conc").run()
        assert c_f.status == TaskStatus.PARTIALLY_COMPLETED
        assert any("concurrency" in obj.lower() for obj in (c_f.extracted_data.get("incomplete_objectives") or []))

        # Test G: Ambiguous request -> CLARIFICATION_REQUIRED
        cortex = get_domain_aware_cortex()
        u_g = await cortex.understand_task("Compare them.")
        base_g = u_g.original if hasattr(u_g, "original") else u_g
        assert base_g.intent_type == IntentType.CLARIFICATION_REQUIRED

        # Test H: Chat Mode refuses execution requests & suggests Work Mode without browser launch
        chat_agent = ChatAgent()
        csid = chat_agent.create_session().session_id
        chat_reply = await chat_agent.respond(csid, "Find me the cheapest flight from Delhi to Bangalore.")
        assert "Work Mode" in chat_reply

        # Travel-search intent contract extraction (zero hardcoding)
        travel_c = build_intent_contract("Find me the cheapest flight from Delhi to Bangalore for 20 December.")
        assert travel_c["objective_type"] == "travel_search"
        assert travel_c["travel_params"]["origin"] == "Delhi"
        assert travel_c["travel_params"]["destination"] == "Bangalore"
        assert travel_c["travel_params"]["preference"] == "cheapest"

        # Test I: Cross-domain generalization (unfamiliar subject, zero hardcoding)
        contract_i = build_intent_contract("Research CRISPR gene editing and explain its applications.")
        assert any("crispr" in s for s in contract_i["subjects"])
        t_i = f"ia_i_{int(time.time())}"
        g_i = "Research CRISPR gene editing and explain its applications."
        await TaskRepository.create_task(t_i, g_i, g_i, tt, user_id="guest")
        with patch(
            "backend.research.search_providers.SearchProviderManager.search_and_discover_sources",
            new=AsyncMock(return_value={"success": True, "discovered_urls": [f"http://127.0.0.1:{port}/crispr"], "blocked": False}),
        ):
            c_i = await TaskRunner(t_i, g_i, None).run()
        assert c_i.status == TaskStatus.COMPLETED
        assert "crispr" in str(c_i.extracted_data["deliverable"]).lower()
    finally:
        srv.shutdown()
