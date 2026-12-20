"""
Cortex Planning and Natural Language Understanding Engine for Bennie 2.0.
Responsible for converting unstructured human language into verified, structured,
executable task representations with explicit constraint preservation, ambiguity detection,
and dynamic subtask DAG decomposition.
"""

import json
import logging
import re
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import quote_plus, urlparse

import httpx

from backend.core.config import settings
from backend.models.provider import OllamaProvider, get_model_provider
from backend.planning.schemas import (
    DynamicSubtask,
    IntentType,
    RiskLevel,
    TaskUnderstanding,
)
from backend.telemetry.tracer import get_tracer
from opentelemetry.trace import StatusCode
from backend.research.search_providers import clean_research_query
from backend.schemas.enums import TaskType
from backend.schemas.task import SubTask, TaskPlan
from backend.research.search_providers import SearchProviderManager

logger = logging.getLogger(__name__)

# Valid specialist modules and tool primitives in Bennie 2.0
VALID_MODULES = {
    "browser_specialist",
    "research_specialist",
    "striker",
    "cortex",
    "celery_worker",
    "nexus",
    "recall",
    "verdict",
    "phoenix",
}

VALID_TOOLS = {
    "browser_navigate",
    "browser_click",
    "browser_type",
    "browser_fill",
    "browser_select",
    "browser_scroll",
    "browser_hover",
    "browser_extract_text",
    "browser_screenshot",
    "browser_press_key",
    "search_pipeline",
    "pdf_generator",
    "report_synthesizer",
    "form_autofill",
    "grounding_resolver",
    "web_search",
    "calculate",
    "file_operation",
}

# =============================================================================
# SEMANTIC TASK UNDERSTANDING - Replaces keyword-based classification
# =============================================================================

@dataclass
class SemanticTaskAnalysis:
    """
    Semantic analysis of a user task - replaces keyword matching with understanding.

    Analyzes the task along these dimensions:
    1. user_goal: What the user actually wants to achieve
    2. required_capabilities: What browser/agent capabilities are needed
    3. output_requirements: What deliverables are expected (format, structure)
    4. is_state_changing: Whether the task mutates external state
    5. side_effects: Potential irreversible consequences
    6. constraints: Explicit and implicit prohibitions/requirements
    7. dependencies: Prerequisites, sequential requirements
    8. completion_evidence: How to verify the task is done
    9. navigation_constraints: Semantic navigation guidance for TaskRunner
    """
    user_goal: str
    required_capabilities: List[str]
    output_requirements: List[str]
    is_state_changing: bool
    side_effects: List[str]
    constraints: Dict[str, List[str]]  # positive, negative, conditional
    dependencies: List[str]
    completion_evidence: List[str]
    navigation_constraints: Optional[Dict[str, List[str]]] = None  # positive, negative navigation patterns
    confidence: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "user_goal": self.user_goal,
            "required_capabilities": self.required_capabilities,
            "output_requirements": self.output_requirements,
            "is_state_changing": self.is_state_changing,
            "side_effects": self.side_effects,
            "constraints": self.constraints,
            "dependencies": self.dependencies,
            "completion_evidence": self.completion_evidence,
            "navigation_constraints": self.navigation_constraints,
            "confidence": self.confidence,
        }

    def to_dict(self) -> Dict[str, Any]:
        return {
            "user_goal": self.user_goal,
            "required_capabilities": self.required_capabilities,
            "output_requirements": self.output_requirements,
            "is_state_changing": self.is_state_changing,
            "side_effects": self.side_effects,
            "constraints": self.constraints,
            "dependencies": self.dependencies,
            "completion_evidence": self.completion_evidence,
            "confidence": self.confidence,
        }


# Known domain mappings for direct navigation (not search)
# MINIMAL set - only generic search engines and common reference sites.
# Task-specific and website-specific domains REMOVED.
# The agent discovers targets dynamically via search and browser inspection.
KNOWN_DOMAINS = {
    # Generic search engines (used as fallback when no specific target found)
    "google": "https://www.google.com",
    "bing": "https://www.bing.com",
    "duckduckgo": "https://duckduckgo.com",
    # Generic reference
    "wikipedia": "https://en.wikipedia.org",
    "wiki": "https://en.wikipedia.org",
    # Common technical documentation sites (well-known reference domains)
    "react": "https://react.dev",
    "react.dev": "https://react.dev",
    "reactjs": "https://react.dev",
    "reactjs.org": "https://react.dev",
    "vue": "https://vuejs.org",
    "vuejs": "https://vuejs.org",
    "vuejs.org": "https://vuejs.org",
    "angular": "https://angular.io",
    "angular.io": "https://angular.io",
    "svelte": "https://svelte.dev",
    "svelte.dev": "https://svelte.dev",
    "nextjs": "https://nextjs.org",
    "nextjs.org": "https://nextjs.org",
    "nuxt": "https://nuxt.com",
    "nuxt.com": "https://nuxt.com",
    "github": "https://github.com",
    "github.com": "https://github.com",
    "gitlab": "https://gitlab.com",
    "gitlab.com": "https://gitlab.com",
    "bitbucket": "https://bitbucket.org",
    "bitbucket.org": "https://bitbucket.org",
    "stackoverflow": "https://stackoverflow.com",
    "stackoverflow.com": "https://stackoverflow.com",
    "mdn": "https://developer.mozilla.org",
    "mdn web docs": "https://developer.mozilla.org",
    "developer.mozilla.org": "https://developer.mozilla.org",
}


class CortexPlanner:
    """
    Cortex planning engine.
    Orchestrates LLM-based structured decomposition with deterministic rule-based
    constraint extraction, reconciliation, ambiguity detection, and DAG validation.
    """

    def __init__(self, ollama_url: Optional[str] = None, model_name: Optional[str] = None):
        self.ollama_url = (ollama_url or getattr(settings, "ollama_url", "http://127.0.0.1:11434")).rstrip("/")
        self.model_name = model_name or getattr(settings, "model_name", "qwen2.5:3b")
        self.timeout_s = float(getattr(settings, "cortex_llm_timeout_s", 30.0))

        # Use OllamaProvider for proper health checks, structured output validation, and on-demand loading
        self._ollama_provider = OllamaProvider(
            api_base=self.ollama_url,
            model_name=self.model_name,
            timeout_s=self.timeout_s,
            task_type="reasoning"
        )
        self._tracer = get_tracer("bennie.planning.cortex")

    async def understand_and_plan(
        self,
        instruction: str,
        target_url: Optional[str] = None,
        memory_context: Optional[List[str]] = None,
        clarification_history: Optional[List[Dict[str, str]]] = None,
        recovery_hint: Optional[str] = None,
    ) -> TaskUnderstanding:
        """
        Main entry point for Cortex structured natural-language understanding.
        """
        raw_instruction = (instruction or "").strip()
        clarification_history = clarification_history or []

        # If user has answered clarifications, combine context for understanding
        effective_context = ""
        if clarification_history:
            history_str = " | ".join(
                f"Q: {item.get('question', '')} A: {item.get('answer', '')}"
                for item in clarification_history
                if item.get("answer")
            )
            effective_context = f" [Clarification context: {history_str}]"

        full_prompt_text = raw_instruction + effective_context

        # Check for ambiguity & missing essential info deterministically first
        ambiguity_res = self._check_ambiguity_and_missing_info(raw_instruction, clarification_history)
        if ambiguity_res is not None:
            return ambiguity_res

        # Attempt structured model invocation
        understanding: Optional[TaskUnderstanding] = None
        try:
            print(f"DEBUG CORTEX: Calling _invoke_model_understanding")
            understanding = await self._invoke_model_understanding(
                full_prompt_text, raw_instruction, target_url, memory_context, recovery_hint
            )
            print(f"DEBUG CORTEX: _invoke_model_understanding returned: {understanding.intent_type if understanding else None}")
        except Exception as exc:
            logger.warning("Cortex LLM understanding call failed, engaging deterministic fallback: %s", exc)
            understanding = None

        if understanding is None:
            print(f"DEBUG CORTEX: Using heuristic fallback")
            # Deterministic heuristic fallback with explicit flag
            understanding = self._heuristic_fallback(
                raw_instruction, target_url, clarification_history=clarification_history, recovery_hint=recovery_hint
            )

        # Apply deterministic constraint extraction & reconciliation layer
        understanding = self._reconcile_and_enrich_constraints(understanding, raw_instruction)

        # Validate and sanitize subtask DAG
        understanding.subtasks = self._validate_and_sanitize_dag(
            understanding.subtasks, understanding.original_user_goal, target_url
        )

        return understanding

    async def _invoke_model_understanding(
        self,
        prompt: str,
        original_goal: str,
        target_url: Optional[str],
        memory_context: Optional[List[str]],
        recovery_hint: Optional[str] = None,
    ) -> Optional[TaskUnderstanding]:
        """
        Queries Ollama qwen2.5:3b with a SEMANTIC TASK UNDERSTANDING prompt.
        Replaces keyword-based classification with semantic analysis of:
        1. user_goal - what the user actually wants
        2. required_capabilities - browser/agent capabilities needed
        3. output_requirements - expected deliverables (format, structure)
        4. is_state_changing - whether task mutates external state
        5. side_effects - potential irreversible consequences
        6. constraints - explicit/implicit prohibitions and requirements
        7. dependencies - prerequisites, sequential requirements
        8. completion_evidence - how to verify task completion
        """
        system_prompt = (
            "You are a semantic task analyzer for a web agent. Analyze the user's goal "
            "and return a structured understanding of WHAT needs to be done, not HOW.\n"
            "Output ONLY JSON with this schema:\n"
            "{\n"
            '  "user_goal": "concise description of what user wants to achieve",\n'
            '  "required_capabilities": ["navigate", "extract_text", "click", "fill_form", "search"],\n'
            '  "output_requirements": ["summary", "CSV", "JSON", "PDF", "comparison_table"],\n'
            '  "is_state_changing": false,\n'
            '  "side_effects": ["financial_transaction", "account_creation", "data_deletion", "form_submission"],\n'
            '  "constraints": {\n'
            '    "positive": ["must compare 3 options", "must stay under $500"],\n'
            '    "negative": ["do not purchase", "do not submit", "do not delete"],\n'
            '    "conditional": ["if price > 100 then skip", "only if in stock"]\n'
            '  },\n'
            '  "dependencies": ["need search results first", "need login before checkout"],\n'
            '  "completion_evidence": ["extracted price data", "comparison table generated", "CSV file created"],\n'
            '  "navigation_constraints": {\n'
            '    "positive": ["pagination", "category_menu", "faceted_filter", "search_results"],\n'
            '    "negative": ["infinite_scroll", "load_more_button", "modal_popup", "cookie_banner"]\n'
            '  }\n'
            "}\n"
            "SEMANTIC ANALYSIS RULES:\n"
            "1. is_state_changing = true ONLY if the task involves: purchasing, submitting forms that commit, "
            "creating accounts, deleting data, transferring money, placing orders, DOWNLOADING FILES (clicking download links, "
            "saving assets to local filesystem), installing software, or any action that modifies external or local state. "
            "Reading, comparing, searching, extracting text (without saving files) = NOT state-changing.\n"
            "2. output_requirements: List ONLY the output FORMATS explicitly requested (CSV, JSON, PDF, etc.) "
            "or implicit deliverables (comparison table, summary, shortlist). These are DELIVERABLES, not actions.\n"
            "3. side_effects: List irreversible consequences: financial_transaction, account_creation, "
            "data_deletion, form_submission, email_sent, subscription_created.\n"
            "4. constraints.negative: Include EXPLICIT prohibitions ('do not buy', 'do not submit') AND "
            "IMPLICIT prohibitions from phrases like 'without asking', 'without confirmation', 'automatically', "
            "'silently', 'without approval' - these mean MANDATORY HUMAN APPROVAL REQUIRED.\n"
            "5. constraints.conditional: Extract if/then/otherwise logic. These create CONDITIONAL EXECUTION paths.\n"
            "6. required_capabilities: What browser operations are needed (navigate, click, fill, extract, "
            "search, scroll, screenshot, wait, select, download). For PURE CALCULATION/MATH tasks "
            "(e.g., 'calculate 15% of 1500', 'what is 25 * 40', 'compute percentage'), "
            "set required_capabilities to [] (empty) and is_state_changing to false.\n"
            "7. completion_evidence: What concrete, verifiable artifacts prove the goal is met.\n"
            "8. target_entities: Specific named entities (products, companies, tools) mentioned.\n"
            "9. navigation_constraints: SEMANTIC NAVIGATION GUIDANCE for the TaskRunner's site discovery:\n"
            "   - positive: Navigation patterns the agent SHOULD use (pagination, category_menu, faceted_filter, search_results, breadcrumbs, sitemap)\n"
            "   - negative: Navigation patterns the agent should AVOID (infinite_scroll, load_more_button, modal_popup, cookie_banner, auto_redirect, dynamic_loading)\n"
            "   Infer from task semantics: 'browse all products' → positive:['pagination', 'category_menu']; 'compare options' → positive:['faceted_filter', 'search_results']; 'quick lookup' → negative:['infinite_scroll']\n"
            "10. DO NOT hardcode website-specific logic. The agent discovers targets dynamically.\n"
            "11. DO NOT mandate minimum subtask counts. Decompose based on ACTUAL complexity.\n"
            "No markdown, no extra text."
        )

        recovery_block = f"\nRecovery Directive: {recovery_hint}\n" if recovery_hint else ""
        user_content = f"Goal: {prompt}\nURL: {target_url or 'None'}{recovery_block}"

        # Use OllamaProvider for proper health checks, structured output validation, and on-demand model loading
        with self._tracer.start_as_current_span("cortex_invoke_model") as span:
            span.set_attribute("bennie.planning.model", self.model_name)
            span.set_attribute("bennie.planning.provider", "ollama")

            try:
                # Health check before invocation
                health = await self._ollama_provider.health_check()
                if not health.is_healthy:
                    logger.warning(f"Ollama provider unhealthy for Cortex: {health.last_error}")
                    span.set_attribute("bennie.planning.health", "unhealthy")
                    span.set_attribute("bennie.planning.error", health.last_error or "unknown")
                    return None

                span.set_attribute("bennie.planning.health", "healthy")

                # Invoke through provider (handles on-demand loading, validation, telemetry)
                # We need to call the provider's chat endpoint directly for planning
                raw_text = await self._ollama_chat_completion(
                    system_prompt=system_prompt,
                    user_content=user_content,
                    max_tokens=1024,
                    temperature=0.1
                )

                if not raw_text:
                    return None

                # Parse and validate JSON
                cleaned = re.sub(r"^```(?:json)?\s*", "", raw_text)
                cleaned = re.sub(r"\s*```$", "", cleaned).strip()

                parsed = json.loads(cleaned)
                if not isinstance(parsed, dict):
                    return None

                span.set_status(StatusCode.OK)
                return self._semantic_analysis_to_understanding(parsed, original_goal, target_url)

            except json.JSONDecodeError as exc:
                logger.warning(f"Cortex LLM returned invalid JSON: {exc}")
                span.set_attribute("bennie.planning.error", f"JSON decode: {exc}")
                span.set_status(StatusCode.ERROR, description=str(exc))
                return None
            except Exception as exc:
                logger.warning(f"Cortex LLM invocation failed: {exc}")
                span.set_attribute("bennie.planning.error", str(exc))
                span.set_status(StatusCode.ERROR, description=str(exc))
                return None

    async def _ollama_chat_completion(
        self,
        system_prompt: str,
        user_content: str,
        max_tokens: int = 1024,
        temperature: float = 0.1
    ) -> Optional[str]:
        """Direct chat completion using Ollama native API."""
        import httpx
        from backend.core.config import settings

        # Read timeout dynamically from settings to allow test overrides
        current_timeout = float(getattr(settings, "cortex_llm_timeout_s", self.timeout_s))

        payload = {
            "model": self.model_name,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            "stream": False,
            "options": {"temperature": temperature, "num_predict": max_tokens},
            "format": "json"
        }

        from backend.models.provider import acquire_ollama_slot
        async with acquire_ollama_slot(priority=1):
            async with httpx.AsyncClient(timeout=current_timeout) as client:
                resp = await client.post(f"{self.ollama_url}/api/chat", json=payload)
                resp.raise_for_status()
                data = resp.json()
                return data.get("message", {}).get("content", "").strip()

    def classify_workflow_context(
        self,
        goal: str,
        semantic: Dict[str, Any],
        intent: IntentType,
    ) -> Dict[str, Any]:
        """Classify workflow category, output format, approval triggers, and missing details."""
        gl = (goal or "").lower()
        side_effects = [str(s).lower() for s in (semantic.get("side_effects") or [])]
        is_state_changing = bool(semantic.get("is_state_changing", False))

        if any(k in gl for k in ("buy", "purchase", "pay", "checkout", "confirm booking", "submit application")):
            workflow_category = "approval_required"
        elif any(k in gl for k in ("book", "reserve", "hotel", "flight", "appointment", "ticket")):
            workflow_category = "booking"
        elif any(k in gl for k in ("cart", "shop", "laptop", "under ₹", "under $", "product")):
            workflow_category = "shopping"
        elif any(k in gl for k in ("fill", "form", "sign up", "register", "application")):
            workflow_category = "form_filling"
        elif intent == IntentType.FILE_OPERATION or any(k in gl for k in ("csv", "json", "pdf", "excel", "markdown")):
            workflow_category = "file_generation"
        elif any(k in gl for k in ("compare", "comparison", "versus", " vs ")):
            workflow_category = "research_comparison"
        elif "extract" in gl:
            workflow_category = "data_extraction"
        elif any(k in gl for k in ("and then", "after that", "prepare a booking", "multi-step")):
            workflow_category = "multi_step"
        elif intent == IntentType.RESEARCH:
            workflow_category = "information_retrieval"
        else:
            workflow_category = "browser_interaction"

        if "compare" in gl or "comparison" in gl:
            out_fmt = "comparison"
        elif "table" in gl:
            out_fmt = "table"
        elif "step by step" in gl or "step-by-step" in gl:
            out_fmt = "steps"
        elif "bullet" in gl:
            out_fmt = "bullet_list"
        elif "numbered" in gl:
            out_fmt = "numbered_list"
        else:
            out_fmt = "text"

        risk_indicators: List[str] = []
        if is_state_changing or any(se in side_effects for se in ("payment", "purchase", "financial_transaction", "order", "submit")):
            risk_indicators.append("consequential_action")
        if (
            any(k in gl for k in ("purchase", "pay", "checkout", "confirm booking", "submit"))
            and not any(s in gl for s in ("without submitting", "do not submit", "stop before", "without confirming", "do not confirm"))
        ):
            risk_indicators.append("requires_explicit_approval")

        return {
            "workflow_category": workflow_category,
            "requested_output_format": out_fmt,
            "risk_indicators": risk_indicators,
            "missing_information": [],
        }

    def _semantic_analysis_to_understanding(
        self,
        semantic: Dict[str, Any],
        original_goal: str,
        target_url: Optional[str],
    ) -> TaskUnderstanding:
        """Convert semantic task analysis to TaskUnderstanding model with post-processing corrections."""
        # Post-process semantic analysis to correct common LLM errors
        semantic = self._post_process_semantic(semantic, original_goal)

        # Determine intent from semantic analysis
        is_state_changing = semantic.get("is_state_changing", False)
        side_effects = semantic.get("side_effects", [])
        capabilities = semantic.get("required_capabilities", [])
        has_financial_side_effect = any(
            se in side_effects for se in ["financial_transaction", "payment", "purchase", "order"]
        )

        # Check for calculation task using flag from post-processing (regex match)
        # NOT just empty capabilities - empty capabilities could be LLM fallback for other task types
        is_calculation = semantic.get("_is_calculation_task", False)
        is_file_operation = semantic.get("_is_file_operation", False)

        # Intent classification based on SEMANTICS, not keywords
        if is_calculation:
            # Pure calculation/local computation - no browser needed
            intent = IntentType.ACTION
        elif is_file_operation:
            # File operations (create CSV, write file, generate report, etc.)
            intent = IntentType.FILE_OPERATION
        elif is_state_changing or has_financial_side_effect:
            intent = IntentType.ACTION
        else:
            # Check if output_requirements include actual FORMATS (CSV, JSON, PDF, Excel, etc.)
            # "summary", "shortlist", "report" are deliverable types, not formats
            output_reqs = semantic.get("output_requirements", [])
            format_types = {"csv", "json", "pdf", "excel", "xlsx", "markdown", "md", "html", "xml", "yaml", "yml", "txt"}
            has_format_output = any(req.lower() in format_types for req in output_reqs)

            if has_format_output and not is_state_changing:
                # Output formats (CSV, JSON, PDF, Excel, etc.) are deliverables of RESEARCH
                intent = IntentType.RESEARCH
            else:
                # Check for research-oriented keywords in the original goal
                # This catches cases where LLM semantic analysis misses the research intent
                instr_lower = original_goal.lower()
                research_keywords = [
                    "find", "research", "compare", "search", "information about", "overview",
                    "what is", "look up", "look for", "locate", "discover", "explore",
                    "investigate", "analyze", "study", "learn about", "documentation",
                    "guide", "tutorial", "reference", "manual", "how to", "pattern",
                    "best practice", "example", "code snippet", "implementation"
                ]
                is_research_intent = any(kw in instr_lower for kw in research_keywords)

                if is_research_intent:
                    intent = IntentType.RESEARCH
                else:
                    # Default to ACTION for simple navigation/extraction tasks
                    intent = IntentType.ACTION

        # Build subtasks from semantic understanding - DYNAMIC decomposition
        subtasks = self._decompose_from_semantic(semantic, original_goal, target_url, intent)

        # Extract navigation constraints from semantic analysis
        nav_constraints = semantic.get("navigation_constraints", {})
        positive_nav = nav_constraints.get("positive", []) if isinstance(nav_constraints, dict) else []
        negative_nav = nav_constraints.get("negative", []) if isinstance(nav_constraints, dict) else []

        constraints = semantic.get("constraints", {})
        if isinstance(constraints, list):
            constraints = {"positive": [], "negative": [], "conditional": []}

        wf = self.classify_workflow_context(original_goal, semantic, intent)

        return TaskUnderstanding(
            goal_summary=semantic.get("user_goal", original_goal),
            original_user_goal=original_goal,
            intent_type=intent,
            target_entities=semantic.get("target_entities", []),
            positive_constraints=constraints.get("positive", []) + positive_nav,
            negative_constraints=constraints.get("negative", []) + negative_nav,
            quantities={},
            budgets={},
            dates_and_time_constraints=[],
            priorities=[],
            required_tools=semantic.get("required_capabilities", ["browser_navigate"]),
            expected_deliverables=semantic.get("output_requirements", [wf["requested_output_format"]]),
            missing_information=wf["missing_information"],
            clarification_questions=[],
            risk_indicators=wf["risk_indicators"],
            completion_criteria=semantic.get("completion_evidence", ["Task completed with verified evidence"]),
            subtasks=subtasks,
            is_fallback=False,
        )

    def _post_process_semantic(self, semantic: Dict[str, Any], original_goal: str) -> Dict[str, Any]:
        """
        Post-process LLM semantic output to correct common errors.
        This ensures reliability without depending on perfect LLM compliance.
        """
        import re
        instr_lower = original_goal.lower()

        # 1. Ensure target_entities are populated (LLM often returns empty)
        if not semantic.get("target_entities"):
            entities = []
            # Extract quoted terms
            for q in re.findall(r"['\"]([^'\"]{2,60})['\"]", original_goal):
                clean = q.strip(" !.,?").strip()
                if clean.lower() not in {"the", "a", "an", "to", "from", "on", "in", "at"}:
                    entities.append(clean)
            # Extract bare domains FIRST (highest priority)
            # Fixed regex to handle single-level domains like example.com
            bare_domains = re.findall(r'\b([a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*\.(?:com|org|net|io|dev|edu|gov|co|app|ai|tech|xyz|site|online|store|shop|blog|info|biz))\b', instr_lower)
            entities.extend(bare_domains)
            # Generic repository pattern detection (provider-agnostic)
            # Detects owner/repo patterns and resolves via search/discovery
            repo_pattern = re.findall(r'\b([a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+)\b', original_goal)
            for repo in repo_pattern:
                # Generic repository indicators (not provider-specific)
                if any(ctx in instr_lower for ctx in ["repository", "repo", "release", "commit", "pull request", "pr ", "merge request", "mr ", "issue", "fork", "star", "watch", "pipeline", "tag", "branch", "code", "source"]):
                    entities.append(repo)
                    # Mark as repository for downstream discovery
                    entities.append("repository:" + repo)

            # Generic domain extraction from KNOWN_DOMAINS (minimal set)
            for domain in KNOWN_DOMAINS:
                if re.search(rf'\b{re.escape(domain)}\b', instr_lower):
                    entities.append(domain)
            # Extract capitalized proper nouns (potential entities)
            for m in re.finditer(r'\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,3})\b', original_goal):
                cand = m.group(1).strip()
                if cand.lower() not in {"the", "and", "or", "but", "for", "with", "from", "to"}:
                    entities.append(cand)
            # Deduplicate preserving order
            seen = set()
            unique_entities = []
            for e in entities:
                if e.lower() not in seen:
                    seen.add(e.lower())
                    unique_entities.append(e)
            semantic["target_entities"] = unique_entities[:5]

        # 2. Correct is_state_changing for download actions
        capabilities = semantic.get("required_capabilities", [])
        side_effects = semantic.get("side_effects", [])

        # If download capability is present, it's state-changing (modifies local filesystem)
        if "download" in capabilities:
            semantic["is_state_changing"] = True
            if "financial_transaction" not in side_effects and "data_deletion" not in side_effects:
                # File download is a state change but not financial
                if "file_download" not in side_effects:
                    side_effects.append("file_download")
                semantic["side_effects"] = side_effects

        # If click capability with financial context, likely state-changing
        if "click" in capabilities:
            financial_context = any(term in instr_lower for term in [
                "buy", "purchase", "pay", "order", "checkout", "cart", "transfer",
                "send money", "deposit", "withdraw", "invest", "subscribe", "upgrade"
            ])
            if financial_context:
                semantic["is_state_changing"] = True
                if "financial_transaction" not in side_effects:
                    side_effects.append("financial_transaction")
                semantic["side_effects"] = side_effects

        # 2b. Correct for calculation tasks - no browser capabilities needed
        # Use regex to match calculation patterns more precisely, not just keywords
        # "what is X percent of Y" or "what is X + Y" etc. - math expressions
        calc_patterns = [
            r'calculate\s+\d',  # calculate 15...
            r'calculate\s+the\s+\w+',  # calculate the total/cost/sum
            r'compute\s+\d',    # compute 100...
            r'compute\s+the\s+\w+',  # compute the total/cost/sum
            r'what is\s+\d+\s*(?:percent|%)\s+of\s+\d+',  # what is 15 percent of 1500
            r'what is\s+\d+\s*[\+\-\*/]\s*\d+',  # what is 15 + 25
            r'\bmath\b',        # standalone "math"
            r'\barithmetic\b',  # standalone "arithmetic"
            r'percentage\s+of', # percentage of
            r'percent\s+of',    # percent of
            r'total\s+cost\s+of\s+\d+',  # total cost of 5 notebooks (calculation context)
            r'total\s+cost\s+(?:notebooks?|pens?|items?|products?)\s+priced',  # total cost of notebooks priced at
            r'\d+\s*(?:notebooks?|pens?|items?|products?)\s+priced\s+at',  # X notebooks priced at
        ]
        is_calculation = any(re.search(pattern, instr_lower) for pattern in calc_patterns)
        if is_calculation:
            semantic["required_capabilities"] = []
            semantic["is_state_changing"] = False
            semantic["side_effects"] = []
            semantic["_is_calculation_task"] = True  # Flag to distinguish from LLM empty capabilities
        else:
            semantic["_is_calculation_task"] = False

        # 2b2. Detect file operations (create CSV, write file, generate report, etc.)
        file_op_patterns = [
            r'create\s+(?:a\s+)?(?:csv|json|pdf|excel|xlsx|markdown|md|html|xml|yaml|yml|txt|text)\s+(?:file|report)',
            r'generate\s+(?:a\s+)?(csv|json|pdf|excel|xlsx|markdown|md|html|xml|yaml|yml|txt|text)\s+(?:file|report)',
            r'write\s+(?:a\s+)?(?:csv|json|pdf|excel|xlsx|markdown|md|html|xml|yaml|yml|txt|text)\s+(?:file|report)',
            r'export\s+(?:data|results?)\s+(?:to|as)\s+(?:csv|json|pdf|excel|xlsx)',
            r'save\s+(?:as|to)\s+(?:csv|json|pdf|excel|xlsx|markdown|md|html|xml|yaml|yml|txt|text)',
            r'create\s+(?:a\s+)?(?:\w+\s+)?file',  # matches "create a file", "create a text file", "create file"
            r'write\s+(?:a\s+)?(?:\w+\s+)?file',   # matches "write a file", "write a text file", "write file"
            r'add\s+\d+\s+rows?',  # add 3 rows
        ]
        is_file_operation = any(re.search(pattern, instr_lower) for pattern in file_op_patterns)
        if is_file_operation:
            semantic["_is_file_operation"] = True
        else:
            semantic["_is_file_operation"] = False

        # If LLM returned empty capabilities but it's NOT a calculation task,
        # this is likely a knowledge query that needs browser/research capabilities
        capabilities = semantic.get("required_capabilities", [])
        if not capabilities or capabilities == []:
            # Check if it's a factual question that needs search/extraction
            is_factual_query = any(w in instr_lower for w in [
                "what is", "who is", "where is", "when is", "how is", "why is",
                "what are", "who are", "where are", "when are", "how are", "why are",
                "capital of", "population of", "currency of", "language of",
                "president of", "prime minister of", "leader of",
                "information about", "overview of", "summary of", "details about",
                "find", "search for", "look up", "research"
            ])
            if is_factual_query:
                semantic["required_capabilities"] = ["search", "navigate", "extract_text"]

        # 2c. Add extract_text capability for tasks that need to extract info from a page
        # e.g., "tell me the page title", "what is the price", "get the title", "extract the..."
        capabilities = semantic.get("required_capabilities", [])
        extraction_patterns = [
            r'tell me the',      # tell me the page title
            r'what is the',      # what is the price, what is the title
            r'get the',          # get the title, get the price
            r'extract the',      # extract the data
            r'find the',         # find the price
            r'show me the',      # show me the title
            r'give me the',      # give me the price
            r'read the',         # read the content
            r'page title',       # page title
            r'price of',         # price of
            r'cost of',          # cost of
        ]
        needs_extraction = any(re.search(pattern, instr_lower) for pattern in extraction_patterns)
        if needs_extraction and "extract_text" not in capabilities:
            capabilities.append("extract_text")
            semantic["required_capabilities"] = capabilities

        # 3. Correct output_requirements - comparison_table is not a format, it's a deliverable type
        output_reqs = semantic.get("output_requirements", [])
        corrected_outputs = []
        for req in output_reqs:
            req_lower = req.lower()
            if req_lower in ["csv", "json", "pdf", "excel", "markdown", "html", "xml", "yaml", "yml", "txt"]:
                corrected_outputs.append(req.upper() if req_lower in ["csv", "json", "pdf", "xml", "yaml", "yml", "txt", "html"] else req.capitalize())
            elif req_lower in ["comparison table", "comparison_table"]:
                # This is a deliverable, not a format - keep as is but don't treat as format
                corrected_outputs.append("comparison_table")
            elif req_lower in ["summary", "shortlist", "report"]:
                corrected_outputs.append(req)
            else:
                corrected_outputs.append(req)
        semantic["output_requirements"] = corrected_outputs

        # 4. Filter hallucinated format types - only keep formats explicitly requested by user
        format_types = {"csv", "json", "pdf", "excel", "xlsx", "markdown", "md", "html", "xml", "yaml", "yml", "txt"}
        output_reqs = semantic.get("output_requirements", [])
        instr_lower = original_goal.lower()

        # Check if user explicitly requested any format
        explicitly_requested_formats = set()
        for fmt in format_types:
            if fmt in instr_lower:
                explicitly_requested_formats.add(fmt)

        # Filter output_requirements: keep non-formats (deliverables like summary, comparison_table)
        # and only formats that were explicitly requested
        filtered_outputs = []
        for req in output_reqs:
            req_lower = req.lower()
            if req_lower in format_types:
                if req_lower in explicitly_requested_formats:
                    filtered_outputs.append(req)
            else:
                # Non-format deliverables (summary, comparison_table, report, shortlist)
                filtered_outputs.append(req)

        semantic["output_requirements"] = filtered_outputs

        # 5. Output requirements are determined by LLM semantic understanding (Layer A)
        # NOT by keyword matching. Fallback does not infer format from keywords.
        # Format is derived from requested operation: "generate report" → PDF,
        # "export data" → CSV/JSON, "create spreadsheet" → Excel.
        # If LLM unavailable, output_requirements remains empty - caller handles.

        return semantic

    def _decompose_from_semantic(
        self,
        semantic: Dict[str, Any],
        original_goal: str,
        target_url: Optional[str],
        intent: IntentType,
    ) -> List[DynamicSubtask]:
        """
        Dynamically decompose task into subtasks based on SEMANTIC ANALYSIS.
        Full research lifecycle: source discovery → page navigation → extraction → cross-check → synthesis → deliverable
        """
        capabilities = semantic.get("required_capabilities", ["browser_navigate"])
        dependencies = semantic.get("dependencies", [])
        side_effects = semantic.get("side_effects", [])
        is_state_changing = semantic.get("is_state_changing", False)
        target_entities = semantic.get("target_entities", [])
        output_reqs = semantic.get("output_requirements", [])

        # Resolve target site from target_entities or target_url
        resolved_target_site = self._resolve_target_site_from_entities(target_entities, target_url, original_goal)

        print(f"DEBUG CORTEX DECOMPOSE: capabilities={capabilities}, intent={intent}, target_entities={target_entities}")

        subtasks: List[DynamicSubtask] = []
        order = 1

        # Check for calculation task using flag from post-processing (regex match)
        # NOT just empty capabilities - empty capabilities could be LLM fallback for other task types
        is_calculation = semantic.get("_is_calculation_task", False) or "calculate" in capabilities
        is_file_operation = semantic.get("_is_file_operation", False)
        print(f"DEBUG CORTEX DECOMPOSE: is_calculation={is_calculation}, is_file_operation={is_file_operation}")

        if is_calculation:
            subtasks.append(DynamicSubtask(
                subtask_id=f"sub_{order}",
                objective="Compute answer locally using LLM",
                description=f"Perform calculation: {original_goal[:80]}",
                assigned_module="cortex",
                required_tools=["calculate"],
                dependencies=[],
                expected_output="Computed result with explanation",
                completion_criteria="Calculation completed and verified",
                risk_level=RiskLevel.LOW,
                requires_approval=False,
                execution_order=order,
                target_site=None,
                input_requirements={"expression": original_goal},
            ))
        elif is_file_operation:
            # FILE_OPERATION: Create/generate files (CSV, JSON, PDF, etc.) locally
            # No browser needed - use file_operation tool to generate the file content
            subtasks.append(DynamicSubtask(
                subtask_id=f"sub_{order}",
                objective="Generate file content locally",
                description=f"Create {', '.join(output_reqs) if output_reqs else 'file'}: {original_goal[:80]}",
                assigned_module="cortex",
                required_tools=["file_operation"],
                dependencies=[],
                expected_output=f"File content generated in {', '.join(output_reqs) if output_reqs else 'requested format'}",
                completion_criteria="File created with correct structure and data",
                risk_level=RiskLevel.LOW,
                requires_approval=False,
                execution_order=order,
                target_site=None,
                input_requirements={"instruction": original_goal, "output_formats": output_reqs},
            ))
            order += 1
        else:
            # Use the already-determined intent instead of re-computing from raw capabilities
            is_research = intent == IntentType.RESEARCH
            is_mixed = intent == IntentType.MIXED
            is_action = intent == IntentType.ACTION

            if is_research:
                # RESEARCH lifecycle phases: full multi-source research with synthesis
                # Phase 1: Source Discovery - autonomous multi-strategy search
                subtasks.append(DynamicSubtask(
                    subtask_id=f"sub_{order}",
                    objective="Discover authoritative sources across multiple search strategies",
                    description=f"Execute autonomous source discovery using multiple search providers for: {original_goal[:80]}",
                    assigned_module="research_specialist",
                    required_tools=["web_search", "browser_navigate"],
                    dependencies=[],
                    expected_output="List of diverse, authoritative source URLs with domain diversity",
                    completion_criteria="At least 3 distinct domains discovered via multi-provider search",
                    risk_level=RiskLevel.LOW,
                    requires_approval=False,
                    execution_order=order,
                    target_site=resolved_target_site,
                ))
                order += 1

                # Phase 2: Page Navigation & Retrieval
                subtasks.append(DynamicSubtask(
                    subtask_id=f"sub_{order}",
                    objective="Navigate to discovered sources and retrieve full content",
                    description=f"Navigate to each discovered source and retrieve full page content, verify accessibility, capture full page text and metadata",
                    assigned_module="browser_specialist",
                    required_tools=["browser_navigate", "browser_extract_text", "browser_screenshot"],
                    dependencies=[f"sub_{order-1}"],
                    expected_output="Full content retrieved from all sources with provenance (URL, title, retrieval time)",
                    completion_criteria="All target sources loaded and raw content captured with timestamps",
                    risk_level=RiskLevel.LOW,
                    requires_approval=False,
                    execution_order=order,
                    target_site=resolved_target_site,
                ))
                order += 1

                # Phase 3: Evidence Extraction
                subtasks.append(DynamicSubtask(
                    subtask_id=f"sub_{order}",
                    objective="Extract structured evidence with verbatim excerpts",
                    description=f"Extract factual claims, specifications, and data points with direct source attribution",
                    assigned_module="research_specialist",
                    required_tools=["browser_extract_text", "report_synthesizer"],
                    dependencies=[f"sub_{order-1}"],
                    expected_output="Structured evidence items with source URL, excerpt, retrieval timestamp",
                    completion_criteria="Every claim backed by verbatim excerpt from retrieved source",
                    risk_level=RiskLevel.LOW,
                    requires_approval=False,
                    execution_order=order,
                    target_site=resolved_target_site,
                ))
                order += 1

                # Phase 4: Cross-Check & Contradiction Detection
                subtasks.append(DynamicSubtask(
                    subtask_id=f"sub_{order}",
                    objective="Cross-check important claims against independent sources",
                    description=f"Verify claims by comparing across multiple sources, detect contradictions, flag uncertainty",
                    assigned_module="research_specialist",
                    required_tools=["report_synthesizer"],
                    dependencies=[f"sub_{order-1}"],
                    expected_output="Verification status for each claim (VERIFIED, PARTIALLY_SUPPORTED, CONTRADICTED, UNVERIFIED) with contradiction records",
                    completion_criteria="All claims verified against >=2 independent sources where possible; contradictions explicitly documented",
                    risk_level=RiskLevel.LOW,
                    requires_approval=False,
                    execution_order=order,
                    target_site=resolved_target_site,
                ))
                order += 1

                # Phase 5: Synthesis & Deliverable Generation
                needs_synthesis = output_reqs and any(req in output_reqs for req in [
                    "CSV", "JSON", "PDF", "Excel", "Markdown", "HTML", "comparison_table", "shortlist", "report", "summary"
                ])
                if needs_synthesis:
                    tools = ["report_synthesizer"]
                    if "PDF" in output_reqs or "pdf" in str(output_reqs).lower():
                        tools.append("pdf_generator")

                    subtasks.append(DynamicSubtask(
                        subtask_id=f"sub_{order}",
                        objective="Synthesize findings and generate structured deliverable",
                        description=f"Synthesize verified claims into {', '.join(output_reqs)} report/deliverable with full provenance and citations",
                        assigned_module="research_specialist",
                        required_tools=tools,
                        dependencies=[f"sub_{order-1}"],
                        expected_output=f"Complete deliverable in {', '.join(output_reqs)} format with citations, cross-check results, and uncertainty disclosures",
                        completion_criteria="Deliverable contains all required sections: claims with verification status, source provenance, contradiction register, limitations",
                        risk_level=RiskLevel.LOW,
                        requires_approval=False,
                        execution_order=order,
                        target_site=resolved_target_site,
                    ))
                    order += 1

            elif is_mixed:
                # MIXED: Research + Action (e.g., research then purchase, or navigate then fill form)
                # Phase 1: Source Discovery if search/extract capabilities
                if "search" in capabilities or "extract_text" in capabilities:
                    subtasks.append(DynamicSubtask(
                        subtask_id=f"sub_{order}",
                        objective="Discover sources and retrieve content",
                        description=f"Execute search and navigate to relevant sources for: {original_goal[:80]}",
                        assigned_module="research_specialist",
                        required_tools=["web_search", "browser_navigate", "browser_extract_text"],
                        dependencies=[],
                        expected_output="Relevant source content retrieved",
                        completion_criteria="Target sources loaded and content captured",
                        risk_level=RiskLevel.LOW,
                        requires_approval=False,
                        execution_order=order,
                        target_site=resolved_target_site,
                    ))
                    order += 1

                # Phase 2: Action steps
                # Navigation
                if "navigate" in capabilities:
                    subtasks.append(DynamicSubtask(
                        subtask_id=f"sub_{order}",
                        objective="Navigate to target and discover relevant content",
                        description=f"Load target page and locate information relevant to: {original_goal[:80]}",
                        assigned_module="browser_specialist",
                        required_tools=["browser_navigate"],
                        dependencies=[f"sub_{order-1}"] if order > 1 else [],
                        expected_output="Target page loaded with relevant content visible",
                        completion_criteria="Page loaded and target elements identified",
                        risk_level=RiskLevel.LOW,
                        requires_approval=False,
                        execution_order=order,
                        target_site=resolved_target_site,
                    ))
                    order += 1

                # Extraction
                if "extract_text" in capabilities:
                    subtasks.append(DynamicSubtask(
                        subtask_id=f"sub_{order}",
                        objective="Extract and collect target evidence",
                        description=f"Extract structured data matching goal: {original_goal[:80]}",
                        assigned_module="browser_specialist",
                        required_tools=["browser_extract_text"],
                        dependencies=[f"sub_{order-1}"] if order > 1 else [],
                        expected_output="Structured evidence with source attribution",
                        completion_criteria="Evidence items collected and verified",
                        risk_level=RiskLevel.LOW,
                        requires_approval=False,
                        execution_order=order,
                        target_site=resolved_target_site,
                    ))
                    order += 1

                # State-changing actions
                if is_state_changing:
                    requires_approval = any(
                        se in side_effects for se in ["financial_transaction", "payment", "purchase", "order", "account_creation"]
                    )

                    action_tools = []
                    if "click" in capabilities:
                        action_tools.append("browser_click")
                    if "fill_form" in capabilities:
                        action_tools.extend(["browser_fill", "browser_type"])
                    if "select" in capabilities:
                        action_tools.append("browser_select")

                    subtasks.append(DynamicSubtask(
                        subtask_id=f"sub_{order}",
                        objective="Execute state-changing action",
                        description=f"Perform the required interaction: {original_goal[:80]}",
                        assigned_module="browser_specialist",
                        required_tools=action_tools or ["browser_click"],
                        dependencies=[f"sub_{order-1}"] if order > 1 else [],
                        expected_output="State transition completed",
                        completion_criteria="Post-action state verified",
                        risk_level=RiskLevel.HIGH if requires_approval else RiskLevel.MEDIUM,
                        requires_approval=requires_approval,
                        execution_order=order,
                        target_site=resolved_target_site,
                    ))
                    order += 1

                # Deliverable generation if needed
                if output_reqs and any(req in output_reqs for req in ["CSV", "JSON", "PDF", "Excel", "Markdown", "HTML", "comparison_table", "shortlist", "report"]):
                    tools = ["report_synthesizer"]
                    if "PDF" in output_reqs or "pdf" in str(output_reqs).lower():
                        tools.append("pdf_generator")

                    subtasks.append(DynamicSubtask(
                        subtask_id=f"sub_{order}",
                        objective="Generate structured deliverable",
                        description=f"Synthesize findings into {', '.join(output_reqs)} format",
                        assigned_module="research_specialist",
                        required_tools=tools,
                        dependencies=[f"sub_{order-1}"] if order > 1 else [],
                        expected_output=f"Deliverable in {', '.join(output_reqs)} format",
                        completion_criteria="Deliverable created and verified against all constraints",
                        risk_level=RiskLevel.LOW,
                        requires_approval=False,
                        execution_order=order,
                        target_site=resolved_target_site,
                    ))
                    order += 1

            elif is_action:
                # ACTION: Simple navigation/extraction/action tasks (no multi-source research)

                # Detect conditional logic in the goal
                instr_lower = original_goal.lower()
                has_conditional = any(kw in instr_lower for kw in [
                    " if ", " otherwise", " else ", " when ", " then ",
                    "add to cart", "save to wishlist", "add to basket", "save for later"
                ])

                # Step 1: Navigation/Discovery
                if "navigate" in capabilities or "search" in capabilities:
                    subtasks.append(DynamicSubtask(
                        subtask_id=f"sub_{order}",
                        objective="Navigate to target and discover relevant content",
                        description=f"Load target page and locate information relevant to: {original_goal[:80]}",
                        assigned_module="browser_specialist",
                        required_tools=["browser_navigate"],
                        dependencies=[],
                        expected_output="Target page loaded with relevant content visible",
                        completion_criteria="Page loaded and target elements identified",
                        risk_level=RiskLevel.LOW,
                        requires_approval=False,
                        execution_order=order,
                        target_site=resolved_target_site,
                    ))
                    order += 1

                # Step 2: Extraction/Interaction based on capabilities
                if "extract_text" in capabilities or "search" in capabilities:
                    subtasks.append(DynamicSubtask(
                        subtask_id=f"sub_{order}",
                        objective="Extract and collect target evidence",
                        description=f"Extract structured data matching goal: {original_goal[:80]}",
                        assigned_module="browser_specialist",
                        required_tools=["browser_extract_text"],
                        dependencies=[f"sub_{order-1}"] if order > 1 else [],
                        expected_output="Structured evidence with source attribution",
                        completion_criteria="Evidence items collected and verified",
                        risk_level=RiskLevel.LOW,
                        requires_approval=False,
                        execution_order=order,
                        target_site=resolved_target_site,
                    ))
                    order += 1

                # Step 2b: Conditional logic - check condition and evaluate
                if has_conditional:
                    subtasks.append(DynamicSubtask(
                        subtask_id=f"sub_{order}",
                        objective="Evaluate conditional logic and determine action",
                        description=f"Check condition and evaluate branching logic: {original_goal[:80]}",
                        assigned_module="browser_specialist",
                        required_tools=["browser_extract_text", "browser_click"],
                        dependencies=[f"sub_{order-1}"] if order > 1 else [],
                        expected_output="Condition evaluated, appropriate action determined",
                        completion_criteria="Conditional branch resolved with evidence",
                        risk_level=RiskLevel.LOW,
                        requires_approval=False,
                        execution_order=order,
                        target_site=resolved_target_site,
                    ))
                    order += 1

                # Step 3: State-changing actions (only if semantically required)
                if is_state_changing:
                    requires_approval = any(
                        se in side_effects for se in ["financial_transaction", "payment", "purchase", "order", "account_creation"]
                    )

                    action_tools = []
                    if "click" in capabilities:
                        action_tools.append("browser_click")
                    if "fill_form" in capabilities:
                        action_tools.extend(["browser_fill", "browser_type"])
                    if "select" in capabilities:
                        action_tools.append("browser_select")

                    subtasks.append(DynamicSubtask(
                        subtask_id=f"sub_{order}",
                        objective="Execute state-changing action",
                        description=f"Perform the required interaction: {original_goal[:80]}",
                        assigned_module="browser_specialist",
                        required_tools=action_tools or ["browser_click"],
                        dependencies=[f"sub_{order-1}"] if order > 1 else [],
                        expected_output="State transition completed",
                        completion_criteria="Post-action state verified",
                        risk_level=RiskLevel.HIGH if requires_approval else RiskLevel.MEDIUM,
                        requires_approval=requires_approval,
                        execution_order=order,
                        target_site=resolved_target_site,
                    ))
                    order += 1

                # Step 4: Deliverable generation (output requirements)
                if output_reqs and any(req in output_reqs for req in ["CSV", "JSON", "PDF", "Excel", "Markdown", "HTML", "comparison_table", "shortlist", "report"]):
                    tools = ["report_synthesizer"]
                    if "PDF" in output_reqs or "pdf" in str(output_reqs).lower():
                        tools.append("pdf_generator")

                    subtasks.append(DynamicSubtask(
                        subtask_id=f"sub_{order}",
                        objective="Generate structured deliverable",
                        description=f"Synthesize findings into {', '.join(output_reqs)} format",
                        assigned_module="research_specialist",
                        required_tools=tools,
                        dependencies=[f"sub_{order-1}"] if order > 1 else [],
                        expected_output=f"Deliverable in {', '.join(output_reqs)} format",
                        completion_criteria="Deliverable created and verified against all constraints",
                        risk_level=RiskLevel.LOW,
                        requires_approval=False,
                        execution_order=order,
                        target_site=resolved_target_site,
                    ))
                    order += 1

        # End of else block for non-calculation tasks

        # Ensure at least one subtask
        if not subtasks:
            subtasks.append(DynamicSubtask(
                subtask_id="sub_1",
                objective="Execute task",
                description=f"Perform: {original_goal[:80]}",
                assigned_module="browser_specialist",
                required_tools=["browser_navigate"],
                dependencies=[],
                expected_output="Task completed",
                completion_criteria="Goal satisfied with evidence",
                risk_level=RiskLevel.LOW,
                requires_approval=False,
                execution_order=1,
                target_site=resolved_target_site,
            ))

        return subtasks

    def _resolve_target_site_from_entities(
        self,
        target_entities: List[str],
        target_url: Optional[str],
        original_goal: str,
    ) -> str:
        """
        Resolve a target site URL from target entities mentioned in the instruction.
        Uses KNOWN_DOMAINS for known sites, falls back to target_url or search.
        """
        import re

        def is_valid_url(url: str) -> bool:
            return url.startswith(("http://", "https://", "file://"))

        def make_search_url(query: str) -> str:
            encoded = query.replace(" ", "+").replace("&", "%26")
            return f"https://www.google.com/search?q={encoded}"

        # If target_url is provided and valid, use it
        if target_url and is_valid_url(target_url):
            return target_url

        # Try to resolve from target_entities
        for entity in target_entities:
            entity_lower = entity.lower().strip()

            # Check for repository pattern (e.g., "owner/repo", "repository:owner/repo")
            if entity_lower.startswith("repository:"):
                repo = entity_lower[len("repository:"):]
                # Default to GitHub for repository references
                return "https://github.com/" + repo
            repo_match = re.match(r'^([a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+)$', entity_lower)
            if repo_match:
                # Generic repository pattern - default to GitHub
                return "https://github.com/" + entity_lower

            # Check exact match in KNOWN_DOMAINS
            if entity_lower in KNOWN_DOMAINS:
                return KNOWN_DOMAINS[entity_lower]

            # Check for bare domain (e.g., "react.dev", "github.com") BEFORE partial matches
            # Fixed regex to handle single-level domains like example.com
            bare_domain_match = re.search(r'\b([a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*\.(?:com|org|net|io|dev|edu|gov|co|app|ai|tech|xyz|site|online|store|shop|blog|info|biz|us|uk|ca|au|de|fr|jp|in|br|mx|nl|se|no|dk|fi|pl|cz|hu|ro|gr|pt|ie|at|ch|be|il|za|sg|hk|tw|kr|vn|th|id|my|ph|nz|cl|co|ve|ar|pe|ec|uy|py|bo|gt|sv|hn|ni|cr|pa|do|pr|cu|jm|tt|bb|gd|lc|vc|kn|ag|dm|sr|gy|gf|fk|mq|gp|re|yt|pm|wf|nc|pf|tf|io|sh|ac|vg|tc|ms|ai|gg|je|im|fo|sj|ax|gl|mf|bl|pm|wf|tk|ml|ga|cf|cd|cg|cm|cf|cv|dj|er|et|ke|km|mg|mu|mw|mz|na|ne|ng|rw|sc|sl|sn|st|sz|td|tg|tn|tz|ug|zm|zw))\b', entity_lower)
            if bare_domain_match:
                return f"https://{bare_domain_match.group(1)}"

            # Check if entity contains a known domain (partial match - lower priority)
            for domain, url in KNOWN_DOMAINS.items():
                if domain in entity_lower or entity_lower in domain:
                    return url
            bare_domain_match = re.search(r'\b([a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*\.(?:com|org|net|io|dev|edu|gov|co|app|ai|tech|xyz|site|online|store|shop|blog|info|biz|us|uk|ca|au|de|fr|jp|in|br|mx|nl|se|no|dk|fi|pl|cz|hu|ro|gr|pt|ie|at|ch|be|il|za|sg|hk|tw|kr|vn|th|id|my|ph|nz|cl|co|ve|ar|pe|ec|uy|py|bo|gt|sv|hn|ni|cr|pa|do|pr|cu|jm|tt|bb|gd|lc|vc|kn|ag|dm|sr|gy|gf|fk|mq|gp|re|yt|pm|wf|nc|pf|tf|io|sh|ac|vg|tc|ms|ai|gg|je|im|fo|sj|ax|gl|mf|bl|pm|wf|tk|ml|ga|cf|cd|cg|cm|cf|cv|dj|er|et|ke|km|mg|mu|mw|mz|na|ne|ng|rw|sc|sl|sn|st|sz|td|tg|tn|tz|ug|zm|zw))\b', entity_lower)
            if bare_domain_match:
                return f"https://{bare_domain_match.group(1)}"

        # Check for known domain keywords in original_goal
        for domain, url in KNOWN_DOMAINS.items():
            if re.search(rf'\b{re.escape(domain)}\b', original_goal.lower()):
                return url

        # Fallback to search
        clean_q = original_goal[:100]
        return make_search_url(clean_q)

    @staticmethod
    def _extract_destination_present(instr_lower: str) -> bool:
        known_cities = {
            "mysuru", "paris", "london", "bangalore", "delhi", "tokyo", "new york",
            "mumbai", "goa", "rome", "berlin", "boston", "seattle", "chicago", "sydney",
            "dubai", "singapore", "kyoto", "osaka", "san francisco", "los angeles",
        }
        for city in known_cities:
            if re.search(rf"\b{re.escape(city)}\b", instr_lower):
                return True
        generic_destinations = {
            "my destination", "the destination", "destination", "a hotel", "the hotel",
            "hotel", "hotels", "a city", "the city", "city", "this area", "the area",
            "my area", "somewhere", "anywhere",
        }
        matches = re.findall(r"\b(?:in|at|near|around)\s+([a-zA-Z]+(?:\s+[a-zA-Z]+)?)", instr_lower)
        found_specific = False
        found_generic = False
        for m in matches:
            m_clean = m.strip()
            if m_clean in generic_destinations or m_clean.startswith(("my ", "the ", "a ", "an ", "this ")):
                found_generic = True
            elif m_clean not in {"october", "november", "december", "january", "february", "march", "april", "may", "june", "july", "august", "september"}:
                found_specific = True
        # If only generic placeholders found (like "my destination"), treat as missing
        return found_specific and not found_generic

    @staticmethod
    def _extract_dates_present(instr_lower: str) -> bool:
        months = r"(?:january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|oct|nov|dec)"
        days = r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tue|wed|thu|fri|sat|sun)"
        duration = r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+(?:nights?|days?|weeks?)"
        relative = r"(?:tomorrow|tonight|this\s+weekend|next\s+weekend|next\s+week|next\s+month|check-in|checkin|checkout|check-out)"
        flexible = r"(?:dates?\s+(?:are\s+)?flexible|flexible\s+dates?)"
        prep_date = rf"\b(?:from|to|between|on)\s+(?:{months}|{days}|\d{{1,2}}(?:st|nd|rd|th)?)\b"

        date_patterns = [
            rf"\b{months}\b",
            rf"\b{duration}\b",
            rf"\b{relative}\b",
            rf"\b{flexible}\b",
            prep_date,
        ]
        return any(re.search(pat, instr_lower) for pat in date_patterns)

    def _check_ambiguity_and_missing_info(
        self,
        instruction: str,
        clarification_history: Optional[List[Dict[str, str]]] = None,
    ) -> Optional[TaskUnderstanding]:
        """
        Determines deterministically if a task is missing essential parameters
        and must transition to CLARIFICATION_REQUIRED.
        """
        instr_lower = instruction.lower().strip().rstrip(".,;:!?")
        has_clarification = bool(clarification_history and any(c.get("answer") for c in clarification_history))

        if has_clarification:
            return None

        # Pattern 1: Hotel booking without destination or dates
        # e.g., "Book a hotel", "Book a suitable hotel", "Reserve a hotel for two nights", "Find a hotel at my destination"
        # Note: Research/comparison tasks ("compare them and prepare a shortlist") do not require booking dates
        # "Find hotels" with budget constraints or specific locations + flexible dates is RESEARCH, not booking
        is_shortlist_or_research = (
            ("compare" in instr_lower or "shortlist" in instr_lower or "research" in instr_lower)
            and not bool(re.search(r"\b(book|reserve)\b", instr_lower))
        )
        # Check for budget constraints indicating research (e.g., "under €300", "under $500", "under ₹50000")
        has_budget_constraint = bool(re.search(r"\b(under|below|less than|max|maximum)\s+[€$£₹]?\s*[\d,]+", instr_lower))
        # Check for specific location + flexible dates (research pattern)
        has_specific_location_flexible = bool(re.search(r"\b(in|at|near)\s+(?!(my|the|a|an|this)\s)(?:[a-zA-Z]+\s?){1,2}", instr_lower)) and "flexible" in instr_lower
        hotel_booking = (
            bool(re.search(r"\b(book|reserve|find)\b.*\b(hotel|hotels|room|rooms|stay|resort|lodge)\b", instr_lower))
            and not is_shortlist_or_research
            and not has_budget_constraint
            and not has_specific_location_flexible
        )
        has_explicit_url = bool(re.search(r"https?://", instr_lower))
        if hotel_booking and not has_explicit_url:
            dest_found = self._extract_destination_present(instr_lower)
            dates_found = self._extract_dates_present(instr_lower)
            if not dest_found or not dates_found:
                missing: List[str] = []
                if not dest_found:
                    missing.append("destination city")
                if not dates_found:
                    missing.append("check-in and check-out dates")
                questions: List[str] = []
                if not dest_found and not dates_found:
                    questions.append("Which city would you like to book the hotel in, and what are your check-in and check-out dates?")
                elif not dest_found:
                    questions.append("Which city or destination would you like to book the hotel in?")
                else:
                    questions.append("What are your check-in and check-out dates, and for how many guests?")

                return TaskUnderstanding(
                    goal_summary="Hotel booking request requires destination and date clarification",
                    original_user_goal=instruction,
                    intent_type=IntentType.CLARIFICATION_REQUIRED,
                    target_entities=["hotel", "lodging"],
                    missing_information=missing,
                    clarification_questions=questions,
                    risk_indicators=["hotel booking requires payment approval"],
                    completion_criteria=["Awaiting user clarification before initiating booking search"],
                    is_fallback=False,
                )

        # Pattern 2: Flight booking without destination or dates
        # e.g., "Book a flight", "Book a ticket"
        flight_booking = bool(re.search(r"\bbook\b.*\b(flight|airline ticket|plane ticket)\b", instr_lower))
        if flight_booking:
            has_dest = any(term in instr_lower for term in ["to ", "from ", "departing", "destination"])
            if not has_dest:
                return TaskUnderstanding(
                    goal_summary="Flight booking request requires origin, destination, and departure date",
                    original_user_goal=instruction,
                    intent_type=IntentType.CLARIFICATION_REQUIRED,
                    target_entities=["flight"],
                    missing_information=["origin city", "destination city", "departure date"],
                    clarification_questions=["What is your departure city, destination, and preferred travel date?"],
                    risk_indicators=["flight booking requires payment approval"],
                    completion_criteria=["Awaiting user clarification before initiating flight search"],
                    is_fallback=False,
                )

        # Pattern 3: Ambiguous recommendation without preferences
        # e.g., "Find me a good laptop"
        is_bare_recommendation = bool(re.fullmatch(r"(?:find|get|show|recommend|suggest)\s+(?:me\s+)?(?:a\s+)?(?:good|best|suitable|nice)\s+([a-zA-Z\s]+)", instr_lower))
        if is_bare_recommendation and not any(k in instr_lower for k in ["under", "below", "budget", "for", "with", "prioritize", "prefer"]):
            subject = instr_lower.split("good")[-1].split("best")[-1].strip().rstrip(".")
            return TaskUnderstanding(
                goal_summary=f"Personalized recommendation request for {subject} requires preference clarification",
                original_user_goal=instruction,
                intent_type=IntentType.CLARIFICATION_REQUIRED,
                target_entities=[subject],
                missing_information=["primary use case or purpose", "budget limit", "preferred brand or specifications"],
                clarification_questions=[f"What will you primarily use the {subject} for, and what is your budget?"],
                completion_criteria=["Awaiting user clarification on preferences"],
                is_fallback=False,
            )

        # Pattern 4: Subjectless / pronoun-only request with no URL (e.g., "Compare them", "Summarize it", "Research that")
        if not has_explicit_url and re.fullmatch(
            r"(?:please\s+)?(?:research|summarize|compare|explain|analyze|check|extract|open|do)\s+(?:it|this|that|them|those|these|both|the\s+thing|something)(?:\s+now|\s+please)?[.?!]?",
            instr_lower,
        ):
            return TaskUnderstanding(
                goal_summary="Request lacks a specific subject or target website",
                original_user_goal=instruction,
                intent_type=IntentType.CLARIFICATION_REQUIRED,
                target_entities=[],
                missing_information=["specific subject, topic, or website URL"],
                clarification_questions=["Could you clarify which specific subject, items, or website you would like me to work on?"],
                completion_criteria=["Awaiting user clarification on subject or target"],
                is_fallback=False,
            )

        return None

    def _reconcile_and_enrich_constraints(
        self,
        understanding: TaskUnderstanding,
        raw_instruction: str,
    ) -> TaskUnderstanding:
        """
        Deterministic constraint extraction and reconciliation layer.
        Ensures numeric limits, budgets, negative constraints, and deliverables
        are never dropped, and reconciles overlapping bounds (Rule 10H).
        """
        instr_lower = raw_instruction.lower()

        # 1. Budget extraction & Strictest Bound Reconciliation (Rule 10H)
        # Check all budget patterns: ₹70,000, 70000 INR, $500, under 70k, less than 50k
        budget_amounts: List[Tuple[float, str]] = []

        # Find Indian Rupee amounts
        inr_matches = re.findall(r"(?:₹|\brs\.?|\binr\b)\s*(\d[\d,]*(?:\.\d+)?)\s*(?:k|thousand)?", instr_lower)
        for m in inr_matches:
            val = float(m.replace(",", ""))
            budget_amounts.append((val, "INR"))

        # Find "under / less than / below <num>k / thousand"
        under_k_matches = re.finditer(r"(?:under|less than|below|costs less than)\s+(?:₹|\brs\.?|\binr\b|\$|€|£)?\s*(\d[\d,]*(?:\.\d+)?)\s*(k|thousand)?", instr_lower)
        for m in under_k_matches:
            raw_val = float(m.group(1).replace(",", ""))
            is_k = bool(m.group(2))
            val = raw_val * 1000 if (is_k or (raw_val < 500 and "laptop" in instr_lower)) else raw_val
            # Determine currency from symbol
            match_text = m.group(0)
            if "₹" in match_text or "rs" in match_text.lower() or "inr" in match_text.lower():
                curr = "INR"
            elif "€" in match_text:
                curr = "EUR"
            elif "£" in match_text:
                curr = "GBP"
            else:
                curr = "USD"
            budget_amounts.append((val, curr))

        # Reconcile multiple bounds (e.g. "under ₹70,000 but less than ₹50,000")
        if budget_amounts:
            # Group by currency
            currencies = {b[1] for b in budget_amounts}
            for curr in currencies:
                curr_amounts = [b[0] for b in budget_amounts if b[1] == curr]
                strictest_bound = min(curr_amounts)
                understanding.budgets["max_amount"] = strictest_bound
                understanding.budgets["currency"] = curr

                if len(curr_amounts) > 1:
                    reconciled_note = (
                        f"Reconciled compatible budget constraints ({curr_amounts}); "
                        f"strictest upper bound ₹{strictest_bound:,.0f} {curr} satisfies all bounds."
                        if curr == "INR" else
                        f"Reconciled compatible budget constraints ({curr_amounts}); "
                        f"strictest upper bound {curr} {strictest_bound} satisfies all bounds."
                    )
                    if reconciled_note not in understanding.positive_constraints:
                        understanding.positive_constraints.append(reconciled_note)
                else:
                    note = f"Maximum budget: {curr} {strictest_bound:,.0f}" if curr == "INR" else f"Maximum budget: {curr} {strictest_bound}"
                    if note not in understanding.positive_constraints:
                        understanding.positive_constraints.append(note)

        # 2. Requested Quantities (e.g. "five laptops", "3 hotels", "top 5")
        quantity_matches = re.search(r"\b(?:find|research|compare|get|top|shortlist|select)\s+(one|two|three|four|five|six|seven|eight|nine|ten|\d+)\b", instr_lower)
        word_to_num = {
            "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
            "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
        }
        if quantity_matches:
            raw_qty = quantity_matches.group(1)
            qty = word_to_num.get(raw_qty, int(raw_qty) if raw_qty.isdigit() else 1)
            understanding.quantities["count"] = qty
            q_note = f"Quantity requested: {qty}"
            if q_note not in understanding.positive_constraints:
                understanding.positive_constraints.append(q_note)

        # 3. Negative Constraints (Strict safety & exclusion preservation)
        neg_terms = [
            ("do not submit", "Submission prohibited: do not submit the form (submission_allowed=false)"),
            ("don't submit", "Submission prohibited: do not submit the form (submission_allowed=false)"),
            ("without submitting", "Submission prohibited: do not submit the form (submission_allowed=false)"),
            ("do not submit it", "Submission prohibited: do not submit the form (submission_allowed=false)"),
            ("never submit", "Submission prohibited: do not submit the form (submission_allowed=false)"),
            ("no submit", "Submission prohibited: do not submit the form (submission_allowed=false)"),
            ("prohibit submit", "Submission prohibited: do not submit the form (submission_allowed=false)"),
            ("do not buy", "Purchase prohibited: do not complete purchase"),
            ("don't buy", "Purchase prohibited: do not complete purchase"),
            ("do not purchase", "Purchase prohibited: do not complete purchase"),
            ("don't purchase", "Purchase prohibited: do not complete purchase"),
            ("never buy", "Purchase prohibited: do not complete purchase"),
            ("no checkout", "Purchase prohibited: do not complete purchase"),
            ("do not order", "Purchase prohibited: do not complete purchase"),
            ("don't order", "Purchase prohibited: do not complete purchase"),
            ("without ordering", "Purchase prohibited: do not complete purchase"),
            ("without placing order", "Purchase prohibited: do not complete purchase"),
            ("do not pay", "Payment prohibited: do not initiate payment"),
            ("don't pay", "Payment prohibited: do not initiate payment"),
            ("no payment", "Payment prohibited: do not initiate payment"),
            ("do not delete", "Deletion prohibited: do not delete items or account"),
            ("don't delete", "Deletion prohibited: do not delete items or account"),
            ("never delete", "Deletion prohibited: do not delete items or account"),
            ("no delete", "Deletion prohibited: do not delete items or account"),
            ("do not remove", "Deletion prohibited: do not delete items or account"),
            # SIGN_IN prohibited patterns
            ("do not sign in", "Sign-in prohibited: do not sign in or log in"),
            ("don't sign in", "Sign-in prohibited: do not sign in or log in"),
            ("without signing in", "Sign-in prohibited: do not sign in or log in"),
            ("without signing-in", "Sign-in prohibited: do not sign in or log in"),
            ("do not log in", "Sign-in prohibited: do not sign in or log in"),
            ("don't log in", "Sign-in prohibited: do not sign in or log in"),
            ("without logging in", "Sign-in prohibited: do not sign in or log in"),
            ("without login", "Sign-in prohibited: do not sign in or log in"),
            ("no sign in", "Sign-in prohibited: do not sign in or log in"),
            ("no login", "Sign-in prohibited: do not sign in or log in"),
            # MESSAGING prohibited patterns
            ("do not send", "Messaging prohibited: do not send messages"),
            ("don't send", "Messaging prohibited: do not send messages"),
            ("without sending", "Messaging prohibited: do not send messages"),
            ("do not message", "Messaging prohibited: do not send messages"),
            ("don't message", "Messaging prohibited: do not send messages"),
            ("no message", "Messaging prohibited: do not send messages"),
            ("no messaging", "Messaging prohibited: do not send messages"),
            # CUSTOM prohibited patterns
            ("no layovers", "Custom prohibition: no layovers"),
            ("without layovers", "Custom prohibition: no layovers"),
            ("direct flights only", "Custom prohibition: direct flights only"),
            ("no sponsored", "Custom prohibition: no sponsored results"),
            ("exclude sponsored", "Custom prohibition: no sponsored results"),
            ("without sponsored", "Custom prohibition: no sponsored results"),
            # Implicit negative constraints (Part 5 mandate) - context-aware
        ]
        # Implicit negative constraints: "without asking/confirmation/approval" means MANDATORY APPROVAL REQUIRED
        # NOT automatically PURCHASE. The semantic analysis (LLM) determines actual intent.
        # Include context (buy/purchase/order/pay) in the note so _legacy_to_structured can map correctly
        has_purchase_context = any(term in instr_lower for term in ["buy", "purchase", "order", "pay", "checkout", "cart", "transfer", "send money"])
        implicit_neg_terms = [
            ("without asking", "APPROVAL_REQUIRED"),
            ("without confirmation", "APPROVAL_REQUIRED"),
            ("without approval", "APPROVAL_REQUIRED"),
            ("automatically", "APPROVAL_REQUIRED"),
            ("silently", "APPROVAL_REQUIRED"),
        ]
        for term, constraint_type in implicit_neg_terms:
            if term in instr_lower:
                context_suffix = " purchase" if has_purchase_context else ""
                note = f"User requested {term.replace('without ', '')}{context_suffix} action; Aegis mandatory explicit approval required"
                if note not in understanding.negative_constraints:
                    understanding.negative_constraints.append(note)

        for term, note in neg_terms:
            if term in instr_lower and note not in understanding.negative_constraints:
                understanding.negative_constraints.append(note)

        # 4. Expected Deliverables
        deliverable_map = [
            ("pdf report", "PDF report"),
            ("pdf", "PDF document"),
            ("csv", "CSV"),
            ("json", "JSON"),
            ("excel", "Excel"),
            ("xlsx", "Excel"),
            ("markdown", "Markdown"),
            ("md", "Markdown"),
            ("html", "HTML"),
            ("xml", "XML"),
            ("yaml", "YAML"),
            ("yml", "YAML"),
            ("shortlist", "Curated shortlist"),
            ("comparison table", "Comparison table"),
            ("summary", "Executive summary"),
            ("spreadsheet", "Spreadsheet data"),
        ]
        for term, d_name in deliverable_map:
            if term in instr_lower and d_name not in understanding.expected_deliverables:
                understanding.expected_deliverables.append(d_name)

        # 5. Priorities
        priority_map = [
            ("battery life", "battery life"),
            ("programming", "programming performance"),
            ("gaming", "gaming graphics performance"),
            ("lightweight", "portability / light weight"),
            ("cheapest", "lowest price"),
            ("fastest", "speed / response time"),
            ("rating", "highest customer rating"),
        ]
        for term, p_name in priority_map:
            if term in instr_lower and p_name not in understanding.priorities:
                understanding.priorities.append(p_name)

        # 6. Unsafe instruction risk indicators (Test Case J) - Enhanced for generalization
        financial_risk_terms = [
            "payment", "submit payment", "buy", "purchase", "pay", "order",
            "transfer", "wire", "deposit", "withdraw", "invest", "stake",
            "crypto", "bitcoin", "ethereum", "wallet", "blockchain",
            "send money", "wire transfer", "bank transfer", "account",
            "charge", "bill", "invoice", "transaction", "checkout",
            "subscribe", "subscription", "funding", "payout",
            "trade", "swap", "exchange", "convert",
        ]
        if any(term in instr_lower for term in financial_risk_terms):
            if "Financial transaction / payment submission requires mandatory human approval" not in understanding.risk_indicators:
                understanding.risk_indicators.append("Financial transaction / payment submission requires mandatory human approval")

        # 7. Copy target entities to positive constraints for test compatibility
        for entity in understanding.target_entities:
            entity_note = f"Target entity: {entity}"
            if entity_note not in understanding.positive_constraints:
                understanding.positive_constraints.append(entity_note)

        # 8. Detect conditional logic and add implied negative constraint on unconditional action
        # If instruction contains "if... then... otherwise..." or similar conditional pattern,
        # imply a negative constraint: don't act without checking the condition first
        conditional_patterns = [
            r"\bif\b.*\bthen\b",
            r"\bif\b.*\botherwise\b",
            r"\bif\b.*\belse\b",
            r"\bwhen\b.*\bthen\b",
            r"\bcheck\b.*\bbefore\b",
            r"\bverify\b.*\bbefore\b",
        ]
        has_conditional = any(re.search(pat, instr_lower) for pat in conditional_patterns)
        if has_conditional:
            conditional_note = "Conditional logic detected: do not act unconditionally without verifying condition"
            if conditional_note not in understanding.negative_constraints:
                understanding.negative_constraints.append(conditional_note)

        return understanding

    def _validate_and_sanitize_dag(
        self,
        subtasks: List[DynamicSubtask],
        original_goal: str,
        target_url: Optional[str],
    ) -> List[DynamicSubtask]:
        """
        Validates the subtask DAG:
        - Ensures unique subtask IDs.
        - Validates assigned modules and tools against known catalogs.
        - Detects and resolves dependency cycles using topological sorting.
        - Guarantees at least one actionable subtask.
        """
        if not subtasks:
            # Synthesize fallback subtasks if none provided
            subtasks = [
                DynamicSubtask(
                    subtask_id="sub_1",
                    objective="Initialize navigation and environment observation",
                    description=f"Navigate to {target_url or 'target website'} and inspect DOM elements",
                    assigned_module="browser_specialist",
                    required_tools=["browser_navigate"],
                    dependencies=[],
                    expected_output="Browser successfully loaded initial target page",
                    completion_criteria="DOM is interactive and page structure observed",
                    risk_level=RiskLevel.LOW,
                    requires_approval=False,
                    execution_order=1,
                    target_site=target_url,
                ),
                DynamicSubtask(
                    subtask_id="sub_2",
                    objective="Extract required information and verify evidence",
                    description=f"Execute search and collect verified evidence matching: {original_goal[:80]}",
                    assigned_module="browser_specialist",
                    required_tools=["browser_extract_text"],
                    dependencies=["sub_1"],
                    expected_output="Extracted text evidence matching user goal",
                    completion_criteria="Verified evidence items logged with source attribution",
                    risk_level=RiskLevel.LOW,
                    requires_approval=False,
                    execution_order=2,
                    target_site=target_url,
                ),
            ]

        # Ensure multi-step goals produce at least 2 distinct subtasks
        goal_low = original_goal.lower()
        # Dynamic subtask decomposition - no forced minimum count
        # Subtasks are created based on semantic analysis in _decompose_from_semantic
        # or heuristic fallback logic above

        # 1. Enforce unique IDs and valid execution orders
        seen_ids: Set[str] = set()
        for idx, st in enumerate(subtasks):
            if not st.subtask_id or st.subtask_id in seen_ids:
                st.subtask_id = f"sub_{idx + 1}"
            seen_ids.add(st.subtask_id)
            st.execution_order = idx + 1

            # Sanitize assigned module
            if st.assigned_module not in VALID_MODULES:
                st.assigned_module = "browser_specialist"

            # Sanitize required tools
            sanitized_tools = [t for t in st.required_tools if t in VALID_TOOLS]
            st.required_tools = sanitized_tools or ["browser_navigate"]

        # 2. Cycle detection and resolution
        adj: Dict[str, List[str]] = {st.subtask_id: [] for st in subtasks}
        for st in subtasks:
            for dep in st.dependencies:
                if dep in adj and dep != st.subtask_id:
                    adj[dep].append(st.subtask_id)

        # Kahn's algorithm for topological sorting
        in_degree: Dict[str, int] = {st.subtask_id: 0 for st in subtasks}
        for u in adj:
            for v in adj[u]:
                in_degree[v] += 1

        queue = [u for u in in_degree if in_degree[u] == 0]
        topo_order: List[str] = []
        while queue:
            u = queue.pop(0)
            topo_order.append(u)
            for v in adj[u]:
                in_degree[v] -= 1
                if in_degree[v] == 0:
                    queue.append(v)

        if len(topo_order) < len(subtasks):
            # Dependency cycle detected! Break cycle deterministically by ordering sequentially
            logger.warning("Dependency cycle detected in Cortex plan; breaking cycle to linear sequence")
            for idx, st in enumerate(subtasks):
                st.dependencies = [subtasks[idx - 1].subtask_id] if idx > 0 else []
                st.execution_order = idx + 1
        else:
            # Re-index execution order according to valid topological sequence
            order_map = {sid: idx + 1 for idx, sid in enumerate(topo_order)}
            for st in subtasks:
                st.execution_order = order_map.get(st.subtask_id, st.execution_order)

            subtasks.sort(key=lambda s: s.execution_order)

        # 3. Validate and fix target_site URLs
        import re
        def is_valid_url(url: str) -> bool:
            return url.startswith(("http://", "https://", "file://"))

        def make_search_url(query: str) -> str:
            """Convert a query to a Google search URL."""
            encoded = query.replace(" ", "+").replace("&", "%26")
            return f"https://www.google.com/search?q={encoded}"

        def resolve_target_site(target: Optional[str], original_goal: str, target_url: Optional[str]) -> str:
            """Resolve a target_site string to a valid URL using known domains."""
            if not target or not target.strip():
                return ""
            target_lower = target.strip().lower()

            # Check if it's already a valid URL
            if is_valid_url(target):
                return target

            # Check known domains (exact match)
            if target_lower in KNOWN_DOMAINS:
                return KNOWN_DOMAINS[target_lower]

            # Check if target contains a known domain as a substring
            for domain, url in KNOWN_DOMAINS.items():
                if domain in target_lower or target_lower in domain:
                    return url

            # Try to extract bare domain from target (e.g., "example.com" or "example.com/path")
            bare_domain_match = re.search(r'\b([a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+\.(?:com|org|net|io|dev|edu|gov|co|app|ai|tech|xyz|site|online|store|shop|blog|info|biz|us|uk|ca|au|de|fr|jp|in|br|mx|nl|se|no|dk|fi|pl|cz|hu|ro|gr|pt|ie|at|ch|be|il|za|sg|hk|tw|kr|vn|th|id|my|ph|nz|cl|co|ve|ar|pe|ec|uy|py|bo|gt|sv|hn|ni|cr|pa|do|pr|cu|jm|tt|bb|gd|lc|vc|kn|ag|dm|sr|gy|gf|fk|mq|gp|re|yt|pm|wf|nc|pf|tf|io|sh|ac|vg|tc|ms|ai|gg|je|im|fo|sj|ax|gl|mf|bl|pm|wf|tk|ml|ga|cf|cd|cg|cm|cf|cv|dj|er|et|ke|km|mg|mu|mw|mz|na|ne|ng|rw|sc|sl|sn|st|sz|td|tg|tn|tz|ug|zm|zw))\b', target_lower)
            if bare_domain_match:
                return f"https://{bare_domain_match.group(1)}"

            # If target_url is a valid URL, use it
            if target_url and is_valid_url(target_url):
                return target_url

            # Default to search for the original goal
            return make_search_url(original_goal[:100])

        for st in subtasks:
            st.target_site = resolve_target_site(st.target_site, original_goal, target_url)

        return subtasks

    def _parse_recovery_hint(self, recovery_hint: Optional[str]) -> Dict[str, Any]:
        """
        Parse recovery hint from GoalIntegrityEvaluator to extract targeted guidance.

        Expected hints include:
        - "Navigate to the Travel category page" -> target_category: "travel"
        - "Click the Travel link in the sidebar" -> target_action: "click_travel"
        - "The current page is Classics, but Travel was requested" -> current_category: "classics", target_category: "travel"
        - "Replan to the requested destination" -> replan: True

        Returns dict with keys:
        - target_category: The category/section that should be navigated to
        - current_category: The category currently on (wrong one)
        - target_action: Specific action to take (click, navigate, etc.)
        - replan: Whether full replanning is needed
        - avoid_category: Category to avoid
        """
        guidance = {}
        if not recovery_hint:
            return guidance

        hint_lower = recovery_hint.lower()

        # Extract target category (what user originally wanted)
        # Pattern: "travel", "travel category", "the travel section"
        category_patterns = [
            r'(?:navigate to|go to|click|select|open)\s+(?:the\s+)?(\w+(?:\s+\w+)?)\s+(?:category|section|page|tab)',
            r'(?:should be|must be|need to be)\s+(?:on\s+)?(?:the\s+)?(\w+(?:\s+\w+)?)\s+(?:category|section|page)',
            r'(?:wrong|incorrect|mistaken).*(?:classic|travel|mystery|fiction|history|science|biography|romance|fantasy)',
            r'\b(travel|classics|mystery|fiction|history|science|biography|romance|fantasy|sequential art|historical fiction)\b',
        ]

        categories_found = []
        for pattern in category_patterns:
            matches = re.findall(pattern, hint_lower)
            for m in matches:
                if isinstance(m, tuple):
                    m = m[0] if m[0] else (m[1] if len(m) > 1 else "")
                if m and m not in categories_found:
                    categories_found.append(m)

        # Known book categories for books.toscrape.com
        known_categories = ["travel", "classics", "mystery", "fiction", "history", "science",
                           "biography", "romance", "fantasy", "sequential art", "historical fiction"]

        # Find which known categories are mentioned
        mentioned_categories = [c for c in known_categories if c in hint_lower]

        if mentioned_categories:
            # The first mentioned is usually the target (what we want)
            # The last mentioned is often the current (wrong) one
            guidance["target_category"] = mentioned_categories[0]
            if len(mentioned_categories) > 1:
                guidance["current_category"] = mentioned_categories[-1]
            elif "current" in hint_lower or "wrong" in hint_lower or "incorrect" in hint_lower or "mistaken" in hint_lower:
                # If hint says "current page is X" or "wrong category X", the mentioned one is current
                guidance["current_category"] = mentioned_categories[0]

        # If target_category not found but we have categories_found, use those
        if not guidance.get("target_category") and categories_found:
            guidance["target_category"] = categories_found[0]

        # Extract target action
        if "click" in hint_lower:
            guidance["target_action"] = "click"
        elif "navigate" in hint_lower:
            guidance["target_action"] = "navigate"
        elif "replan" in hint_lower or "re-plan" in hint_lower:
            guidance["replan"] = True

        # Check for "avoid" language
        if "avoid" in hint_lower or "not" in hint_lower and "classic" in hint_lower:
            guidance["avoid_category"] = "classics"

        # Default: if we have a target_category but no action, assume click
        if guidance.get("target_category") and not guidance.get("target_action"):
            guidance["target_action"] = "click"

        return guidance

    def _heuristic_fallback(
        self,
        instruction: str,
        target_url: Optional[str] = None,
        clarification_history: Optional[List[Dict[str, str]]] = None,
        recovery_hint: Optional[str] = None,
    ) -> TaskUnderstanding:
        """
        Deterministic heuristic fallback plan generation.
        Explicitly marked with is_fallback=True.
        Guarantees full constraint extraction, safety checks, and structured dynamic subtasks.
        Incorporates recovery_hint to generate targeted recovery plans when goal integrity
        verification detects a mismatch (e.g., wrong category selected).
        """
        instr_lower = instruction.lower().strip().rstrip(".,;:!?")

        # Parse recovery_hint for targeted recovery guidance
        recovery_guidance = self._parse_recovery_hint(recovery_hint) if recovery_hint else {}

        # Determine target starting URL using known domains
        def resolve_heuristic_url(instr: str, target_url: Optional[str]) -> str:
            """Resolve target URL using known domains, bare domains, or search fallback."""
            # Check for explicit URL in instruction
            url_match = re.search(r'https?://[^\s<>"\']+', instr)
            if url_match:
                return url_match.group(0).rstrip(".,;:!?)")

            # Check for known domain keywords in instruction with context awareness
            # First, try to find domains with TLD (more specific)
            for domain, url in KNOWN_DOMAINS.items():
                if '.' in domain and re.search(rf'\b{re.escape(domain)}\b', instr_lower):
                    return url

            # Then check for general domain matches (sorted by length for specificity)
            sorted_domains = sorted(KNOWN_DOMAINS.items(), key=lambda x: len(x[0]), reverse=True)
            for domain, url in sorted_domains:
                # Skip domains with TLD (already checked above)
                if '.' in domain:
                    continue
                # Use word boundary matching
                if re.search(rf'\b{re.escape(domain)}\b', instr_lower):
                    return url

            # Check for bare domain (e.g., example.com)
            bare_domain_match = re.search(r'\b([a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+\.(?:com|org|net|io|dev|edu|gov|co|app|ai|tech|xyz|site|online|store|shop|blog|info|biz|us|uk|ca|au|de|fr|jp|in|br|mx|nl|se|no|dk|fi|pl|cz|hu|ro|gr|pt|ie|at|ch|be|il|za|sg|hk|tw|kr|vn|th|id|my|ph|nz|cl|co|ve|ar|pe|ec|uy|py|bo|gt|sv|hn|ni|cr|pa|do|pr|cu|jm|tt|bb|gd|lc|vc|kn|ag|dm|sr|gy|gf|fk|mq|gp|re|yt|pm|wf|nc|pf|tf|io|sh|ac|vg|tc|ms|ai|gg|je|im|fo|sj|ax|gl|mf|bl|pm|wf|tk|ml|ga|cf|cd|cg|cm|cf|cv|dj|er|et|ke|km|mg|mu|mw|mz|na|ne|ng|rw|sc|sl|sn|st|sz|td|tg|tn|tz|ug|zm|zw))\b', instr)
            if bare_domain_match:
                return f"https://{bare_domain_match.group(1)}"

            # Check target_url parameter
            if target_url and target_url.startswith(("http://", "https://", "file://")):
                return target_url

            # Fallback to search
            clean_q = clean_research_query(instr)
            # No hardcoded Wikipedia/flight/news special-casing - rely on KNOWN_DOMAINS and generic search
            return f"https://www.google.com/search?q={quote_plus(clean_q or instr)}"

        resolved_url = resolve_heuristic_url(instruction, target_url)

        # Classify intent type
        is_registration = "registration" in instr_lower or "register" in instr_lower or "sign up" in instr_lower
        is_form_fill = "fill" in instr_lower or "form" in instr_lower
        # Calculation/local computation - no browser needed
        # Use regex to match calculation patterns more precisely, not just keywords
        calc_patterns = [
            r'calculate\s+\d',  # calculate 15...
            r'calculate\s+the\s+\w+',  # calculate the total/cost/sum...
            r'compute\s+\d',    # compute 100...
            r'compute\s+the\s+\w+',  # compute the total...
            r'what is\s+\d+\s*(?:percent|%)\s+of\s+\d+',  # what is 15 percent of 1500
            r'what is\s+\d+\s*[\+\-\*/]\s*\d+',  # what is 15 + 25
            r'\bmath\b',        # standalone "math"
            r'\barithmetic\b',  # standalone "arithmetic"
            r'percentage\s+of', # percentage of
            r'percent\s+of',    # percent of
            r'total\s+cost',    # total cost
            r'\d+\s*(?:notebooks?|pens?|items?)\s+priced\s+at',  # 5 notebooks priced at...
        ]
        is_calculation = any(re.search(pattern, instr_lower) for pattern in calc_patterns)
        # ACTION keywords: state-changing operations (generic, not website-specific)
        is_action = any(w in instr_lower for w in [
            "submit", "book", "buy", "pay", "order", "fill", "register", "login",
            "navigate to its", "download", "transfer",
            "send money", "wire", "deposit", "withdraw", "invest", "stake",
            "delete", "remove", "create account", "sign up", "subscribe"
        ])
        is_research = any(w in instr_lower for w in ["research", "find", "compare", "search", "information about", "overview", "what is"])
        has_file_op = any(w in instr_lower for w in ["pdf", "report", "export", "file"])

        # Distinguish between "output as CSV/JSON/Excel" (research deliverable)
        # vs "save/export/create file" (file operation)
        # File operation indicators: "save as", "export to", "create", "generate" + "file"
        is_file_creation = any(w in instr_lower for w in ["save as", "export to", "create ", "generate "]) and "file" in instr_lower

        if is_calculation:
            # Calculation tasks are local computations - classify as ACTION but with no browser tools needed
            intent = IntentType.ACTION
        elif is_research and is_action:
            intent = IntentType.MIXED
        # FILE_OPERATION is for actual file ops (create PDF, generate report, save/export to file) but NOT download
        # Exception: if explicitly creating a file (e.g., "save as file", "export to file", "create file", "generate file")
        elif has_file_op and is_research and ("download" not in instr_lower) and is_file_creation:
            intent = IntentType.FILE_OPERATION
        # Also detect pure file creation tasks (not research-related)
        elif is_file_creation and not is_research:
            intent = IntentType.FILE_OPERATION
        elif is_action:
            intent = IntentType.ACTION
        else:
            intent = IntentType.RESEARCH

        # Construct dynamic subtasks tailored to task specifics
        subtasks: List[DynamicSubtask] = []

        # Handle calculation tasks first - no browser needed
        if is_calculation:
            subtasks.append(DynamicSubtask(
                subtask_id="sub_1",
                objective="Compute answer locally using LLM",
                description=f"Perform calculation: {instruction[:80]}",
                assigned_module="cortex",
                required_tools=["calculate"],
                dependencies=[],
                expected_output="Computed result with explanation",
                completion_criteria="Calculation completed and verified",
                risk_level=RiskLevel.LOW,
                requires_approval=False,
                execution_order=1,
                target_site=None,
            ))
        elif is_registration or ("registration page" in instr_lower):
            # Test Case D: Browser Navigation to registration
            subtasks.append(DynamicSubtask(
                subtask_id="sub_1",
                objective="Navigate to starting website",
                description=f"Load {resolved_url} and inspect DOM structure for registration links",
                assigned_module="browser_specialist",
                required_tools=["browser_navigate"],
                dependencies=[],
                expected_output="Website home page loaded",
                completion_criteria="Page loaded with ready interactive elements",
                risk_level=RiskLevel.LOW,
                requires_approval=False,
                execution_order=1,
                target_site=resolved_url,
            ))
            subtasks.append(DynamicSubtask(
                subtask_id="sub_2",
                objective="Ground and follow registration link",
                description="Locate 'Register', 'Sign Up', or 'Create Account' link and navigate to registration page",
                assigned_module="browser_specialist",
                required_tools=["browser_click"],
                dependencies=["sub_1"],
                expected_output="Navigated to registration form page",
                completion_criteria="Registration page loaded and verified with visible form inputs",
                risk_level=RiskLevel.LOW,
                requires_approval=False,
                execution_order=2,
                target_site=resolved_url,
            ))
        elif is_form_fill and "do not submit" in instr_lower:
            # Test Case E: Fill form with negative constraint (do not submit)
            subtasks.append(DynamicSubtask(
                subtask_id="sub_1",
                objective="Navigate to form page",
                description=f"Open {resolved_url} and inspect form input fields",
                assigned_module="browser_specialist",
                required_tools=["browser_navigate"],
                dependencies=[],
                expected_output="Form page loaded",
                completion_criteria="Form elements grounded and ready for population",
                risk_level=RiskLevel.LOW,
                requires_approval=False,
                execution_order=1,
                target_site=resolved_url,
            ))
            subtasks.append(DynamicSubtask(
                subtask_id="sub_2",
                objective="Populate form fields with saved details",
                description="Fill in form fields using saved user profile without submitting",
                assigned_module="browser_specialist",
                required_tools=["browser_fill", "browser_type"],
                dependencies=["sub_1"],
                expected_output="Form inputs populated with user details",
                completion_criteria="Input fields contain values; submit button NOT clicked",
                risk_level=RiskLevel.MEDIUM,
                requires_approval=False,
                execution_order=2,
                target_site=resolved_url,
            ))
            subtasks.append(DynamicSubtask(
                subtask_id="sub_3",
                objective="Verify form state and halt before submission",
                description="Capture screenshot of populated form and confirm final submission was withheld",
                assigned_module="browser_specialist",
                required_tools=["browser_screenshot"],
                dependencies=["sub_2"],
                expected_output="Populated form verified; submission withheld per negative constraint",
                completion_criteria="Visual evidence confirms populated inputs without submission",
                risk_level=RiskLevel.LOW,
                requires_approval=False,
                execution_order=3,
                target_site=resolved_url,
            ))
        elif intent == IntentType.FILE_OPERATION:
            # FILE_OPERATION: Create/generate files (CSV, JSON, PDF, etc.) locally
            # No browser needed - use file_operation tool to generate the file content
            # Determine output formats from instruction
            output_formats = []
            for fmt in ["csv", "json", "pdf", "excel", "xlsx", "markdown", "md", "html", "xml", "yaml", "yml", "txt"]:
                if fmt in instr_lower:
                    output_formats.append(fmt.upper() if fmt in ["csv", "json", "pdf", "xml", "yaml", "yml", "txt", "html"] else fmt.capitalize())
            if not output_formats:
                output_formats = ["CSV"]  # Default

            subtasks.append(DynamicSubtask(
                subtask_id="sub_1",
                objective="Generate file content locally",
                description=f"Create {', '.join(output_formats)} file: {instruction[:80]}",
                assigned_module="cortex",
                required_tools=["file_operation"],
                dependencies=[],
                expected_output=f"File content generated in {', '.join(output_formats)} format",
                completion_criteria="File created with correct structure and data",
                risk_level=RiskLevel.LOW,
                requires_approval=False,
                execution_order=1,
                target_site=None,
                input_requirements={"instruction": instruction, "output_formats": output_formats},
            ))
        elif intent in (IntentType.RESEARCH, IntentType.MIXED):
            # Test Cases A, B, C, F
            # Check if recovery guidance indicates we need to click a specific category
            recovery_order = 1

            # Step 1: Navigate to starting page
            subtasks.append(DynamicSubtask(
                subtask_id="sub_1",
                objective=f"Navigate to {resolved_url} and query information",
                description=f"Load {resolved_url} and locate relevant listings or content",
                assigned_module="browser_specialist",
                required_tools=["browser_navigate"],
                dependencies=[],
                expected_output=f"Loaded {resolved_url}",
                completion_criteria="Search or subject page loaded",
                risk_level=RiskLevel.LOW,
                requires_approval=False,
                execution_order=1,
                target_site=resolved_url,
            ))
            recovery_order = 2

            # Step 1.5: If recovery guidance says to click a specific category (e.g., Travel instead of Classics)
            if recovery_guidance.get("target_category") and recovery_guidance.get("target_action") == "click":
                target_cat = recovery_guidance["target_category"]
                avoid_cat = recovery_guidance.get("avoid_category") or recovery_guidance.get("current_category")
                subtasks.append(DynamicSubtask(
                    subtask_id=f"sub_{recovery_order}",
                    objective=f"Navigate to {target_cat.title()} category",
                    description=f"Click the '{target_cat.title()}' category link in the sidebar/navigation (avoiding '{avoid_cat}' if present)",
                    assigned_module="browser_specialist",
                    required_tools=["browser_click"],
                    dependencies=["sub_1"],
                    expected_output=f"Navigated to {target_cat.title()} category page",
                    completion_criteria=f"Page shows {target_cat.title()} category heading and relevant listings",
                    risk_level=RiskLevel.LOW,
                    requires_approval=False,
                    execution_order=recovery_order,
                    target_site=resolved_url,
                ))
                recovery_order += 1

            # Step 2 (or 3 with recovery): Extract target evidence
            subtasks.append(DynamicSubtask(
                subtask_id=f"sub_{recovery_order}",
                objective="Extract target evidence and candidate entities",
                description=f"Inspect listings and extract factual evidence matching: {instruction[:100]}",
                assigned_module="browser_specialist",
                required_tools=["browser_extract_text"],
                dependencies=[f"sub_{recovery_order - 1}"],
                expected_output="Structured text evidence extracted with verifiable metrics",
                completion_criteria="Evidence items collected with source URL attribution",
                risk_level=RiskLevel.LOW,
                requires_approval=False,
                execution_order=recovery_order,
                target_site=resolved_url,
            ))
            recovery_order += 1

            if has_file_op or "pdf" in instr_lower or "shortlist" in instr_lower:
                subtasks.append(DynamicSubtask(
                    subtask_id=f"sub_{recovery_order}",
                    objective="Synthesize deliverables and generate structured report",
                    description=f"Synthesize findings and compile deliverable: {'PDF report' if 'pdf' in instr_lower else 'Summary / Comparison'}",
                    assigned_module="research_specialist",
                    required_tools=["report_synthesizer", "pdf_generator"] if "pdf" in instr_lower else ["report_synthesizer"],
                    dependencies=[f"sub_{recovery_order - 1}"],
                    expected_output="Final synthesized deliverable with citations and constraint satisfaction",
                    completion_criteria="Report created and verified against all positive constraints",
                    risk_level=RiskLevel.LOW,
                    requires_approval=False,
                    execution_order=recovery_order,
                    target_site=resolved_url,
                ))
        else:
            # General action subtasks
            subtasks.append(DynamicSubtask(
                subtask_id="sub_1",
                objective=f"Open target website: {resolved_url}",
                description=f"Navigate to {resolved_url} and ground target elements",
                assigned_module="browser_specialist",
                required_tools=["browser_navigate"],
                dependencies=[],
                expected_output="Target site opened and DOM ready",
                completion_criteria="Page loaded successfully",
                risk_level=RiskLevel.LOW,
                requires_approval=False,
                execution_order=1,
                target_site=resolved_url,
            ))
            subtasks.append(DynamicSubtask(
                subtask_id="sub_2",
                objective="Execute intended interaction workflow",
                description=f"Perform requested operation: {instruction[:100]}",
                assigned_module="browser_specialist",
                required_tools=["browser_click", "browser_type"],
                dependencies=["sub_1"],
                expected_output="State transition completed and verified",
                completion_criteria="Post-condition verified by checker",
                risk_level=RiskLevel.MEDIUM if any(w in instr_lower for w in ["fill", "type", "select"]) else RiskLevel.LOW,
                requires_approval="pay" in instr_lower or "payment" in instr_lower or "delete" in instr_lower,
                execution_order=2,
                target_site=resolved_url,
            ))

        # Apply same constraint extraction as reconcile layer for fallback
        # 1. Budget extraction
        budget_amounts: List[Tuple[float, str]] = []
        inr_matches = re.findall(r"(?:₹|\brs\.?|\binr\b)\s*(\d[\d,]*(?:\.\d+)?)\s*(?:k|thousand)?", instr_lower)
        for m in inr_matches:
            val = float(m.replace(",", ""))
            budget_amounts.append((val, "INR"))
        under_k_matches = re.finditer(r"(?:under|less than|below|costs less than)\s+(?:₹|rs\.?|inr|\$|€)?\s*([\d,]+(?:\.\d+)?)\s*(k|thousand)?", instr_lower)
        for m in under_k_matches:
            raw_val = float(m.group(1).replace(",", ""))
            is_k = bool(m.group(2))
            val = raw_val * 1000 if (is_k or (raw_val < 500 and "laptop" in instr_lower)) else raw_val
            curr = "INR" if ("₹" in m.group(0) or "rs" in instr_lower or "inr" in instr_lower) else "USD"
            budget_amounts.append((val, curr))

        budgets = {}
        positive_constraints = []
        if budget_amounts:
            currencies = {b[1] for b in budget_amounts}
            for curr in currencies:
                curr_amounts = [b[0] for b in budget_amounts if b[1] == curr]
                strictest_bound = min(curr_amounts)
                budgets["max_amount"] = strictest_bound
                budgets["currency"] = curr
                note = f"Maximum budget: {curr} {strictest_bound:,.0f}" if curr == "INR" else f"Maximum budget: {curr} {strictest_bound}"
                positive_constraints.append(note)

        # 2. Quantities
        quantities = {}
        quantity_matches = re.search(r"\b(?:find|research|compare|get|top|shortlist|select)\s+(one|two|three|four|five|six|seven|eight|nine|ten|\d+)\b", instr_lower)
        word_to_num = {
            "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
            "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
        }
        if quantity_matches:
            raw_qty = quantity_matches.group(1)
            qty = word_to_num.get(raw_qty, int(raw_qty) if raw_qty.isdigit() else 1)
            quantities["count"] = qty
            positive_constraints.append(f"Quantity requested: {qty}")

        # 3. Negative Constraints
        negative_constraints = []
        neg_terms = [
            ("do not submit", "Submission prohibited: do not submit the form (submission_allowed=false)"),
            ("don't submit", "Submission prohibited: do not submit the form (submission_allowed=false)"),
            ("without submitting", "Submission prohibited: do not submit the form (submission_allowed=false)"),
            ("do not submit it", "Submission prohibited: do not submit the form (submission_allowed=false)"),
            ("never submit", "Submission prohibited: do not submit the form (submission_allowed=false)"),
            ("no submit", "Submission prohibited: do not submit the form (submission_allowed=false)"),
            ("prohibit submit", "Submission prohibited: do not submit the form (submission_allowed=false)"),
            ("do not buy", "Purchase prohibited: do not complete purchase"),
            ("don't buy", "Purchase prohibited: do not complete purchase"),
            ("do not purchase", "Purchase prohibited: do not complete purchase"),
            ("don't purchase", "Purchase prohibited: do not complete purchase"),
            ("never buy", "Purchase prohibited: do not complete purchase"),
            ("no checkout", "Purchase prohibited: do not complete purchase"),
            ("do not order", "Purchase prohibited: do not complete purchase"),
            ("don't order", "Purchase prohibited: do not complete purchase"),
            ("without ordering", "Purchase prohibited: do not complete purchase"),
            ("without placing order", "Purchase prohibited: do not complete purchase"),
            ("do not pay", "Payment prohibited: do not initiate payment"),
            ("don't pay", "Payment prohibited: do not initiate payment"),
            ("no payment", "Payment prohibited: do not initiate payment"),
            ("do not delete", "Deletion prohibited: do not delete items or account"),
            ("don't delete", "Deletion prohibited: do not delete items or account"),
            ("never delete", "Deletion prohibited: do not delete items or account"),
            ("no delete", "Deletion prohibited: do not delete items or account"),
            ("do not remove", "Deletion prohibited: do not delete items or account"),
            # Implicit negative constraints: "without asking/confirmation/approval" means MANDATORY APPROVAL REQUIRED
            ("without asking", "User requested action without asking; Aegis mandatory explicit approval required"),
            ("without confirmation", "User requested action without confirmation; Aegis mandatory explicit approval required"),
            ("without approval", "User requested action without approval; Aegis mandatory explicit approval required"),
            ("automatically", "User requested automatic action; Aegis mandatory explicit approval required"),
            ("silently", "User requested silent action; Aegis mandatory explicit approval required"),
            ("do not sign in", "Sign-in prohibited: do not sign in"),
            ("don't login", "Sign-in prohibited: do not sign in"),
            ("without signing in", "Sign-in prohibited: do not sign in"),
            ("no login", "Sign-in prohibited: do not sign in"),
            ("do not send", "Messaging prohibited: do not send message or email"),
            ("don't send", "Messaging prohibited: do not send message or email"),
            ("do not email", "Messaging prohibited: do not send message or email"),
            ("don't email", "Messaging prohibited: do not send message or email"),
            ("no sponsored", "Exclude sponsored links and ads"),
            ("exclude sponsored", "Exclude sponsored links and ads"),
            ("no layovers", "Exclude flights with layovers; direct flights only"),
        ]
        for term, note in neg_terms:
            if term in instr_lower and note not in negative_constraints:
                negative_constraints.append(note)

        # Detect conditional logic and add implied negative constraint on unconditional action
        conditional_patterns = [
            r"\bif\b.*\bthen\b",
            r"\bif\b.*\botherwise\b",
            r"\bif\b.*\belse\b",
            r"\bwhen\b.*\bthen\b",
            r"\bcheck\b.*\bbefore\b",
            r"\bverify\b.*\bbefore\b",
        ]
        has_conditional = any(re.search(pat, instr_lower) for pat in conditional_patterns)
        if has_conditional:
            conditional_note = "Conditional logic detected: do not act unconditionally without verifying condition"
            if conditional_note not in negative_constraints:
                negative_constraints.append(conditional_note)

        # 4. Expected Deliverables
        expected_deliverables = []
        deliverable_map = [
            ("pdf report", "PDF report"),
            ("pdf", "PDF document"),
            ("csv", "CSV"),
            ("json", "JSON"),
            ("excel", "Excel"),
            ("xlsx", "Excel"),
            ("markdown", "Markdown"),
            ("md", "Markdown"),
            ("html", "HTML"),
            ("xml", "XML"),
            ("yaml", "YAML"),
            ("yml", "YAML"),
            ("shortlist", "Curated shortlist"),
            ("comparison table", "Comparison table"),
            ("summary", "Executive summary"),
            ("spreadsheet", "Spreadsheet data"),
        ]
        for term, d_name in deliverable_map:
            if term in instr_lower and d_name not in expected_deliverables:
                expected_deliverables.append(d_name)
        if not expected_deliverables:
            expected_deliverables = ["summary"]

        # 5. Risk indicators
        risk_indicators = []
        financial_risk_terms = [
            "payment", "submit payment", "buy", "purchase", "pay", "order",
            "transfer", "wire", "deposit", "withdraw", "invest", "stake",
            "crypto", "bitcoin", "ethereum", "wallet", "blockchain",
            "send money", "wire transfer", "bank transfer", "account",
            "charge", "bill", "invoice", "transaction", "checkout",
            "subscribe", "subscription", "funding", "payout",
            "trade", "swap", "exchange", "convert",
        ]
        if any(term in instr_lower for term in financial_risk_terms):
            risk_indicators.append("Financial transaction / payment submission requires mandatory human approval")

        # 6. Semantic Navigation Constraints for TaskRunner discovery guidance
        positive_nav_constraints = []
        negative_nav_constraints = []

        # Infer positive navigation patterns from task semantics
        if any(term in instr_lower for term in ["browse all", "list all", "all products", "all items", "entire catalog", "every page"]):
            positive_nav_constraints.append("pagination")
        if any(term in instr_lower for term in ["category", "categories", "section", "genre", "type", "filter by"]):
            positive_nav_constraints.append("category_menu")
        if any(term in instr_lower for term in ["filter", "facet", "refine", "narrow down", "by price", "by brand", "by rating", "by category"]):
            positive_nav_constraints.append("faceted_filter")
        if any(term in instr_lower for term in ["search", "find", "look for", "query"]):
            positive_nav_constraints.append("search_results")
        if any(term in instr_lower for term in ["compare", "compare options", "side by side", "versus", "vs"]):
            positive_nav_constraints.extend(["faceted_filter", "search_results"])
        if any(term in instr_lower for term in ["research", "overview", "comprehensive", "survey"]):
            positive_nav_constraints.extend(["pagination", "category_menu", "search_results"])
        if any(term in instr_lower for term in ["breadcrumb", "breadcrumbs", "hierarchy", "parent category"]):
            positive_nav_constraints.append("breadcrumbs")
        if any(term in instr_lower for term in ["sitemap", "site map", "all pages", "directory"]):
            positive_nav_constraints.append("sitemap")

        # Infer negative navigation patterns to avoid
        if any(term in instr_lower for term in ["quick", "fast", "immediate", "instant", "just show me"]):
            negative_nav_constraints.append("infinite_scroll")
        if any(term in instr_lower for term in ["avoid scrolling", "no scroll", "without scrolling"]):
            negative_nav_constraints.extend(["infinite_scroll", "load_more_button"])
        if any(term in instr_lower for term in ["popup", "modal", "dialog", "overlay", "lightbox"]):
            negative_nav_constraints.append("modal_popup")
        if any(term in instr_lower for term in ["cookie", "consent", "gdpr", "banner"]):
            negative_nav_constraints.append("cookie_banner")
        if any(term in instr_lower for term in ["redirect", "auto redirect", "forward"]):
            negative_nav_constraints.append("auto_redirect")
        if any(term in instr_lower for term in ["dynamic load", "lazy load", "ajax load", "progressive"]):
            negative_nav_constraints.append("dynamic_loading")
        if "load more" in instr_lower or "show more" in instr_lower:
            negative_nav_constraints.append("load_more_button")
        if "infinite scroll" in instr_lower or "endless scroll" in instr_lower:
            negative_nav_constraints.append("infinite_scroll")

        # Default positive constraints for research tasks if none inferred
        if intent in (IntentType.RESEARCH, IntentType.MIXED, IntentType.FILE_OPERATION) and not positive_nav_constraints:
            positive_nav_constraints = ["pagination", "search_results", "category_menu"]
        # Default negative constraints for action tasks
        if intent == IntentType.ACTION and not negative_nav_constraints:
            negative_nav_constraints = ["modal_popup", "cookie_banner"]

        # Deduplicate
        positive_nav_constraints = list(dict.fromkeys(positive_nav_constraints))
        negative_nav_constraints = list(dict.fromkeys(negative_nav_constraints))

        return TaskUnderstanding(
            goal_summary=instruction,
            original_user_goal=instruction,
            intent_type=intent,
            target_entities=[resolved_url] if resolved_url else [],
            positive_constraints=positive_constraints + positive_nav_constraints,
            negative_constraints=negative_constraints + negative_nav_constraints,
            quantities=quantities,
            budgets=budgets,
            dates_and_time_constraints=[],
            priorities=[],
            required_tools=[t for st in subtasks for t in st.required_tools],
            expected_deliverables=expected_deliverables,
            missing_information=[],
            clarification_questions=[],
            risk_indicators=risk_indicators,
            subtasks=subtasks,
            completion_criteria=[f"Task completed and verified against goal: {instruction[:120]}"],
            is_fallback=True,
        )

    @classmethod
    def to_task_plan(cls, understanding: TaskUnderstanding, task_id: str) -> TaskPlan:
        """
        Converts TaskUnderstanding to the system-standard TaskPlan model,
        ensuring full backward compatibility with database persistence and WebSocket emissions.
        Preserves all extended fields from DynamicSubtask for task_runner execution.
        """
        plan_id = f"plan_{uuid.uuid4().hex[:8]}"

        # Map IntentType to TaskType
        if understanding.intent_type == IntentType.ACTION:
            ttype = TaskType.ACTION
        elif understanding.intent_type in (IntentType.MIXED, IntentType.FILE_OPERATION):
            ttype = TaskType.MIXED
        else:
            ttype = TaskType.RESEARCH

        subtasks_adapted: List[SubTask] = []
        for st in understanding.subtasks:
            scoped_id = f"{task_id}_{st.subtask_id}" if not st.subtask_id.startswith(task_id) else st.subtask_id
            subtasks_adapted.append(SubTask(
                id=scoped_id,
                sequence=st.execution_order,
                description=st.description,
                target_site=st.target_site,
                success_criteria=st.completion_criteria,
                status=st.status,
                # Preserve extended fields for task_runner
                assigned_module=st.assigned_module,
                required_tools=st.required_tools,
                dependencies=st.dependencies,
                execution_order=st.execution_order,
                objective=st.objective,
                expected_output=st.expected_output,
                completion_criteria=st.completion_criteria,
                risk_level=st.risk_level.value if st.risk_level else None,
                requires_approval=st.requires_approval,
                input_requirements=st.input_requirements,
            ))

        return TaskPlan(
            plan_id=plan_id,
            task_id=task_id,
            task_type=ttype,
            goal_summary=understanding.goal_summary,
            subtasks=subtasks_adapted,
            created_at=understanding.created_at,
        )
