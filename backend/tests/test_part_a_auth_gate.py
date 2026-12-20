import pytest
from httpx import AsyncClient, ASGITransport
from starlette.testclient import TestClient

from backend.main import app
from backend.database.db import init_db, get_db_connection


@pytest.mark.asyncio
async def test_part_a_signup_login_guest_and_protected_endpoints(monkeypatch):
    monkeypatch.setenv("BENNIE_REQUIRE_AUTH", "true")
    await init_db()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Protected endpoints reject unauthenticated requests
        for method, path, body in [
            ("POST", "/api/chat/message", {"message": "hello"}),
            ("POST", "/api/tasks", {"instruction": "open example.com"}),
            ("GET", "/api/tasks", None),
            ("POST", "/api/work/execute", {"instruction": "open example.com"}),
            ("GET", "/api/auth/me", None),
        ]:
            res = await client.request(method, path, json=body)
            assert res.status_code == 401, f"{method} {path} returned {res.status_code}"

        # 2. Invalid name / email rejected
        bad_name = await client.post("/api/auth/signup", json={
            "name": "A",
            "email": "alice_auth@example.com",
        })
        assert bad_name.status_code == 400

        bad_email = await client.post("/api/auth/signup", json={
            "name": "Alice Student",
            "email": "not-an-email",
        })
        assert bad_email.status_code == 400

        # 3. Valid passwordless signup with optional organization
        signup_res = await client.post("/api/auth/signup", json={
            "name": "Alice Student",
            "email": "alice_auth@example.com",
            "organization": "Engineering College",
        })
        assert signup_res.status_code == 200
        sdata = signup_res.json()
        assert sdata["token"].startswith("bsess_")
        assert sdata["user"]["name"] == "Alice Student"
        assert sdata["user"]["email"] == "alice_auth@example.com"
        assert sdata["user"]["is_guest"] is False

        # 4. Duplicate email rejected
        dup_res = await client.post("/api/auth/signup", json={
            "name": "Alice Two",
            "email": "alice_auth@example.com",
        })
        assert dup_res.status_code == 409

        # 5. Unregistered email login rejected
        wrong_login = await client.post("/api/auth/login", json={
            "email": "nobody@example.com",
        })
        assert wrong_login.status_code == 401

        # 6. Registered email login works and /api/auth/me validates bearer token
        login_res = await client.post("/api/auth/login", json={
            "email": "alice_auth@example.com",
        })
        assert login_res.status_code == 200
        tok = login_res.json()["token"]
        me_res = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {tok}"})
        assert me_res.status_code == 200
        assert me_res.json()["user"]["email"] == "alice_auth@example.com"

        # Protected endpoint accepts valid token
        list_res = await client.get("/api/tasks", headers={"Authorization": f"Bearer {tok}"})
        assert list_res.status_code == 200

        # 7. Guest session + cleanup on logout
        guest_res = await client.post("/api/auth/guest")
        assert guest_res.status_code == 200
        gdata = guest_res.json()
        gtok = gdata["token"]
        gid = gdata["user"]["id"]
        assert gdata["user"]["is_guest"] is True
        assert gdata["user"]["name"] == "Guest"

        logout_res = await client.post("/api/auth/logout", headers={"Authorization": f"Bearer {gtok}"})
        assert logout_res.status_code == 200

        me_after = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {gtok}"})
        assert me_after.status_code == 401

        async with get_db_connection() as db:
            async with db.execute("SELECT id FROM users WHERE id = ?", (gid,)) as cur:
                assert await cur.fetchone() is None

        # Cleanup test user
        async with get_db_connection() as db:
            await db.execute("DELETE FROM users WHERE email = ?", ("alice_auth@example.com",))
            await db.commit()


def test_part_a_websocket_rejects_unauthenticated(monkeypatch):
    monkeypatch.setenv("BENNIE_REQUIRE_AUTH", "true")
    with TestClient(app) as client:
        with pytest.raises(Exception):
            with client.websocket_connect("/api/ws/tasks/task_nonexistent"):
                pass
        with pytest.raises(Exception):
            with client.websocket_connect("/api/ws"):
                pass
