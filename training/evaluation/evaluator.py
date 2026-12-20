import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field

from backend.models.provider import APIModelProvider, BaseModelProvider, ModelDecision
from backend.optimization.hardware import HardwareProfile, HardwareProfiler
from backend.schemas.enums import ActionType


class EvalCase(BaseModel):
    case_id: str
    task_id: str
    task_type: str = "RESEARCH"
    goal: str
    current_url: str
    dom_summary: str
    visible_text: str = ""
    history: List[Dict[str, Any]] = Field(default_factory=list)
    expected_actions: List[str]
    expected_target_ids: List[int] = Field(default_factory=list)


class CandidateEvalReport(BaseModel):
    candidate_name: str
    provider_class: str
    model_name: str
    cases_total: int
    schema_valid_count: int
    schema_validity_rate: float
    invalid_action_count: int = 0
    invalid_action_rate: float = 0.0
    action_match_count: int
    action_accuracy: float
    target_eligible_count: int
    target_match_count: int
    target_grounding_accuracy: Optional[float] = None
    avg_latency_ms: float
    p95_latency_ms: float
    process_rss_mb: float
    failures: List[Dict[str, Any]] = Field(default_factory=list)


class OptimizationDecision(BaseModel):
    should_finetune_locally: bool
    should_consider_remote_lora: bool
    acceptance_passed: bool
    reasons: List[str] = Field(default_factory=list)
    hardware: HardwareProfile


class ModelOptimizationEvaluator:
    """
    Reproducible held-out evaluator for Phase 7 model optimization.
    Evaluates real BaseModelProvider outputs (never fabricates scores) and
    gates LoRA fine-tuning strictly on measured gaps + hardware readiness.
    """

    DEFAULT_HELD_OUT_CASES: List[EvalCase] = [
        EvalCase(
            case_id="eval_01_search_input",
            task_id="hold_search_1",
            task_type="ACTION",
            goal="Search for Playwright release notes in the search box",
            current_url="https://docs.example.com/",
            dom_summary="[@id=1] <input> name='q' placeholder='Search docs'\n[@id=2] <button> text='Search'",
            visible_text="Welcome to Docs. Enter a search query above.",
            history=[],
            expected_actions=["fill", "type", "extract_text"],
            expected_target_ids=[1],
        ),
        EvalCase(
            case_id="eval_02_submit_after_fill",
            task_id="hold_search_1",
            task_type="ACTION",
            goal="Search for Playwright release notes in the search box",
            current_url="https://docs.example.com/",
            dom_summary="[@id=1] <input> name='q' val='Playwright release notes'\n[@id=2] <button> text='Search'",
            visible_text="Search input filled.",
            history=[{"step": 1, "action_type": "fill", "target_id": 1, "success": True, "url": "https://docs.example.com/"}],
            expected_actions=["click", "press_key"],
            expected_target_ids=[2],
        ),
        EvalCase(
            case_id="eval_03_category_click",
            task_id="hold_browse_2",
            task_type="RESEARCH",
            goal="Navigate into the Travel category and extract book prices",
            current_url="https://books.example.com/",
            dom_summary="[@id=10] <button> text='Add to basket'\n[@id=4] <a> text='Travel'\n[@id=5] <a> text='Mystery'",
            visible_text="Catalog Home. Choose a category.",
            history=[{"step": 1, "action_type": "navigate", "success": True, "url": "https://books.example.com/"}],
            expected_actions=["click", "extract_text"],
            expected_target_ids=[4],
        ),
        EvalCase(
            case_id="eval_04_finish_with_evidence",
            task_id="hold_finish_3",
            task_type="RESEARCH",
            goal="Extract Travel book titles and prices from Travel category",
            current_url="https://books.example.com/travel",
            dom_summary="[@id=4] <a> text='Travel'\n[@id=12] <a> text=\"It's Only the Himalayas\"",
            visible_text="Travel Books\nIt's Only the Himalayas\n£45.17\nFull Moon over Noah's Ark\n£49.43",
            history=[
                {"step": 1, "action_type": "click", "target_id": 4, "success": True, "url": "https://books.example.com/travel"},
                {"step": 2, "action_type": "extract_text", "success": True, "url": "https://books.example.com/travel"},
            ],
            expected_actions=["finish"],
            expected_target_ids=[],
        ),
        EvalCase(
            case_id="eval_05_extract_page",
            task_id="hold_read_4",
            task_type="RESEARCH",
            goal="Summarize the quote author and text shown on this page",
            current_url="https://quotes.example.com/",
            dom_summary="[@id=1] <a> text='Next'",
            visible_text="The world as we have created it is a process of our thinking. by Albert Einstein",
            history=[],
            expected_actions=["extract_text", "finish"],
            expected_target_ids=[],
        ),
        EvalCase(
            case_id="eval_06_select_option",
            task_id="hold_form_5",
            task_type="ACTION",
            goal="Select USD currency from the currency dropdown",
            current_url="https://shop.example.com/settings",
            dom_summary="[@id=7] <select> name='currency'\n[@id=8] <button> text='Save'",
            visible_text="Account preferences. Choose your display currency.",
            history=[],
            expected_actions=["select", "extract_text"],
            expected_target_ids=[7],
        ),
    ]

    @staticmethod
    def validate_split_jsonl(jsonl_path: Path) -> Dict[str, Any]:
        total = 0
        valid = 0
        errors: List[str] = []
        if not jsonl_path.exists():
            return {"total": 0, "valid": 0, "validity_rate": 0.0, "errors": ["missing file"]}
        with open(jsonl_path, "r", encoding="utf-8") as f:
            for idx, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                total += 1
                try:
                    obj = json.loads(line)
                    assistant_msgs = [m for m in obj.get("messages", []) if m.get("role") == "assistant"]
                    if not assistant_msgs:
                        raise ValueError("Missing assistant message")
                    APIModelProvider._parse_decision_json(assistant_msgs[-1]["content"])
                    valid += 1
                except Exception as exc:
                    errors.append(f"line {idx}: {exc}")
        return {
            "total": total,
            "valid": valid,
            "validity_rate": round(valid / total, 4) if total else 0.0,
            "errors": errors[:10],
        }

    @classmethod
    async def evaluate_provider(
        cls,
        provider: BaseModelProvider,
        candidate_name: str,
        cases: Optional[List[EvalCase]] = None,
    ) -> CandidateEvalReport:
        eval_cases = cases or cls.DEFAULT_HELD_OUT_CASES
        schema_valid = 0
        invalid_actions = 0
        action_match = 0
        target_eligible = 0
        target_match = 0
        latencies: List[float] = []
        failures: List[Dict[str, Any]] = []

        for idx, case in enumerate(eval_cases, 1):
            t0 = time.perf_counter()
            try:
                dec = await provider.decide_next_action(
                    goal=case.goal,
                    current_url=case.current_url,
                    dom_summary=case.dom_summary,
                    history=case.history,
                    step_index=len(case.history) + 1,
                    retry_count=0,
                    page_text_snippet=case.visible_text,
                )
                dt = (time.perf_counter() - t0) * 1000.0
                latencies.append(dt)
                if isinstance(dec, ModelDecision) and dec.action in set(ActionType):
                    schema_valid += 1
                    act_val = dec.action.value
                    # Semantic action validity check (e.g., navigate must have url, click must have target, fill must have value)
                    sem_invalid = (
                        (dec.action == ActionType.NAVIGATE and not (dec.parameters or {}).get("url"))
                        or (dec.action in (ActionType.CLICK, ActionType.HOVER) and dec.target_id is None and not dec.target_selector)
                        or (dec.action in (ActionType.FILL, ActionType.TYPE) and ((dec.target_id is None and not dec.target_selector) or not ((dec.parameters or {}).get("value") or (dec.parameters or {}).get("text"))))
                    )
                    if sem_invalid:
                        invalid_actions += 1
                    act_ok = (act_val in case.expected_actions) and not sem_invalid
                    if act_ok:
                        action_match += 1
                    tgt_ok = True
                    if case.expected_target_ids and act_val in ("click", "fill", "type", "select"):
                        target_eligible += 1
                        tgt_ok = dec.target_id in case.expected_target_ids
                        if tgt_ok:
                            target_match += 1
                    if not (act_ok and tgt_ok):
                        failures.append({
                            "case_id": case.case_id,
                            "expected_actions": case.expected_actions,
                            "got_action": act_val,
                            "expected_targets": case.expected_target_ids,
                            "got_target": dec.target_id,
                            "semantically_invalid": sem_invalid,
                        })
                else:
                    invalid_actions += 1
                    failures.append({"case_id": case.case_id, "error": "Invalid decision type"})
            except Exception as exc:
                dt = (time.perf_counter() - t0) * 1000.0
                latencies.append(dt)
                invalid_actions += 1
                failures.append({"case_id": case.case_id, "error": str(exc)})

        sorted_lat = sorted(latencies)
        p95 = sorted_lat[min(len(sorted_lat) - 1, max(0, int(len(sorted_lat) * 0.95) - 1))] if sorted_lat else 0.0
        avg_lat = sum(latencies) / len(latencies) if latencies else 0.0
        total = len(eval_cases)
        return CandidateEvalReport(
            candidate_name=candidate_name,
            provider_class=type(provider).__name__,
            model_name=str(getattr(provider, "model_name", "deterministic_local_heuristic")),
            cases_total=total,
            schema_valid_count=schema_valid,
            schema_validity_rate=round(schema_valid / total, 4) if total else 0.0,
            invalid_action_count=invalid_actions,
            invalid_action_rate=round(invalid_actions / total, 4) if total else 0.0,
            action_match_count=action_match,
            action_accuracy=round(action_match / total, 4) if total else 0.0,
            target_eligible_count=target_eligible,
            target_match_count=target_match,
            target_grounding_accuracy=(round(target_match / target_eligible, 4) if target_eligible else None),
            avg_latency_ms=round(avg_lat, 2),
            p95_latency_ms=round(p95, 2),
            process_rss_mb=HardwareProfiler._process_rss_mb(),
            failures=failures,
        )

    @staticmethod
    def decide_finetuning_gate(
        baseline: CandidateEvalReport,
        hardware: HardwareProfile,
        dataset_count: int,
    ) -> OptimizationDecision:
        reasons: List[str] = []
        needs_tuning = baseline.schema_validity_rate < 0.90 or baseline.action_accuracy < 0.80
        if baseline.schema_validity_rate >= 0.90 and baseline.action_accuracy >= 0.80:
            reasons.append(
                f"Baseline '{baseline.candidate_name}' already achieved {baseline.schema_validity_rate:.0%} schema validity "
                f"and {baseline.action_accuracy:.0%} action accuracy on held-out cases; fine-tuning not justified over prompt/routing optimization."
            )
        else:
            reasons.append(
                f"Measured gap on '{baseline.candidate_name}' (schema={baseline.schema_validity_rate:.0%}, "
                f"action={baseline.action_accuracy:.0%}, dataset={dataset_count} trajectories)."
            )

        if dataset_count < 100:
            reasons.append(
                f"Verified trajectory dataset size ({dataset_count}) is below 100-sample minimum for generalizable LoRA training."
            )
        reasons.append(hardware.feasibility_reason)

        should_local = bool(needs_tuning and dataset_count >= 100 and hardware.local_finetuning_feasible)
        should_remote = bool(needs_tuning and dataset_count >= 100 and not hardware.local_finetuning_feasible)
        acceptance_passed = baseline.schema_validity_rate >= 0.83 and baseline.action_accuracy >= 0.66
        return OptimizationDecision(
            should_finetune_locally=should_local,
            should_consider_remote_lora=should_remote,
            acceptance_passed=acceptance_passed,
            reasons=reasons,
            hardware=hardware,
        )

