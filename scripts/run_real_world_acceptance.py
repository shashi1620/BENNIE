import argparse
import asyncio
import json
import os
import shutil
import time
import uuid
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.database.db import get_db_connection, init_db
from backend.database.repository import TaskRepository
from backend.execution.browser import BrowserManager
from backend.execution.primitives import BrowserPrimitives
from backend.models.router import get_routed_model_provider
from backend.orchestration.task_runner import TaskRunner
from backend.schemas.enums import TaskStatus, TaskType
from backend.verification.goal_integrity import GoalIntegrityEvaluator


SCREENSHOTS_DIR = ROOT / "docs" / "real_world_acceptance" / "screenshots"
TRACES_DIR = ROOT / "docs" / "real_world_acceptance" / "action_traces"


def _check_bot_block(url: str, title: str, text: str) -> Optional[str]:
    low_text = (text or "").lower()
    low_title = (title or "").lower()
    low_url = (url or "").lower()
    indicators = [
        ("cloudflare", "Cloudflare security / challenge gate"),
        ("captcha", "CAPTCHA verification challenge"),
        ("robot", "Bot detection gate"),
        ("access denied", "Access Denied / 403 Forbidden"),
        ("perimeterx", "PerimeterX bot detection"),
        ("consent.google", "Google cookie consent wall"),
        ("sorry/index", "Google automated query block"),
        ("just a moment", "Cloudflare interstitial"),
        ("security check", "Security verification challenge"),
    ]
    for pattern, label in indicators:
        if pattern in low_title or pattern in low_url or pattern in low_text[:500]:
            return label
    return None


async def run_scenario(scenario_idx: int, name: str, instruction: str, target_url: str) -> Dict[str, Any]:
    base_id = f"rw_{scenario_idx}_{name}"
    existing = await TaskRepository.get_task(base_id)
    if existing:
        task_id = f"{base_id}_{uuid.uuid4().hex[:6]}"
    else:
        task_id = base_id

    print(f"\n=================================================================")
    print(f"[{scenario_idx}] STARTING REAL-WORLD TASK: {task_id}")
    print(f"Instruction: {instruction}")
    print(f"Target URL:  {target_url}")
    print(f"=================================================================")

    bm = BrowserManager.get_instance()
    before_shot = SCREENSHOTS_DIR / f"{task_id}_before.png"
    after_shot = SCREENSHOTS_DIR / f"{task_id}_after.png"

    timeout_stage: Optional[str] = None
    runner_error: Optional[str] = None
    nav_duration: float = 0.0
    t_start = time.perf_counter()

    # Stage 1: Pre-capture initial page screenshot before agent interaction (bounded 30s timeout)
    try:
        async def _pre_nav():
            nonlocal nav_duration
            p = await bm.get_page(session_id=task_id)
            t_nav_start = time.perf_counter()
            nav_res = await BrowserPrimitives.navigate(p, target_url)
            nav_duration = round(time.perf_counter() - t_nav_start, 2)
            await p.screenshot(path=str(before_shot))
            return nav_res

        await asyncio.wait_for(_pre_nav(), timeout=30.0)
    except asyncio.TimeoutError:
        timeout_stage = "pre_navigation"
        runner_error = "Initial navigation/screenshot timed out after 30s"
        print(f"Pre-navigation timeout on {task_id}")
    except Exception as e:
        print(f"Initial navigation/screenshot note: {e}")

    # Stage 2: Create task in SQLite and run through TaskRunner & ModelRouter (bounded 90s timeout)
    await TaskRepository.create_task(task_id, instruction, instruction, TaskType.RESEARCH)
    runner = TaskRunner(task_id=task_id, instruction=instruction, target_url=target_url)

    if not timeout_stage:
        try:
            await asyncio.wait_for(runner.run(), timeout=90.0)
        except asyncio.TimeoutError:
            timeout_stage = "runner_execution"
            runner_error = "Task timed out after 90 seconds in runner execution"
            print(f"TaskRunner timeout on {task_id}")
        except Exception as exc:
            runner_error = str(exc)
            print(f"TaskRunner error on {task_id}: {exc}")

    t_duration = round(time.perf_counter() - t_start, 2)

    # Stage 3: Retrieve final page state and final screenshot from runner
    final_url = getattr(runner, "final_url", None) or target_url
    final_title = getattr(runner, "final_title", "")
    final_body = getattr(runner, "final_body", "")

    last_shot = getattr(runner, "last_screenshot_path", None)
    if last_shot and os.path.exists(last_shot):
        try:
            shutil.copy2(last_shot, str(after_shot))
        except Exception as e:
            print(f"Error copying final screenshot: {e}")
    else:
        try:
            async def _final_capture():
                nonlocal final_url, final_title, final_body
                if task_id in bm._pages:
                    page = await bm.get_page(session_id=task_id)
                    final_url = page.url or final_url
                    final_title = await page.title() or final_title
                    final_body = await page.inner_text("body") or final_body
                    await page.screenshot(path=str(after_shot))

            await asyncio.wait_for(_final_capture(), timeout=10.0)
        except Exception as e:
            print(f"Final screenshot note: {e}")

    # Gather trace from DB
    task_rec = await TaskRepository.get_task(task_id)
    trace = []
    if task_rec and task_rec.steps:
        for s in task_rec.steps:
            trace.append({
                "sequence": getattr(s, "sequence", 0),
                "action_type": getattr(s, "action_type", ""),
                "action_summary": getattr(s, "action_summary", ""),
                "expected_result": getattr(s, "expected_result", ""),
                "actual_result": getattr(s, "actual_result", ""),
                "status": getattr(s, "status", ""),
                "verification_status": getattr(s, "verification_status", None),
                "started_at": getattr(s, "started_at", None),
                "completed_at": getattr(s, "completed_at", None),
            })
    trace_file = TRACES_DIR / f"{task_id}_trace.json"
    trace_file.write_text(json.dumps(trace, indent=2), encoding="utf-8")

    # Evidence
    ev_texts = [e.content for e in (task_rec.evidence if task_rec else [])]
    if not ev_texts and final_body:
        ev_texts = [final_body[:1000]]

    # Independent Goal Integrity Evaluation
    ge = GoalIntegrityEvaluator.evaluate(
        original_instruction=instruction,
        target_url=target_url,
        current_url=final_url,
        page_title=final_title,
        page_text=final_body[:4000],
        evidence_texts=ev_texts,
        proposed_summary=ev_texts[0] if ev_texts else "",
        successful_actions=len([s for s in trace if s.get("status") == "SUCCESS"]),
    )

    # Determine status according to mandatory classifications:
    # COMPLETED | PARTIALLY_COMPLETED | FAILED | BLOCKED | INCORRECT_COMPLETED
    block_check = _check_bot_block(final_url, final_title, final_body)
    if block_check:
        final_status = "BLOCKED"
    elif timeout_stage or runner_error:
        final_status = "FAILED"
    elif ge.goal_satisfaction == "SATISFIED" and ge.satisfied:
        final_status = "COMPLETED"
    elif ge.goal_satisfaction == "PARTIAL":
        final_status = "PARTIALLY_COMPLETED"
    elif ge.goal_satisfaction == "MISMATCHED":
        final_status = "INCORRECT_COMPLETED"
    else:
        final_status = "FAILED"

    # Model metrics
    latencies = runner.metrics.get("model_call_latencies_ms", [])
    avg_lat = round(sum(latencies) / len(latencies), 2) if latencies else 0.0
    sorted_lat = sorted(latencies)
    p95_lat = round(sorted_lat[int(len(sorted_lat) * 0.95)], 2) if latencies else 0.0

    recovery_count = len([s for s in trace if "recover" in str(s.get("action_type", "")).lower() or "recovery" in str(s.get("action_summary", "")).lower()])

    try:
        await bm.close_session(task_id)
    except Exception as e:
        print(f"Error closing session {task_id}: {e}")

    result = {
        "index": scenario_idx,
        "task_id": task_id,
        "name": name,
        "instruction": instruction,
        "target_url": target_url,
        "final_url": final_url,
        "status": final_status,
        "execution_time_s": t_duration,
        "navigation_duration_s": nav_duration,
        "timeout_stage": timeout_stage,
        "error": runner_error,
        "bot_block": block_check,
        "steps_count": len(trace),
        "recovery_attempts": recovery_count,
        "model_metrics": {
            "model_calls": len(latencies),
            "avg_latency_ms": avg_lat,
            "p95_latency_ms": p95_lat,
            "provider_breakdown": runner.metrics.get("provider_calls", {}),
        },
        "goal_integrity": {
            "satisfied": ge.satisfied,
            "goal_satisfaction": ge.goal_satisfaction,
            "evidence_validity": ge.evidence_validity,
            "mismatches": ge.mismatches,
            "missing_requirements": ge.missing_requirements,
            "matched_signals": ge.matched_signals,
        },
    }

    print(f"--> RESULT [{task_id}]: {final_status} in {t_duration}s (Nav: {nav_duration}s, Goal: {ge.goal_satisfaction})")
    return result


async def main():
    parser = argparse.ArgumentParser(description="Real-World Acceptance Test Runner")
    parser.add_argument("--smoke-only", action="store_true", help="Run only the 2 live smoke tests (Wikipedia and Hacker News)")
    parser.add_argument("--limit", type=int, default=None, help="Limit number of scenarios to run")
    parser.add_argument("--scenarios", type=str, default=None, help="Comma-separated scenario indices to run")
    parser.add_argument("--include-smoke", action="store_true", help="Include tasks 1 & 2 from smoke_acceptance_metrics.json in final report")
    args = parser.parse_args()

    await init_db()
    SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    TRACES_DIR.mkdir(parents=True, exist_ok=True)

    # 10 Real-world public website scenarios
    scenarios = [
        (
            1,
            "wikipedia_facts",
            "Find information about WebAssembly on Wikipedia and extract five relevant facts with source links.",
            "https://en.wikipedia.org/wiki/WebAssembly",
        ),
        (
            2,
            "hackernews_top",
            "Find the five highest-ranked stories on Hacker News and extract their titles and links.",
            "https://news.ycombinator.com/",
        ),
        (
            3,
            "python_asyncio_docs",
            "Locate documentation for Python asynchronous programming on docs.python.org and summarize asyncio coroutines.",
            "https://docs.python.org/3/library/asyncio.html",
        ),
        (
            4,
            "mdn_promises",
            "Find documentation about JavaScript Promises on MDN and extract key concepts.",
            "https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference/Global_Objects/Promise",
        ),
        (
            5,
            "github_repo_info",
            "Open the public repository psf/requests on GitHub and extract its description, primary language, and release info.",
            "https://github.com/psf/requests",
        ),
        (
            6,
            "google_search_tech",
            "Research WebAssembly system interface on Google Search and collect information from distinct accessible sources.",
            "https://www.google.com/search?q=WebAssembly+system+interface",
        ),
        (
            7,
            "product_price_compare",
            "Navigate to books.toscrape.com travel books, find three products matching Travel requirement and compare displayed prices.",
            "https://books.toscrape.com/catalogue/category/books/travel_2/index.html",
        ),
        (
            8,
            "travel_goa_hotels",
            "Find hotels in Goa matching price and location constraints on a public travel website where public browsing is available.",
            "https://www.booking.com/searchresults.html?ss=Goa%2C+India",
        ),
        (
            9,
            "demo_form_submission",
            "Fill and submit the demonstration pizza order form on httpbin.org and verify the resulting confirmation.",
            "https://httpbin.org/forms/post",
        ),
        (
            10,
            "dynamic_js_content",
            "Navigate to quotes.toscrape.com/js/, wait for dynamically loaded quotes to render, and extract quote text and author.",
            "https://quotes.toscrape.com/js/",
        ),
    ]

    if args.smoke_only:
        scenarios = scenarios[:2]
    elif args.scenarios:
        indices = [int(s.strip()) for s in args.scenarios.split(",") if s.strip()]
        scenarios = [s for s in scenarios if s[0] in indices]
    elif args.limit:
        scenarios = scenarios[:args.limit]

    all_results: List[Dict[str, Any]] = []

    # Preload completed smoke tests if requested
    if args.include_smoke:
        smoke_file = ROOT / "docs" / "real_world_acceptance" / "smoke_acceptance_metrics.json"
        if smoke_file.exists():
            try:
                smoke_data = json.loads(smoke_file.read_text(encoding="utf-8"))
                for t in smoke_data.get("tasks", []):
                    if t.get("index") in (1, 2):
                        all_results.append(t)
                print(f"Loaded {len(all_results)} smoke test records (tasks 1 & 2)")
            except Exception as e:
                print(f"Note: Could not preload smoke results: {e}")

    for idx, name, inst, url in scenarios:
        try:
            res = await run_scenario(idx, name, inst, url)
            all_results.append(res)
        except Exception as exc:
            print(f"Scenario {idx} ({name}) error: {exc}")
            all_results.append({
                "index": idx,
                "task_id": f"rw_{idx}_{name}",
                "name": name,
                "instruction": inst,
                "target_url": url,
                "final_url": url,
                "status": "FAILED",
                "execution_time_s": 0.0,
                "navigation_duration_s": 0.0,
                "timeout_stage": None,
                "error": str(exc),
                "bot_block": None,
                "steps_count": 0,
                "recovery_attempts": 0,
                "model_metrics": {"model_calls": 0, "avg_latency_ms": 0.0, "p95_latency_ms": 0.0, "provider_breakdown": {}},
                "goal_integrity": {"satisfied": False, "goal_satisfaction": "UNSATISFIED", "evidence_validity": "INSUFFICIENT", "mismatches": [], "missing_requirements": [str(exc)], "matched_signals": []},
            })
        await asyncio.sleep(1.0)  # brief polite pause between live website tasks

    # Ensure tasks are ordered by index
    all_results.sort(key=lambda x: x.get("index", 0))

    # Calculate overall metrics
    total = len(all_results)
    completed = sum(1 for r in all_results if r["status"] == "COMPLETED")
    partial = sum(1 for r in all_results if r["status"] == "PARTIALLY_COMPLETED")
    failed = sum(1 for r in all_results if r["status"] == "FAILED")
    blocked = sum(1 for r in all_results if r["status"] == "BLOCKED")
    incorrect = sum(1 for r in all_results if r["status"] == "INCORRECT_COMPLETED")

    exec_times = [r["execution_time_s"] for r in all_results]
    avg_exec = round(sum(exec_times) / total, 2) if total else 0.0
    sorted_exec = sorted(exec_times)
    median_exec = sorted_exec[total // 2] if total else 0.0

    all_latencies = []
    for r in all_results:
        if r.get("model_metrics", {}).get("avg_latency_ms"):
            all_latencies.append(r["model_metrics"]["avg_latency_ms"])
    avg_model_lat = round(sum(all_latencies) / len(all_latencies), 2) if all_latencies else 0.0
    sorted_m_lat = sorted(all_latencies)
    p95_model_lat = sorted_m_lat[int(len(sorted_m_lat) * 0.95)] if all_latencies else 0.0

    auto_completion_rate = round(completed / total, 4) if total else 0.0
    actionable_tasks = total - blocked
    effective_rate = round(completed / actionable_tasks, 4) if actionable_tasks else 0.0

    metrics_summary = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "total_tasks_attempted": total,
        "correctly_completed_tasks": completed,
        "partially_completed_tasks": partial,
        "failed_tasks": failed,
        "blocked_tasks": blocked,
        "incorrect_completions": incorrect,
        "autonomous_completion_rate": auto_completion_rate,
        "effective_completion_rate_ex_blocked": effective_rate,
        "average_execution_time_s": avg_exec,
        "median_execution_time_s": median_exec,
        "model_average_latency_ms": avg_model_lat,
        "model_p95_latency_ms": p95_model_lat,
        "recovery_success_count": sum(r["recovery_attempts"] for r in all_results),
        "tasks": all_results,
    }

    # Verify historical records remain preserved in SQLite
    preserved_records = {}
    for tid in ("books_bench_8d39db", "books_rerun_da1804", "books_p85_278cfc"):
        rec = await TaskRepository.get_task(tid)
        preserved_records[tid] = rec is not None
    metrics_summary["historical_records_preserved"] = preserved_records

    # Save metrics JSON (smoke metrics or full metrics)
    metrics_fname = "smoke_acceptance_metrics.json" if args.smoke_only else "real_world_metrics.json"
    metrics_file = ROOT / "docs" / "real_world_acceptance" / metrics_fname
    metrics_file.write_text(json.dumps(metrics_summary, indent=2), encoding="utf-8")
    print(f"\n=================================================================")
    print(f"RUN COMPLETED: {completed}/{total} Completed, {blocked}/{total} Blocked, {partial}/{total} Partial, {failed}/{total} Failed, {incorrect}/{total} Incorrect")
    print(f"Metrics saved to {metrics_file}")
    print(f"Historical SQLite records preserved: {preserved_records}")
    print(f"=================================================================")


if __name__ == "__main__":
    asyncio.run(main())
