import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import AsyncMock, patch
import pytest

from backend.agents.chat_agent import ChatAgent
from backend.schemas.task import TaskStatus, TaskType, build_intent_contract, detect_entity_schema, validate_entity_record


def test_hinglish_multilingual_capabilities():
    c_shop = build_intent_contract("Mujhe 30000 ke andar laptop dhundh ke do.")
    assert c_shop["objective_type"] == "shopping"

    c_course = build_intent_contract("Python seekhne ke liye free courses batao.")
    assert c_course["objective_type"] == "research"
    assert detect_entity_schema(c_course)["entity_type"] == "course"

    c_flight = build_intent_contract("Bengaluru se Delhi ki flights compare karo.")
    assert c_flight["objective_type"] == "travel_search"

    c_hotel = build_intent_contract("Goa mein beach ke paas hotels dhundho.")
    assert c_hotel["objective_type"] == "hotel_search"

    c_res = build_intent_contract("AI ke advantages aur disadvantages research karo.")
    assert c_res["objective_type"] == "comparison"

    c_click = build_intent_contract("Green button pe click karo.")
    assert c_click["objective_type"] == "action"


def test_dynamic_entity_schemas_across_categories():
    # Headphones (no RAM/battery assumed)
    c_hp = build_intent_contract("Find 3 wireless headphones under ₹5000.")
    s_hp = detect_entity_schema(c_hp)
    assert s_hp["entity_type"] == "product"
    assert "specs" not in s_hp["mandatory_fields"]
    ok_hp, norm_hp, _, _ = validate_entity_record(
        {"name": "Sony WH-CH520", "attribution": "₹4,490", "link": "https://example.com/sony", "image": "https://example.com/sony.jpg"},
        s_hp,
        c_hp,
    )
    assert ok_hp and norm_hp["price"] == "₹4,490" and norm_hp["image"] == "https://example.com/sony.jpg"

    # Flights
    c_fl = build_intent_contract("Find 3 non-stop flights from Mumbai to Delhi on 2026-12-25.")
    s_fl = detect_entity_schema(c_fl)
    assert s_fl["entity_type"] == "flight"
    assert set(["name", "price", "timing", "link"]).issubset(set(s_fl["mandatory_fields"]))

    # Hotels
    c_ht = build_intent_contract("Find 3 beach hotels in Goa under ₹6000.")
    s_ht = detect_entity_schema(c_ht)
    assert s_ht["entity_type"] == "hotel"

    # Unseen cybersecurity learning resources
    c_sec = build_intent_contract("Find 3 free cybersecurity courses with platforms and direct links.")
    s_sec = detect_entity_schema(c_sec)
    assert s_sec["entity_type"] == "course"

    # Unseen entity category: vector databases
    c_vdb = build_intent_contract("Find 3 open-source vector databases with their official websites and main features.")
    s_vdb = detect_entity_schema(c_vdb)
    assert s_vdb["entity_type"] == "generic"
    assert s_vdb["mandatory_fields"] == ["name", "link"]

    # Course "Start free" must NOT be labeled "Free"
    c_py = build_intent_contract("Find 3 free Python courses with platforms and direct links.")
    s_py = detect_entity_schema(c_py)
    ok_sf, norm_sf, _, _ = validate_entity_record(
        {"name": "Python Specialization", "attribution": "Coursera Start free 7-day free trial", "link": "https://coursera.org/py"},
        s_py,
        c_py,
    )
    assert ok_sf and "trial" in norm_sf["free_status"].lower()

    # Shopping: reject news/category pages & enforce INR budget
    c_lap = build_intent_contract("Find 3 laptops under ₹60,000.")
    s_lap = detect_entity_schema(c_lap)
    ok_news, _, _, _ = validate_entity_record(
        {"name": "Best Laptops Under 60000", "attribution": "₹55,000", "link": "https://example.com/news/best-laptops"},
        s_lap,
        c_lap,
    )
    assert not ok_news
    ok_over, _, _, _ = validate_entity_record(
        {"name": "MacBook Air M2", "attribution": "₹85,000", "link": "https://example.com/macbook"},
        s_lap,
        c_lap,
    )
    assert not ok_over

    # Flight: reject generic flight search landing page
    ok_gen_fl, _, _, _ = validate_entity_record(
        {"name": "Book Cheap Flights Delhi to Mumbai", "attribution": "₹4,500", "link": "https://example.com/flights"},
        s_fl,
        c_fl,
    )
    assert not ok_gen_fl


@pytest.mark.asyncio
async def test_chat_mode_multiturn_hinglish_and_work_redirect():
    agent = ChatAgent()
    sess = agent.create_session("cap_matrix_sess", user_id="u_cap", is_guest=False)
    assert sess.session_id == "cap_matrix_sess"

    # Live work request in Chat Mode must redirect cleanly without launching browser
    r_redirect = await agent.respond("cap_matrix_sess", "Find today's weather in Bengaluru.", user_id="u_cap", is_guest=False)
    assert "work mode" in r_redirect.lower()

    # Normal + Hinglish multi-turn chat calls Ollama without browser
    with patch.object(agent, "_respond_llm", new=AsyncMock(side_effect=[("Recursion is a function calling itself.", None), ("Haan, factorial ek classic recursion example hai.", None)])):
        r1 = await agent.respond("cap_matrix_sess", "Explain recursion with an example.", user_id="u_cap", is_guest=False)
        r2 = await agent.respond("cap_matrix_sess", "Iska ek simple example Hindi/Hinglish mein do.", user_id="u_cap", is_guest=False)
        assert "Recursion" in r1
        assert "factorial" in r2
        assert len(agent.get_session("cap_matrix_sess").messages) >= 4


class _RandomizedVisualHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        html = """<!doctype html>
<html><head><title>Randomized Visual & Icon Targets</title></head>
<body style="margin:0;padding:0;background:#ffffff;font-family:sans-serif;">
  <div style="position:relative;width:1000px;height:600px;">
    <div id="blueTarget" onclick="document.getElementById('out').textContent='BLUE_TARGET_OK';"
         style="position:absolute;left:540px;top:290px;width:130px;height:70px;background:#2563eb;border-radius:8px;cursor:pointer;"></div>
    <button aria-label="Download Report" onclick="document.getElementById('out').textContent='ICON_OK';"
            style="position:absolute;left:180px;top:140px;width:48px;height:48px;border:1px solid #cbd5e1;border-radius:8px;background:#f8fafc;cursor:pointer;">
      <svg width="24" height="24" viewBox="0 0 24 24"><path d="M12 3v12m0 0l-4-4m4 4l4-4M4 19h16" stroke="#0f172a" stroke-width="2" fill="none"/></svg>
    </button>
    <p id="out" style="position:absolute;left:40px;top:40px;font-size:20px;font-weight:bold;">IDLE</p>
  </div>
</body></html>"""
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(html.encode("utf-8"))

    def log_message(self, format, *args):
        return


@pytest.mark.asyncio
async def test_randomized_non_green_visual_and_icon_targets(tmp_path, monkeypatch):
    from backend.core.config import settings
    from backend.database.db import init_db
    from backend.database.repository import TaskRepository
    from backend.orchestration.task_runner import TaskRunner

    monkeypatch.setattr(settings, "db_path", str(tmp_path / "cap_vis.db"))
    await init_db()

    srv = HTTPServer(("127.0.0.1", 0), _RandomizedVisualHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    try:
        # 1) Non-color icon-only button via DOM/aria-label grounding
        tid_icon = "task_cap_icon_001"
        g_icon = f"Open http://127.0.0.1:{port} and click the Download Report button and verify that the page displays ICON_OK."
        await TaskRepository.create_task(tid_icon, g_icon, g_icon, TaskType.RESEARCH, user_id="local_user")
        ctx_icon = await TaskRunner(task_id=tid_icon, instruction=g_icon, target_url=f"http://127.0.0.1:{port}").run()
        assert ctx_icon.status == TaskStatus.COMPLETED
        assert "icon_ok" in (ctx_icon.extracted_data.get("page_text") or "").lower()

        # 2) Randomized position blue rectangle (records exact grounding method used)
        tid_blue = "task_cap_blue_001"
        g_blue = f"Open http://127.0.0.1:{port} and visually identify the blue rectangle. Click its center and verify that the page displays BLUE_TARGET_OK."
        await TaskRepository.create_task(tid_blue, g_blue, g_blue, TaskType.RESEARCH, user_id="local_user")
        ctx_blue = await TaskRunner(task_id=tid_blue, instruction=g_blue, target_url=f"http://127.0.0.1:{port}").run()
        assert ctx_blue.status == TaskStatus.COMPLETED
        assert "blue_target_ok" in (ctx_blue.extracted_data.get("page_text") or "").lower()
        assert ctx_blue.extracted_data.get("grounding_methods_used"), "Expected explicit grounding_methods_used telemetry"
    finally:
        srv.shutdown()
        srv.server_close()
