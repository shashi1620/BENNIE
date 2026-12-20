import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
import pytest

from backend.schemas.task import build_intent_contract, validate_evidence_text, TaskStatus
from backend.agents.chat_agent import ChatAgent


def test_hinglish_weather_location_parsing():
    c1 = build_intent_contract("Mujhe Bengaluru ka aaj ka weather batao.")
    assert c1["objective_type"] == "weather"
    assert c1["subjects"] == ["bengaluru"]
    assert c1["search_query"].lower() == "weather bengaluru"

    c2 = build_intent_contract("Please tell me Delhi ka weather")
    assert c2["subjects"] == ["delhi"]


def test_invalid_error_pages_rejected_by_evidence_gate():
    bad_samples = [
        "Access Denied. You don't have permission to access http://www.makemytrip.com on this server. Reference #18.4f3d.edgesuite.net",
        "Vercel Security Checkpoint: We're verifying your browser before proceeding.",
        "Something went wrong while searching. Unable to find flights for your route right now.",
        "503 Service Temporarily Unavailable",
    ]
    for sample in bad_samples:
        ok, reason = validate_evidence_text(sample)
        assert not ok, f"Expected rejection for: {sample}"


def test_explicit_fallback_urls_and_expected_verification_text():
    c_fb = build_intent_contract(
        "Open http://127.0.0.1:8091. If the page fails to load, recover automatically by opening http://127.0.0.1:8090 instead.",
        target_url="http://127.0.0.1:8091",
    )
    assert c_fb["fallback_urls"] == ["http://127.0.0.1:8090"]

    c_vis = build_intent_contract(
        "Open http://127.0.0.1:8090 and visually identify the green rectangle. Click its center and verify that the page displays GREEN_OK.",
        target_url="http://127.0.0.1:8090",
    )
    assert c_vis["expected_verification_text"] == "GREEN_OK"


@pytest.mark.asyncio
async def test_tasks_and_chats_listing_ownership(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from backend.main import app
    from backend.database.db import init_db
    from backend.core.config import settings

    db_file = str(tmp_path / "test_bennie_list.db")
    monkeypatch.setattr(settings, "db_path", db_file)
    await init_db()

    with TestClient(app) as client:
        gres = client.post("/api/auth/guest")
        assert gres.status_code == 200
        gdata = gres.json()
        headers = {"Authorization": f"Bearer {gdata['token']}"}

        # Create a chat session and check listing
        cs = client.post("/api/chat/sessions", headers=headers)
        assert cs.status_code == 200
        sid = cs.json()["session_id"]
        cl = client.get("/api/chat/sessions", headers=headers)
        assert cl.status_code == 200
        assert any(s["session_id"] == sid for s in cl.json()["sessions"])

        # Create a task row directly via repository and verify GET /api/tasks returns it for this guest
        from backend.database.repository import TaskRepository
        from backend.schemas.task import TaskType
        tid = "task_test_list_001"
        await TaskRepository.create_task(
            tid,
            "Test listing visibility",
            "Test listing visibility",
            TaskType.RESEARCH,
            user_id=gdata["user"]["id"],
        )
        tl = client.get("/api/tasks", headers=headers)
        assert tl.status_code == 200
        tasks = tl.json()["tasks"]
        assert any(t["id"] == tid and t["instruction"] == "Test listing visibility" for t in tasks)


class _GreenBoxHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        html = """<!doctype html>
<html>
<head><title>Visual Target Test</title></head>
<body style="margin:40px;font-family:sans-serif;background:#ffffff;">
  <h1>Visual Perception Target</h1>
  <p>This local verification page demonstrates autonomous Phoenix fallback recovery and visual perception targeting.</p>
  <div id="greenRect" onclick="document.getElementById('result').textContent='GREEN_OK';"
       style="width:180px;height:80px;background:#16a34a;border-radius:6px;cursor:pointer;"></div>
  <p id="result" style="margin-top:20px;font-size:20px;font-weight:bold;">Waiting for action</p>
</body>
</html>"""
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(html.encode("utf-8"))

    def log_message(self, format, *args):
        return


@pytest.mark.asyncio
async def test_phoenix_fallback_and_visual_click_verification(tmp_path, monkeypatch):
    from backend.core.config import settings
    from backend.database.db import init_db
    from backend.database.repository import TaskRepository
    from backend.schemas.task import TaskType
    from backend.orchestration.task_runner import TaskRunner

    db_file = str(tmp_path / "test_bennie_e2e.db")
    monkeypatch.setattr(settings, "db_path", db_file)
    await init_db()

    server = HTTPServer(("127.0.0.1", 0), _GreenBoxHandler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()

    try:
        # 1) Phoenix fallback from closed port 18099 -> working local server
        tid_fb = "task_phoenix_fb_001"
        goal_fb = (
            f"Open http://127.0.0.1:18099. If the page fails to load, recover automatically by "
            f"opening http://127.0.0.1:{port} instead and summarize the heading."
        )
        await TaskRepository.create_task(tid_fb, goal_fb, goal_fb, TaskType.RESEARCH, user_id="local_user")
        runner_fb = TaskRunner(task_id=tid_fb, instruction=goal_fb, target_url="http://127.0.0.1:18099")
        ctx_fb = await runner_fb.run()
        assert ctx_fb.status == TaskStatus.COMPLETED, f"Expected COMPLETED, got {ctx_fb.status}: {ctx_fb.last_error}"
        assert ctx_fb.extracted_data.get("recovery_events"), "Expected Phoenix recovery_events to be recorded"
        assert f"127.0.0.1:{port}" in ctx_fb.extracted_data["recovery_events"][0]["recovered_url"]

        # 2) Visual click + GREEN_OK post-click verification
        tid_vis = "task_visual_click_001"
        goal_vis = (
            f"Open http://127.0.0.1:{port} and visually identify the green rectangle. "
            f"Click its center and verify that the page displays GREEN_OK."
        )
        await TaskRepository.create_task(tid_vis, goal_vis, goal_vis, TaskType.RESEARCH, user_id="local_user")
        runner_vis = TaskRunner(task_id=tid_vis, instruction=goal_vis, target_url=f"http://127.0.0.1:{port}")
        ctx_vis = await runner_vis.run()
        assert ctx_vis.status == TaskStatus.COMPLETED, (
            f"Expected COMPLETED, got {ctx_vis.status}: {ctx_vis.last_error} | "
            f"steps={[(s.action.action_type if s.action else None, s.action.target if s.action else s.description, s.status, s.error) for s in (ctx_vis.plan.steps if ctx_vis.plan else [])]} | "
            f"methods={ctx_vis.extracted_data.get('perception_methods_used')}"
        )
        assert "green_ok" in (ctx_vis.extracted_data.get("page_text") or "").lower()
    finally:
        server.shutdown()
        server.server_close()
