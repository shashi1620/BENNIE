import asyncio
import json
import os
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.core.config import settings
from backend.database.db import get_db_connection, init_db
from backend.database.repository import TaskRepository
from backend.execution.browser import BrowserManager
from backend.models.provider import APIModelProvider, LocalHeuristicProvider
from backend.models.router import ModelRouter
from backend.orchestration.task_runner import TaskRunner
from backend.schemas.enums import TaskType
from training.evaluation.evaluator import ModelOptimizationEvaluator
from training.evaluation.phase8_5_cases import build_phase8_5_cases, verify_no_train_leakage


async def check_preserved_records():
    async with get_db_connection() as db:
        out = {}
        for tid in ("books_bench_8d39db", "books_rerun_da1804"):
            async with db.execute("SELECT id, status, result_summary FROM tasks WHERE id = ?", (tid,)) as cur:
                row = await cur.fetchone()
            async with db.execute("SELECT COUNT(*) FROM evidence WHERE task_id = ?", (tid,)) as cur2:
                ecnt = (await cur2.fetchone())[0]
            out[tid] = {"exists": row is not None, "status": row[1] if row else None, "evidence_count": ecnt}
        return out


async def main():
    await init_db()
    preserved = await check_preserved_records()
    print("=== PRESERVED RECORDS ===")
    print(json.dumps(preserved, indent=2))

    cases = build_phase8_5_cases()
    leak_info = verify_no_train_leakage(cases)
    print("=== LEAKAGE CHECK ===")
    print(json.dumps(leak_info, indent=2))

    api_base = os.getenv("BENNIE_API_BASE", "http://127.0.0.1:11434/v1")
    model_name = os.getenv("BENNIE_MODEL_NAME", "qwen2.5:3b")

    qwen = APIModelProvider(api_base=api_base, model_name=model_name)
    heuristic = LocalHeuristicProvider()
    router = ModelRouter(primary=qwen, fallback=heuristic, policy="auto", circuit_failure_threshold=2)

    print("Evaluating LocalHeuristicProvider on 54 examples...")
    rep_heur = await ModelOptimizationEvaluator.evaluate_provider(heuristic, "LocalHeuristicProvider", cases=cases)

    print(f"Evaluating {model_name} on 54 examples via {api_base}...")
    rep_qwen = await ModelOptimizationEvaluator.evaluate_provider(qwen, f"Ollama({model_name})", cases=cases)

    print("Evaluating ModelRouter(auto: qwen2.5:3b + heuristic fallback) on 54 examples...")
    rep_router = await ModelOptimizationEvaluator.evaluate_provider(router, "ModelRouter(auto)", cases=cases)
    router_stats = router.get_status()

    # Real browser + real qwen2.5:3b Books to Scrape Travel task with GoalIntegrityEvaluator
    live_tid = f"books_p85_{uuid.uuid4().hex[:6]}"
    live_instr = "Navigate to https://books.toscrape.com, open the Travel category, and extract two book titles and prices."
    await TaskRepository.create_task(live_tid, live_instr, live_instr, TaskType.RESEARCH)
    runner = TaskRunner(
        task_id=live_tid,
        instruction=live_instr,
        target_url="https://books.toscrape.com/",
    )
    runner.model_provider = ModelRouter(
        primary=APIModelProvider(api_base=api_base, model_name=model_name),
        fallback=LocalHeuristicProvider(),
        policy="auto",
    )
    orig_max = settings.max_steps_per_task
    settings.max_steps_per_task = 10
    try:
        print(f"Running live Books to Scrape Travel task {live_tid}...")
        await asyncio.wait_for(runner.run(), timeout=180.0)
    finally:
        settings.max_steps_per_task = orig_max
        await BrowserManager.get_instance().close()

    live_task = await TaskRepository.get_task(live_tid)
    live_report = {
        "task_id": live_tid,
        "status": live_task.status.value if live_task else "MISSING",
        "result_summary": live_task.result_summary if live_task else None,
        "error_message": live_task.error_message if live_task else None,
        "steps": [
            {
                "seq": s.sequence,
                "action": s.action_type,
                "status": s.status,
                "verification": s.verification_status,
                "actual": s.actual_result[:140] if s.actual_result else "",
            }
            for s in (live_task.steps if live_task else [])
        ],
        "evidence": [
            {"id": e.id, "url": e.source_url, "title": e.source_title, "snippet": e.content[:180]}
            for e in (live_task.evidence if live_task else [])
        ],
        "goal_evaluation": runner.metrics.get("goal_evaluation"),
        "metrics": runner.metrics,
    }

    payload = {
        "preserved_records": preserved,
        "leakage_check": leak_info,
        "routing_evaluation": {
            "heuristic": rep_heur.model_dump(),
            "qwen2_5_3b": rep_qwen.model_dump(),
            "router_auto": rep_router.model_dump(),
            "router_status": router_stats,
        },
        "live_books_travel_task": live_report,
    }
    out_path = Path(__file__).resolve().parents[1] / "data" / "phase8_5_eval_results.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Wrote evaluation results to {out_path}")
    print(json.dumps({
        "heuristic": {
            "schema": rep_heur.schema_validity_rate,
            "invalid_rate": rep_heur.invalid_action_rate,
            "action_acc": rep_heur.action_accuracy,
            "target_acc": rep_heur.target_grounding_accuracy,
            "avg_ms": rep_heur.avg_latency_ms,
        },
        "qwen2_5_3b": {
            "schema": rep_qwen.schema_validity_rate,
            "invalid_rate": rep_qwen.invalid_action_rate,
            "action_acc": rep_qwen.action_accuracy,
            "target_acc": rep_qwen.target_grounding_accuracy,
            "avg_ms": rep_qwen.avg_latency_ms,
            "p95_ms": rep_qwen.p95_latency_ms,
            "failures_count": len(rep_qwen.failures),
        },
        "router_auto": {
            "schema": rep_router.schema_validity_rate,
            "invalid_rate": rep_router.invalid_action_rate,
            "action_acc": rep_router.action_accuracy,
            "target_acc": rep_router.target_grounding_accuracy,
            "avg_ms": rep_router.avg_latency_ms,
            "p95_ms": rep_router.p95_latency_ms,
            "router_stats": router_stats,
        },
        "live_task": {
            "task_id": live_tid,
            "status": live_report["status"],
            "goal_eval": live_report["goal_evaluation"],
            "evidence_urls": [e["url"] for e in live_report["evidence"]],
        },
    }, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
