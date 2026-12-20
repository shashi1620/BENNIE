import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from typing import Dict, List, Any, Optional
from fastapi import WebSocket

logger = logging.getLogger("bennie.websocket")
REDIS_WS_CHANNEL = "bennie:ws_events"

# Global sequence counter for event replay
_ws_sequence_counter = 0

# Process identifier for deduplication
import uuid
_WS_PROCESS_ID = str(uuid.uuid4())[:8]

# Track recently seen event sequences for deduplication
_recent_event_sequences: Dict[str, set] = {}
_MAX_RECENT_SEQUENCES = 1000


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _next_sequence() -> int:
    global _ws_sequence_counter
    _ws_sequence_counter += 1
    return _ws_sequence_counter


# Standardized WebSocket event types
class WSEventType:
    # Task lifecycle events
    TASK_STATUS_CHANGED = "task.status_changed"
    TASK_CLARIFICATION_REQUIRED = "task.clarification_required"
    TASK_CONFIRMATION_REQUIRED = "task.confirmation_required"
    TASK_PLAN_CREATED = "task.plan_created"

    # Step/execution events
    SUBTASK_STARTED = "subtask.started"
    STEP_STARTED = "step.started"
    STEP_COMPLETED = "step.completed"

    # Verification events
    VERIFICATION_EVALUATED = "verification.evaluated"
    VERDICT_FINAL = "verdict.final"

    # Phoenix healing events
    PHOENIX_HEALING_REPORT = "phoenix.healing_report"
    PHOENIX_RECOVERY_SUCCEEDED = "phoenix.recovery_succeeded"
    PHOENIX_REPLAN_REQUESTED = "phoenix.replan_requested"

    # Goal integrity events
    GOAL_INTEGRITY_RECOVERY_HINT = "goal_integrity.recovery_hint"

    # Reconciliation events
    TASK_RECONCILIATION_REQUIRED = "task.reconciliation_required"

    # Evidence/memory events
    EVIDENCE_ADDED = "evidence.added"
    MEMORY_RETRIEVED = "memory.retrieved"

    # Browser events
    BROWSER_STATE_CHANGED = "browser.state_changed"

    # Safety events
    SAFETY_WARNING = "safety.warning"
    APPROVAL_REQUIRED = "approval.required"


def build_standard_payload(
    task_id: str,
    event: str,
    data: Dict[str, Any],
    goal_evaluation: Optional[Dict[str, Any]] = None,
    phoenix_healing: Optional[Dict[str, Any]] = None,
    recovery_hint: Optional[str] = None,
    execution_context: Optional[Dict[str, Any]] = None,
    verdict: Optional[Dict[str, Any]] = None,
    status: Optional[str] = None,
    message: Optional[str] = None,
    error: Optional[str] = None,
    metrics: Optional[Dict[str, Any]] = None,
    sequence: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Build a standardized WebSocket event payload with consistent fields.

    All task events should use this builder to ensure consistent structure:
    {
        "task_id": str,
        "event": str,
        "timestamp": str,
        "sequence": int,  // For event replay
        "data": {
            "goal_evaluation": Dict,
            "phoenix_healing": Dict,
            "recovery_hint": str,
            "execution_context": Dict,
            "verdict": Dict,
            "status": str,
            "message": str
        }
    }
    """
    payload_data = {
        "goal_evaluation": goal_evaluation or {},
        "phoenix_healing": phoenix_healing or {},
        "recovery_hint": recovery_hint,
        "execution_context": execution_context or {},
        "verdict": verdict or {},
        "status": status or "",
        "message": message or "",
        "error": error or "",
        "metrics": metrics or {},
    }
    # Merge any additional data fields
    payload_data.update(data)

    return {
        "task_id": task_id,
        "event": event,
        "timestamp": utc_now_iso(),
        "sequence": sequence or _next_sequence(),
        "data": payload_data,
    }


class ConnectionManager:
    def __init__(self):
        self.active_connections: Dict[str, List[WebSocket]] = {}
        self.global_connections: List[WebSocket] = []
        self._task_owners: Dict[str, str] = {}
        # Event store for replay: task_id -> list of events
        self._event_store: Dict[str, List[Dict[str, Any]]] = {}
        self._max_stored_events = 500  # Keep last 500 events per task

    def register_task_owner(self, task_id: str, owner: str) -> None:
        self._task_owners[task_id] = owner or "local_user"

    def is_owner_authorized(self, task_id: str, owner: Optional[str]) -> bool:
        expected = self._task_owners.get(task_id)
        if not expected:
            return True
        return (owner or "local_user") == expected

    async def connect(self, websocket: WebSocket, task_id: Optional[str] = None):
        await websocket.accept()
        if task_id:
            if task_id not in self.active_connections:
                self.active_connections[task_id] = []
            self.active_connections[task_id].append(websocket)
        else:
            self.global_connections.append(websocket)

    def disconnect(self, websocket: WebSocket, task_id: Optional[str] = None):
        if task_id and task_id in self.active_connections:
            if websocket in self.active_connections[task_id]:
                self.active_connections[task_id].remove(websocket)
        if websocket in self.global_connections:
            self.global_connections.remove(websocket)

    def _store_event(self, task_id: str, event: Dict[str, Any]):
        """Store event for replay capability."""
        if task_id not in self._event_store:
            self._event_store[task_id] = []
        self._event_store[task_id].append(event)
        # Trim to max size
        if len(self._event_store[task_id]) > self._max_stored_events:
            self._event_store[task_id] = self._event_store[task_id][-self._max_stored_events:]

    def _get_events_from_sequence(self, task_id: str, from_sequence: int) -> List[Dict[str, Any]]:
        """Get events from a specific sequence number for replay."""
        events = self._event_store.get(task_id, [])
        return [e for e in events if e.get("sequence", 0) > from_sequence]

    async def broadcast_task_event_local(self, task_id: str, event_type: str, data: Dict[str, Any]):
        """Broadcast using standardized payload structure."""
        # If data already has the standard structure, use it; otherwise wrap it
        if all(k in data for k in ("goal_evaluation", "phoenix_healing", "recovery_hint", "execution_context", "verdict", "status", "message")):
            # Already standardized - add sequence if missing
            payload = {
                "task_id": task_id,
                "event": event_type,
                "timestamp": utc_now_iso(),
                "sequence": data.get("sequence") or _next_sequence(),
                "data": data,
            }
        else:
            # Wrap in standard structure
            payload = build_standard_payload(task_id, event_type, data)

        # Store for replay
        self._store_event(task_id, payload)

        text = json.dumps(payload, default=str)
        # send to task listeners
        if task_id in self.active_connections:
            for ws in list(self.active_connections[task_id]):
                try:
                    await ws.send_text(text)
                except Exception:
                    pass
        # send to global listeners
        for ws in list(self.global_connections):
            try:
                await ws.send_text(text)
            except Exception:
                pass

    async def broadcast_task_event(self, task_id: str, event_type: str, data: Dict[str, Any]):
        # 1. Deliver to local in-process connections (if any)
        await self.broadcast_task_event_local(task_id, event_type, data)

        # 2. Publish across process boundary via Redis pub/sub if available
        try:
            import redis.asyncio as aioredis
            redis_url = os.getenv("BENNIE_REDIS_URL", "redis://localhost:6379/0")
            r = aioredis.from_url(redis_url, socket_timeout=1.0)
            # Ensure standardized payload for cross-process
            if all(k in data for k in ("goal_evaluation", "phoenix_healing", "recovery_hint", "execution_context", "verdict", "status", "message")):
                msg_payload = {
                    "task_id": task_id,
                    "event": event_type,
                    "timestamp": utc_now_iso(),
                    "sequence": data.get("sequence") or _next_sequence(),
                    "data": data,
                    "source_process": _WS_PROCESS_ID,
                }
            else:
                msg_payload = build_standard_payload(task_id, event_type, data)
                msg_payload["source_process"] = _WS_PROCESS_ID
            msg = json.dumps(msg_payload, default=str)
            await r.publish(REDIS_WS_CHANNEL, msg)
            await r.aclose()
        except Exception as e:
            logger.error(f"broadcast_task_event failed: {e}")

    async def broadcast_event(self, event_type: str, data: Dict[str, Any]):
        await self.broadcast_task_event("global", event_type, data)

    async def handle_replay_request(self, websocket: WebSocket, task_id: str, from_sequence: int):
        """Handle client replay request by sending missed events."""
        events = self._get_events_from_sequence(task_id, from_sequence)
        if events:
            replay_payload = {
                "type": "replay_response",
                "events": events
            }
            try:
                await websocket.send_text(json.dumps(replay_payload, default=str))
            except Exception:
                pass


ws_manager = ConnectionManager()


async def redis_ws_bridge_loop():
    """Background listener inside FastAPI process forwarding Celery worker events to local WebSockets."""
    import redis.asyncio as aioredis
    redis_url = os.getenv("BENNIE_REDIS_URL", "redis://localhost:6379/0")
    logger.info("Redis WebSocket bridge loop STARTED")
    while True:
        try:
            r = aioredis.from_url(redis_url, socket_timeout=None, socket_connect_timeout=5.0)
            pubsub = r.pubsub()
            await pubsub.subscribe(REDIS_WS_CHANNEL)
            logger.info("Subscribed to Redis WebSocket event bridge.")
            async for raw_msg in pubsub.listen():
                if raw_msg and raw_msg.get("type") == "message":
                    try:
                        parsed = json.loads(raw_msg["data"])
                        # Deduplication: check if we've already processed this event sequence
                        task_id = parsed.get("task_id", "global")
                        sequence = parsed.get("sequence", 0)
                        source_process = parsed.get("source_process", "")

                        # Skip if from our own process (we already broadcast locally)
                        if source_process == _WS_PROCESS_ID:
                            logger.debug(f"Skipping event from self (process {_WS_PROCESS_ID}): {task_id}:{sequence}")
                            continue

                        # Track seen sequences per task per source process
                        if task_id not in _recent_event_sequences:
                            _recent_event_sequences[task_id] = set()

                        seq_key = f"{source_process}:{sequence}"
                        if seq_key in _recent_event_sequences[task_id]:
                            logger.debug(f"Skipping duplicate event: {task_id}:{seq_key}")
                            continue

                        # Add to seen set and trim if needed
                        _recent_event_sequences[task_id].add(seq_key)
                        if len(_recent_event_sequences[task_id]) > _MAX_RECENT_SEQUENCES:
                            # Remove oldest entries (first items) - simple FIFO trim
                            to_remove = len(_recent_event_sequences[task_id]) - _MAX_RECENT_SEQUENCES
                            for old_key in list(_recent_event_sequences[task_id])[:to_remove]:
                                _recent_event_sequences[task_id].discard(old_key)

                        await ws_manager.broadcast_task_event_local(
                            task_id,
                            parsed.get("event", "event"),
                            parsed.get("data", {}),
                        )
                    except Exception as p_err:
                        logger.debug(f"Error parsing redis ws message: {p_err}")
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"redis_ws_bridge_loop error: {e}")
            await asyncio.sleep(2.0)
