import json
from pathlib import Path
from typing import Any, Dict, List, Optional
import aiosqlite
from pydantic import BaseModel, Field

from backend.core.config import settings
from backend.schemas.enums import ActionType


class TrajectoryExample(BaseModel):
    example_id: str
    task_id: str
    step_id: str
    task_type: str
    task_status: str
    goal: str
    current_url: str
    page_title: str = ""
    visible_text: str = ""
    dom_summary: str = ""
    previous_actions: List[Dict[str, Any]] = Field(default_factory=list)
    action: str
    reason: str
    expected_result: str
    actual_result: str = ""
    verification_status: str = "INCONCLUSIVE"
    step_status: str = "PENDING"
    evidence_count: int = 0
    is_recovery_example: bool = False
    failure_reason: Optional[str] = None
    source: str = "bennie_sqlite_trajectory"
    license: str = "internal_local_first"


class TrajectoryCollector:
    """
    Extracts Bennie's own recorded browser-agent trajectories from SQLite
    preserving observation, context, action, verification, and failure reasons.
    """

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or settings.db_path

    async def collect(
        self,
        include_failed: bool = True,
        require_observation: bool = True,
        limit_tasks: int = 200,
    ) -> List[TrajectoryExample]:
        examples: List[TrajectoryExample] = []
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            status_filter = "" if include_failed else "WHERE status IN ('COMPLETED', 'PARTIALLY_COMPLETED')"
            async with db.execute(
                f"SELECT * FROM tasks {status_filter} ORDER BY created_at DESC LIMIT ?",
                (limit_tasks,),
            ) as cur:
                tasks = await cur.fetchall()

            for task in tasks:
                task_id = task["id"]
                async with db.execute(
                    "SELECT * FROM steps WHERE task_id = ? ORDER BY sequence ASC",
                    (task_id,),
                ) as s_cur:
                    steps = await s_cur.fetchall()

                async with db.execute(
                    "SELECT * FROM observations WHERE task_id = ?",
                    (task_id,),
                ) as o_cur:
                    obs_rows = await o_cur.fetchall()
                obs_by_step = {o["step_id"]: dict(o) for o in obs_rows if o["step_id"]}

                async with db.execute(
                    "SELECT COUNT(*) as cnt FROM evidence WHERE task_id = ?",
                    (task_id,),
                ) as e_cur:
                    evi_row = await e_cur.fetchone()
                evi_count = int(evi_row["cnt"]) if evi_row else 0

                prior: List[Dict[str, Any]] = []
                for step in steps:
                    step_id = step["id"]
                    act = (step["action_type"] or "").strip().lower()
                    if act not in {a.value for a in ActionType}:
                        continue
                    obs = obs_by_step.get(step_id)
                    if require_observation and not obs and act != ActionType.NAVIGATE.value:
                        continue

                    step_failed = step["status"] == "FAILED" or step["verification_status"] == "FAILED"
                    examples.append(
                        TrajectoryExample(
                            example_id=f"{task_id}_{step_id}",
                            task_id=task_id,
                            step_id=step_id,
                            task_type=task["task_type"] or "RESEARCH",
                            task_status=task["status"] or "IDLE",
                            goal=task["normalized_goal"] or task["original_instruction"] or "",
                            current_url=(obs or {}).get("url") or "",
                            page_title=(obs or {}).get("title") or "",
                            visible_text=(obs or {}).get("text_summary") or "",
                            dom_summary=(obs or {}).get("dom_summary") or "",
                            previous_actions=prior[-4:],
                            action=act,
                            reason=step["action_input"] or "",
                            expected_result=step["expected_result"] or "",
                            actual_result=step["actual_result"] or "",
                            verification_status=step["verification_status"] or "INCONCLUSIVE",
                            step_status=step["status"] or "PENDING",
                            evidence_count=evi_count,
                            is_recovery_example=bool(step_failed or (step["retry_count"] or 0) > 0),
                            failure_reason=(step["actual_result"] if step_failed else task["error_message"]),
                        )
                    )
                    prior.append({
                        "step": step["sequence"],
                        "action_type": act,
                        "url": (obs or {}).get("url") or "",
                        "success": not step_failed,
                    })
        return examples

    @staticmethod
    def write_raw_jsonl(examples: List[TrajectoryExample], out_path: Path) -> Path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            for ex in examples:
                f.write(json.dumps(ex.model_dump(), ensure_ascii=False) + "\n")
        return out_path

