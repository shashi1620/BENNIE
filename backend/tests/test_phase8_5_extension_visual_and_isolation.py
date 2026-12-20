import asyncio
import json
from pathlib import Path
import uuid
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
import pytest

from backend.core.config import settings
from backend.database.db import init_db
from backend.database.repository import TaskRepository
from backend.execution.browser import BrowserManager
from backend.execution.primitives import BrowserPrimitives
from backend.grounding.grounder import GroundingResolver
from backend.main import app
from backend.models.provider import BaseModelProvider, ModelDecision
from backend.orchestration.task_runner import TaskRunner
from backend.perception.dom_extractor import DOMExtractor
from backend.schemas.enums import ActionType, TaskStatus, TaskType


@pytest.mark.asyncio
async def test_extension_manifest_handover_approval_sanitization_and_cookie_rejection():
    await init_db()
    ext_dir = Path(__file__).resolve().parent.parent.parent / "extension"
    manifest = json.loads((ext_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 3
    assert manifest["permissions"] == ["activeTab"]
    assert all("127.0.0.1" in hp or "localhost" in hp for hp in manifest["host_permissions"])
    popup_js = (ext_dir / "popup.js").read_text(encoding="utf-8")
    assert "document.cookie" not in popup_js
    assert "chrome.cookies" not in popup_js
    assert "sanitizeTabUrl" in popup_js

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        st = await client.get("/api/extension/status")
        assert st.status_code == 200
        assert st.json()["manifest_present"] is True
        assert st.json()["local_only"] is True

        # Rejects non-HTTP(S) schemes from extension handover
        for bad_url in ("javascript:alert(1)", "file:///etc/passwd", "data:text/html,<script>1</script>"):
            r_bad = await client.post("/api/extension/handover", json={"url": bad_url, "auto_start": False})
            assert r_bad.status_code == 400

        # Rejects forbidden cookie / credential payload fields via extra="forbid"
        r_secret = await client.post(
            "/api/extension/handover",
            json={
                "url": "https://example.com/dashboard",
                "cookies": "session=abc123",
                "auto_start": False,
            },
        )
        assert r_secret.status_code == 422

        # Strips sensitive query params, userinfo, and fragments from handed-over URL
        r_clean = await client.post(
            "/api/extension/handover",
            json={
                "url": "https://user:pass@example.com/account?token=secret123&session_id=xyz&view=summary#access_token=abc",
                "instruction": "Summarize visible account summary",
                "auto_start": False,
            },
        )
        assert r_clean.status_code == 200
        data_clean = r_clean.json()
        assert data_clean["url"] == "https://example.com/account?view=summary"
        assert "token=secret123" not in data_clean["url"]
        assert "user:pass" not in data_clean["url"]
        assert set(data_clean["redacted_params"]) >= {"userinfo", "token", "session_id", "fragment"}

        # Explicit approval gate: auto_start=True WITHOUT user_approved=True stages AWAITING_APPROVAL instead of running
        r_stage = await client.post(
            "/api/extension/handover",
            json={
                "url": "https://example.com/report",
                "instruction": "Inspect report",
                "auto_start": True,
                "user_approved": False,
            },
        )
        assert r_stage.status_code == 200
        assert r_stage.json()["status"] == TaskStatus.AWAITING_APPROVAL.value
        assert r_stage.json()["requires_approval"] is True


@pytest.mark.asyncio
async def test_visual_grounding_scroll_overlap_label_mismatch_and_screenshot(tmp_path: Path):
    html_file = tmp_path / "visual_grounding.html"
    html_file.write_text(
        """<!doctype html><html><head><title>Visual Grounding Fixture</title>
        <style>
          body { margin: 0; font-family: sans-serif; height: 2200px; }
          #targetBtn { position: absolute; left: 60px; top: 80px; width: 160px; height: 42px; }
          #scrolledBtn { position: absolute; left: 60px; top: 1100px; width: 180px; height: 42px; }
          #overlay { display: none; position: fixed; left: 20px; top: 40px; width: 320px; height: 140px; background: rgba(0,0,0,0.85); color: #fff; z-index: 9999; }
        </style></head><body>
        <button id="targetBtn" onclick="document.getElementById('out').innerText='TargetClicked'">Primary Action</button>
        <div id="overlay">Modal Overlay Blocking Click</div>
        <div id="out" style="margin-top:200px">Idle</div>
        <button id="scrolledBtn" onclick="document.getElementById('out').innerText='ScrolledClicked'">Lower Section</button>
        </body></html>""",
        encoding="utf-8",
    )

    bm = BrowserManager.get_instance()
    sid = f"vis_{uuid.uuid4().hex[:6]}"
    page = await bm.get_page(session_id=sid)
    try:
        nav = await BrowserPrimitives.navigate(page, html_file.as_uri())
        assert nav["success"] is True

        elements = await DOMExtractor.extract_interactive_elements(page)
        btn = next(e for e in elements if "Primary Action" in (e.text or ""))
        coords = GroundingResolver.get_visual_coordinates(btn)
        assert coords is not None and "scroll_y" in coords

        # 1. Valid coordinate click succeeds cleanly + screenshot evidence works
        res_ok = await BrowserPrimitives.click_coordinates(
            page,
            coords["x"],
            coords["y"],
            expected_selector=btn.selector,
            expected_text="Primary Action",
            captured_scroll_x=coords["scroll_x"],
            captured_scroll_y=coords["scroll_y"],
        )
        assert res_ok["success"] is True
        assert res_ok["mode"] == "dom_bbox_coordinates"
        assert await page.locator("#out").inner_text() == "TargetClicked"

        shot = tmp_path / "coord_evidence.png"
        shot_res = await BrowserPrimitives.capture_screenshot(page, str(shot))
        assert shot_res == str(shot) and shot.exists() and shot.stat().st_size > 100

        # 2. Label mismatch detection
        res_lbl = await BrowserPrimitives.click_coordinates(
            page,
            coords["x"],
            coords["y"],
            expected_selector=btn.selector,
            expected_text="Delete Account",
        )
        assert res_lbl["success"] is False and res_lbl.get("label_mismatch") is True

        # 3. Overlapping modal blocks coordinate click (`document.elementFromPoint` detects occlusion)
        await page.evaluate("() => { document.getElementById('overlay').style.display = 'block'; }")
        res_occ = await BrowserPrimitives.click_coordinates(
            page,
            coords["x"],
            coords["y"],
            expected_selector=btn.selector,
            expected_text="Primary Action",
        )
        assert res_occ["success"] is False
        assert res_occ.get("occluded") is True
        # DOM text remains unchanged — blind click did not hit the overlay or wrong button
        assert await page.locator("#out").inner_text() == "TargetClicked"

        # 4. Stale bbox after viewport scrolls off-screen
        await page.evaluate("() => { document.getElementById('overlay').style.display = 'none'; window.scrollTo(0, 900); }")
        res_stale = await BrowserPrimitives.click_coordinates(
            page,
            coords["x"],
            coords["y"],
            expected_selector=btn.selector,
            captured_scroll_x=coords["scroll_x"],
            captured_scroll_y=coords["scroll_y"],
        )
        assert res_stale["success"] is False
        assert res_stale.get("stale_bbox") is True

        # 5. Re-grounding after scroll finds lower button accurately
        fresh_els = await DOMExtractor.extract_interactive_elements(page)
        low_btn = next(e for e in fresh_els if "Lower Section" in (e.text or ""))
        low_coords = GroundingResolver.get_visual_coordinates(low_btn)
        res_low = await BrowserPrimitives.click_coordinates(
            page,
            low_coords["x"],
            low_coords["y"],
            expected_selector=low_btn.selector,
            expected_text="Lower Section",
            captured_scroll_x=low_coords["scroll_x"],
            captured_scroll_y=low_coords["scroll_y"],
        )
        assert res_low["success"] is True
        assert await page.locator("#out").inner_text() == "ScrolledClicked"
    finally:
        await bm.close_session(sid)


class _SimpleExtractProvider(BaseModelProvider):
    async def decide_next_action(self, goal, current_url, dom_summary, history, step_index, retry_count=0, memory_context=None, page_text_snippet=""):
        if not any(h.get("action_type") == "extract" for h in history):
            return ModelDecision(action=ActionType.EXTRACT_TEXT, reason="Extract isolated page", expected_result="Extracted")
        return ModelDecision(
            action=ActionType.FINISH,
            is_task_complete=True,
            final_summary=page_text_snippet.strip()[:160],
            reason="Done",
            expected_result="Done",
        )


@pytest.mark.asyncio
async def test_concurrent_browser_task_isolation_and_ownership_authorization(tmp_path: Path):
    await init_db()
    page_a = tmp_path / "site_a.html"
    page_b = tmp_path / "site_b.html"
    page_a.write_text("<html><head><title>Tenant A</title></head><body><h1>Tenant A Secret</h1><script>document.cookie='tenant=alpha';</script></body></html>", encoding="utf-8")
    page_b.write_text("<html><head><title>Tenant B</title></head><body><h1>Tenant B Data</h1><script>document.cookie='tenant=beta';</script></body></html>", encoding="utf-8")

    # 1. Verify isolated BrowserManager contexts do not share cookies or active pages
    bm = BrowserManager.get_instance()
    pg1 = await bm.get_page(session_id="sess_iso_1")
    pg2 = await bm.get_page(session_id="sess_iso_2")
    await BrowserPrimitives.navigate(pg1, page_a.as_uri())
    await BrowserPrimitives.navigate(pg2, page_b.as_uri())
    assert pg1 != pg2
    assert await pg1.title() == "Tenant A"
    assert await pg2.title() == "Tenant B"
    bm.set_user_takeover(True, session_id="sess_iso_1")
    assert bm.is_user_takeover("sess_iso_1") is True
    assert bm.is_user_takeover("sess_iso_2") is False
    await bm.close_session("sess_iso_1")
    await bm.close_session("sess_iso_2")

    # 2. Run two real TaskRunners concurrently with isolated sessions
    ta = f"iso_a_{uuid.uuid4().hex[:6]}"
    tb = f"iso_b_{uuid.uuid4().hex[:6]}"
    await TaskRepository.create_task(ta, "Extract Tenant A content", "Extract Tenant A content", TaskType.RESEARCH, user_id="user_alpha")
    await TaskRepository.create_task(tb, "Extract Tenant B content", "Extract Tenant B content", TaskType.RESEARCH, user_id="user_beta")

    orig_delay = settings.action_delay_ms
    settings.action_delay_ms = 30
    try:
        r_a = TaskRunner(ta, "Extract Tenant A content", target_url=page_a.as_uri())
        r_a.model_provider = _SimpleExtractProvider()
        r_b = TaskRunner(tb, "Extract Tenant B content", target_url=page_b.as_uri())
        r_b.model_provider = _SimpleExtractProvider()
        await asyncio.gather(r_a.run(), r_b.run())
    finally:
        settings.action_delay_ms = orig_delay

    rec_a = await TaskRepository.get_task(ta)
    rec_b = await TaskRepository.get_task(tb)
    assert rec_a.status == TaskStatus.COMPLETED and "Tenant A" in rec_a.result_summary
    assert rec_b.status == TaskStatus.COMPLETED and "Tenant B" in rec_b.result_summary
    assert "Tenant B" not in rec_a.result_summary
    assert "Tenant A" not in rec_b.result_summary

    # 3. API & WebSocket ownership boundaries reject cross-user access
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        ok_a = await client.get(f"/api/tasks/{ta}", headers={"X-Bennie-Owner": "user_alpha"})
        assert ok_a.status_code == 200
        forbidden_a = await client.get(f"/api/tasks/{ta}", headers={"X-Bennie-Owner": "user_beta"})
        assert forbidden_a.status_code == 403
        forbidden_cancel = await client.post(f"/api/tasks/{ta}/cancel", headers={"X-Bennie-Owner": "user_beta"})
        assert forbidden_cancel.status_code == 403

        # Automation ownership check
        auto_resp = await client.post(
            "/api/automations",
            json={"name": "Owner Test Auto", "task_instruction": "Inspect example", "interval_seconds": 300},
            headers={"X-Bennie-Owner": "user_alpha"},
        )
        assert auto_resp.status_code == 200
        auto_id = auto_resp.json()["id"]
        assert (await client.post(f"/api/automations/{auto_id}/toggle?enabled=false", headers={"X-Bennie-Owner": "user_beta"})).status_code == 403
        assert (await client.delete(f"/api/automations/{auto_id}", headers={"X-Bennie-Owner": "user_beta"})).status_code == 403
        assert (await client.delete(f"/api/automations/{auto_id}", headers={"X-Bennie-Owner": "user_alpha"})).status_code == 200

    # 4. Async WebSocket owner check (pure async, no blocking TestClient on active BrowserManager loop)
    from backend.api.websocket import ws_manager
    ws_manager.register_task_owner(ta, "user_alpha")
    assert ws_manager.is_owner_authorized(ta, "user_alpha") is True
    assert ws_manager.is_owner_authorized(ta, "user_beta") is False


def test_websocket_task_owner_isolation_sync():
    """Isolated synchronous TestClient test verifying WebSocket room ownership enforcement."""
    from starlette.websockets import WebSocketDisconnect
    from backend.api.websocket import ws_manager

    tid = f"ws_iso_{uuid.uuid4().hex[:6]}"
    ws_manager.register_task_owner(tid, "user_alpha")
    with TestClient(app) as sync_client:
        with pytest.raises((WebSocketDisconnect, Exception)):
            with sync_client.websocket_connect(f"/api/ws/tasks/{tid}?owner=user_beta"):
                pass
        with sync_client.websocket_connect(f"/api/ws/tasks/{tid}?owner=user_alpha") as ws:
            assert ws is not None
