import pytest
from httpx import AsyncClient, ASGITransport
from backend.main import app
from backend.database.db import init_db
from backend.database.repository import TaskRepository

@pytest.mark.asyncio
async def test_health_and_task_lifecycle_e2e():
    await init_db()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Health endpoint
        res = await client.get("/api/health")
        assert res.status_code == 200
        health_data = res.json()
        assert health_data["status"] == "healthy"
        assert "Bennie" in health_data["app"]

        # 2. Create task
        create_res = await client.post("/api/tasks", json={
            "instruction": "Summarize test announcements on local test fixture",
            "target_url": "about:blank"
        })
        assert create_res.status_code == 200
        task_data = create_res.json()
        task_id = task_data["id"]
        assert task_id.startswith("task_")

        # 3. Retrieve task
        get_res = await client.get(f"/api/tasks/{task_id}")
        assert get_res.status_code == 200
        retrieved_task = get_res.json()
        assert retrieved_task["id"] == task_id
        assert retrieved_task["instruction"] == "Summarize test announcements on local test fixture"

        # 4. List tasks
        list_res = await client.get("/api/tasks")
        assert list_res.status_code == 200
        tasks_list = list_res.json()
        # API returns paginated response with "tasks" key
        tasks = tasks_list.get("tasks", []) if isinstance(tasks_list, dict) else tasks_list
        assert any(t["id"] == task_id for t in tasks)

