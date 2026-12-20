"""
Tests for Work Mode (Task 11).
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from backend.api.routes import WorkModeRequest, WorkModePlanRequest, WorkModePlanResponse


class TestWorkModeModels:
    """Test Work Mode request/response models."""

    def test_work_mode_request_valid(self):
        """Test valid WorkModeRequest."""
        req = WorkModeRequest(
            instruction="Find the best laptops under $1000",
            target_url="https://example.com",
            task_type="research",
            output_formats=["CSV", "JSON"],
            max_steps=15,
            require_approval=True,
        )
        assert req.instruction == "Find the best laptops under $1000"
        assert req.target_url == "https://example.com"
        assert req.task_type == "research"
        assert req.output_formats == ["CSV", "JSON"]
        assert req.max_steps == 15
        assert req.require_approval is True

    def test_work_mode_request_minimal(self):
        """Test minimal WorkModeRequest."""
        req = WorkModeRequest(
            instruction="What is the capital of France?",
        )
        assert req.instruction == "What is the capital of France?"
        assert req.target_url is None
        assert req.task_type is None
        assert req.output_formats is None
        assert req.max_steps == 20
        assert req.require_approval is True

    def test_work_mode_plan_request(self):
        """Test WorkModePlanRequest."""
        req = WorkModePlanRequest(
            instruction="Compare iPhone 15 vs Samsung S24",
            target_url="https://example.com",
        )
        assert req.instruction == "Compare iPhone 15 vs Samsung S24"
        assert req.target_url == "https://example.com"

    def test_work_mode_plan_response(self):
        """Test WorkModePlanResponse."""
        resp = WorkModePlanResponse(
            task_id="plan_abc123",
            plan={"goal_summary": "Test goal", "subtasks": []},
            intent_type="RESEARCH",
            requires_approval=False,
            estimated_steps=3,
        )
        assert resp.task_id == "plan_abc123"
        assert resp.intent_type == "RESEARCH"
        assert resp.requires_approval is False
        assert resp.estimated_steps == 3


class TestWorkModePlanning:
    """Test Work Mode planning logic (using Cortex)."""

    @pytest.mark.asyncio
    async def test_cortex_plan_research_task(self):
        """Test Cortex planning for a research task."""
        from backend.planning.cortex import CortexPlanner

        cortex = CortexPlanner()
        understanding = await cortex.understand_and_plan(
            instruction="Find the best laptops under $1000 for programming",
            target_url=None,
        )

        assert understanding is not None
        assert understanding.intent_type is not None
        assert understanding.goal_summary is not None
        assert len(understanding.subtasks) > 0

        # Should have research-type subtasks
        subtask_types = [st.assigned_module for st in understanding.subtasks]
        assert "research_specialist" in subtask_types or "browser_specialist" in subtask_types

    @pytest.mark.asyncio
    async def test_cortex_plan_action_task(self):
        """Test Cortex planning for an action task."""
        from backend.planning.cortex import CortexPlanner

        cortex = CortexPlanner()
        understanding = await cortex.understand_and_plan(
            instruction="Navigate to example.com and extract the page title",
            target_url="https://example.com",
        )

        assert understanding is not None
        assert len(understanding.subtasks) > 0

        # Should have browser_specialist subtasks for navigation/extraction
        subtask_types = [st.assigned_module for st in understanding.subtasks]
        assert "browser_specialist" in subtask_types

    @pytest.mark.asyncio
    async def test_cortex_plan_calculation_task(self):
        """Test Cortex planning for a calculation task."""
        from backend.planning.cortex import CortexPlanner

        cortex = CortexPlanner()
        understanding = await cortex.understand_and_plan(
            instruction="Calculate 15 percent of 1500",
            target_url=None,
        )

        assert understanding is not None
        # Calculation tasks should have cortex module
        subtask_types = [st.assigned_module for st in understanding.subtasks]
        assert "cortex" in subtask_types

    @pytest.mark.asyncio
    async def test_cortex_plan_file_operation(self):
        """Test Cortex planning for a file operation."""
        from backend.planning.cortex import CortexPlanner

        cortex = CortexPlanner()
        understanding = await cortex.understand_and_plan(
            instruction="Create a CSV file with product data",
            target_url=None,
        )

        assert understanding is not None
        # File operations should have cortex module with file_operation tool
        subtask_types = [st.assigned_module for st in understanding.subtasks]
        assert "cortex" in subtask_types

    @pytest.mark.asyncio
    async def test_cortex_clarification_required(self):
        """Test Cortex returns clarification for ambiguous hotel booking."""
        from backend.planning.cortex import CortexPlanner
        from backend.planning.schemas import IntentType

        cortex = CortexPlanner()
        understanding = await cortex.understand_and_plan(
            instruction="Book a hotel",
            target_url=None,
        )

        assert understanding is not None
        assert understanding.intent_type == IntentType.CLARIFICATION_REQUIRED
        assert len(understanding.clarification_questions) > 0
        assert len(understanding.missing_information) > 0


class TestWorkModeConstraints:
    """Test Work Mode constraint handling."""

    @pytest.mark.asyncio
    async def test_negative_constraint_no_submit(self):
        """Test that 'do not submit' is captured as negative constraint."""
        from backend.planning.cortex import CortexPlanner

        cortex = CortexPlanner()
        understanding = await cortex.understand_and_plan(
            instruction="Fill the form but do not submit it",
            target_url="https://example.com/form",
        )

        assert understanding is not None
        neg_constraints = [c.lower() for c in understanding.negative_constraints]
        assert any("submit" in c and "prohibited" in c for c in neg_constraints)

    @pytest.mark.asyncio
    async def test_negative_constraint_no_buy(self):
        """Test that 'do not buy' is captured as negative constraint."""
        from backend.planning.cortex import CortexPlanner

        cortex = CortexPlanner()
        understanding = await cortex.understand_and_plan(
            instruction="Compare prices but do not buy anything",
            target_url=None,
        )

        assert understanding is not None
        neg_constraints = [c.lower() for c in understanding.negative_constraints]
        assert any("purchase" in c and "prohibited" in c for c in neg_constraints)

    @pytest.mark.asyncio
    async def test_negative_constraint_no_sign_in(self):
        """Test that 'without signing in' is captured as negative constraint."""
        from backend.planning.cortex import CortexPlanner

        cortex = CortexPlanner()
        understanding = await cortex.understand_and_plan(
            instruction="Extract product info without signing in",
            target_url="https://example.com/products",
        )

        assert understanding is not None
        neg_constraints = [c.lower() for c in understanding.negative_constraints]
        assert any("sign-in" in c or "login" in c for c in neg_constraints)

    @pytest.mark.asyncio
    async def test_implicit_approval_required(self):
        """Test that 'without asking' triggers approval requirement."""
        from backend.planning.cortex import CortexPlanner

        cortex = CortexPlanner()
        understanding = await cortex.understand_and_plan(
            instruction="Buy the product without asking for confirmation",
            target_url="https://example.com/product",
        )

        assert understanding is not None
        neg_constraints = [c.lower() for c in understanding.negative_constraints]
        assert any("approval" in c for c in neg_constraints)

    @pytest.mark.asyncio
    async def test_budget_constraint_extraction(self):
        """Test budget constraint extraction."""
        from backend.planning.cortex import CortexPlanner

        cortex = CortexPlanner()
        understanding = await cortex.understand_and_plan(
            instruction="Find laptops under $1000",
            target_url=None,
        )

        assert understanding is not None
        pos_constraints = [c.lower() for c in understanding.positive_constraints]
        assert any("budget" in c or "1000" in c for c in pos_constraints)


class TestWorkModeDeliverables:
    """Test Work Mode deliverable generation."""

    @pytest.mark.asyncio
    async def test_expected_deliverables_csv(self):
        """Test CSV deliverable detection."""
        from backend.planning.cortex import CortexPlanner

        cortex = CortexPlanner()
        understanding = await cortex.understand_and_plan(
            instruction="Research laptops and export as CSV",
            target_url=None,
        )

        assert understanding is not None
        deliverables = [d.lower() for d in understanding.expected_deliverables]
        assert any("csv" in d for d in deliverables)

    @pytest.mark.asyncio
    async def test_expected_deliverables_pdf(self):
        """Test PDF deliverable detection."""
        from backend.planning.cortex import CortexPlanner

        cortex = CortexPlanner()
        understanding = await cortex.understand_and_plan(
            instruction="Research and create a PDF report",
            target_url=None,
        )

        assert understanding is not None
        deliverables = [d.lower() for d in understanding.expected_deliverables]
        assert any("pdf" in d for d in deliverables)

    @pytest.mark.asyncio
    async def test_expected_deliverables_comparison(self):
        """Test comparison table deliverable detection."""
        from backend.planning.cortex import CortexPlanner

        cortex = CortexPlanner()
        understanding = await cortex.understand_and_plan(
            instruction="Compare the options and create a comparison table",
            target_url=None,
        )

        assert understanding is not None
        deliverables = [d.lower() for d in understanding.expected_deliverables]
        assert any("comparison" in d for d in deliverables)


class TestWorkModeAPI:
    """Test Work Mode API endpoint logic."""

    @pytest.mark.asyncio
    async def test_work_mode_plan_endpoint_logic(self):
        """Test the plan endpoint logic."""
        from backend.planning.cortex import CortexPlanner

        cortex = CortexPlanner()
        understanding = await cortex.understand_and_plan(
            instruction="Research AI trends and create a summary",
            target_url=None,
        )

        assert understanding is not None
        assert understanding.goal_summary is not None
        assert len(understanding.subtasks) > 0
        assert understanding.intent_type is not None

    @pytest.mark.asyncio
    async def test_work_mode_execute_logic(self):
        """Test the execute endpoint logic (using TaskRunner)."""
        from backend.orchestration.task_runner import TaskRunner

        # Create a runner (won't actually execute without browser)
        runner = TaskRunner(max_steps=20)

        assert runner.max_steps == 20
        assert runner.navigator is not None
        assert runner.evidence_pipeline is not None
        assert runner.cortex is not None
        assert runner.verdict_engine is not None


class TestWorkModeIntegration:
    """Integration tests for Work Mode."""

    @pytest.mark.asyncio
    async def test_end_to_end_research_plan(self):
        """Test full research task planning pipeline."""
        from backend.planning.cortex import CortexPlanner

        cortex = CortexPlanner()
        understanding = await cortex.understand_and_plan(
            instruction="Find 3 Python web frameworks, compare them, and create a CSV",
            target_url=None,
        )

        assert understanding is not None
        assert understanding.intent_type is not None

        # Should have research lifecycle subtasks
        subtask_count = len(understanding.subtasks)
        assert subtask_count >= 2  # At least discovery + extraction

        # Should have deliverables
        deliverables = [d.lower() for d in understanding.expected_deliverables]
        assert any("csv" in d for d in deliverables)

    @pytest.mark.asyncio
    async def test_end_to_end_action_plan(self):
        """Test full action task planning pipeline."""
        from backend.planning.cortex import CortexPlanner

        cortex = CortexPlanner()
        understanding = await cortex.understand_and_plan(
            instruction="Go to github.com and find the trending repositories",
            target_url="https://github.com",
        )

        assert understanding is not None
        assert len(understanding.subtasks) > 0

        # Should have browser_specialist for navigation
        modules = [st.assigned_module for st in understanding.subtasks]
        assert "browser_specialist" in modules


if __name__ == "__main__":
    pytest.main([__file__, "-v"])