"""
Tests for Dynamic Multi-Step Execution with Replanning
"""

import pytest
from typing import Optional, Dict, Any, List
from unittest.mock import AsyncMock, MagicMock, patch, PropertyMock

from backend.orchestration.task_runner import (
    TaskRunner,
    TaskContext,
    ExecutionPlan,
    ExecutionStep,
    TaskStatus,
    StepStatus,
    get_task_runner,
    set_task_runner,
)
from backend.verification.engine import (
    VerdictEngine,
    VerificationResult,
    VerificationStatus,
    VerificationLevel,
    GoalIntegrityResult,
    ExecutionVerificationResult,
    get_verdict_engine,
    set_verdict_engine,
)
from backend.execution.universal_navigator import (
    UniversalNavigator,
    NavigationAction,
    NavigationResult,
    InteractionType,
    PagePerception,
    NavigationStrategy,
)
from backend.research.evidence_pipeline import (
    EvidencePipeline,
    ResearchResult,
    Claim,
    ClaimType,
    Source,
)


class MockNavigator:
    """Mock navigator for testing."""

    def __init__(self):
        self.current_strategy = NavigationStrategy.DOCUMENTATION
        self.current_perception = None
        self.navigate_to_called_with = None
        # Create a mock browser/page with screenshot method for vision provider
        self.browser = MagicMock()
        self.browser.is_closed = MagicMock(return_value=False)
        self.browser.screenshot = AsyncMock(return_value=b"fake_screenshot_bytes")
        self.browser.evaluate = AsyncMock(return_value=[])

    async def navigate_to(self, url, wait_until="networkidle"):
        self.navigate_to_called_with = url
        # Return content that matches common test goals (transformers, neural networks, etc.)
        perception = PagePerception(
            url=url,
            title="Test Page - Transformers and Neural Networks",
            page_type="documentation",
            main_content="Transformers are a type of neural network architecture. BERT, GPT, and other models use transformers for natural language processing. This page contains information about transformers and their applications in AI.",
            headings=["Transformers Overview", "Neural Networks", "Applications"],
            links=[{"text": "Link", "href": "/link"}],
        )
        self.current_perception = perception
        return perception

    async def perceive_page(self):
        return PagePerception(
            url=self.navigate_to_called_with or "https://example.com/",
            title="Test Page - Transformers and Neural Networks",
            page_type="documentation",
            main_content="Transformers are a type of neural network architecture. BERT, GPT, and other models use transformers for natural language processing. This page contains information about transformers and their applications in AI.",
            headings=["Transformers Overview", "Neural Networks", "Applications"],
            links=[{"text": "Link", "href": "/link"}],
        )

    async def execute_action(self, action):
        return True

    async def extract_structured_data(self, perception, schema):
        return {"field1": "value1"}

    async def extract_page_deliverable(self, goal=None, requested_count=None):
        return {
            "records": [{"field1": "value1", "field2": "value2"}],
            "record_count": 1,
            "title": "Test Page",
            "description": "Test description",
            "paragraphs": ["Test paragraph"],
            "url": self.navigate_to_called_with or "https://example.com/",
        }

    def _plan_navigation(self, goal, max_steps=10):
        return [
            NavigationAction(
                action_type=InteractionType.CLICK,
                target=".link",
                description="Click link",
            ),
            NavigationAction(
                action_type=InteractionType.EXTRACT,
                target="main",
                description="Extract content",
            ),
        ]


class MockEvidencePipeline:
    """Mock evidence pipeline for testing."""

    def research(self, query, domain_id="", max_sources=10, max_claims=50):
        source = Source(
            url="https://arxiv.org/1",
            domain="arxiv.org",
            title="Test Paper",
            content_snippet="Test content",
            source_type="academic",
            credibility_score=0.9,
        )
        claim = Claim(
            text="Test claim from research",
            claim_type=ClaimType.FACTUAL,
            source=source,
            verification_status="verified",
            confidence=0.9,
        )
        return ResearchResult(
            query=query,
            domain=domain_id,
            claims=[claim],
            sources=[source],
            summary="Research summary",
            confidence=0.9,
        )


class MockCortex:
    """Mock cortex for testing."""

    async def understand_task(self, task_description: str, context: Optional[Dict[str, Any]] = None):
        from backend.planning.schemas import TaskUnderstanding, IntentType
        return TaskUnderstanding(
            goal_summary=task_description,
            original_user_goal=task_description,
            intent_type=IntentType.RESEARCH,
            confidence=0.9,
            target_entities=["test-domain"],
            constraints={},
            required_capabilities=[],
            risk_level="low",
            reasoning="Mock understanding",
        )


class MockModelProvider:
    """Mock model provider for testing."""

    def __init__(self):
        self.provider_name = "mock"
        self.model_name = "mock"
        self._decision_sequence = []
        self._decision_index = 0

    def set_decisions(self, decisions: List[Any]):
        """Set a sequence of decisions to return."""
        self._decision_sequence = decisions
        self._decision_index = 0

    async def decide_next_action(
        self,
        goal: str,
        current_url: str,
        dom_summary: str,
        history: List[Dict[str, Any]],
        step_index: int,
        retry_count: int = 0,
        memory_context: Optional[List[str]] = None,
        page_text_snippet: str = "",
    ):
        from backend.models.provider import ModelDecision
        from backend.schemas.enums import ActionType

        if self._decision_index < len(self._decision_sequence):
            decision = self._decision_sequence[self._decision_index]
            self._decision_index += 1
            return decision

        # Default: finish the task
        return ModelDecision(
            action=ActionType.FINISH,
            reason="Task completed",
            expected_result="Task completed",
            is_task_complete=True,
            final_summary="Mock task completed",
        )

    async def health_check(self):
        from backend.models.provider import ProviderHealthStatus
        return ProviderHealthStatus(
            provider_name=self.provider_name,
            model_name=self.model_name,
            is_healthy=True,
            last_check=0,
        )


class MockVisionProvider:
    """Mock vision provider for testing."""

    def __init__(self):
        self.model_name = "mock-vision"
        self.perception_frequency = 999  # Never run vision in tests

    def _should_run_vision(self, step_count: int) -> bool:
        return step_count % self.perception_frequency == 0

    async def check_availability(self) -> bool:
        return True

    async def analyze_screenshot(self, page, goal, dom_summary="", page_title="", step_count=0):
        from backend.perception.vision_provider import VisionAnalysisResult
        return VisionAnalysisResult(
            elements=[],
            page_summary="Mock page",
            visual_state="clean",
            confidence=1.0,
        )

    async def verify_action_outcome(self, page, action, target, expected_outcome, before_screenshot, step_count=0):
        from backend.perception.vision_provider import VerificationResult
        return VerificationResult(
            success=True,
            expected_change=expected_outcome,
            observed_change="Mock verification passed",
            confidence=1.0,
            before_hash="mock",
            after_hash="mock",
        )

    async def _capture_optimized_screenshot(self, page):
        return b"mock_screenshot"


class MockVerdictEngine:
    """Mock verdict engine for testing."""

    async def verify_claim(self, claim, evidence, domain=""):
        return VerificationResult(
            claim=claim,
            status=VerificationStatus.VERIFIED,
            confidence=0.9,
            evidence_used=evidence,
            reasoning="Verified",
        )

    async def evaluate_goal_integrity(self, goal, achieved_results, evidence, domain=""):
        return GoalIntegrityResult(
            goal=goal,
            achieved=True,
            completeness=1.0,
            accuracy=1.0,
            evidence_quality=1.0,
        )

    async def verify_execution(self, task_id, goal, execution_results, evidence, domain=""):
        return ExecutionVerificationResult(
            task_id=task_id,
            goal_integrity=await self.evaluate_goal_integrity(goal, execution_results, evidence),
            overall_confidence=0.9,
            passed=True,
        )


class TestTaskStatus:
    """Test TaskStatus enum."""

    def test_status_values(self):
        assert TaskStatus.PENDING.value == "pending"
        assert TaskStatus.PLANNING.value == "PLANNING"
        assert TaskStatus.RUNNING.value == "EXECUTING"
        assert TaskStatus.COMPLETED.value == "COMPLETED"
        assert TaskStatus.FAILED.value == "FAILED"
        assert TaskStatus.REPLANNING.value == "RECOVERING"
        assert TaskStatus.PAUSED.value == "PAUSED_BY_USER"
        assert TaskStatus.CANCELLED.value == "CANCELLED"


class TestStepStatus:
    """Test StepStatus enum."""

    def test_status_values(self):
        assert StepStatus.PENDING.value == "PENDING"
        assert StepStatus.RUNNING.value == "RUNNING"
        assert StepStatus.COMPLETED.value == "COMPLETED"
        assert StepStatus.FAILED.value == "FAILED"
        assert StepStatus.SKIPPED.value == "SKIPPED"
        assert StepStatus.RETRYING.value == "RETRYING"


class TestExecutionStep:
    """Test ExecutionStep dataclass."""

    def test_step_creation(self):
        action = NavigationAction(
            action_type=InteractionType.NAVIGATE,
            target="https://example.com",
            description="Navigate",
        )

        step = ExecutionStep(
            step_id="step_1",
            action=action,
            description="Navigate to example.com",
            expected_outcome="Page loaded",
        )

        assert step.step_id == "step_1"
        assert step.status == StepStatus.PENDING
        assert step.retry_count == 0
        assert step.max_retries == 3


class TestExecutionPlan:
    """Test ExecutionPlan dataclass."""

    def test_plan_creation(self):
        plan = ExecutionPlan(
            plan_id="plan_1",
            goal="Test goal",
            domain_id="ai-machine-learning",
        )

        assert plan.plan_id == "plan_1"
        assert plan.goal == "Test goal"
        assert plan.domain_id == "ai-machine-learning"
        assert len(plan.steps) == 0


class TestTaskContext:
    """Test TaskContext dataclass."""

    def test_context_creation(self):
        context = TaskContext(
            task_id="task_1",
            goal="Test goal",
            domain_id="ai-machine-learning",
        )

        assert context.task_id == "task_1"
        assert context.status == TaskStatus.PENDING
        assert context.current_step_index == 0
        assert context.total_steps == 0


class TestTaskRunner:
    """Test TaskRunner class."""

    def setup_method(self):
        """Set up fresh runner for each test."""
        set_task_runner(None)
        self.mock_navigator = MockNavigator()
        self.mock_evidence = MockEvidencePipeline()
        self.mock_cortex = MockCortex()
        self.mock_verdict = MockVerdictEngine()
        self.mock_model_provider = MockModelProvider()
        self.mock_vision_provider = MockVisionProvider()

        # Patch get_vision_provider to return mock
        self.vision_patcher = patch('backend.perception.vision_provider.get_vision_provider', return_value=self.mock_vision_provider)
        self.vision_patcher.start()

        self.runner = TaskRunner(
            navigator=self.mock_navigator,
            evidence_pipeline=self.mock_evidence,
            cortex=self.mock_cortex,
            verdict_engine=self.mock_verdict,
            model_provider=self.mock_model_provider,
        )

    def teardown_method(self):
        """Clean up patches."""
        self.vision_patcher.stop()

    @pytest.mark.asyncio
    async def test_execute_task_basic(self):
        """Test basic task execution."""
        context = await self.runner.execute_task(
            goal="Find information about transformers",
            domain_id="ai-machine-learning",
            initial_url="https://example.com/",
        )

        # Research goals without specific extraction patterns may result in PARTIALLY_COMPLETED
        # when only a single page is visited and no structured deliverable is built
        assert context.task_id is not None
        assert context.goal == "Find information about transformers"
        assert context.domain_id == "ai-machine-learning"
        assert context.status in (TaskStatus.COMPLETED, TaskStatus.PARTIALLY_COMPLETED)
        assert context.plan is not None
        assert len(context.plan.steps) > 0
        assert context.completed_steps > 0

    @pytest.mark.asyncio
    async def test_execute_task_creates_plan(self):
        """Test that execution creates a proper plan."""
        context = await self.runner.execute_task(
            goal="Research neural networks",
            domain_id="ai-deep-learning",
        )

        assert context.plan is not None
        assert context.plan.goal == "Research neural networks"
        assert context.plan.domain_id == "ai-deep-learning"
        assert context.total_steps == len(context.plan.steps)

    @pytest.mark.asyncio
    async def test_execute_task_with_initial_url(self):
        """Test task execution with initial URL."""
        context = await self.runner.execute_task(
            goal="Extract data from page",
            domain_id="web-development",
            initial_url="https://docs.example.com/guide",
        )

        assert len(context.perceptions) > 0
        assert context.perceptions[0].url == "https://docs.example.com/guide"

    @pytest.mark.asyncio
    async def test_pause_resume_task(self):
        """Test pausing and resuming a task."""
        # Create a task context manually with a plan
        plan = ExecutionPlan(
            plan_id="test_plan",
            goal="Test pause/resume",
            domain_id="test",
            steps=[
                ExecutionStep(
                    step_id="step_1",
                    action=NavigationAction(
                        action_type=InteractionType.CLICK,
                        target=".link",
                        description="Click link",
                    ),
                    description="Click link",
                    expected_outcome="Link clicked",
                ),
            ],
        )
        context = TaskContext(
            task_id="pause_test",
            goal="Test pause/resume",
            domain_id="test",
            plan=plan,
            status=TaskStatus.RUNNING,
            navigator=self.mock_navigator,
        )
        self.runner._tasks["pause_test"] = context

        # Pause
        result = await self.runner.pause_task("pause_test")
        assert result is True
        assert context.status == TaskStatus.PAUSED

        # Resume - just verify it doesn't error (execution will complete quickly)
        result = await self.runner.resume_task("pause_test")
        assert result is True

    @pytest.mark.asyncio
    async def test_cancel_task(self):
        """Test cancelling a task."""
        context = TaskContext(
            task_id="cancel_test",
            goal="Test cancel",
            domain_id="test",
            status=TaskStatus.RUNNING,
        )
        self.runner._tasks["cancel_test"] = context

        result = await self.runner.cancel_task("cancel_test")
        assert result is True
        assert context.status == TaskStatus.CANCELLED

    def test_get_task_status(self):
        """Test getting task status."""
        context = TaskContext(
            task_id="status_test",
            goal="Test status",
            domain_id="test",
        )
        self.runner._tasks["status_test"] = context

        retrieved = self.runner.get_task_status("status_test")
        assert retrieved is context

        # Non-existent
        assert self.runner.get_task_status("non_existent") is None

    def test_list_tasks(self):
        """Test listing tasks."""
        for i in range(3):
            ctx = TaskContext(
                task_id=f"task_{i}",
                goal=f"Goal {i}",
                domain_id="test",
            )
            self.runner._tasks[f"task_{i}"] = ctx

        tasks = self.runner.list_tasks()
        assert len(tasks) == 3
        assert all("task_id" in t for t in tasks)
        assert all("progress" in t for t in tasks)


class TestVerdictEngine:
    """Test VerdictEngine class."""

    def setup_method(self):
        """Set up fresh engine for each test."""
        set_verdict_engine(None)
        self.engine = VerdictEngine()

    @pytest.mark.asyncio
    async def test_verify_claim_with_evidence(self):
        """Test claim verification with supporting evidence."""
        claim = "Transformer models use attention mechanisms for sequence processing"
        evidence = [
            "The Transformer architecture uses self-attention mechanisms to process sequences",
            "Attention mechanisms allow the model to weigh different parts of the input",
        ]

        result = await self.engine.verify_claim(claim, evidence)

        assert isinstance(result, VerificationResult)
        assert result.claim == claim
        assert result.status in [VerificationStatus.VERIFIED, VerificationStatus.PARTIALLY_VERIFIED]
        assert result.confidence > 0
        assert len(result.evidence_used) > 0

    @pytest.mark.asyncio
    async def test_verify_claim_no_evidence(self):
        """Test claim verification without evidence."""
        claim = "Some claim without evidence"
        evidence = []

        result = await self.engine.verify_claim(claim, evidence)

        assert result.status == VerificationStatus.INSUFFICIENT_EVIDENCE
        assert result.confidence == 0.0

    @pytest.mark.asyncio
    async def test_verify_claim_contradicted(self):
        """Test claim verification with contradictory evidence."""
        claim = "Transformers do not use attention mechanisms"
        evidence = [
            "Transformers use self-attention mechanisms as their core component",
            "The attention mechanism is what makes Transformers effective",
        ]

        result = await self.engine.verify_claim(claim, evidence)

        assert result.status == VerificationStatus.CONTRADICTED
        assert len(result.contradictions) > 0

    @pytest.mark.asyncio
    async def test_evaluate_goal_integrity_achieved(self):
        """Test goal integrity evaluation when goal achieved."""
        goal = "Find and extract information about transformer self-attention mechanisms"
        achieved_results = {
            "self_attention": "Transformers use self-attention mechanisms",
            "multi_head": "Multi-head attention allows parallel processing",
        }
        evidence = [
            "Transformers use self-attention mechanisms as their core component",
            "Multi-head attention allows the model to attend to different positions",
        ]

        result = await self.engine.evaluate_goal_integrity(goal, achieved_results, evidence)

        assert isinstance(result, GoalIntegrityResult)
        assert result.goal == goal
        assert result.achieved is True
        assert result.completeness > 0
        assert result.accuracy > 0

    @pytest.mark.asyncio
    async def test_evaluate_goal_integrity_not_achieved(self):
        """Test goal integrity evaluation when goal not achieved."""
        goal = "Find information about quantum computing algorithms"
        achieved_results = {
            "found_papers": "Found papers on classical algorithms",
        }
        evidence = [
            "Classical sorting algorithms paper",
        ]

        result = await self.engine.evaluate_goal_integrity(goal, achieved_results, evidence)

        assert result.achieved is False
        assert result.completeness < 0.8
        assert len(result.gaps) > 0

    @pytest.mark.asyncio
    async def test_verify_execution(self):
        """Test full execution verification."""
        task_id = "test_task"
        goal = "Research transformer architectures"
        execution_results = {
            "claim_1": "Transformers use self-attention",
            "claim_2": "Multi-head attention improves performance",
        }
        evidence = [
            "Transformers use self-attention mechanisms",
            "Multi-head attention allows parallel processing",
        ]

        result = await self.engine.verify_execution(
            task_id=task_id,
            goal=goal,
            execution_results=execution_results,
            evidence=evidence,
        )

        assert isinstance(result, ExecutionVerificationResult)
        assert result.task_id == task_id
        assert result.overall_confidence > 0
        assert result.passed is True


class TestVerificationEnums:
    """Test verification enums."""

    def test_verification_level_values(self):
        assert VerificationLevel.BASIC.value == "basic"
        assert VerificationLevel.STANDARD.value == "standard"
        assert VerificationLevel.THOROUGH.value == "thorough"
        assert VerificationLevel.EXHAUSTIVE.value == "exhaustive"

    def test_verification_status_values(self):
        assert VerificationStatus.VERIFIED.value == "verified"
        assert VerificationStatus.PARTIALLY_VERIFIED.value == "partially_verified"
        assert VerificationStatus.UNVERIFIED.value == "unverified"
        assert VerificationStatus.CONTRADICTED.value == "contradicted"
        assert VerificationStatus.INSUFFICIENT_EVIDENCE.value == "insufficient_evidence"


class TestGlobalInstances:
    """Test global instance functions."""

    def setup_method(self):
        set_task_runner(None)
        set_verdict_engine(None)

    def test_get_task_runner(self):
        runner = get_task_runner()
        assert isinstance(runner, TaskRunner)

        runner2 = get_task_runner()
        assert runner is runner2

    def test_set_task_runner(self):
        runner = TaskRunner()
        set_task_runner(runner)

        retrieved = get_task_runner()
        assert retrieved is runner

    def test_get_verdict_engine(self):
        engine = get_verdict_engine()
        assert isinstance(engine, VerdictEngine)

        engine2 = get_verdict_engine()
        assert engine is engine2

    def test_set_verdict_engine(self):
        engine = VerdictEngine()
        set_verdict_engine(engine)

        retrieved = get_verdict_engine()
        assert retrieved is engine


if __name__ == "__main__":
    pytest.main([__file__, "-v"])