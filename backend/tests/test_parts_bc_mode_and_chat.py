import json
import pytest
from unittest.mock import patch
from httpx import AsyncClient, ASGITransport

from backend.main import app
from backend.database.db import init_db, get_db_connection
from backend.agents.chat_agent import ChatAgent
from backend.models.provider import OllamaProvider


@pytest.mark.asyncio
async def test_part_bc_mode_enforcement_and_preference_persistence(monkeypatch):
    monkeypatch.setenv("BENNIE_REQUIRE_AUTH", "true")
    await init_db()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        sres = await client.post("/api/auth/signup", json={
            "name": "Bob Mode",
            "email": "bob_mode@example.com",
            "password": "password123",
        })
        assert sres.status_code == 200
        tok = sres.json()["token"]
        headers = {"Authorization": f"Bearer {tok}"}

        # Default mode is work
        me1 = await client.get("/api/auth/me", headers=headers)
        assert me1.json()["user"]["preferred_mode"] == "work"

        # Switch and persist preferred mode -> chat
        mres = await client.put("/api/auth/mode", headers=headers, json={"mode": "chat"})
        assert mres.status_code == 200
        assert mres.json()["mode"] == "chat"

        me2 = await client.get("/api/auth/me", headers=headers)
        assert me2.json()["user"]["preferred_mode"] == "chat"

        # Backend rejects task/work execution in chat mode
        t_reject = await client.post("/api/tasks", headers=headers, json={
            "instruction": "open example.com",
            "mode": "chat",
        })
        assert t_reject.status_code == 400

        w_reject = await client.post("/api/work/execute", headers=headers, json={
            "instruction": "open example.com",
            "mode": "chat",
        })
        assert w_reject.status_code == 400

        # Backend rejects chat endpoint when mode='work'
        c_reject = await client.post("/api/chat/message", headers=headers, json={
            "message": "hi",
            "mode": "work",
        })
        assert c_reject.status_code == 400

        async with get_db_connection() as db:
            await db.execute("DELETE FROM users WHERE email = ?", ("bob_mode@example.com",))
            await db.commit()


@pytest.mark.asyncio
async def test_part_bc_chat_no_browser_no_task_honest_ollama_error_and_history(monkeypatch):
    monkeypatch.setenv("BENNIE_REQUIRE_AUTH", "true")
    await init_db()

    # Point OllamaProvider to closed local port -> must return honest error, NOT canned fallback
    broken_provider = OllamaProvider(api_base="http://127.0.0.1:59999", model_name="qwen2.5:3b", timeout_s=1.0)
    agent = ChatAgent(model_provider=broken_provider, max_history=10)

    # Assert context capped at 10 messages
    sess = agent.create_session("cap_sess", user_id="u1", is_guest=False)
    for i in range(15):
        agent.add_message("cap_sess", "user", f"msg {i}")
    ctx = agent._build_context("cap_sess")
    # 1 system + 10 latest messages
    assert len(ctx) == 11
    assert ctx[1]["content"] == "msg 5"
    assert ctx[-1]["content"] == "msg 14"

    # Honest error when Ollama unreachable
    reply = await agent.respond("err_sess", "Hello Bennie", user_id="u1", is_guest=False)
    assert "unavailable" in reply.lower() or "ollama" in reply.lower()
    assert "web automation assistant" not in reply.lower()

    # Verify Chat API invokes NO browser/Playwright/Cortex/TaskRunner
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        sres = await client.post("/api/auth/signup", json={
            "name": "Cara Chat",
            "email": "cara_chat@example.com",
            "password": "password123",
        })
        tok = sres.json()["token"]
        uid = sres.json()["user"]["id"]
        headers = {"Authorization": f"Bearer {tok}"}

        with patch("backend.execution.browser.BrowserManager.get_page", side_effect=AssertionError("Browser must not launch in Chat mode")), \
             patch("backend.orchestration.task_runner.TaskRunner.run", side_effect=AssertionError("TaskRunner must not run in Chat mode")), \
             patch("backend.planning.cortex.CortexPlanner.understand_and_plan", side_effect=AssertionError("Cortex must not run in Chat mode")):
            with patch("backend.api.routes.get_chat_agent", return_value=agent):
                stream_res = await client.post("/api/chat/stream", headers=headers, json={
                    "message": "Explain AI simply",
                    "mode": "chat",
                })
                assert stream_res.status_code == 200
                assert "text/event-stream" in stream_res.headers.get("content-type", "")
                body_text = stream_res.text
                assert '"done": true' in body_text

                # Verify signed-up user chat history persisted in SQLite
                async with get_db_connection() as db:
                    async with db.execute("SELECT COUNT(*) FROM chat_messages WHERE user_id = ?", (uid,)) as cur:
                        cnt = (await cur.fetchone())[0]
                assert cnt >= 2

        async with get_db_connection() as db:
            await db.execute("DELETE FROM chat_sessions WHERE user_id = ?", (uid,))
            await db.execute("DELETE FROM users WHERE id = ?", (uid,))
            await db.commit()
