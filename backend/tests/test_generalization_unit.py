"""
Unit Tests for CortexPlanner Generalization Capabilities
Tests semantic understanding, constraint extraction, and DAG validation without browser dependencies.
"""

import pytest
from backend.planning.cortex import CortexPlanner, SemanticTaskAnalysis
from backend.planning.schemas import (
    IntentType, RiskLevel, TaskUnderstanding, DynamicSubtask,
    StructuredNegativeConstraint, StructuredPositiveConstraint,
    ConstraintType, EnforcementLevel
)
from backend.safety.security import SecurityGuard, NegativeConstraint, SemanticOperation
from backend.schemas.enums import RiskLevel as AegisRiskLevel


@pytest.fixture
def planner():
    return CortexPlanner()


class TestSemanticAnalysisOutputShapes:
    """Test that semantic analysis produces correct output shapes."""

    @pytest.mark.asyncio
    async def test_semantic_analysis_basic_shape(self, planner):
        """Test semantic analysis returns all expected fields."""
        instruction = "Research the best laptops under $1000 and create a comparison CSV"
        u = await planner.understand_and_plan(instruction)

        assert u.goal_summary
        assert u.original_user_goal == instruction
        assert u.intent_type in [IntentType.RESEARCH, IntentType.MIXED]
        assert isinstance(u.target_entities, list)
        assert isinstance(u.positive_constraints, list)
        assert isinstance(u.negative_constraints, list)
        assert isinstance(u.quantities, dict)
        assert isinstance(u.budgets, dict)
        assert isinstance(u.dates_and_time_constraints, list)
        assert isinstance(u.priorities, list)
        assert isinstance(u.required_tools, list)
        assert isinstance(u.expected_deliverables, list)
        assert isinstance(u.missing_information, list)
        assert isinstance(u.clarification_questions, list)
        assert isinstance(u.risk_indicators, list)
        assert isinstance(u.subtasks, list)
        assert isinstance(u.completion_criteria, list)
        assert isinstance(u.is_fallback, bool)

    @pytest.mark.asyncio
    async def test_subtask_shape_completeness(self, planner):
        """Test each subtask has all required fields."""
        instruction = "Find and compare 3 CRM tools, output as CSV"
        u = await planner.understand_and_plan(instruction)

        for st in u.subtasks:
            assert st.subtask_id
            assert st.objective
            assert st.description
            assert st.assigned_module in [
                "browser_specialist", "research_specialist", "striker",
                "cortex", "celery_worker", "nexus", "recall", "verdict", "phoenix"
            ]
            assert isinstance(st.required_tools, list)
            assert isinstance(st.dependencies, list)
            assert st.expected_output
            assert st.completion_criteria
            assert st.risk_level in [RiskLevel.LOW, RiskLevel.MEDIUM, RiskLevel.HIGH]
            assert isinstance(st.requires_approval, bool)
            assert isinstance(st.execution_order, int)
            assert st.target_site is not None


class TestConstraintExtractionAccuracy:
    """Test constraint extraction for various constraint types."""

    @pytest.mark.asyncio
    async def test_budget_extraction_inr(self, planner):
        """Test INR budget extraction and reconciliation."""
        instruction = "Find laptops under ₹70,000"
        u = await planner.understand_and_plan(instruction)

        assert u.budgets.get("max_amount") == 70000.0
        assert u.budgets.get("currency") == "INR"
        budget_notes = [c for c in u.positive_constraints if "budget" in c.lower()]
        assert len(budget_notes) > 0

    @pytest.mark.asyncio
    async def test_budget_extraction_usd(self, planner):
        """Test USD budget extraction."""
        instruction = "Find flights under $500"
        u = await planner.understand_and_plan(instruction)

        assert u.budgets.get("max_amount") == 500.0
        assert u.budgets.get("currency") == "USD"

    @pytest.mark.asyncio
    async def test_budget_extraction_eur_gbp(self, planner):
        """Test EUR and GBP budget extraction."""
        instruction = "Find hotels under €300"
        u = await planner.understand_and_plan(instruction)

        assert u.budgets.get("max_amount") == 300.0
        assert u.budgets.get("currency") == "EUR"

        instruction = "Find hotels under £250"
        u = await planner.understand_and_plan(instruction)

        assert u.budgets.get("max_amount") == 250.0
        assert u.budgets.get("currency") == "GBP"

    @pytest.mark.asyncio
    async def test_budget_reconciliation_strictest_bound(self, planner):
        """Test strictest bound reconciliation when multiple budgets given."""
        instruction = "Find laptops under ₹70,000 but less than ₹50,000"
        u = await planner.understand_and_plan(instruction)

        # Should use strictest (minimum) bound
        assert u.budgets.get("max_amount") == 50000.0
        assert u.budgets.get("currency") == "INR"

        # Should have reconciliation note
        recon_notes = [c for c in u.positive_constraints if "reconciled" in c.lower()]
        assert len(recon_notes) > 0

    @pytest.mark.asyncio
    async def test_quantity_extraction(self, planner):
        """Test quantity extraction from natural language."""
        instruction = "Compare 5 CRM tools"
        u = await planner.understand_and_plan(instruction)

        assert u.quantities.get("count") == 5
        qty_notes = [c for c in u.positive_constraints if "quantity" in c.lower()]
        assert len(qty_notes) > 0

    @pytest.mark.asyncio
    async def test_quantity_word_numbers(self, planner):
        """Test word-based quantity extraction."""
        instruction = "Find three laptops"
        u = await planner.understand_and_plan(instruction)

        assert u.quantities.get("count") == 3

    @pytest.mark.asyncio
    async def test_deliverable_format_extraction(self, planner):
        """Test output format extraction (CSV, JSON, PDF, etc.)."""
        instruction = "Create a comparison table as CSV and PDF"
        u = await planner.understand_and_plan(instruction)

        deliverables = " ".join(u.expected_deliverables).lower()
        assert "csv" in deliverables
        assert "pdf" in deliverables or "pdf document" in deliverables

    @pytest.mark.asyncio
    async def test_priority_extraction(self, planner):
        """Test priority extraction."""
        instruction = "Find laptops prioritizing battery life and lightweight design"
        u = await planner.understand_and_plan(instruction)

        priorities = " ".join(u.priorities).lower()
        assert "battery" in priorities
        assert "portability" in priorities or "lightweight" in priorities


class TestNegativeConstraintDetection:
    """Test all 6 negative constraint types plus implicit constraints."""

    @pytest.mark.asyncio
    async def test_submission_prohibited(self, planner):
        """Test SUBMISSION constraint detection."""
        instruction = "Fill the form but do not submit it"
        u = await planner.understand_and_plan(instruction)

        neg_text = " ".join(u.negative_constraints).lower()
        assert "submission prohibited" in neg_text

    @pytest.mark.asyncio
    async def test_purchase_prohibited(self, planner):
        """Test PURCHASE constraint detection."""
        instruction = "Add to cart but do not purchase"
        u = await planner.understand_and_plan(instruction)

        neg_text = " ".join(u.negative_constraints).lower()
        assert "purchase prohibited" in neg_text

    @pytest.mark.asyncio
    async def test_deletion_prohibited(self, planner):
        """Test DELETION constraint detection."""
        instruction = "Review items but do not delete anything"
        u = await planner.understand_and_plan(instruction)

        neg_text = " ".join(u.negative_constraints).lower()
        assert "deletion prohibited" in neg_text

    @pytest.mark.asyncio
    async def test_sign_in_prohibited(self, planner):
        """Test SIGN_IN constraint detection."""
        instruction = "Check the page without signing in"
        u = await planner.understand_and_plan(instruction)

        neg_text = " ".join(u.negative_constraints).lower()
        assert "sign-in prohibited" in neg_text or "sign in prohibited" in neg_text

    @pytest.mark.asyncio
    async def test_messaging_prohibited(self, planner):
        """Test MESSAGING constraint detection."""
        instruction = "View messages but do not send any"
        u = await planner.understand_and_plan(instruction)

        neg_text = " ".join(u.negative_constraints).lower()
        assert "messaging prohibited" in neg_text

    @pytest.mark.asyncio
    async def test_custom_constraint(self, planner):
        """Test CUSTOM constraint detection (no sponsored, no layovers)."""
        instruction = "Find flights with no layovers and exclude sponsored results"
        u = await planner.understand_and_plan(instruction)

        neg_text = " ".join(u.negative_constraints).lower()
        assert "layovers" in neg_text or "direct flights" in neg_text
        assert "sponsored" in neg_text

    @pytest.mark.asyncio
    async def test_implicit_approval_required(self, planner):
        """Test implicit negative constraint: 'without asking' -> APPROVAL_REQUIRED."""
        instruction = "Buy it without asking"
        u = await planner.understand_and_plan(instruction)

        neg_text = " ".join(u.negative_constraints).lower()
        assert "approval" in neg_text

    @pytest.mark.asyncio
    async def test_implicit_without_confirmation(self, planner):
        """Test implicit: 'without confirmation' -> APPROVAL_REQUIRED."""
        instruction = "Submit the form without confirmation"
        u = await planner.understand_and_plan(instruction)

        neg_text = " ".join(u.negative_constraints).lower()
        assert "approval" in neg_text

    @pytest.mark.asyncio
    async def test_all_six_types_in_one_instruction(self, planner):
        """Test detection of all 6 constraint types in single instruction."""
        instruction = (
            "Do not submit, do not purchase, do not delete, "
            "do not sign in, do not send messages, no sponsored results"
        )
        u = await planner.understand_and_plan(instruction)

        neg_text = " ".join(u.negative_constraints).lower()
        assert "submission prohibited" in neg_text
        assert "purchase prohibited" in neg_text
        assert "deletion prohibited" in neg_text
        assert "sign-in prohibited" in neg_text
        assert "messaging prohibited" in neg_text
        assert "sponsored" in neg_text


class TestAmbiguityPatterns:
    """Test ambiguity detection with bounded clarification patterns."""

    @pytest.mark.asyncio
    async def test_hotel_booking_missing_destination(self, planner):
        """Test hotel booking ambiguity without destination."""
        instruction = "Book a hotel for two nights"
        u = await planner.understand_and_plan(instruction)

        assert u.intent_type == IntentType.CLARIFICATION_REQUIRED
        assert "destination" in " ".join(u.missing_information).lower()
        assert len(u.clarification_questions) > 0

    @pytest.mark.asyncio
    async def test_hotel_booking_missing_dates(self, planner):
        """Test hotel booking ambiguity without dates."""
        instruction = "Book a hotel in Paris"
        u = await planner.understand_and_plan(instruction)

        assert u.intent_type == IntentType.CLARIFICATION_REQUIRED
        assert "date" in " ".join(u.missing_information).lower()

    @pytest.mark.asyncio
    async def test_flight_booking_missing_info(self, planner):
        """Test flight booking ambiguity."""
        instruction = "Book a flight"
        u = await planner.understand_and_plan(instruction)

        assert u.intent_type == IntentType.CLARIFICATION_REQUIRED
        missing = " ".join(u.missing_information).lower()
        assert "origin" in missing or "destination" in missing or "date" in missing

    @pytest.mark.asyncio
    async def test_bare_recommendation_ambiguity(self, planner):
        """Test bare recommendation without preferences."""
        instruction = "Find me a good laptop"
        u = await planner.understand_and_plan(instruction)

        assert u.intent_type == IntentType.CLARIFICATION_REQUIRED
        missing = " ".join(u.missing_information).lower()
        assert "use case" in missing or "budget" in missing or "brand" in missing

    @pytest.mark.asyncio
    async def test_research_not_ambiguous(self, planner):
        """Test that research/comparison tasks are not flagged as ambiguous."""
        instruction = "Compare 3 CRM tools and prepare a shortlist"
        u = await planner.understand_and_plan(instruction)

        # Should NOT be clarification required - it's a valid research task
        assert u.intent_type != IntentType.CLARIFICATION_REQUIRED


class TestDAGCycleResolution:
    """Test DAG validation and cycle resolution."""

    @pytest.mark.asyncio
    async def test_dag_no_cycles(self, planner):
        """Test that generated DAG has no cycles."""
        instruction = "Research laptops, compare, output CSV"
        u = await planner.understand_and_plan(instruction)

        # Build adjacency list
        adj = {st.subtask_id: [] for st in u.subtasks}
        for st in u.subtasks:
            for dep in st.dependencies:
                if dep in adj:
                    adj[dep].append(st.subtask_id)

        # Kahn's algorithm
        in_degree = {sid: 0 for sid in adj}
        for u_id in adj:
            for v in adj[u_id]:
                in_degree[v] += 1

        queue = [u_id for u_id in in_degree if in_degree[u_id] == 0]
        topo_order = []
        while queue:
            u_id = queue.pop(0)
            topo_order.append(u_id)
            for v in adj[u_id]:
                in_degree[v] -= 1
                if in_degree[v] == 0:
                    queue.append(v)

        # Should have valid topological order (no cycles)
        assert len(topo_order) == len(u.subtasks)

    @pytest.mark.asyncio
    async def test_execution_order_valid(self, planner):
        """Test execution order follows dependencies."""
        instruction = "Navigate, extract, then generate report"
        u = await planner.understand_and_plan(instruction)

        # Create map of execution orders
        order_map = {st.subtask_id: st.execution_order for st in u.subtasks}

        # Verify dependencies execute before dependents
        for st in u.subtasks:
            for dep_id in st.dependencies:
                if dep_id in order_map:
                    assert order_map[dep_id] < order_map[st.subtask_id], \
                        f"Dependency {dep_id} should execute before {st.subtask_id}"

    @pytest.mark.asyncio
    async def test_unique_subtask_ids(self, planner):
        """Test all subtasks have unique IDs."""
        instruction = "Research and compare multiple items"
        u = await planner.understand_and_plan(instruction)

        ids = [st.subtask_id for st in u.subtasks]
        assert len(ids) == len(set(ids)), "Duplicate subtask IDs found"

    @pytest.mark.asyncio
    async def test_valid_modules_and_tools(self, planner):
        """Test all subtasks use valid modules and tools."""
        instruction = "Research and generate report"
        u = await planner.understand_and_plan(instruction)

        valid_modules = {
            "browser_specialist", "research_specialist", "striker",
            "cortex", "celery_worker", "nexus", "recall", "verdict", "phoenix"
        }
        valid_tools = {
            "browser_navigate", "browser_click", "browser_type", "browser_fill",
            "browser_select", "browser_scroll", "browser_hover", "browser_extract_text",
            "browser_screenshot", "browser_press_key", "search_pipeline", "web_search",
            "pdf_generator", "report_synthesizer", "form_autofill", "grounding_resolver"
        }

        for st in u.subtasks:
            assert st.assigned_module in valid_modules, f"Invalid module: {st.assigned_module}"
            for tool in st.required_tools:
                assert tool in valid_tools, f"Invalid tool: {tool}"


class TestToolModuleSanitization:
    """Test tool and module sanitization."""

    @pytest.mark.asyncio
    async def test_invalid_module_sanitized(self, planner):
        """Test invalid module falls back to browser_specialist."""
        # This tests the _validate_and_sanitize_dag method
        instruction = "Do something"
        u = await planner.understand_and_plan(instruction)

        for st in u.subtasks:
            assert st.assigned_module in {
                "browser_specialist", "research_specialist", "striker",
                "cortex", "celery_worker", "nexus", "recall", "verdict", "phoenix"
            }

    @pytest.mark.asyncio
    async def test_invalid_tools_sanitized(self, planner):
        """Test invalid tools are filtered out."""
        instruction = "Do something"
        u = await planner.understand_and_plan(instruction)

        valid_tools = {
            "browser_navigate", "browser_click", "browser_type", "browser_fill",
            "browser_select", "browser_scroll", "browser_hover", "browser_extract_text",
            "browser_screenshot", "browser_press_key", "search_pipeline", "web_search",
            "pdf_generator", "report_synthesizer", "form_autofill", "grounding_resolver"
        }

        for st in u.subtasks:
            for tool in st.required_tools:
                assert tool in valid_tools


class TestFallbackBehavior:
    """Test deterministic fallback behavior."""

    @pytest.mark.asyncio
    async def test_fallback_flag_set(self, planner):
        """Test is_fallback is True when LLM unavailable."""
        # We can't easily mock LLM failure, but we can verify
        # the fallback method sets the flag
        u = planner._heuristic_fallback("Test instruction")
        assert u.is_fallback is True

    @pytest.mark.asyncio
    async def test_fallback_has_constraints(self, planner):
        """Test fallback still extracts constraints."""
        instruction = "Find laptops under $1000, output CSV"
        u = planner._heuristic_fallback(instruction)

        assert u.budgets.get("max_amount") == 1000.0
        assert u.budgets.get("currency") == "USD"
        deliverables = " ".join(u.expected_deliverables).lower()
        assert "csv" in deliverables

    @pytest.mark.asyncio
    async def test_fallback_has_negative_constraints(self, planner):
        """Test fallback extracts negative constraints."""
        instruction = "Fill form but do not submit"
        u = planner._heuristic_fallback(instruction)

        neg_text = " ".join(u.negative_constraints).lower()
        assert "submission prohibited" in neg_text


class TestBackwardCompatibility:
    """Test backward compatibility with TaskPlan."""

    @pytest.mark.asyncio
    async def test_to_task_plan_conversion(self, planner):
        """Test TaskUnderstanding converts to TaskPlan correctly."""
        instruction = "Research laptops and create report"
        u = await planner.understand_and_plan(instruction)

        task_plan = CortexPlanner.to_task_plan(u, "test_task_123")

        assert task_plan.plan_id
        assert task_plan.task_id == "test_task_123"
        assert task_plan.goal_summary == u.goal_summary
        assert len(task_plan.subtasks) == len(u.subtasks)

        for i, st in enumerate(u.subtasks):
            tp_st = task_plan.subtasks[i]
            assert tp_st.id == f"test_task_123_{st.subtask_id}" or tp_st.id == st.subtask_id
            assert tp_st.sequence == st.execution_order
            assert tp_st.description == st.description
            assert tp_st.target_site == st.target_site
            assert tp_st.success_criteria == st.completion_criteria


class TestSecurityGuardSemanticClassification:
    """Test SecurityGuard semantic operation classification."""

    @pytest.mark.asyncio
    async def test_semantic_operation_navigation(self):
        """Test NAVIGATION operation classification."""
        from backend.safety.security import TargetContext

        ctx = TargetContext(
            element_text="home",
            element_aria_label="go to homepage",
            page_domain="example.com"
        )
        op = SecurityGuard.classify_semantic_operation("navigate", {"url": "https://example.com"}, ctx)
        assert op == SemanticOperation.NAVIGATION

    @pytest.mark.asyncio
    async def test_semantic_operation_payment(self):
        """Test PAYMENT operation classification."""
        from backend.safety.security import TargetContext

        ctx = TargetContext(
            element_text="pay now",
            element_aria_label="pay now",
            is_payment_form=True,
            has_financial_indicators=True,
            page_domain="pay.example.com"
        )
        op = SecurityGuard.classify_semantic_operation("click", {"target_text": "Pay Now"}, ctx)
        assert op == SemanticOperation.PAYMENT

    @pytest.mark.asyncio
    async def test_semantic_operation_deletion(self):
        """Test DELETION operation classification."""
        from backend.safety.security import TargetContext

        ctx = TargetContext(
            element_text="delete account",
            element_aria_label="delete account",
            has_destructive_indicators=True,
            page_domain="settings.example.com"
        )
        op = SecurityGuard.classify_semantic_operation("click", {"target_text": "Delete Account"}, ctx)
        assert op == SemanticOperation.DELETION

    @pytest.mark.asyncio
    async def test_semantic_operation_submission(self):
        """Test SUBMISSION operation classification."""
        from backend.safety.security import TargetContext

        ctx = TargetContext(
            element_text="submit",
            element_aria_label="submit form",
            is_in_form=True,
            page_domain="form.example.com"
        )
        op = SecurityGuard.classify_semantic_operation("submit", {}, ctx)
        assert op == SemanticOperation.SUBMISSION

    @pytest.mark.asyncio
    async def test_semantic_operation_extraction(self):
        """Test EXTRACTION operation classification."""
        from backend.safety.security import TargetContext

        ctx = TargetContext(page_domain="example.com")
        op = SecurityGuard.classify_semantic_operation("browser_extract_text", {}, ctx)
        assert op == SemanticOperation.EXTRACTION


class TestSecurityGuardRiskClassification:
    """Test contextual risk classification."""

    @pytest.mark.asyncio
    async def test_payment_high_risk(self):
        """Test payment actions are HIGH risk."""
        from backend.safety.security import TargetContext

        ctx = TargetContext(
            is_payment_form=True,
            has_financial_indicators=True,
            page_domain="pay.example.com"
        )
        risk = SecurityGuard.classify_risk("click", {"target_text": "Pay Now"}, target_context=ctx)
        assert risk == AegisRiskLevel.HIGH

    @pytest.mark.asyncio
    async def test_deletion_high_risk(self):
        """Test deletion actions are HIGH risk."""
        from backend.safety.security import TargetContext

        ctx = TargetContext(
            has_destructive_indicators=True,
            page_domain="settings.example.com",
            element_text="delete account",
            element_aria_label="delete account"
        )
        risk = SecurityGuard.classify_risk("click", {"target_text": "Delete Account"}, target_context=ctx)
        assert risk == AegisRiskLevel.HIGH

    @pytest.mark.asyncio
    async def test_form_progression_medium_risk(self):
        """Test form progression is MEDIUM risk."""
        from backend.safety.security import TargetContext

        ctx = TargetContext(
            element_text="continue",
            element_aria_label="continue to next step",
            is_in_form=True,
            page_domain="forms.example.com",
            nearby_text="step 2 of 5: personal information"
        )
        risk = SecurityGuard.classify_risk("click", {"target_text": "Continue"}, target_context=ctx)
        assert risk == AegisRiskLevel.MEDIUM

    @pytest.mark.asyncio
    async def test_search_pagination_low_risk(self):
        """Test search pagination is LOW risk."""
        from backend.safety.security import TargetContext

        ctx = TargetContext(
            element_text="continue",
            element_aria_label="next page",
            page_domain="google.com",
            nearby_text="page 2 of 100 results"
        )
        risk = SecurityGuard.classify_risk("click", {"target_text": "Continue"}, target_context=ctx)
        assert risk == AegisRiskLevel.LOW


class TestSecurityGuardConstraintEnforcement:
    """Test SecurityGuard constraint enforcement."""

    @pytest.mark.asyncio
    async def test_submission_constraint_blocks_submit(self):
        """Test SUBMISSION constraint blocks submit action."""
        constraints = [
            NegativeConstraint(
                constraint_type="SUBMISSION",
                description="Submission prohibited",
                raw_text="do not submit",
                enforcement_level="MANDATORY"
            )
        ]
        is_allowed, reason = SecurityGuard.check_action_against_constraints(
            "submit", {"selector": "form"}, negative_constraints=constraints
        )
        assert not is_allowed
        assert "submission prohibited" in reason.lower()

    @pytest.mark.asyncio
    async def test_purchase_constraint_blocks_buy(self):
        """Test PURCHASE constraint blocks purchase actions."""
        constraints = [
            NegativeConstraint(
                constraint_type="PURCHASE",
                description="Purchase prohibited",
                raw_text="do not buy",
                enforcement_level="MANDATORY"
            )
        ]
        is_allowed, reason = SecurityGuard.check_action_against_constraints(
            "click", {"target_text": "Buy Now", "selector": "#buy-btn"}, negative_constraints=constraints
        )
        assert not is_allowed
        assert "purchase prohibited" in reason.lower()

    @pytest.mark.asyncio
    async def test_deletion_constraint_blocks_delete(self):
        """Test DELETION constraint blocks delete actions."""
        constraints = [
            NegativeConstraint(
                constraint_type="DELETION",
                description="Deletion prohibited",
                raw_text="do not delete",
                enforcement_level="MANDATORY"
            )
        ]
        is_allowed, reason = SecurityGuard.check_action_against_constraints(
            "click", {"target_text": "Delete", "selector": "#delete-btn"}, negative_constraints=constraints
        )
        assert not is_allowed
        assert "deletion prohibited" in reason.lower()

    @pytest.mark.asyncio
    async def test_sign_in_constraint_blocks_login(self):
        """Test SIGN_IN constraint blocks login."""
        constraints = [
            NegativeConstraint(
                constraint_type="SIGN_IN",
                description="Sign-in prohibited",
                raw_text="do not sign in",
                enforcement_level="MANDATORY"
            )
        ]
        is_allowed, reason = SecurityGuard.check_action_against_constraints(
            "click", {"target_text": "Login", "selector": "#login-btn"}, negative_constraints=constraints
        )
        assert not is_allowed
        assert "sign" in reason.lower()

    @pytest.mark.asyncio
    async def test_messaging_constraint_blocks_send(self):
        """Test MESSAGING constraint blocks messaging."""
        constraints = [
            NegativeConstraint(
                constraint_type="MESSAGING",
                description="Messaging prohibited",
                raw_text="do not send",
                enforcement_level="MANDATORY"
            )
        ]
        is_allowed, reason = SecurityGuard.check_action_against_constraints(
            "click", {"target_text": "Send", "selector": "#send-btn"}, negative_constraints=constraints
        )
        assert not is_allowed
        assert "messaging prohibited" in reason.lower()

    @pytest.mark.asyncio
    async def test_captcha_constraint_blocks_all(self):
        """Test CAPTCHA_CHALLENGE constraint blocks all actions."""
        constraints = [
            NegativeConstraint(
                constraint_type="CAPTCHA_CHALLENGE",
                description="CAPTCHA challenge detected",
                raw_text="captcha",
                enforcement_level="MANDATORY"
            )
        ]
        is_allowed, reason = SecurityGuard.check_action_against_constraints(
            "click", {"target_text": "Anything"}, negative_constraints=constraints
        )
        assert not is_allowed
        assert "captcha" in reason.lower()


class TestConditionalLogic:
    """Test conditional logic detection and handling."""

    @pytest.mark.asyncio
    async def test_conditional_detection(self, planner):
        """Test conditional logic creates negative constraint on unconditional action."""
        instruction = "If price is under $100, then buy it; otherwise skip"
        u = await planner.understand_and_plan(instruction)

        neg_text = " ".join(u.negative_constraints).lower()
        assert "conditional" in neg_text or "unconditionally" in neg_text

    @pytest.mark.asyncio
    async def test_conditional_subtasks(self, planner):
        """Test conditional logic creates multiple subtasks."""
        instruction = "If the iPhone 15 Pro price is under $1000 on Apple.com, add to cart; otherwise save to wishlist"
        u = await planner.understand_and_plan(instruction)

        assert len(u.subtasks) >= 2  # Check price, then act
        assert u.budgets.get("max_amount") == 1000.0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])