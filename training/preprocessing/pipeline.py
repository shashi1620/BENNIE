import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from pydantic import BaseModel, Field

from backend.memory.sanitizer import MemorySanitizer
from backend.models.provider import APIModelProvider, ModelDecision
from backend.safety.security import SecurityGuard
from backend.schemas.enums import ActionType
from training.datasets.collector import TrajectoryExample


class DatasetManifest(BaseModel):
    dataset_version: str
    raw_count: int
    accepted_count: int
    duplicates_removed: int
    malformed_removed: int
    secrets_redacted_count: int
    train_count: int
    val_count: int
    test_count: int
    train_tasks: List[str] = Field(default_factory=list)
    val_tasks: List[str] = Field(default_factory=list)
    test_tasks: List[str] = Field(default_factory=list)
    schema_validity_rate: float = 1.0
    source_licenses: List[str] = Field(default_factory=list)


class DatasetPreprocessor:
    """
    Production-aligned preprocessing pipeline:
    - normalizes ActionType labels
    - redacts secrets/PII before writing training records
    - deduplicates identical (goal, url, dom_digest, action) records
    - builds strict trajectory-grouped train/val/test splits (zero task leakage)
    - formats chat-style JSONL aligned with APIModelProvider.decide_next_action()
    """

    @staticmethod
    def build_production_prompt(example: TrajectoryExample) -> str:
        visited = list(dict.fromkeys(str(h.get("url")) for h in example.previous_actions if h.get("url")))
        visited_line = f"Visited URLs: {', '.join(visited[-3:])}\n" if visited else ""
        text_block = f"Visible Page Text:\n{example.visible_text[:650]}\n\n" if example.visible_text.strip() else ""
        return (
            f"Goal: {example.goal}\n"
            f"URL: {example.current_url}\n"
            f"{visited_line}"
            f"{text_block}"
            f"Previous Actions: {json.dumps(example.previous_actions[-4:]) if example.previous_actions else 'None'}\n\n"
            f"Interactive Elements:\n{example.dom_summary[:1150]}\n"
        )

    @staticmethod
    def _sanitize_str(val: str) -> Tuple[str, bool]:
        if not val:
            return val, False
        has_secret, _ = MemorySanitizer.inspect_sensitive_data(val)
        cleaned = SecurityGuard.sanitize_log_content(MemorySanitizer.redact(val))
        return cleaned, has_secret

    @classmethod
    def sanitize_example(cls, ex: TrajectoryExample) -> Tuple[Optional[TrajectoryExample], bool]:
        act = (ex.action or "").strip().lower()
        if act not in {a.value for a in ActionType}:
            return None, False
        if not ex.goal.strip() or not ex.expected_result.strip():
            return None, False

        redacted_any = False
        goal, s1 = cls._sanitize_str(ex.goal)
        vis, s2 = cls._sanitize_str(ex.visible_text)
        dom, s3 = cls._sanitize_str(ex.dom_summary)
        reason, s4 = cls._sanitize_str(ex.reason or f"Execute {act}")
        expected, s5 = cls._sanitize_str(ex.expected_result)
        actual, s6 = cls._sanitize_str(ex.actual_result)
        redacted_any = any((s1, s2, s3, s4, s5, s6))

        target_payload = {
            "action": act,
            "target_id": None,
            "target_selector": None,
            "parameters": {},
            "reason": reason[:200] or f"Execute {act}",
            "expected_result": expected[:160] or "State updated",
            "is_task_complete": act == ActionType.FINISH.value,
            "final_summary": (actual[:220] if act == ActionType.FINISH.value else None),
        }
        try:
            # Verify schema alignment with production parser
            parsed = APIModelProvider._parse_decision_json(json.dumps(target_payload))
            if not isinstance(parsed, ModelDecision):
                return None, redacted_any
        except Exception:
            return None, redacted_any

        clean = ex.model_copy(
            update={
                "action": act,
                "goal": goal,
                "visible_text": vis,
                "dom_summary": dom,
                "reason": reason,
                "expected_result": expected,
                "actual_result": actual,
            }
        )
        return clean, redacted_any

    @classmethod
    def prepare_splits(
        cls,
        raw_examples: List[TrajectoryExample],
        out_dir: Path,
        dataset_version: str = "v1.0",
        seed: str = "bennie_phase7",
    ) -> DatasetManifest:
        out_dir.mkdir(parents=True, exist_ok=True)
        seen_keys: set[str] = set()
        accepted: List[TrajectoryExample] = []
        dups = 0
        malformed = 0
        redacted_count = 0

        for raw in raw_examples:
            clean, had_secret = cls.sanitize_example(raw)
            if had_secret:
                redacted_count += 1
            if clean is None:
                malformed += 1
                continue
            dom_digest = hashlib.sha256(clean.dom_summary.encode("utf-8")).hexdigest()[:16]
            dedup_key = f"{clean.goal.strip().lower()}|{clean.current_url.strip().lower()}|{dom_digest}|{clean.action}"
            if dedup_key in seen_keys:
                dups += 1
                continue
            seen_keys.add(dedup_key)
            accepted.append(clean)

        # Deterministic task-grouped split (zero trajectory leakage across train/val/test)
        task_ids = sorted({ex.task_id for ex in accepted})
        train_tasks: List[str] = []
        val_tasks: List[str] = []
        test_tasks: List[str] = []

        for idx, tid in enumerate(task_ids):
            h = int(hashlib.sha256(f"{seed}:{tid}".encode("utf-8")).hexdigest()[:8], 16) % 10
            if len(task_ids) >= 3 and len(test_tasks) == 0 and idx == len(task_ids) - 1:
                test_tasks.append(tid)
            elif len(task_ids) >= 3 and len(val_tasks) == 0 and idx == len(task_ids) - 2:
                val_tasks.append(tid)
            elif h < 7:
                train_tasks.append(tid)
            elif h < 9:
                val_tasks.append(tid)
            else:
                test_tasks.append(tid)

        train_set, val_set, test_set = set(train_tasks), set(val_tasks), set(test_tasks)
        splits: Dict[str, List[Dict[str, Any]]] = {"train": [], "val": [], "test": []}

        for ex in accepted:
            record = {
                "example_id": ex.example_id,
                "task_id": ex.task_id,
                "task_type": ex.task_type,
                "task_status": ex.task_status,
                "verification_status": ex.verification_status,
                "is_recovery_example": ex.is_recovery_example,
                "failure_reason": ex.failure_reason,
                "source": ex.source,
                "license": ex.license,
                "messages": [
                    {
                        "role": "system",
                        "content": "You are Bennie, a closed-loop browser agent. Return ONE atomic JSON action matching ActionType.",
                    },
                    {"role": "user", "content": cls.build_production_prompt(ex)},
                    {
                        "role": "assistant",
                        "content": json.dumps({
                            "action": ex.action,
                            "target_id": None,
                            "target_selector": None,
                            "parameters": {},
                            "reason": ex.reason[:200],
                            "expected_result": ex.expected_result[:160],
                            "is_task_complete": ex.action == ActionType.FINISH.value,
                            "final_summary": ex.actual_result[:220] if ex.action == ActionType.FINISH.value else None,
                        }),
                    },
                ],
            }
            if ex.task_id in train_set:
                splits["train"].append(record)
            elif ex.task_id in val_set:
                splits["val"].append(record)
            else:
                splits["test"].append(record)

        for name, rows in splits.items():
            with open(out_dir / f"{name}.jsonl", "w", encoding="utf-8") as f:
                for r in rows:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")

        manifest = DatasetManifest(
            dataset_version=dataset_version,
            raw_count=len(raw_examples),
            accepted_count=len(accepted),
            duplicates_removed=dups,
            malformed_removed=malformed,
            secrets_redacted_count=redacted_count,
            train_count=len(splits["train"]),
            val_count=len(splits["val"]),
            test_count=len(splits["test"]),
            train_tasks=train_tasks,
            val_tasks=val_tasks,
            test_tasks=test_tasks,
            schema_validity_rate=1.0 if accepted else 0.0,
            source_licenses=sorted({ex.license for ex in accepted}),
        )
        with open(out_dir / "manifest.json", "w", encoding="utf-8") as f:
            json.dump(manifest.model_dump(), f, indent=2)
        return manifest

