"""
Automated tests for Result System Refinement, Verification Repair, Cortex Workflow Classification,
and Advanced Work Mode Form/Shopping/Booking Capabilities.
"""

import http.server
import socketserver
import threading
import pytest

from backend.execution.universal_navigator import PagePerception
from backend.orchestration.task_runner import TaskContext, TaskRunner, TaskStatus
from backend.planning.cortex import CortexPlanner, IntentType
from backend.schemas.task import build_structured_result


def test_dynamic_structured_result_formats():
    for fmt, payload in [
        ("table", {"type": "table", "headers": ["Name", "Lang"], "rows": [["cpython", "C"]]}),
        ("bullet_list", {"type": "bullet_list", "items": [{"text": "Point A", "attribution": ""}]}),
        ("numbered_list", {"type": "numbered_list", "items": [{"text": "Item 1", "attribution": "Auth"}]}),
        ("text", {"type": "text", "heading": "Summary", "paragraphs": ["Concise summary."]}),
        ("steps", {"type": "steps", "items": [{"title": "Step 1", "detail": "Do X"}]}),
        ("comparison", {"type": "comparison", "headers": ["Item", "Price"], "rows": [["A", "10"]], "conclusion": "A wins"}),
    ]:
        sr = build_structured_result(
            task_id=f"t_{fmt}",
            status=TaskStatus.COMPLETED,
            title=f"Test {fmt}",
            summary="Done",
            deliverable=payload,
            extracted_data={"warnings": ["Optional note"] if fmt == "table" else []},
        )
        assert sr["status"] == "Success"
        assert sr["deliverable"]["type"] == fmt
        if fmt == "table":
            assert sr["warnings"] == ["Optional note"]


def test_cortex_workflow_classification_and_approval_flags():
    cortex = CortexPlanner()
    wf_shop = cortex.classify_workflow_context("Find a laptop under ₹60,000 with 16 GB RAM and compare five options.", {}, IntentType.RESEARCH)
    assert wf_shop["workflow_category"] == "shopping"
    assert wf_shop["requested_output_format"] == "comparison"
    assert "requires_explicit_approval" not in wf_shop["risk_indicators"]

    wf_buy = cortex.classify_workflow_context("Purchase the selected laptop now.", {"is_state_changing": True, "side_effects": ["purchase"]}, IntentType.ACTION)
    assert wf_buy["workflow_category"] == "approval_required"
    assert "requires_explicit_approval" in wf_buy["risk_indicators"]

    wf_form = cortex.classify_workflow_context("Fill the application form without submitting.", {}, IntentType.ACTION)
    assert wf_form["workflow_category"] == "form_filling"
    assert "requires_explicit_approval" not in wf_form["risk_indicators"]

    wf_book = cortex.classify_workflow_context("Search hotels in Kyoto and compare prices.", {}, IntentType.RESEARCH)
    assert wf_book["workflow_category"] == "booking"


@pytest.mark.asyncio
async def test_optional_vs_mandatory_verification_and_meta_description():
    runner = TaskRunner()

    # Optional field (language) missing on 1 of 3 repos -> COMPLETED with warning
    ctx_opt = TaskContext(task_id="opt_1", domain_id="", goal="Extract 3 trending repositories with their programming languages.")
    recs = [
        {"text": "org/repo1", "attribution": "Python", "source_url": "https://github.com/trending"},
        {"text": "org/repo2", "attribution": "Rust", "source_url": "https://github.com/trending"},
        {"text": "org/docs-only", "attribution": "", "source_url": "https://github.com/trending"},
    ]
    ctx_opt.perceptions.append(PagePerception(url="https://github.com/trending", page_type="list", title="Trending", main_content=" ".join(r["text"] for r in recs)))
    ctx_opt.extracted_data["deliverable_records"] = recs
    await runner._final_verification(ctx_opt)
    assert ctx_opt.status == TaskStatus.COMPLETED
    assert len(ctx_opt.extracted_data["warnings"]) == 1

    # Mandatory field (author) missing on 1 of 3 quotes -> PARTIALLY_COMPLETED
    ctx_mand = TaskContext(task_id="mand_1", domain_id="", goal="Extract 3 quotes with their authors.")
    ctx_mand.perceptions.append(PagePerception(url="https://quotes.test", page_type="list", title="Quotes", main_content=" ".join(r["text"] for r in recs)))
    ctx_mand.extracted_data["deliverable_records"] = recs
    await runner._final_verification(ctx_mand)
    assert ctx_mand.status == TaskStatus.PARTIALLY_COMPLETED

    # Meta description outside <main>.innerText -> COMPLETED when meta_description is present
    ctx_meta = TaskContext(task_id="meta_1", domain_id="", goal="Open https://github.com/python/cpython and extract its name and description.")
    ctx_meta.perceptions.append(PagePerception(url="https://github.com/python/cpython", page_type="repo", title="GitHub - python/cpython", main_content="python / cpython README content"))
    ctx_meta.extracted_data["page_metadata"] = {
        "title": "GitHub - python/cpython: The Python programming language",
        "description": "The Python programming language. Contribute to python/cpython development.",
        "meta_description": "The Python programming language. Contribute to python/cpython development.",
        "url": "https://github.com/python/cpython",
    }
    await runner._final_verification(ctx_meta)
    assert ctx_meta.status == TaskStatus.COMPLETED


@pytest.mark.asyncio
async def test_local_form_filling_and_shopping_comparison_workflows():
    submitted = {"flag": False}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/form":
                html = """<html><head><title>Local Form</title></head><body><main>
                <form action="/submit" method="post">
                  <label for="full_name">Full Name</label>
                  <input id="full_name" name="full_name" type="text" required />
                  <label for="email">Email</label>
                  <input id="email" name="email" type="email" required />
                  <label for="plan">Plan</label>
                  <select id="plan" name="plan"><option>Basic</option><option>Pro</option></select>
                  <label for="pwd">Password</label>
                  <input id="pwd" name="password" type="password" />
                  <button type="submit">Submit</button>
                </form></main></body></html>"""
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(html.encode())
            elif self.path == "/shop":
                html = """<html><head><title>Laptops</title></head><body><main>
                <div class="product"><h3>AlphaBook 16GB</h3><span class="price">₹54,990</span></div>
                <div class="product"><h3>BetaPro 16GB</h3><span class="price">₹58,500</span></div>
                <div class="product"><h3>GammaLite 16GB</h3><span class="price">₹52,000</span></div>
                </main></body></html>"""
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(html.encode())
            else:
                self.send_response(404)
                self.end_headers()

        def do_POST(self):
            submitted["flag"] = True
            self.send_response(200)
            self.end_headers()

    srv = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        # Form filling without submitting (and password masking)
        cf = await TaskRunner().execute_task(
            goal=f"Open http://127.0.0.1:{port}/form and fill Full Name: Alice Smith, Email: alice@example.com, Plan: Pro, Password: secret123 without submitting.",
            task_id="wf_form_1",
        )
        assert cf.status == TaskStatus.COMPLETED
        assert submitted["flag"] is False
        filled = cf.extracted_data["form_result"]["filled"]
        assert filled["Full Name"]["verified"] is True
        assert filled["Email"]["verified"] is True
        assert filled["Password"]["value"] == "***"

        # Shopping comparison in comparison/table format
        cs = await TaskRunner().execute_task(
            goal=f"Open http://127.0.0.1:{port}/shop and compare 3 laptops with their prices.",
            task_id="wf_shop_1",
        )
        assert cs.status == TaskStatus.COMPLETED
        assert cs.extracted_data["deliverable"]["type"] == "comparison"
        assert len(cs.extracted_data["deliverable"]["rows"]) == 3
    finally:
        srv.shutdown()
