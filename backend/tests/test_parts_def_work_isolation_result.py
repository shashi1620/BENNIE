import threading
import time
from http.server import HTTPServer, BaseHTTPRequestHandler
import pytest
from httpx import AsyncClient, ASGITransport

from backend.main import app
from backend.database.db import init_db
from backend.database.repository import TaskRepository
from backend.execution.browser import BrowserManager, close_browser_manager
from backend.schemas.enums import TaskStatus, TaskType
from backend.schemas.task import TaskStep, EvidenceItem, build_structured_result


class _MockSiteHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = (
            b"<html><head><title>Mock Flight Deal</title></head>"
            b"<body><h1>Flight BLR to DEL</h1>"
            b"<div id='price'>Rs 4,500</div><div id='time'>09:30 AM</div>"
            b"<a id='next' href='/details'>Details</a></body></html>"
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        return


@pytest.mark.asyncio
async def test_part_df_structured_result_states():
    await init_db()

    # 1. Success state
    s_steps = [
        TaskStep(
            id="st1", task_id="t_ok", sequence=1, action_type="navigate",
            action_summary="Open mock flight page", expected_result="Page loaded",
            actual_result="Loaded", status="COMPLETED",
            started_at="2026-12-16T10:00:00+00:00", completed_at="2026-12-16T10:00:01.200000+00:00",
        )
    ]
    s_ev = [
        EvidenceItem(
            id="ev1", task_id="t_ok", step_id="st1", evidence_type="extraction",
            source_url="http://127.0.0.1:9000", source_title="Price", content="Rs 4,500",
            timestamp="2026-12-16T10:00:01+00:00",
        )
    ]
    sr_ok = build_structured_result(
        task_id="t_ok",
        status=TaskStatus.COMPLETED,
        title="Check flight price",
        summary="Found flight BLR to DEL at Rs 4,500.",
        evidence=s_ev,
        steps=s_steps,
        duration_ms=1450.5,
        extracted_data={"flight": "BLR-DEL", "price": "Rs 4,500"},
    )
    assert sr_ok["status"] == "Success"
    assert sr_ok["task_id"] == "t_ok"
    assert sr_ok["duration_ms"] == 1450.5
    assert any(f["label"] == "Flight" and f["value"] == "BLR-DEL" for f in sr_ok["fields"])
    assert sr_ok["steps"][0]["duration_ms"] == 1200.0

    # 2. Needs you (hand-over / approval)
    sr_needs = build_structured_result(
        task_id="t_hold",
        status=TaskStatus.AWAITING_APPROVAL,
        title="Checkout",
        summary="Waiting for explicit approval before payment.",
        steps=s_steps,
        duration_ms=800.0,
    )
    assert sr_needs["status"] == "Needs you"

    # 3. Failed (honest partial breakdown)
    f_steps = s_steps + [
        TaskStep(
            id="st2", task_id="t_fail", sequence=2, action_type="click",
            action_summary="Click book button", expected_result="Booking page",
            actual_result="Selector timeout", status="FAILED",
            started_at="2026-12-16T10:00:02+00:00", completed_at="2026-12-16T10:00:05+00:00",
        )
    ]
    sr_fail = build_structured_result(
        task_id="t_fail",
        status=TaskStatus.FAILED,
        title="Book ticket",
        steps=f_steps,
        duration_ms=5000.0,
        error_message="Button not found",
    )
    assert sr_fail["status"] == "Failed"
    assert "1/2" in sr_fail["summary"]
    assert "Button not found" in sr_fail["summary"]

    # 4. Refused (blocked)
    sr_refused = build_structured_result(
        task_id="t_blk",
        status=TaskStatus.BLOCKED,
        title="Access restricted URL",
        error_message="Blocked private network address",
        duration_ms=12.0,
    )
    assert sr_refused["status"] == "Refused"


@pytest.mark.asyncio
async def test_part_de_browser_isolation_and_live_timings(monkeypatch):
    monkeypatch.setenv("BENNIE_REQUIRE_AUTH", "true")
    await init_db()

    server = HTTPServer(("127.0.0.1", 0), _MockSiteHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        # 1. Measure COLD Chromium startup -> first frame -> extraction
        await close_browser_manager()
        BrowserManager._instance = None
        bm = BrowserManager.get_instance()

        t0_cold = time.perf_counter()
        page_cold = await bm.get_page(session_id="cold_task")
        await page_cold.goto(f"http://127.0.0.1:{port}/", wait_until="domcontentloaded")
        _ = await page_cold.screenshot(full_page=False)
        cold_first_frame_ms = round((time.perf_counter() - t0_cold) * 1000.0, 2)
        title_text = await page_cold.title()
        assert title_text == "Mock Flight Deal"
        cold_total_ms = round((time.perf_counter() - t0_cold) * 1000.0, 2)

        # Open an extra tab to verify isolation reset closes extra tabs
        extra_page = await bm.create_page()
        assert len(bm._pages) >= 2

        # Reset workspace tabs via API -> extra tabs closed, primary at about:blank
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            gres = await client.post("/api/auth/guest")
            tok = gres.json()["token"]
            headers = {"Authorization": f"Bearer {tok}"}

            rres = await client.post("/api/browser/reset?session_id=cold_task", headers=headers)
            assert rres.status_code == 200
            assert bm._pages[0].url == "about:blank"
            assert len(bm._pages) == 1

            # 2. Measure PRE-WARMED Chromium -> first frame -> extraction
            t0_warm = time.perf_counter()
            page_warm = bm._pages[0]
            await page_warm.goto(f"http://127.0.0.1:{port}/", wait_until="domcontentloaded")
            _ = await page_warm.screenshot(full_page=False)
            warm_first_frame_ms = round((time.perf_counter() - t0_warm) * 1000.0, 2)
            price_text = await page_warm.locator("#price").inner_text()
            assert price_text == "Rs 4,500"
            warm_total_ms = round((time.perf_counter() - t0_warm) * 1000.0, 2)

            print(
                f"\n[TIMINGS] Cold Chromium: first_frame={cold_first_frame_ms}ms total={cold_total_ms}ms | "
                f"Pre-warmed Chromium: first_frame={warm_first_frame_ms}ms total={warm_total_ms}ms"
            )
            assert warm_first_frame_ms < cold_first_frame_ms

            await client.post("/api/auth/logout", headers=headers)
    finally:
        server.shutdown()
        await close_browser_manager()
