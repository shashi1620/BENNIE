import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo
import aiosqlite

from backend.database.db import get_db_connection


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso(dt: Optional[datetime] = None) -> str:
    return (dt or utc_now()).isoformat()


def compute_next_run_at(
    trigger: Dict[str, Any],
    after: Optional[datetime] = None,
    tz_name: str = "UTC",
) -> datetime:
    """
    Computes the next UTC execution timestamp for either interval triggers
    or timezone/DST-aware daily wall-clock schedules (`daily_time: "HH:MM"`).
    """
    ref = (after or utc_now()).astimezone(timezone.utc)
    daily_time = (trigger or {}).get("daily_time")
    if (trigger or {}).get("type") == "daily" or daily_time:
        hh_mm = str(daily_time or "09:00").strip()
        try:
            hh, mm = [int(p) for p in hh_mm.split(":", 1)]
        except Exception:
            hh, mm = 9, 0
        try:
            tz = ZoneInfo(tz_name or "UTC")
        except Exception:
            tz = timezone.utc
        local_ref = ref.astimezone(tz)
        candidate = local_ref.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if candidate <= local_ref:
            candidate = (local_ref + timedelta(days=1)).replace(hour=hh, minute=mm, second=0, microsecond=0)
        return candidate.astimezone(timezone.utc)

    interval_s = int((trigger or {}).get("interval_seconds") or 3600)
    return ref + timedelta(seconds=max(5, interval_s))


class AutomationRepository:
    @staticmethod
    def _row_to_dict(row: aiosqlite.Row) -> Dict[str, Any]:
        d = dict(row)
        for json_col, out_key in (
            ("trigger_config", "trigger"),
            ("condition_config", "condition"),
            ("permission_config", "permissions"),
        ):
            raw = d.get(json_col)
            try:
                d[out_key] = json.loads(raw) if raw else {}
            except Exception:
                d[out_key] = {}
        d["enabled"] = bool(d.get("enabled", 1))
        return d

    @classmethod
    async def create(
        cls,
        name: str,
        task_instruction: str,
        trigger: Dict[str, Any],
        condition: Optional[Dict[str, Any]] = None,
        permissions: Optional[Dict[str, Any]] = None,
        target_url: Optional[str] = None,
        max_runs: Optional[int] = None,
        cooldown_seconds: int = 60,
        enabled: bool = True,
        automation_id: Optional[str] = None,
        timezone_name: str = "UTC",
        missed_policy: str = "catch_up_once",
        owner_id: str = "local_user",
        next_run_at: Optional[str] = None,
    ) -> Dict[str, Any]:
        auto_id = automation_id or f"auto_{uuid.uuid4().hex[:8]}"
        now = utc_now()
        tz_clean = str(trigger.get("timezone") or timezone_name or "UTC")
        try:
            ZoneInfo(tz_clean)
        except Exception:
            tz_clean = "UTC"
        policy_clean = missed_policy if missed_policy in ("skip_missed", "catch_up_once") else "catch_up_once"
        computed_next = next_run_at or (utc_iso(compute_next_run_at(trigger, after=now, tz_name=tz_clean)) if enabled else None)

        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            await db.execute(
                """
                INSERT INTO automations (
                    id, owner_id, name, trigger_config, condition_config, task_instruction,
                    target_url, permission_config, enabled, run_count, max_runs,
                    cooldown_seconds, timezone, missed_policy, last_status, next_run_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    auto_id,
                    owner_id,
                    name,
                    json.dumps(trigger),
                    json.dumps(condition or {"type": "always"}),
                    task_instruction,
                    target_url,
                    json.dumps(permissions or {"allow_high_risk": False}),
                    1 if enabled else 0,
                    max_runs,
                    max(0, int(cooldown_seconds)),
                    tz_clean,
                    policy_clean,
                    "IDLE",
                    computed_next,
                    utc_iso(now),
                ),
            )
            await db.commit()
        return await cls.get(auto_id)

    @classmethod
    async def get(cls, automation_id: str) -> Optional[Dict[str, Any]]:
        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute("SELECT * FROM automations WHERE id = ?", (automation_id,)) as cur:
                row = await cur.fetchone()
                return cls._row_to_dict(row) if row else None

    @classmethod
    async def list_all(cls) -> List[Dict[str, Any]]:
        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute("SELECT * FROM automations ORDER BY created_at DESC, rowid DESC") as cur:
                rows = await cur.fetchall()
                return [cls._row_to_dict(r) for r in rows]

    @classmethod
    async def list_due(cls, now_iso: Optional[str] = None) -> List[Dict[str, Any]]:
        cutoff = now_iso or utc_iso()
        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                """
                SELECT * FROM automations
                WHERE enabled = 1 AND next_run_at IS NOT NULL AND next_run_at <= ?
                ORDER BY next_run_at ASC
                """,
                (cutoff,),
            ) as cur:
                rows = await cur.fetchall()
                return [cls._row_to_dict(r) for r in rows]

    @classmethod
    async def set_enabled(cls, automation_id: str, enabled: bool) -> Optional[Dict[str, Any]]:
        item = await cls.get(automation_id)
        if not item:
            return None
        tz_name = item.get("timezone") or "UTC"
        next_run = utc_iso(compute_next_run_at(item.get("trigger") or {}, after=utc_now(), tz_name=tz_name)) if enabled else None
        async with get_db_connection() as db:
            await db.execute(
                "UPDATE automations SET enabled = ?, next_run_at = ? WHERE id = ?",
                (1 if enabled else 0, next_run, automation_id),
            )
            await db.commit()
        return await cls.get(automation_id)

    @classmethod
    async def claim_execution_lease(
        cls,
        automation_id: str,
        owner_token: str,
        slot_key: Optional[str] = None,
        lease_seconds: int = 300,
    ) -> bool:
        """
        Atomically acquires a cross-restart SQLite lease and guards against
        re-executing the same due schedule slot (`last_slot_key`).
        """
        now = utc_now()
        now_str = utc_iso(now)
        exp_str = utc_iso(now + timedelta(seconds=max(10, int(lease_seconds))))
        async with get_db_connection() as db:
            if slot_key:
                cur = await db.execute(
                    """
                    UPDATE automations
                    SET lease_owner = ?, lease_expires_at = ?
                    WHERE id = ?
                      AND (lease_owner IS NULL OR lease_expires_at IS NULL OR lease_expires_at <= ?)
                      AND (last_slot_key IS NULL OR last_slot_key != ?)
                    """,
                    (owner_token, exp_str, automation_id, now_str, slot_key),
                )
            else:
                cur = await db.execute(
                    """
                    UPDATE automations
                    SET lease_owner = ?, lease_expires_at = ?
                    WHERE id = ?
                      AND (lease_owner IS NULL OR lease_expires_at IS NULL OR lease_expires_at <= ?)
                    """,
                    (owner_token, exp_str, automation_id, now_str),
                )
            await db.commit()
            return cur.rowcount == 1

    @classmethod
    async def release_execution_lease(cls, automation_id: str, slot_key: Optional[str] = None) -> None:
        async with get_db_connection() as db:
            if slot_key:
                await db.execute(
                    "UPDATE automations SET lease_owner = NULL, lease_expires_at = NULL, last_slot_key = ? WHERE id = ?",
                    (slot_key, automation_id),
                )
            else:
                await db.execute(
                    "UPDATE automations SET lease_owner = NULL, lease_expires_at = NULL WHERE id = ?",
                    (automation_id,),
                )
            await db.commit()

    @classmethod
    async def advance_next_run(
        cls,
        automation_id: str,
        next_run_iso: Optional[str],
        last_slot_key: Optional[str] = None,
        status: Optional[str] = None,
    ) -> None:
        async with get_db_connection() as db:
            await db.execute(
                """
                UPDATE automations
                SET next_run_at = ?,
                    last_slot_key = COALESCE(?, last_slot_key),
                    last_status = COALESCE(?, last_status),
                    lease_owner = NULL,
                    lease_expires_at = NULL
                WHERE id = ?
                """,
                (next_run_iso, last_slot_key, status, automation_id),
            )
            await db.commit()

    @classmethod
    async def record_run(
        cls,
        automation_id: str,
        task_id: Optional[str],
        trigger_reason: str,
        condition_matched: bool,
        status: str,
        summary: str,
        interval_seconds: int,
        disable_after_run: bool = False,
        execution_key: Optional[str] = None,
        slot_key: Optional[str] = None,
        next_run_override: Optional[str] = None,
    ) -> Dict[str, Any]:
        run_id = f"arun_{uuid.uuid4().hex[:8]}"
        now = utc_now()
        now_str = utc_iso(now)
        auto = await cls.get(automation_id)
        if disable_after_run:
            next_str = None
        elif next_run_override:
            next_str = next_run_override
        elif auto:
            next_str = utc_iso(compute_next_run_at(auto.get("trigger") or {"interval_seconds": interval_seconds}, after=now, tz_name=auto.get("timezone") or "UTC"))
        else:
            next_str = utc_iso(now + timedelta(seconds=max(5, interval_seconds)))

        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            try:
                await db.execute(
                    """
                    INSERT INTO automation_runs (
                        id, automation_id, task_id, execution_key, trigger_reason, condition_matched,
                        status, summary, started_at, completed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (run_id, automation_id, task_id, execution_key, trigger_reason, 1 if condition_matched else 0, status, summary, now_str, now_str),
                )
            except aiosqlite.IntegrityError:
                return {"status": "SKIPPED_DUPLICATE", "automation_id": automation_id, "execution_key": execution_key}

            await db.execute(
                """
                UPDATE automations
                SET run_count = COALESCE(run_count, 0) + 1,
                    last_status = ?,
                    last_task_id = COALESCE(?, last_task_id),
                    last_run_at = ?,
                    next_run_at = ?,
                    last_slot_key = COALESCE(?, last_slot_key),
                    lease_owner = NULL,
                    lease_expires_at = NULL,
                    enabled = CASE WHEN ? = 1 THEN 0 ELSE enabled END
                WHERE id = ?
                """,
                (status, task_id, now_str, next_str, slot_key, 1 if disable_after_run else 0, automation_id),
            )
            await db.commit()
        return {"run_id": run_id, "automation_id": automation_id, "status": status, "condition_matched": condition_matched, "summary": summary, "next_run_at": next_str}

    @classmethod
    async def list_runs(cls, automation_id: Optional[str] = None, limit: int = 25) -> List[Dict[str, Any]]:
        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            if automation_id:
                q = "SELECT * FROM automation_runs WHERE automation_id = ? ORDER BY started_at DESC LIMIT ?"
                params = (automation_id, limit)
            else:
                q = "SELECT * FROM automation_runs ORDER BY started_at DESC LIMIT ?"
                params = (limit,)
            async with db.execute(q, params) as cur:
                return [dict(r) for r in await cur.fetchall()]

    @classmethod
    async def delete(cls, automation_id: str) -> bool:
        async with get_db_connection() as db:
            cur = await db.execute("DELETE FROM automations WHERE id = ?", (automation_id,))
            await db.commit()
            return cur.rowcount > 0


class NotificationRepository:
    @staticmethod
    async def create(
        title: str,
        message: str,
        level: str = "info",
        task_id: Optional[str] = None,
        automation_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        nid = f"notif_{uuid.uuid4().hex[:8]}"
        now = utc_iso()
        async with get_db_connection() as db:
            await db.execute(
                """
                INSERT INTO notifications (id, task_id, automation_id, level, title, message, read, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (nid, task_id, automation_id, level, title, message, now),
            )
            await db.commit()
        return {
            "id": nid,
            "task_id": task_id,
            "automation_id": automation_id,
            "level": level,
            "title": title,
            "message": message,
            "read": False,
            "created_at": now,
        }

    @staticmethod
    async def list_all(unread_only: bool = False, limit: int = 40) -> List[Dict[str, Any]]:
        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            where = "WHERE read = 0" if unread_only else ""
            async with db.execute(
                f"SELECT * FROM notifications {where} ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ) as cur:
                rows = await cur.fetchall()
                out = []
                for r in rows:
                    d = dict(r)
                    d["read"] = bool(d.get("read", 0))
                    out.append(d)
                return out

    @staticmethod
    async def mark_read(notification_id: Optional[str] = None) -> int:
        async with get_db_connection() as db:
            if notification_id:
                cur = await db.execute("UPDATE notifications SET read = 1 WHERE id = ?", (notification_id,))
            else:
                cur = await db.execute("UPDATE notifications SET read = 1 WHERE read = 0")
            await db.commit()
            return cur.rowcount


class SystemControlRepository:
    @staticmethod
    async def get_flag(key: str, default: bool = False) -> bool:
        async with get_db_connection() as db:
            async with db.execute("SELECT value FROM system_control WHERE key = ?", (key,)) as cur:
                row = await cur.fetchone()
                if not row:
                    return default
                return str(row[0]).lower() in ("1", "true", "yes")

    @staticmethod
    async def set_flag(key: str, value: bool) -> None:
        now_str = utc_iso()
        async with get_db_connection() as db:
            await db.execute(
                """
                INSERT INTO system_control (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, "true" if value else "false", now_str),
            )
            await db.commit()

