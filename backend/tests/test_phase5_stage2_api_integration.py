"""
Phase 5.2 / 5.2.6: API Integration and Active TaskRunner Lifecycle Acceptance Tests.

Explicitly separates:
1. Unit/Mock API mode: forces direct runner execution for predictable in-memory testing.
2. Worker Integration mode: verifies worker-owned Celery dispatch, payload structure, and idempotency.
3. Regression tests: proves that clarification and plan confirmation succeed after the original
   in-memory runner has been destroyed (no AttributeError on Pydantic TaskResponse).
"""

import asyncio
import pytest
from httpx import AsyncClient, ASGITransport
from unittest.mock import AsyncMock, patch, MagicMock

from backend.main import app
from backend.database.db import init_db
from backend.database.repository import TaskRepository
from backend.orchestration.task_runner import TaskRunner
from backend.api.routes import active_runners
from backend.planning.schemas import IntentType, TaskUnderstanding, DynamicSubtask, RiskLevel
from backend.schemas.enums import TaskStatus, TaskType
from backend.schemas.task import TaskPlan, SubTask
from backend.celery_app.dispatcher import CeleryDispatcher


@pytest.fixture(autouse=True)
async def setup_db_and_mocks():
    await init_db()
    # Reset global instances to ensure clean state for each test
    from backend.domain.cortex_integration import _global_domain_cortex
    import backend.domain.cortex_integration as cortex_integration_module
    cortex_integration_module._global_domain_cortex = None

    from backend.orchestration.task_runner import _global_task_runner
    import backend.orchestration.task_runner as task_runner_module
    task_runner_module._global_task_runner = None

    from backend.execution.universal_navigator import _global_navigator
    import backend.execution.universal_navigator as navigator_module
    navigator_module._global_navigator = None

    from backend.research.evidence_pipeline import _global_evidence_pipeline
    import backend.research.evidence_pipeline as evidence_module
    evidence_module._global_evidence_pipeline = None

    from backend.verification.engine import _global_verdict_engine
    import backend.verification.engine as verdict_module
    verdict_module._global_verdict_engine = None

    with patch("backend.execution.browser.BrowserManager.get_page", new_callable=AsyncMock) as mock_get_page, \
         patch("backend.execution.browser.BrowserManager.create_context", new_callable=AsyncMock) as mock_create_context, \
         patch("backend.execution.browser.BrowserManager.create_page", new_callable=AsyncMock) as mock_create_page, \
         patch("backend.execution.browser.BrowserManager.initialize", new_callable=AsyncMock) as mock_initialize, \
         patch("backend.execution.primitives.BrowserPrimitives.navigate", new_callable=AsyncMock) as mock_nav, \
         patch("backend.execution.primitives.BrowserPrimitives.capture_screenshot", new_callable=AsyncMock) as mock_shot, \
         patch("backend.execution.primitives.BrowserPrimitives.dismiss_common_modals", new_callable=AsyncMock) as mock_dismiss, \
         patch("backend.execution.primitives.BrowserPrimitives.extract_text", new_callable=AsyncMock) as mock_extract, \
         patch("backend.execution.primitives.BrowserPrimitives.wait_for_selector", new_callable=AsyncMock) as mock_wait, \
         patch("backend.research.pipeline.ResearchPipeline.run", new_callable=AsyncMock) as mock_research_run, \
         patch("backend.research.search_providers.SearchProviderManager.search_and_discover_sources", new_callable=AsyncMock) as mock_search, \
         patch("backend.planning.cortex.CortexPlanner._invoke_model_understanding", new_callable=AsyncMock) as mock_cortex_invoke:

        # Create a side_effect function for page.evaluate to return different values for different calls
        evaluate_call_count = 0
        async def mock_evaluate(script):
            nonlocal evaluate_call_count
            evaluate_call_count += 1
            # First call: DOM structure (perceive_page line 335)
            if evaluate_call_count == 1:
                return [
                    {"tag": "div", "id": "main", "classes": ["content"], "text": "Mock content", "href": None, "role": None, "aria_label": None, "type": None, "name": None, "rect": {"x": 0, "y": 0, "width": 100, "height": 100}, "visible": True},
                    {"tag": "a", "id": "link1", "classes": ["nav-link"], "text": "Link 1", "href": "https://example.com/link1", "role": "link", "aria_label": None, "type": None, "name": None, "rect": {"x": 10, "y": 10, "width": 50, "height": 20}, "visible": True},
                ]
            # Second call: main content text (perceive_page line 394)
            elif evaluate_call_count == 2:
                return "Mock page content for testing"
            # Calls 3-8: 6 framework checks in _detect_tech_stack
            elif 3 <= evaluate_call_count <= 8:
                return False
            # Call 9: meta generator check in _detect_tech_stack
            elif evaluate_call_count == 9:
                return None
            # Call 10+: extract_structured_data call (line 769)
            else:
                return {"field1": "value1"}

        mock_page = AsyncMock()
        mock_page.url = "about:blank"
        mock_page.title = AsyncMock(return_value="Mock Page")
        mock_page.evaluate = mock_evaluate
        mock_page.goto = AsyncMock(return_value=None)
        mock_page.click = AsyncMock(return_value=None)
        mock_page.fill = AsyncMock(return_value=None)
        mock_page.wait_for_timeout = AsyncMock(return_value=None)
        mock_page.hover = AsyncMock(return_value=None)
        mock_page.select_option = AsyncMock(return_value=None)
        mock_page.screenshot = AsyncMock(return_value=None)
        mock_locator = AsyncMock()
        mock_locator.first = AsyncMock()
        mock_locator.first.click = AsyncMock(return_value=None)
        mock_page.locator = MagicMock(return_value=mock_locator)
        mock_get_page.return_value = mock_page
        mock_create_context.return_value = AsyncMock()
        mock_create_page.return_value = mock_page
        mock_initialize.return_value = None
        mock_nav.return_value = {"success": True, "title": "Mock Page", "status_code": 200}
        mock_shot.return_value = True
        mock_dismiss.return_value = None
        mock_extract.return_value = "Mock page content for testing"
        mock_wait.return_value = True

        # Mock research pipeline to return a quick successful result
        from backend.research.pipeline import ResearchReport, ResearchSource
        from backend.schemas.research import ResearchSourceStatus
        from backend.planning.schemas import DynamicSubtask, IntentType, RiskLevel
        import uuid
        mock_report = ResearchReport(
            id="test_report",
            task_id="test",
            research_question="test",
            search_queries=[],
            summary_markdown="Test research summary",
            sources=[
                ResearchSource(
                    id=f"src_{uuid.uuid4().hex[:8]}",
                    task_id="test",
                    url="https://example.com",
                    title="Test Source",
                    raw_excerpt="Test content about project management tools pricing and features.",
                    status=ResearchSourceStatus.RETRIEVED,
                    retrieved_at="2024-01-01T00:00:00Z",
                )
            ],
            claims=[],
            contradictions=[],
            limitations=[],
            metrics={
                "sources_retrieved": 1,
                "distinct_websites_inspected": 1,
                "requested_websites_count": 1,
                "sources_attempted": 1,
                "claims_verified": 1,
                "contradictions_detected": 0,
                "blocked": False,
            },
            generated_at="2024-01-01T00:00:00Z",
        )
        mock_research_run.return_value = mock_report
        mock_search.return_value = {
            "success": True,
            "blocked": False,
            "discovered_urls": ["https://example.com"],
            "error": None,
            "suggestion": None,
        }

        # Mock Cortex planner to return a quick understanding (bypasses Ollama)
        # Use a side_effect to return different understanding based on the instruction
        def mock_cortex_side_effect(prompt, original_goal, target_url, memory_context, recovery_hint):
            # Check if the instruction requires clarification (hotel booking without details)
            if "book a suitable hotel" in original_goal.lower():
                return TaskUnderstanding(
                    goal_summary="Book a hotel",
                    original_user_goal=original_goal,
                    intent_type=IntentType.CLARIFICATION_REQUIRED,
                    target_entities=[],
                    positive_constraints=[],
                    negative_constraints=[],
                    quantities={},
                    budgets={},
                    dates_and_time_constraints=[],
                    priorities=[],
                    required_tools=["browser_navigate"],
                    expected_deliverables=["booking_confirmation"],
                    missing_information=["destination", "check_in_date", "check_out_date", "guests"],
                    clarification_questions=[
                        "What is the destination city?",
                        "What are the check-in and check-out dates?",
                        "How many guests?"
                    ],
                    risk_indicators=[],
                    completion_criteria=["Hotel booked successfully"],
                    is_fallback=True,
                    subtasks=[],
                )
            # Check if the instruction requires plan confirmation (deletion task)
            elif "delete all user accounts" in original_goal.lower():
                return TaskUnderstanding(
                    goal_summary="Delete all user accounts",
                    original_user_goal=original_goal,
                    intent_type=IntentType.RESEARCH,  # Using RESEARCH but with approval risk
                    target_entities=[],
                    positive_constraints=[],
                    negative_constraints=[],
                    quantities={},
                    budgets={},
                    dates_and_time_constraints=[],
                    priorities=[],
                    required_tools=["browser_navigate"],
                    expected_deliverables=["deletion_confirmation"],
                    missing_information=[],
                    clarification_questions=[],
                    risk_indicators=["approval_required", "data_loss_risk"],
                    completion_criteria=["User accounts deleted with confirmation"],
                    is_fallback=True,
                    subtasks=[],
                )
            # Default: research task
            else:
                return TaskUnderstanding(
                    goal_summary="Research and compare five project management tools",
                    original_user_goal="Research five project management tools and compare their pricing and features.",
                    intent_type=IntentType.RESEARCH,
                    target_entities=[],
                    positive_constraints=["Quantity requested: 5"],
                    negative_constraints=[],
                    quantities={"count": 5},
                    budgets={},
                    dates_and_time_constraints=[],
                    priorities=[],
                    required_tools=["browser_navigate"],
                    expected_deliverables=["summary"],
                    missing_information=[],
                    clarification_questions=[],
                    risk_indicators=[],
                    completion_criteria=["Task completed with verified evidence"],
                    is_fallback=True,
                    subtasks=[
                        DynamicSubtask(
                            subtask_id="sub_1",
                            objective="Identify five project management tools",
                            description="Search for and list five project management tools",
                            assigned_module="browser_specialist",
                            required_tools=["browser_navigate"],
                            dependencies=[],
                            input_requirements={},
                            expected_output="Search for and list five project management tools",
                            completion_criteria="Search for and list five project management tools",
                            risk_level=RiskLevel.LOW,
                            requires_approval=False,
                            execution_order=1,
                            target_site="search engines, project management tool websites",
                            status="PENDING",
                        ),
                        DynamicSubtask(
                            subtask_id="sub_2",
                            objective="Gather pricing information for the identified tools",
                            description="Visit each identified tool's website and note their pricing plans",
                            assigned_module="browser_specialist",
                            required_tools=["browser_navigate"],
                            dependencies=[],
                            input_requirements={},
                            expected_output="Visit each identified tool's website and note their pricing plans",
                            completion_criteria="Visit each identified tool's website and note their pricing plans",
                            risk_level=RiskLevel.LOW,
                            requires_approval=False,
                            execution_order=2,
                            target_site="identified project management tool websites",
                            status="PENDING",
                        ),
                        DynamicSubtask(
                            subtask_id="sub_3",
                            objective="Gather feature information for the identified tools",
                            description="Visit each identified tool's website and note their features",
                            assigned_module="browser_specialist",
                            required_tools=["browser_navigate"],
                            dependencies=[],
                            input_requirements={},
                            expected_output="Visit each identified tool's website and note their features",
                            completion_criteria="Visit each identified tool's website and note their features",
                            risk_level=RiskLevel.LOW,
                            requires_approval=False,
                            execution_order=3,
                            target_site="identified project management tool websites",
                            status="PENDING",
                        ),
                        DynamicSubtask(
                            subtask_id="sub_4",
                            objective="Compare the gathered information",
                            description="Compare the pricing and features of the identified tools",
                            assigned_module="browser_specialist",
                            required_tools=["browser_navigate"],
                            dependencies=[],
                            input_requirements={},
                            expected_output="Compare the pricing and features of the identified tools",
                            completion_criteria="Compare the pricing and features of the identified tools",
                            risk_level=RiskLevel.LOW,
                            requires_approval=False,
                            execution_order=4,
                            target_site="comparison of identified project management tool websites",
                            status="PENDING",
                        ),
                        DynamicSubtask(
                            subtask_id="sub_5",
                            objective="Summarize the findings",
                            description="Compile a summary of the research findings",
                            assigned_module="browser_specialist",
                            required_tools=["browser_navigate"],
                            dependencies=[],
                            input_requirements={},
                            expected_output="Compile a summary of the research findings",
                            completion_criteria="Compile a summary of the research findings",
                            risk_level=RiskLevel.LOW,
                            requires_approval=False,
                            execution_order=5,
                            target_site="summary document",
                            status="PENDING",
                        ),
                    ],
                )

        mock_cortex_invoke.side_effect = mock_cortex_side_effect

        yield


@pytest.fixture
def auth_headers():
    return {
        "X-Bennie-Owner": "local_user",
        "X-Bennie-Owner-Token": "test_token",
    }


# ==============================================================================
# 1. UNIT / MOCK API MODE (Direct in-memory runner execution)
# ==============================================================================

@pytest.mark.asyncio
async def test_unit_mode_create_task_with_cortex_understanding(auth_headers):
    """
    Unit mode: Forces direct runner execution (mocking broker unavailable),
    verifies Cortex planning and structured understanding retrieval.
    """
    # Use LocalHeuristicProvider (fallback) for fast, deterministic Cortex planning
    from backend.models.router import get_routed_model_provider
    router = get_routed_model_provider()
    router.configure(policy="fallback_only")

    with patch.object(CeleryDispatcher, "is_broker_connected", return_value=False):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/tasks",
                json={
                    "instruction": "Research five project management tools and compare their pricing and features.",
                    "target_url": "about:blank",
                },
                headers=auth_headers,
            )
            assert resp.status_code == 200, resp.text
            task_data = resp.json()
            task_id = task_data["id"]

            u_data = None
            for _ in range(70):
                u_resp = await client.get(f"/api/tasks/{task_id}/understanding", headers=auth_headers)
                if u_resp.status_code == 200:
                    u_data = u_resp.json()
                    break
                await asyncio.sleep(0.2)

            assert u_data is not None, "Failed to retrieve task understanding"
            assert u_data["quantities"]["count"] == 5
            assert u_data["original_user_goal"] == "Research five project management tools and compare their pricing and features."
            assert len(u_data["subtasks"]) >= 2
            assert all("assigned_module" in st for st in u_data["subtasks"])

            runner = active_runners.get(task_id)
            if runner:
                await runner.cancel_task(task_id)


@pytest.mark.asyncio
async def test_unit_mode_clarification_workflow(auth_headers):
    """
    Unit mode: Incomplete booking triggers CLARIFICATION_REQUIRED,
    and submitting clarification via POST /api/tasks/{task_id}/clarify updates in-memory runner.
    """
    with patch.object(CeleryDispatcher, "is_broker_connected", return_value=False):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/tasks",
                json={
                    "instruction": "Book a suitable hotel.",
                },
                headers=auth_headers,
            )
            assert resp.status_code == 200
            task_id = resp.json()["id"]

            status = None
            for _ in range(30):
                await asyncio.sleep(0.1)
                t_resp = await client.get(f"/api/tasks/{task_id}", headers=auth_headers)
                status = t_resp.json().get("status")
                if status == TaskStatus.CLARIFICATION_REQUIRED.value:
                    break

            assert status == TaskStatus.CLARIFICATION_REQUIRED.value, f"Expected CLARIFICATION_REQUIRED, got {status}"

            clarify_resp = await client.post(
                f"/api/tasks/{task_id}/clarify",
                json={
                    "answer": "Destination: Mysuru, Check-in: Dec 1, Check-out: Dec 3, 2 guests",
                },
                headers=auth_headers,
            )
            assert clarify_resp.status_code == 200
            assert clarify_resp.json()["status"] == "clarification_recorded"
            assert clarify_resp.json()["answer"] == "Destination: Mysuru, Check-in: Dec 1, Check-out: Dec 3, 2 guests"

            runner = active_runners.get(task_id)
            if runner:
                await runner.cancel_task(task_id)


@pytest.mark.asyncio
async def test_unit_mode_confirm_plan(auth_headers):
    """
    Unit mode: Verifies POST /api/tasks/{task_id}/confirm_plan endpoint with in-memory runner.
    Uses a task that requires plan confirmation (approval risk).
    """
    with patch.object(CeleryDispatcher, "is_broker_connected", return_value=False):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # Use a task that triggers plan confirmation (has approval risk)
            resp = await client.post(
                "/api/tasks",
                json={
                    "instruction": "Delete all user accounts from the system.",
                    "target_url": "about:blank",
                },
                headers=auth_headers,
            )
            assert resp.status_code == 200
            task_id = resp.json()["id"]

            # Wait for task to reach AWAITING_CONFIRMATION state
            status = None
            for _ in range(30):
                await asyncio.sleep(0.1)
                t_resp = await client.get(f"/api/tasks/{task_id}", headers=auth_headers)
                status = t_resp.json().get("status")
                if status == "AWAITING_CONFIRMATION":
                    break

            assert status == "AWAITING_CONFIRMATION", f"Expected AWAITING_CONFIRMATION, got {status}"

            conf_resp = await client.post(f"/api/tasks/{task_id}/confirm_plan", headers=auth_headers)
            assert conf_resp.status_code == 200
            assert conf_resp.json()["status"] == "plan_confirmed"

            runner = active_runners.get(task_id)
            if runner:
                await runner.cancel_task(task_id)


# ==============================================================================
# 2. REGRESSION TESTS: IN-MEMORY RUNNER DESTROYED (Phase 5.2.6 Defect Verification)
# ==============================================================================

@pytest.mark.asyncio
async def test_regression_clarify_after_runner_destroyed(auth_headers):
    """
    Phase 5.2.6 Regression Test:
    Proves that POST /api/tasks/{task_id}/clarify succeeds when the original
    in-memory runner is destroyed/evicted (active_runners.pop), correctly reading
    the Pydantic TaskResponse from TaskRepository without AttributeError.
    """
    import uuid
    task_id = f"task_clarify_{uuid.uuid4().hex[:8]}"
    owner = "local_user"
    await TaskRepository.create_task(
        task_id=task_id,
        instruction="Book a suitable hotel.",
        normalized_goal="Book a suitable hotel.",
        task_type=TaskType.RESEARCH,
        user_id=owner,
    )
    # Ensure runner is NOT in active_runners
    active_runners.pop(task_id, None)

    mock_dispatch = MagicMock(return_value="mock_celery_task_id")
    with patch.object(CeleryDispatcher, "is_broker_connected", return_value=True), \
         patch.object(CeleryDispatcher, "dispatch_task", mock_dispatch):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                f"/api/tasks/{task_id}/clarify",
                json={"answer": "Mysuru, Dec 1 to Dec 3"},
                headers=auth_headers,
            )
            assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"
            data = resp.json()
            assert data["status"] == "clarification_recorded"
            assert data["answer"] == "Mysuru, Dec 1 to Dec 3"

            # Verify Celery redispatch was triggered with proper payload
            mock_dispatch.assert_called_once()
            called_payload = mock_dispatch.call_args[0][0]
            assert called_payload["task_id"] == task_id
            assert called_payload["instruction"] == "Book a suitable hotel."
            assert called_payload["resume_step"] == "resume_after_clarification"
            assert called_payload["clarification_answer"] == "Mysuru, Dec 1 to Dec 3"


@pytest.mark.asyncio
async def test_regression_confirm_plan_after_runner_destroyed(auth_headers):
    """
    Phase 5.2.6 Regression Test:
    Proves that POST /api/tasks/{task_id}/confirm_plan succeeds when the original
    in-memory runner is destroyed/evicted (active_runners.pop), correctly confirming
    the durable plan and accessing Pydantic TaskResponse without AttributeError.
    """
    import uuid
    task_id = f"task_confirm_{uuid.uuid4().hex[:8]}"
    owner = "local_user"
    await TaskRepository.create_task(
        task_id=task_id,
        instruction="Open Wikipedia and find information about artificial intelligence.",
        normalized_goal="Open Wikipedia and find information about artificial intelligence.",
        task_type=TaskType.RESEARCH,
        user_id=owner,
    )
    # Persist a plan in the DB
    from datetime import datetime, timezone
    plan = TaskPlan(
        plan_id=f"plan_{uuid.uuid4().hex[:8]}",
        task_id=task_id,
        goal_summary="Wikipedia AI research",
        task_type="RESEARCH",
        subtasks=[
            SubTask(
                id="sub_1",
                sequence=1,
                description="Navigate to Wikipedia",
                target_site="https://en.wikipedia.org",
                success_criteria="Navigated to Wikipedia",
            )
        ],
        target_site="https://en.wikipedia.org",
        created_at=datetime.now(timezone.utc).isoformat(),
    )
    await TaskRepository.save_plan(task_id, plan)

    # Ensure runner is NOT in active_runners
    active_runners.pop(task_id, None)

    mock_dispatch = MagicMock(return_value="mock_celery_task_id")
    with patch.object(CeleryDispatcher, "is_broker_connected", return_value=True), \
         patch.object(CeleryDispatcher, "dispatch_task", mock_dispatch):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                f"/api/tasks/{task_id}/confirm_plan",
                headers=auth_headers,
            )
            assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"
            data = resp.json()
            assert data["status"] == "plan_confirmed"
            assert data["task_id"] == task_id
            assert data["confirmed_by"] == owner

            # Verify Celery redispatch was triggered with proper payload
            mock_dispatch.assert_called_once()
            called_payload = mock_dispatch.call_args[0][0]
            assert called_payload["task_id"] == task_id
            assert called_payload["target_url"] == "https://en.wikipedia.org"
            assert called_payload["resume_step"] == "resume_after_confirmation"


# ==============================================================================
# 3. WORKER INTEGRATION MODE (Celery dispatch verification)
# ==============================================================================

@pytest.mark.asyncio
async def test_worker_integration_mode_task_dispatch(auth_headers):
    """
    Worker Integration mode: Verifies that when Celery broker is active,
    POST /api/tasks dispatches task payload to Celery with correct idempotency key.
    """
    mock_dispatch = MagicMock(return_value="celery_task_id_123")
    with patch.object(CeleryDispatcher, "is_broker_connected", return_value=True), \
         patch.object(CeleryDispatcher, "dispatch_task", mock_dispatch):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/tasks",
                json={
                    "instruction": "Worker integration execution test",
                    "target_url": "about:blank",
                },
                headers=auth_headers,
            )
            assert resp.status_code == 200
            task_id = resp.json()["id"]

            mock_dispatch.assert_called_once()
            call_kwargs = mock_dispatch.call_args
            payload = call_kwargs[0][0]
            idempotency_key = call_kwargs[1].get("idempotency_key")

            assert payload["task_id"] == task_id
            assert payload["instruction"] == "Worker integration execution test"
            assert payload["target_url"] == "about:blank"
            assert payload["user_id"] == "local_user"
            assert idempotency_key == f"task_{task_id}"
