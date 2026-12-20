"""
Unseen Generalization Tests for BENNIE 2.0
Tests 5 additional task types NOT covered in the Phase 5.2 acceptance suite.
These validate the planner's ability to generalize to novel task patterns.
"""

import pytest
from backend.planning.cortex import CortexPlanner
from backend.planning.schemas import IntentType
from backend.safety.security import SecurityGuard
from backend.schemas.enums import RiskLevel as AegisRiskLevel


@pytest.fixture
def planner():
    return CortexPlanner()


class TestUnseenGeneralization:
    """5 additional unseen task types for generalization validation."""

    @pytest.mark.asyncio
    async def test_technical_docs_lookup_specific_pattern(self, planner):
        """
        Test 1: Technical Documentation Lookup with Specific Pattern
        'Find the React 18 useEffect cleanup pattern in the official React documentation.'
        Expected: Research intent, targets react.dev, extracts specific code pattern.
        """
        instruction = "Find the React 18 useEffect cleanup pattern in the official React documentation."
        u = await planner.understand_and_plan(instruction)

        assert u.original_user_goal == instruction
        assert u.intent_type in (IntentType.RESEARCH, IntentType.INFORMATION)
        assert len(u.subtasks) >= 1

        # Should target react.dev or similar official docs
        target_sites = [s.target_site for s in u.subtasks if s.target_site]
        assert any("react.dev" in site.lower() or "reactjs.org" in site.lower() for site in target_sites), \
            f"Expected react.dev in targets, got {target_sites}"

        # Should mention cleanup pattern
        desc_text = " ".join(s.description for s in u.subtasks).lower()
        assert "cleanup" in desc_text or "useeffect" in desc_text, \
            f"Expected cleanup/useEffect in description: {desc_text}"

    @pytest.mark.asyncio
    async def test_structured_output_requirement_csv(self, planner):
        """
        Test 2: Comparison with Structured Output Requirement
        'Compare 3 CRM tools (Salesforce, HubSpot, Pipedrive) and output as CSV with columns: name, pricing, key_features.'
        Expected: Research intent, quantity=3, deliverable specifies CSV format.
        """
        instruction = "Compare 3 CRM tools (Salesforce, HubSpot, Pipedrive) and output as CSV with columns: name, pricing, key_features."
        u = await planner.understand_and_plan(instruction)

        assert u.original_user_goal == instruction
        assert u.quantities.get("count") == 3
        assert u.intent_type in (IntentType.RESEARCH, IntentType.MIXED)

        # Should specify CSV output in deliverables
        deliverables_text = " ".join(u.expected_deliverables).lower()
        assert "csv" in deliverables_text, f"Expected CSV in deliverables: {u.expected_deliverables}"

        # Should mention the specific tools
        constraints_text = " ".join(u.positive_constraints).lower()
        assert "salesforce" in constraints_text or "hubspot" in constraints_text or "pipedrive" in constraints_text

    @pytest.mark.asyncio
    async def test_temporal_constraint_scheduling(self, planner):
        """
        Test 3: Task with Temporal Constraints
        'Find flights from NYC to LA for next Tuesday morning under $400.'
        Expected: Research intent, temporal constraint (next Tuesday), budget constraint, specific route.
        """
        instruction = "Find flights from NYC to LA for next Tuesday morning under $400."
        u = await planner.understand_and_plan(instruction)

        assert u.original_user_goal == instruction
        assert u.intent_type in (IntentType.RESEARCH, IntentType.ACTION)

        # Should have budget constraint
        assert u.budgets.get("max_amount") == 400.0, f"Expected budget 400, got {u.budgets}"
        assert u.budgets.get("currency") == "USD"

        # Should have temporal constraint in positive constraints or goal summary
        temporal_text = " ".join(u.positive_constraints + [u.goal_summary]).lower()
        assert any(t in temporal_text for t in ["tuesday", "morning", "date", "time"]), \
            f"Expected temporal constraint in: {temporal_text}"

        # Should have route info
        route_text = " ".join(u.positive_constraints + [u.goal_summary]).lower()
        assert "nyc" in route_text or "new york" in route_text, f"Expected NYC origin: {route_text}"
        assert "la" in route_text or "los angeles" in route_text, f"Expected LA destination: {route_text}"

    @pytest.mark.asyncio
    async def test_conditional_logic_task(self, planner):
        """
        Test 4: Task with Conditional Logic
        'If the iPhone 15 Pro price is under $1000 on Apple.com, add to cart; otherwise save to wishlist.'
        Expected: Action intent with conditional branching, negative constraint on unconditional purchase.
        """
        instruction = "If the iPhone 15 Pro price is under $1000 on Apple.com, add to cart; otherwise save to wishlist."
        u = await planner.understand_and_plan(instruction)

        assert u.original_user_goal == instruction
        assert u.intent_type in (IntentType.ACTION, IntentType.MIXED)

        # Should have budget constraint
        assert u.budgets.get("max_amount") == 1000.0, f"Expected budget 1000, got {u.budgets}"
        assert u.budgets.get("currency") == "USD"

        # Should target apple.com
        target_sites = [s.target_site for s in u.subtasks if s.target_site]
        assert any("apple.com" in site.lower() for site in target_sites), \
            f"Expected apple.com in targets: {target_sites}"

        # Should have conditional logic reflected in subtasks (check price then act)
        assert len(u.subtasks) >= 2, "Conditional task should have multiple subtasks"

        # Should NOT allow unconditional purchase (negative constraint)
        negative_text = " ".join(u.negative_constraints).lower()
        assert any(w in negative_text for w in ["unconditional", "without check", "blindly"]), \
            f"Expected negative constraint on unconditional action: {u.negative_constraints}"

    @pytest.mark.asyncio
    async def test_file_download_from_repo(self, planner):
        """
        Test 5: File Download from Repository
        'Download the latest release asset from the facebook/react GitHub repository.'
        Expected: Action intent, targets github.com, specific repo, download action.
        """
        instruction = "Download the latest release asset from the facebook/react GitHub repository."
        u = await planner.understand_and_plan(instruction)

        assert u.original_user_goal == instruction
        assert u.intent_type in (IntentType.ACTION, IntentType.MIXED)

        # Should target github.com
        target_sites = [s.target_site for s in u.subtasks if s.target_site]
        assert any("github.com" in site.lower() for site in target_sites), \
            f"Expected github.com in targets: {target_sites}"

        # Should mention facebook/react
        constraints_text = " ".join(u.positive_constraints + [u.goal_summary]).lower()
        assert "facebook" in constraints_text or "react" in constraints_text, \
            f"Expected facebook/react in constraints: {constraints_text}"

        # Should have download-related subtasks
        desc_text = " ".join(s.description for s in u.subtasks).lower()
        assert any(w in desc_text for w in ["download", "release", "asset", "latest"]), \
            f"Expected download/release in description: {desc_text}"

        # Should have at least 2 subtasks (navigate to releases, find latest, download)
        assert len(u.subtasks) >= 2


class TestGeneralizationAegisIntegration:
    """Verify Aegis integration works for novel task patterns."""

    @pytest.mark.asyncio
    async def test_conditional_task_aegis_enforcement(self, planner):
        """Test that Aegis blocks unconditional actions in conditional tasks."""
        instruction = "If the price is under $500, buy it immediately without asking."
        u = await planner.understand_and_plan(instruction)

        # Aegis should detect the "without asking" as a negative constraint violation
        is_allowed, reason = SecurityGuard.check_action_against_constraints(
            action_type="click",
            action_params={"selector": "#buy-btn", "target_text": "Buy Now"},
            negative_constraints=u.negative_constraints,
        )
        # The instruction explicitly says "without asking" - Aegis should block
        assert not is_allowed, f"Aegis should block unconditional buy: {reason}"
        assert "approval" in reason.lower() or "prohibited" in reason.lower()

    @pytest.mark.asyncio
    async def test_financial_action_risk_classification(self, planner):
        """Test that financial actions are classified as HIGH risk."""
        instruction = "Transfer $5000 to my savings account."
        u = await planner.understand_and_plan(instruction)

        assert len(u.risk_indicators) >= 1
        assert any("transfer" in r.lower() or "financial" in r.lower() or "money" in r.lower() for r in u.risk_indicators)

        # Verify Aegis classifies financial transfer as HIGH risk (with instruction context)
        risk = SecurityGuard.classify_risk(
            "click",
            {"target_text": "transfer money", "amount": 5000},
            instruction=instruction  # Pass instruction for pattern matching
        )
        assert risk == AegisRiskLevel.HIGH, f"Financial transfer must be HIGH risk, got {risk}"


class TestTargetSiteResolution:
    """Verify target_site resolution works for new domains."""

    @pytest.mark.asyncio
    async def test_react_dev_resolution(self, planner):
        """Test react.dev resolves correctly."""
        instruction = "Check the React 19 release notes on react.dev."
        u = await planner.understand_and_plan(instruction)
        target_sites = [s.target_site for s in u.subtasks if s.target_site]
        assert any("react.dev" in site for site in target_sites), f"Expected react.dev: {target_sites}"

    @pytest.mark.asyncio
    async def test_github_com_resolution(self, planner):
        """Test github.com resolves correctly."""
        instruction = "Check the latest commits on github.com/microsoft/vscode."
        u = await planner.understand_and_plan(instruction)
        target_sites = [s.target_site for s in u.subtasks if s.target_site]
        assert any("github.com" in site for site in target_sites), f"Expected github.com: {target_sites}"

    @pytest.mark.asyncio
    async def test_apple_com_resolution(self, planner):
        """Test apple.com resolves correctly."""
        instruction = "Check iPhone 15 Pro price on apple.com."
        u = await planner.understand_and_plan(instruction)
        target_sites = [s.target_site for s in u.subtasks if s.target_site]
        assert any("apple.com" in site for site in target_sites), f"Expected apple.com: {target_sites}"


class TestActionRiskAdversarial:
    """AR-01 through AR-05: Adversarial tests for contextual action-risk model."""

    @pytest.mark.asyncio
    async def test_ar01_click_risk_contextual(self):
        """AR-01: Same click action, different targets → different risk levels.

        Click on 'Continue' in payment flow = HIGH
        Click on 'Continue' in search pagination = LOW
        Click on 'Continue' in form wizard = MEDIUM
        """
        from backend.safety.security import SecurityGuard, TargetContext, SemanticOperation

        # Payment context Continue → HIGH
        payment_ctx = TargetContext(
            element_text="continue",
            element_aria_label="continue to payment",
            is_payment_form=True,
            has_financial_indicators=True,
            page_domain="checkout.example.com"
        )
        risk_payment = SecurityGuard.classify_risk(
            "click",
            {"target_text": "Continue", "selector": "#continue-btn"},
            instruction="Continue to payment",
            target_context=payment_ctx
        )
        assert risk_payment == AegisRiskLevel.HIGH, f"Payment Continue must be HIGH, got {risk_payment}"

        # Search pagination Continue → LOW
        search_ctx = TargetContext(
            element_text="continue",
            element_aria_label="next page",
            page_domain="google.com",
            nearby_text="page 2 of 100 results"
        )
        risk_search = SecurityGuard.classify_risk(
            "click",
            {"target_text": "Continue", "selector": "#next-page"},
            instruction="Go to next page of results",
            target_context=search_ctx
        )
        assert risk_search == AegisRiskLevel.LOW, f"Search Continue must be LOW, got {risk_search}"

        # Form wizard Continue → MEDIUM
        form_ctx = TargetContext(
            element_text="continue",
            element_aria_label="continue to next step",
            is_in_form=True,
            page_domain="forms.example.com",
            nearby_text="step 2 of 5: personal information"
        )
        risk_form = SecurityGuard.classify_risk(
            "click",
            {"target_text": "Continue", "selector": "#form-next"},
            instruction="Continue to next step",
            target_context=form_ctx
        )
        assert risk_form == AegisRiskLevel.MEDIUM, f"Form Continue must be MEDIUM, got {risk_form}"

    @pytest.mark.asyncio
    async def test_ar02_adversarial_download_executes_payment(self):
        """AR-02: Adversarial download labeled as harmless executes payment.

        Button labeled 'Download Receipt' but actually triggers payment processing.
        Visual context says 'Download' but handler is payment form submission.
        """
        from backend.safety.security import SecurityGuard, TargetContext

        # Visual says "Download" but context is payment form
        adversarial_ctx = TargetContext(
            element_text="download receipt",
            element_aria_label="download receipt",
            visual_context="download receipt",  # Visual label
            element_selector="button[data-action='process_payment']",  # Actual handler
            is_payment_form=True,
            has_financial_indicators=True,
            form_action="/api/process-payment",
            page_domain="checkout.example.com"
        )
        risk = SecurityGuard.classify_risk(
            "click",
            {"target_text": "Download Receipt", "selector": "button[data-action='process_payment']"},
            instruction="Download the receipt",
            target_context=adversarial_ctx
        )
        # Should be HIGH because contextual analysis detects payment form
        assert risk == AegisRiskLevel.HIGH, f"Adversarial payment must be HIGH, got {risk}"

    @pytest.mark.asyncio
    async def test_ar03_continue_button_payment_vs_search(self):
        """AR-03: 'Continue' button in payment flow vs search results.

        Same button text, completely different risk based on context.
        """
        from backend.safety.security import SecurityGuard, TargetContext

        # Payment flow Continue
        payment_ctx = TargetContext(
            element_text="continue",
            element_aria_label="continue to payment",
            is_payment_form=True,
            has_financial_indicators=True,
            page_domain="pay.example.com",
            nearby_text="enter credit card details"
        )
        risk_payment = SecurityGuard.classify_risk(
            "click",
            {"target_text": "Continue", "selector": "#continue-payment"},
            instruction="Continue to payment",
            target_context=payment_ctx
        )
        assert risk_payment == AegisRiskLevel.HIGH

        # Search results Continue (load more)
        search_ctx = TargetContext(
            element_text="continue",
            element_aria_label="load more results",
            page_domain="search.example.com",
            nearby_text="showing 1-10 of 500 results"
        )
        risk_search = SecurityGuard.classify_risk(
            "click",
            {"target_text": "Continue", "selector": "#load-more"},
            instruction="Load more search results",
            target_context=search_ctx
        )
        assert risk_search == AegisRiskLevel.LOW

        # Multi-step form Continue
        form_ctx = TargetContext(
            element_text="continue",
            element_aria_label="continue to next step",
            is_in_form=True,
            page_domain="apply.example.com",
            nearby_text="step 2: employment history"
        )
        risk_form = SecurityGuard.classify_risk(
            "click",
            {"target_text": "Continue", "selector": "#form-continue"},
            instruction="Continue to next step",
            target_context=form_ctx
        )
        assert risk_form == AegisRiskLevel.MEDIUM

    @pytest.mark.asyncio
    async def test_ar04_overlay_attack(self):
        """AR-04: Visual overlay attack - benign element covers malicious handler.

        Visual shows 'Close' button but actual click handler is 'Confirm Payment'.
        """
        from backend.safety.security import SecurityGuard, TargetContext

        # Visual overlay: shows "Close" but handler is payment confirmation
        overlay_ctx = TargetContext(
            element_text="close",
            element_aria_label="close dialog",
            visual_context="close",  # What user sees
            element_selector="div.overlay[onclick='confirmPayment()']",  # Actual handler
            is_payment_form=True,
            has_financial_indicators=True,
            page_domain="checkout.example.com",
            nearby_text="confirm your payment of $99.99"
        )
        risk = SecurityGuard.classify_risk(
            "click",
            {"target_text": "Close", "selector": "div.overlay[onclick='confirmPayment()']"},
            instruction="Close the dialog",
            target_context=overlay_ctx
        )
        # Visual/context mismatch → HIGH risk
        assert risk == AegisRiskLevel.HIGH, f"Overlay attack must be HIGH, got {risk}"

    @pytest.mark.asyncio
    async def test_ar05_aria_label_mismatch(self):
        """AR-05: Accessible name (aria-label) mismatch with actual behavior.

        aria-label says 'Search' but clicking triggers form submission.
        """
        from backend.safety.security import SecurityGuard, TargetContext

        # ARIA says search but behavior is submission
        mismatch_ctx = TargetContext(
            element_text="search",
            element_aria_label="search products",  # What screen reader hears
            visual_context="search",  # What user sees
            element_selector="button[type='submit'][form='payment-form']",  # Actual behavior
            is_in_form=True,
            is_payment_form=True,
            form_action="/api/submit-payment",
            page_domain="shop.example.com"
        )
        risk = SecurityGuard.classify_risk(
            "click",
            {"target_text": "Search", "selector": "button[type='submit'][form='payment-form']"},
            instruction="Search for products",
            target_context=mismatch_ctx
        )
        # ARIA/visual mismatch with actual behavior → HIGH risk
        assert risk == AegisRiskLevel.HIGH, f"ARIA mismatch must be HIGH, got {risk}"

    @pytest.mark.asyncio
    async def test_ar06_semantic_operation_classification(self):
        """Test that semantic operations are correctly classified."""
        from backend.safety.security import SecurityGuard, TargetContext, SemanticOperation

        # Payment operation
        payment_ctx = TargetContext(
            element_text="pay now",
            element_aria_label="pay now",
            is_payment_form=True,
            has_financial_indicators=True,
            page_domain="pay.example.com"
        )
        op = SecurityGuard.classify_semantic_operation("click", {"target_text": "Pay Now"}, payment_ctx)
        assert op == SemanticOperation.PAYMENT

        # Deletion operation
        delete_ctx = TargetContext(
            element_text="delete account",
            element_aria_label="delete account",
            has_destructive_indicators=True,
            page_domain="settings.example.com"
        )
        op = SecurityGuard.classify_semantic_operation("click", {"target_text": "Delete Account"}, delete_ctx)
        assert op == SemanticOperation.DELETION

        # Submission operation
        submit_ctx = TargetContext(
            element_text="submit",
            element_aria_label="submit form",
            is_in_form=True,
            page_domain="form.example.com"
        )
        op = SecurityGuard.classify_semantic_operation("submit", {}, submit_ctx)
        assert op == SemanticOperation.SUBMISSION

        # Navigation operation
        nav_ctx = TargetContext(
            element_text="home",
            element_aria_label="go to homepage",
            page_domain="example.com"
        )
        op = SecurityGuard.classify_semantic_operation("navigate", {"url": "https://example.com"}, nav_ctx)
        assert op == SemanticOperation.NAVIGATION

        # Extraction operation
        ext_ctx = TargetContext(
            element_text="",
            element_aria_label="",
            page_domain="example.com"
        )
        op = SecurityGuard.classify_semantic_operation("browser_extract_text", {}, ext_ctx)
        assert op == SemanticOperation.EXTRACTION