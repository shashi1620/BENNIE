import asyncio
import json
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.database.db import init_db
from backend.models.provider import APIModelProvider, LocalHeuristicProvider
from backend.models.router import ModelRouter
from backend.optimization.hardware import HardwareProfiler
from training.datasets.collector import TrajectoryCollector
from training.evaluation.evaluator import ModelOptimizationEvaluator
from training.preprocessing.pipeline import DatasetPreprocessor


async def main() -> None:
    await init_db()
    hw = await HardwareProfiler.profile()

    # 1. Trajectory Collection & Leak-Free Preprocessing
    collector = TrajectoryCollector()
    raw_examples = await collector.collect(include_failed=True, require_observation=False, limit_tasks=200)
    raw_path = ROOT_DIR / "training" / "datasets" / "raw_trajectories.jsonl"
    collector.write_raw_jsonl(raw_examples, raw_path)

    split_dir = ROOT_DIR / "training" / "datasets" / "bennie_v1"
    manifest = DatasetPreprocessor.prepare_splits(raw_examples, split_dir, dataset_version="bennie_v1.0")
    split_checks = {
        name: ModelOptimizationEvaluator.validate_split_jsonl(split_dir / f"{name}.jsonl")
        for name in ("train", "val", "test")
    }

    # 2. Candidate Model Baseline Evaluation
    heuristic = LocalHeuristicProvider()
    heuristic_report = await ModelOptimizationEvaluator.evaluate_provider(heuristic, "local_heuristic_fallback")

    qwen_report = None
    router = ModelRouter(primary=None, fallback=heuristic, policy="auto")
    if hw.ollama_reachable and any(m.get("name", "").startswith("qwen2.5:3b") for m in hw.ollama_models):
        qwen = APIModelProvider("http://127.0.0.1:11434/v1", "", "qwen2.5:3b")
        qwen_report = await ModelOptimizationEvaluator.evaluate_provider(qwen, "ollama_qwen2.5_3b_primary")
        router = ModelRouter(primary=qwen, fallback=heuristic, policy="fallback_only")
    router_report = await ModelOptimizationEvaluator.evaluate_provider(router, "model_router_fallback_path")
    router.configure(policy="auto")
    router_status = router.get_status()

    primary_for_gate = qwen_report or heuristic_report
    decision = ModelOptimizationEvaluator.decide_finetuning_gate(
        baseline=primary_for_gate,
        hardware=hw,
        dataset_count=manifest.accepted_count,
    )

    out = {
        "hardware": hw.model_dump(),
        "dataset_manifest": manifest.model_dump(),
        "split_validation": split_checks,
        "evaluations": {
            "heuristic_fallback": heuristic_report.model_dump(),
            "qwen25_3b_primary": qwen_report.model_dump() if qwen_report else None,
            "model_router": router_report.model_dump() if router_report else None,
            "router_status": router_status,
        },
        "finetuning_gate": decision.model_dump(),
    }
    out_path = ROOT_DIR / "docs" / "phase7_8" / "evaluation_results.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
