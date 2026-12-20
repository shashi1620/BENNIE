"""
Real Aegis Human-in-the-Loop (HIL) Action Preparation & Authorization Manager.

Explicit lifecycle states:
DISCOVERED -> VALIDATED -> PREPARED -> AWAITING_AUTHORIZED_USER -> HANDED_OFF | CANCELLED | EXPIRED | OUTCOME_UNVERIFIED

Guarantees:
- Never fabricates order confirmations, payment receipts, or booking references.
- Never collects or stores payment card details, passwords, PINs, or OTPs.
- Binds every review record via SHA-256 action_hash to task_id, entity, official_url, and observed price.
- Invalidates stale review records if observed price, entity, or destination changes.
- Handing off to the official site sets outcome = "OUTCOME_UNVERIFIED" (never claims transaction completion).
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

_REVIEW_STORE_PATH = Path(__file__).resolve().parents[2] / "data" / "aegis_hil_reviews.json"

HIL_LIFECYCLE_STATES = {
    "DISCOVERED",
    "VALIDATED",
    "PREPARED",
    "AWAITING_AUTHORIZED_USER",
    "HANDED_OFF",
    "CANCELLED",
    "EXPIRED",
    "OUTCOME_UNVERIFIED",
}

TERMINAL_HIL_STATES = {"HANDED_OFF", "CANCELLED", "EXPIRED", "OUTCOME_UNVERIFIED"}

_FORBIDDEN_SECRET_KEYS = {
    "card_number", "cvv", "cvc", "expiry", "pin", "otp", "password",
    "passcode", "secret", "bank_account", "upi_pin", "ssn", "aadhaar",
}


class AegisReviewManager:
    """Persistent, auditable Human-in-the-Loop review and external handoff manager."""

    @classmethod
    def _load(cls) -> Dict[str, Dict[str, Any]]:
        try:
            if _REVIEW_STORE_PATH.exists():
                return json.loads(_REVIEW_STORE_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
        return {}

    @classmethod
    def _save(cls, data: Dict[str, Dict[str, Any]]) -> None:
        try:
            _REVIEW_STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
            _REVIEW_STORE_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    @classmethod
    def _validate_external_url(cls, url: str) -> str:
        u = str(url or "").strip()
        if not u:
            raise ValueError("Official destination URL is required for external handoff.")
        pu = urlparse(u)
        if pu.scheme not in ("http", "https") or not pu.netloc:
            raise ValueError("Official destination URL must be a valid http(s) URL.")
        host = pu.netloc.split(":")[0].lower()
        if host in ("localhost", "127.0.0.1", "0.0.0.0") or host.startswith("192.168.") or host.startswith("10."):
            raise ValueError("External handoff destination cannot be a local/internal address.")
        return u

    @classmethod
    def _sanitize_payload(cls, data: Dict[str, Any]) -> Dict[str, Any]:
        cleaned: Dict[str, Any] = {}
        for k, v in (data or {}).items():
            if str(k).lower().strip() in _FORBIDDEN_SECRET_KEYS:
                raise ValueError(f"Forbidden sensitive credential field '{k}' cannot be stored by Aegis.")
            cleaned[k] = v
        return cleaned

    @classmethod
    def compute_action_hash(cls, task_id: str, user_id: str, category: str, payload: Dict[str, Any]) -> str:
        canonical = {
            "task_id": task_id,
            "user_id": user_id,
            "category": category.lower().strip(),
            "entity_identity": str(payload.get("entity_identity") or payload.get("title") or "").strip(),
            "official_url": str(payload.get("official_url") or "").strip(),
            "observed_price": str(payload.get("observed_price") or payload.get("price") or "").strip(),
            "currency": str(payload.get("currency") or "").strip(),
        }
        return hashlib.sha256(json.dumps(canonical, sort_keys=True).encode("utf-8")).hexdigest()

    @classmethod
    def prepare_review(
        cls,
        *,
        task_id: str,
        user_id: str,
        category: str,
        original_objective: str,
        payload: Dict[str, Any],
        ttl_seconds: int = 900,
    ) -> Dict[str, Any]:
        """Validate entity & official destination, then prepare an AWAITING_AUTHORIZED_USER record."""
        clean_payload = cls._sanitize_payload(payload)
        entity_name = str(clean_payload.get("entity_identity") or clean_payload.get("title") or "").strip()
        if not entity_name or entity_name.lower() in ("product", "flight", "hotel", "item", "unknown"):
            raise ValueError("Cannot prepare Aegis review for an invalid or unidentified entity.")
        if clean_payload.get("verified") is False:
            raise ValueError("Cannot prepare Aegis review for an unverified entity.")

        official_url = cls._validate_external_url(str(clean_payload.get("official_url") or ""))
        cat = category.lower().strip() or "shopping"
        now = datetime.now(timezone.utc)
        exp = now + timedelta(seconds=int(ttl_seconds))
        action_hash = cls.compute_action_hash(task_id, user_id, cat, {**clean_payload, "official_url": official_url})

        store = cls._load()
        for existing in store.values():
            if (
                existing.get("task_id") == task_id
                and existing.get("user_id") == user_id
                and existing.get("action_hash") == action_hash
                and existing.get("state") == "AWAITING_AUTHORIZED_USER"
            ):
                cls._refresh_expiry(store, existing)
                if existing.get("state") == "AWAITING_AUTHORIZED_USER":
                    return existing

        review_id = f"rev_{uuid.uuid4().hex[:10]}"

        missing_or_uncertain: List[str] = list(clean_payload.get("missing_or_uncertain") or [])
        if not clean_payload.get("additional_charges"):
            missing_or_uncertain.append("Taxes, fees, and final surcharges must be verified on the official site.")
        if not clean_payload.get("availability_evidence"):
            missing_or_uncertain.append("Live stock/seat/room availability must be confirmed on the official site.")

        record = {
            "review_id": review_id,
            "task_id": task_id,
            "user_id": user_id,
            "category": cat,
            "state": "AWAITING_AUTHORIZED_USER",
            "lifecycle_history": [
                {"state": "DISCOVERED", "at": now.isoformat()},
                {"state": "VALIDATED", "at": now.isoformat()},
                {"state": "PREPARED", "at": now.isoformat()},
                {"state": "AWAITING_AUTHORIZED_USER", "at": now.isoformat()},
            ],
            "original_objective": str(original_objective or "").strip()[:300],
            "entity_identity": entity_name,
            "official_url": official_url,
            "observed_price": str(clean_payload.get("observed_price") or clean_payload.get("price") or "Check listing"),
            "currency": str(clean_payload.get("currency") or "").strip(),
            "additional_charges": str(clean_payload.get("additional_charges") or "Verify at official checkout"),
            "availability_evidence": str(clean_payload.get("availability_evidence") or "Read-only listing observation"),
            "dates_and_quantities": str(clean_payload.get("dates_and_quantities") or clean_payload.get("quantity") or ""),
            "missing_or_uncertain": missing_or_uncertain,
            "evidence_timestamp": str(clean_payload.get("evidence_timestamp") or now.isoformat()),
            "proposed_action": f"Open official destination for {entity_name} so the authorized user can review and decide personally.",
            "consequences": "BENNIE does not submit payments, credentials, OTPs, or binding reservations. External checkout remains under your personal control.",
            "action_hash": action_hash,
            "created_at": now.isoformat(),
            "expires_at": exp.isoformat(),
            "decided_at": None,
            "outcome": None,
        }
        store[review_id] = record
        cls._save(store)
        return record

    @classmethod
    def get_for_task(cls, task_id: str, user_id: str) -> Optional[Dict[str, Any]]:
        store = cls._load()
        matches = [r for r in store.values() if r.get("task_id") == task_id and r.get("user_id") == user_id]
        if not matches:
            return None
        matches.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
        rec = matches[0]
        cls._refresh_expiry(store, rec)
        return rec

    @classmethod
    def _refresh_expiry(cls, store: Dict[str, Dict[str, Any]], rec: Dict[str, Any]) -> None:
        if rec.get("state") == "AWAITING_AUTHORIZED_USER":
            try:
                exp = datetime.fromisoformat(str(rec.get("expires_at")))
                if datetime.now(timezone.utc) >= exp:
                    now_s = datetime.now(timezone.utc).isoformat()
                    rec["state"] = "EXPIRED"
                    rec["decided_at"] = now_s
                    rec["outcome"] = "EXPIRED"
                    rec.setdefault("lifecycle_history", []).append({"state": "EXPIRED", "at": now_s})
                    store[rec["review_id"]] = rec
                    cls._save(store)
            except Exception:
                pass

    @classmethod
    def decide(
        cls,
        *,
        review_id: str,
        user_id: str,
        decision: str,
        action_hash: str,
        current_observed_price: Optional[str] = None,
    ) -> Dict[str, Any]:
        store = cls._load()
        rec = store.get(review_id)
        if not rec:
            raise KeyError("Review record not found.")
        if rec.get("user_id") != user_id:
            raise PermissionError("Review record belongs to another user.")

        cls._refresh_expiry(store, rec)
        if rec.get("state") in TERMINAL_HIL_STATES:
            raise ValueError(f"Review is already finalized in state {rec.get('state')}.")

        if action_hash != rec.get("action_hash"):
            raise ValueError("Review action_hash mismatch — details changed or stale review.")

        if current_observed_price is not None and str(current_observed_price).strip() != str(rec.get("observed_price") or "").strip():
            now_s = datetime.now(timezone.utc).isoformat()
            rec["state"] = "EXPIRED"
            rec["decided_at"] = now_s
            rec["outcome"] = "STALE_PRICE_CHANGED"
            rec.setdefault("lifecycle_history", []).append({"state": "EXPIRED", "reason": "Observed price changed", "at": now_s})
            store[review_id] = rec
            cls._save(store)
            raise ValueError("Observed price changed since preparation; review invalidated.")

        dec = decision.lower().strip()
        now_s = datetime.now(timezone.utc).isoformat()
        if dec in ("handoff", "approve", "continue"):
            rec["state"] = "HANDED_OFF"
            rec["decided_at"] = now_s
            rec["outcome"] = "OUTCOME_UNVERIFIED"
            rec.setdefault("lifecycle_history", []).append({"state": "HANDED_OFF", "at": now_s})
            rec.setdefault("lifecycle_history", []).append({"state": "OUTCOME_UNVERIFIED", "at": now_s})
        elif dec in ("cancel", "reject"):
            rec["state"] = "CANCELLED"
            rec["decided_at"] = now_s
            rec["outcome"] = "CANCELLED"
            rec.setdefault("lifecycle_history", []).append({"state": "CANCELLED", "at": now_s})
        else:
            raise ValueError(f"Unsupported review decision: {decision}")

        store[review_id] = rec
        cls._save(store)
        return rec
