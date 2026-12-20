"""
Tests for Task Isolation & Approval Controls (Task 14).
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from backend.orchestration.task_runner import TaskRunner, TaskContext, TaskStatus, StepStatus, ExecutionStep, ExecutionPlan
from backend.execution.universal_navigator import NavigationAction, InteractionType
from backend.safety.security import SecurityGuard, NegativeConstraint, SemanticOperation, RiskLevel, AegisPolicy
from backend.api.websocket import ConnectionManager, ws_manager, build_standard_payload
from backend.api.routes import WorkModeRequest


class TestTaskIsolation:
    """Test task isolation for concurrent task handling."""

    @pytest.mark.asyncio
    async def test_concurrent_tasks_independent_contexts(self):
        """Test that multiple tasks run with independent contexts."""
        runner = TaskRunner(max_steps=10)

        # Create two tasks
        context1 = await runner.execute_task(
            goal="Research Python frameworks",
            domain_id="software_development",
            task_id="task_1"
        )

        context2 = await runner.execute_task(
            goal="Research JavaScript frameworks",
            domain_id="software_development",
            task_id="task_2"
        )

        # Each task should have its own context
        assert context1.task_id == "task_1"
        assert context2.task_id == "task_2"
        assert context1.goal != context2.goal

        # Task list should show both
        tasks = runner.list_tasks()
        assert len(tasks) == 2
        task_ids = [t["task_id"] for t in tasks]
        assert "task_1" in task_ids
        assert "task_2" in task_ids

    @pytest.mark.asyncio
    async def test_task_state_isolation(self):
        """Test that task state is properly isolated."""
        runner = TaskRunner(max_steps=5)

        context = await runner.execute_task(
            goal="Test task",
            task_id="isolated_task"
        )

        # Get task status
        status = runner.get_task_status("isolated_task")
        assert status is not None
        assert status.task_id == "isolated_task"
        assert status.goal == "Test task"

        # Non-existent task returns None
        assert runner.get_task_status("nonexistent") is None

    @pytest.mark.asyncio
    async def test_pause_resume_task(self):
        """Test pausing and resuming a task."""
        runner = TaskRunner(max_steps=5)

        # Create a task context manually with a plan to test pause/resume
        context = TaskContext(
            task_id="pause_test",
            goal="Test task",
            domain_id="",
            status=TaskStatus.RUNNING,
            navigator=runner.navigator,
            evidence_pipeline=runner.evidence_pipeline,
            cortex=runner.cortex,
            verdict_engine=runner.verdict_engine,
        )
        # Create a minimal plan for the task
        context.plan = ExecutionPlan(
            plan_id="plan_pause_test",
            goal="Test task",
            domain_id="",
            steps=[
                ExecutionStep(
                    step_id="step_0",
                    action=NavigationAction(
                        action_type=InteractionType.NAVIGATE,
                        target="https://example.com",
                        description="Navigate to example.com",
                    ),
                    description="Navigate to example.com",
                    expected_outcome="Page loaded",
                ),
                ExecutionStep(
                    step_id="step_1",
                    action=NavigationAction(
                        action_type=InteractionType.EXTRACT,
                        target="page",
                        description="Extract data",
                    ),
                    description="Extract data from page",
                    expected_outcome="Data extracted",
                ),
            ],
        )
        context.total_steps = len(context.plan.steps)
        runner._tasks["pause_test"] = context

        # Pause task
        paused = await runner.pause_task("pause_test")
        assert paused is True

        status = runner.get_task_status("pause_test")
        assert status.status == TaskStatus.PAUSED

        # Resume task
        resumed = await runner.resume_task("pause_test")
        assert resumed is True

        status = runner.get_task_status("pause_test")
        assert status.status == TaskStatus.RUNNING

    @pytest.mark.asyncio
    async def test_cancel_task(self):
        """Test cancelling a task."""
        runner = TaskRunner(max_steps=5)

        # Create a task context manually to test cancel
        context = TaskContext(
            task_id="cancel_test",
            goal="Test task",
            domain_id="",
            status=TaskStatus.RUNNING,
            navigator=runner.navigator,
            evidence_pipeline=runner.evidence_pipeline,
            cortex=runner.cortex,
            verdict_engine=runner.verdict_engine,
        )
        runner._tasks["cancel_test"] = context

        # Cancel task
        cancelled = await runner.cancel_task("cancel_test")
        assert cancelled is True

        status = runner.get_task_status("cancel_test")
        assert status.status == TaskStatus.CANCELLED

    @pytest.mark.asyncio
    async def test_task_checkpoint_creation(self):
        """Test that checkpoints are created during execution."""
        runner = TaskRunner(max_steps=5)

        context = await runner.execute_task(
            goal="Checkpoint test",
            task_id="checkpoint_test"
        )

        # Checkpoints should exist
        assert len(context.checkpoints) > 0
        assert "initial_plan" in context.checkpoints


class TestAegisApprovalControls:
    """Test Aegis approval workflows for state-changing actions."""

    def test_negative_constraint_no_submit(self):
        """Test that 'do not submit' constraint blocks submission."""
        constraint = NegativeConstraint(
            constraint_type="SUBMISSION",
            description="Do not submit the form",
            raw_text="Fill the form but do not submit it"
        )

        # Test submit action
        allowed, reason = SecurityGuard.check_action_against_constraints(
            action_type="submit",
            action_params={},
            negative_constraints=[constraint]
        )
        assert allowed is False
        assert "submission prohibited" in reason.lower()

    def test_negative_constraint_no_buy(self):
        """Test that 'do not buy' constraint blocks purchase."""
        constraint = NegativeConstraint(
            constraint_type="PURCHASE",
            description="Do not complete purchase",
            raw_text="Compare prices but do not buy anything"
        )

        # Test purchase action
        allowed, reason = SecurityGuard.check_action_against_constraints(
            action_type="click",
            action_params={"target_text": "Buy Now", "selector": "button.buy"},
            negative_constraints=[constraint]
        )
        assert allowed is False
        assert "purchase prohibited" in reason.lower()

    def test_negative_constraint_no_sign_in(self):
        """Test that 'without signing in' constraint blocks auth."""
        constraint = NegativeConstraint(
            constraint_type="SIGN_IN",
            description="Do not sign in",
            raw_text="Extract product info without signing in"
        )

        # Test sign in action
        allowed, reason = SecurityGuard.check_action_against_constraints(
            action_type="click",
            action_params={"target_text": "Sign In", "selector": "a.login"},
            negative_constraints=[constraint]
        )
        assert allowed is False
        assert "sign in prohibited" in reason.lower()

    def test_negative_constraint_no_confirmation_waived(self):
        """Test that 'without asking' for purchase still requires approval."""
        constraint = NegativeConstraint(
            constraint_type="PURCHASE",
            description="User requested purchase without asking; Aegis mandatory approval cannot be waived",
            raw_text="Buy the product without asking for confirmation"
        )

        # Even with "without asking", Aegis should block
        allowed, reason = SecurityGuard.check_action_against_constraints(
            action_type="click",
            action_params={"target_text": "Buy Now", "selector": "button.buy"},
            negative_constraints=[constraint]
        )
        assert allowed is False
        assert "approval cannot be waived" in reason.lower() or "mandatory approval" in reason.lower()

    def test_captcha_challenge_blocked(self):
        """Test that CAPTCHA/OTP challenges are always blocked."""
        constraint = NegativeConstraint(
            constraint_type="CAPTCHA_CHALLENGE",
            description="CAPTCHA/OTP challenge detected; Aegis mandatory block",
            raw_text="CAPTCHA challenge detected"
        )

        # Any action should be blocked when CAPTCHA is detected
        allowed, reason = SecurityGuard.check_action_against_constraints(
            action_type="click",
            action_params={"target_text": "Continue"},
            negative_constraints=[constraint]
        )
        assert allowed is False
        assert "captcha" in reason.lower()

    def test_cloud_upload_blocked(self):
        """Test that cloud uploads are blocked."""
        constraint = NegativeConstraint(
            constraint_type="CLOUD_UPLOAD",
            description="Cloud upload prohibited; Aegis mandatory block",
            raw_text="Do not upload to cloud storage"
        )

        allowed, reason = SecurityGuard.check_action_against_constraints(
            action_type="click",
            action_params={"target_text": "Upload to S3", "selector": "button.upload"},
            negative_constraints=[constraint]
        )
        assert allowed is False
        assert "cloud upload prohibited" in reason.lower()

    def test_web_authorization_blocked(self):
        """Test that web authorization (OAuth/SSO) is blocked."""
        constraint = NegativeConstraint(
            constraint_type="WEB_AUTHORIZATION",
            description="Web authorization required; Aegis mandatory block",
            raw_text="No OAuth or SSO"
        )

        allowed, reason = SecurityGuard.check_action_against_constraints(
            action_type="click",
            action_params={"target_text": "Continue with Google", "selector": "button.google"},
            negative_constraints=[constraint]
        )
        assert allowed is False
        assert "web authorization" in reason.lower()

    def test_semantic_operation_classification(self):
        """Test semantic operation classification."""
        # Payment operation
        op = SecurityGuard.classify_semantic_operation(
            "click",
            {"target_text": "Pay Now", "is_payment_form": True, "has_financial_indicators": True}
        )
        assert op == SemanticOperation.PAYMENT

        # Deletion operation
        op = SecurityGuard.classify_semantic_operation(
            "click",
            {"target_text": "Delete Account", "has_destructive_indicators": True}
        )
        assert op == SemanticOperation.DELETION

        # Submission operation
        op = SecurityGuard.classify_semantic_operation(
            "submit",
            {}
        )
        assert op == SemanticOperation.SUBMISSION

        # Form progression
        op = SecurityGuard.classify_semantic_operation(
            "click",
            {"target_text": "Continue", "is_in_form": True}
        )
        assert op == SemanticOperation.FORM_PROGRESSION

    def test_contextual_risk_classification(self):
        """Test contextual risk classification with supremacy."""
        # Payment context should be HIGH risk
        risk = SecurityGuard.classify_risk(
            action_type="click",
            action_params={"target_text": "Pay $100", "is_payment_form": True},
            instruction="Pay for the product"
        )
        assert risk == RiskLevel.HIGH

        # Deletion context should be HIGH risk
        risk = SecurityGuard.classify_risk(
            action_type="click",
            action_params={"target_text": "Delete Account", "has_destructive_indicators": True},
            instruction="Delete my account"
        )
        assert risk == RiskLevel.HIGH

        # Navigation should be LOW risk
        risk = SecurityGuard.classify_risk(
            action_type="navigate",
            action_params={"target": "https://example.com"},
            instruction="Go to example.com"
        )
        assert risk == RiskLevel.LOW

    def test_aegis_policy_mandatory_constraints(self):
        """Test AegisPolicy mandatory constraints."""
        assert AegisPolicy.is_mandatory("PURCHASE") is True
        assert AegisPolicy.is_mandatory("SUBMISSION") is True
        assert AegisPolicy.is_mandatory("DELETION") is True
        assert AegisPolicy.is_mandatory("CAPTCHA_CHALLENGE") is True
        assert AegisPolicy.is_mandatory("CLOUD_UPLOAD") is True
        assert AegisPolicy.is_mandatory("WEB_AUTHORIZATION") is True

        assert AegisPolicy.requires_approval(SemanticOperation.PAYMENT) is True
        assert AegisPolicy.requires_approval(SemanticOperation.DELETION) is True


class TestWebSocketTaskIsolation:
    """Test WebSocket handling for concurrent tasks."""

    @pytest.mark.asyncio
    async def test_connection_manager_task_isolation(self):
        """Test that connections are isolated per task."""
        manager = ConnectionManager()

        # Register task owners
        manager.register_task_owner("task_1", "user_1")
        manager.register_task_owner("task_2", "user_2")

        # Verify owner authorization
        assert manager.is_owner_authorized("task_1", "user_1") is True
        assert manager.is_owner_authorized("task_1", "user_2") is False
        assert manager.is_owner_authorized("task_2", "user_2") is True

    @pytest.mark.asyncio
    async def test_event_store_per_task(self):
        """Test that events are stored per task for replay."""
        manager = ConnectionManager()

        # Store events for different tasks
        event1 = build_standard_payload("task_1", "test.event", {"data": "task1"})
        event2 = build_standard_payload("task_2", "test.event", {"data": "task2"})

        manager._store_event("task_1", event1)
        manager._store_event("task_2", event2)

        # Events should be isolated
        events_task1 = manager._get_events_from_sequence("task_1", 0)
        events_task2 = manager._get_events_from_sequence("task_2", 0)

        assert len(events_task1) == 1
        assert len(events_task2) == 1
        assert events_task1[0]["data"]["data"] == "task1"
        assert events_task2[0]["data"]["data"] == "task2"

    @pytest.mark.asyncio
    async def test_replay_from_sequence(self):
        """Test event replay from specific sequence."""
        manager = ConnectionManager()

        # Store multiple events with sequences
        for i in range(5):
            event = build_standard_payload("replay_task", "test.event", {"seq": i}, sequence=i+1)
            manager._store_event("replay_task", event)

        # Replay from sequence 2
        events = manager._get_events_from_sequence("replay_task", 2)
        assert len(events) == 3  # sequences 3, 4, 5
        assert events[0]["sequence"] == 3
        assert events[2]["sequence"] == 5


class TestWorkModeApprovalIntegration:
    """Test Work Mode integration with approval controls."""

    def test_work_mode_request_requires_approval(self):
        """Test that WorkModeRequest has require_approval field."""
        req = WorkModeRequest(
            instruction="Buy a product",
            task_type="browser_task",
            require_approval=True
        )
        assert req.require_approval is True

    def test_work_mode_request_default_approval(self):
        """Test that WorkModeRequest defaults to require_approval=True."""
        req = WorkModeRequest(
            instruction="Research something"
        )
        assert req.require_approval is True


if __name__ == "__main__":
    pytest.main([__file__, "-v"])