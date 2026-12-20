"""
Universal Aegis Simulated Approval & Transaction Sandbox.
Supports Shopping, Flight, Hotel, and fictional Train demo approvals with:
- Cryptographic action_hash binding (prevents replay, modification, duplicate approval)
- Expiration enforcement (EXPIRED state)
- User/session ownership enforcement
- Persistent local storage across page refreshes & restarts
- Clearly labelled simulated receipts (never executes real purchases/bookings)
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

_STORE_PATH = Path(__file__).resolve().parents[2] / "data" / "aegis_approvals.json"

TERMINAL_APPROVAL_STATES = {"APPROVED", "REJECTED", "EXPIRED", "COMPLETED", "FAILED"}


class AegisDemoManager:
    """Persistent manager for Aegis simulated checkout & reservation approvals."""

    @classmethod
    def _load(cls) -> Dict[str, Dict[str, Any]]:
        try:
            if _STORE_PATH.exists():
                return json.loads(_STORE_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
        return {}

    @classmethod
    def _save(cls, data: Dict[str, Dict[str, Any]]) -> None:
        try:
            _STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
            _STORE_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    @classmethod
    def _compute_hash(cls, task_id: str, user_id: str, demo_type: str, prepared_action: Dict[str, Any]) -> str:
        blob = json.dumps(
            {
                "task_id": task_id,
                "user_id": user_id,
                "demo_type": demo_type,
                "prepared_action": prepared_action,
            },
            sort_keys=True,
        )
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()

    @classmethod
    def prepare_demo_approval(
        cls,
        *,
        task_id: str,
        user_id: str,
        demo_type: str,
        prepared_action: Dict[str, Any],
        ttl_seconds: int = 900,
    ) -> Dict[str, Any]:
        """Prepare an immutable Aegis approval request in AWAITING_APPROVAL state."""
        now = datetime.now(timezone.utc)
        exp = now + timedelta(seconds=max(1, int(ttl_seconds)))
        approval_id = f"aegis_{uuid.uuid4().hex[:10]}"

        # Build human-readable immutable summary
        dt = demo_type.lower().strip()
        item_name = str(prepared_action.get("item_name") or prepared_action.get("name") or "Selected Item")
        total_str = str(prepared_action.get("simulated_total") or prepared_action.get("price") or "—")
        if dt == "train":
            summary = f"Fictional Train Demo: {item_name} on {prepared_action.get('travel_date') or 'N/A'} — Simulated Fare {total_str}"
        elif dt == "flight":
            summary = f"Simulated Flight Reservation: {item_name} ({prepared_action.get('passengers') or 1} pax) — Simulated Total {total_str}"
        elif dt == "hotel":
            summary = f"Simulated Hotel Stay: {item_name} ({prepared_action.get('nights') or 1} night(s)) — Simulated Total {total_str}"
        else:
            summary = f"Simulated Checkout: {item_name} (Qty {prepared_action.get('quantity') or 1}) — Simulated Total {total_str}"

        action_hash = cls._compute_hash(task_id, user_id, dt, prepared_action)
        record = {
            "approval_id": approval_id,
            "task_id": task_id,
            "user_id": user_id,
            "demo_type": dt,
            "state": "AWAITING_APPROVAL",
            "is_simulated": True,
            "notice": "SIMULATED DEMO — No real purchase, payment, or reservation will occur.",
            "prepared_action": prepared_action,
            "review_summary": summary,
            "action_hash": action_hash,
            "created_at": now.isoformat(),
            "expires_at": exp.isoformat(),
            "decided_at": None,
            "decision": None,
            "simulated_receipt": None,
        }
        store = cls._load()
        store[approval_id] = record
        cls._save(store)
        return record

    @classmethod
    def get_for_task(cls, task_id: str, user_id: str) -> Optional[Dict[str, Any]]:
        store = cls._load()
        matches = [
            r for r in store.values()
            if r.get("task_id") == task_id and r.get("user_id") == user_id
        ]
        if not matches:
            return None
        matches.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
        rec = matches[0]
        # Auto-expire if past expires_at while still awaiting approval
        if rec.get("state") == "AWAITING_APPROVAL":
            try:
                if datetime.now(timezone.utc) > datetime.fromisoformat(rec["expires_at"]):
                    rec["state"] = "EXPIRED"
                    store[rec["approval_id"]] = rec
                    cls._save(store)
            except Exception:
                pass
        return rec

    @classmethod
    def decide(
        cls,
        *,
        approval_id: str,
        user_id: str,
        decision: str,
        expected_action_hash: Optional[str] = None,
    ) -> Dict[str, Any]:
        store = cls._load()
        rec = store.get(approval_id)
        if not rec:
            raise ValueError("Approval request not found.")
        if rec.get("user_id") != user_id:
            raise PermissionError("Unauthorized approval attempt for another user session.")
        if rec.get("state") != "AWAITING_APPROVAL":
            raise ValueError(f"Approval already finalized with state {rec.get('state')} (duplicate/replay blocked).")

        # Check expiration
        try:
            if datetime.now(timezone.utc) > datetime.fromisoformat(rec["expires_at"]):
                rec["state"] = "EXPIRED"
                store[approval_id] = rec
                cls._save(store)
                raise ValueError("Approval request has expired.")
        except ValueError:
            raise
        except Exception:
            pass

        # Verify immutable action hash
        actual_hash = cls._compute_hash(
            rec["task_id"],
            rec["user_id"],
            rec["demo_type"],
            rec["prepared_action"],
        )
        if actual_hash != rec.get("action_hash") or (expected_action_hash and expected_action_hash != actual_hash):
            raise ValueError("Prepared action details changed; a new review is required.")

        dec = decision.lower().strip()
        now_iso = datetime.now(timezone.utc).isoformat()
        if dec in ("reject", "rejected", "cancel"):
            rec["state"] = "REJECTED"
            rec["decision"] = "rejected"
            rec["decided_at"] = now_iso
            store[approval_id] = rec
            cls._save(store)
            return rec

        if dec in ("revise", "revised"):
            rec["state"] = "REJECTED"
            rec["decision"] = "revise"
            rec["decided_at"] = now_iso
            store[approval_id] = rec
            cls._save(store)
            return rec

        if dec not in ("approve", "approved"):
            raise ValueError(f"Unsupported approval decision: {decision}")

        # Execute local simulated transaction only
        rec["state"] = "COMPLETED"
        rec["decision"] = "approved"
        rec["decided_at"] = now_iso
        rec["simulated_receipt"] = {
            "receipt_id": f"SIM-{uuid.uuid4().hex[:8].upper()}",
            "simulated": True,
            "disclaimer": "SIMULATED CONFIRMATION — Local sandbox only. No real payment, order, or booking was placed.",
            "summary": rec["review_summary"],
            "demo_type": rec["demo_type"],
            "confirmed_at": now_iso,
            "details": rec["prepared_action"],
        }
        store[approval_id] = rec
        cls._save(store)
        return rec
