import json
from typing import List, Optional
import aiosqlite

from backend.database.db import get_db_connection
from backend.schemas.research import (
    ClaimStatus,
    ContradictionRecord,
    EvidenceSupportType,
    ResearchClaim,
    ResearchReport,
    ResearchSource,
    ResearchSourceStatus,
    SourceExcerpt,
)


class ResearchRepository:
    """SQLite persistence for multi-source research provenance, claims, and verified reports."""

    @staticmethod
    async def save_source(source: ResearchSource) -> None:
        async with get_db_connection() as db:
            await db.execute(
                """
                INSERT OR REPLACE INTO research_sources (
                    id, task_id, url, title, domain, status, error_message,
                    raw_excerpt, content_hash, retrieved_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    source.id,
                    source.task_id,
                    source.url,
                    source.title,
                    source.domain,
                    source.status.value,
                    source.error_message,
                    source.raw_excerpt,
                    source.content_hash,
                    source.retrieved_at,
                ),
            )
            await db.commit()

    @staticmethod
    async def save_claim(claim: ResearchClaim) -> None:
        async with get_db_connection() as db:
            await db.execute(
                """
                INSERT OR REPLACE INTO research_claims (
                    id, task_id, claim_text, topic_key, support_type, verification_status,
                    supporting_source_ids_json, contradicting_source_ids_json, excerpts_json,
                    verification_note, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    claim.id,
                    claim.task_id,
                    claim.claim_text,
                    claim.topic_key,
                    claim.support_type.value,
                    claim.verification_status.value,
                    json.dumps(claim.supporting_source_ids),
                    json.dumps(claim.contradicting_source_ids),
                    json.dumps([ex.model_dump() for ex in claim.excerpts]),
                    claim.verification_note,
                    claim.created_at,
                ),
            )
            await db.commit()

    @staticmethod
    async def save_report(report: ResearchReport) -> None:
        async with get_db_connection() as db:
            await db.execute(
                """
                INSERT OR REPLACE INTO research_reports (
                    id, task_id, research_question, search_queries_json,
                    contradictions_json, limitations_json, summary_markdown,
                    metrics_json, generated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report.id,
                    report.task_id,
                    report.research_question,
                    json.dumps(report.search_queries),
                    json.dumps([c.model_dump() for c in report.contradictions]),
                    json.dumps(report.limitations),
                    report.summary_markdown,
                    json.dumps(report.metrics),
                    report.generated_at,
                ),
            )
            await db.commit()

    @staticmethod
    async def get_sources(task_id: str) -> List[ResearchSource]:
        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM research_sources WHERE task_id = ? ORDER BY retrieved_at ASC",
                (task_id,),
            ) as cursor:
                rows = await cursor.fetchall()
        return [
            ResearchSource(
                id=r["id"],
                task_id=r["task_id"],
                url=r["url"],
                title=r["title"],
                domain=r["domain"],
                status=ResearchSourceStatus(r["status"]),
                error_message=r["error_message"],
                raw_excerpt=r["raw_excerpt"],
                content_hash=r["content_hash"],
                retrieved_at=r["retrieved_at"],
                prompt_injection_flagged=bool(
                    r["error_message"] and str(r["error_message"]).startswith("Prompt injection pattern flagged")
                ),
            )
            for r in rows
        ]

    @staticmethod
    async def get_claims(task_id: str) -> List[ResearchClaim]:
        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM research_claims WHERE task_id = ? ORDER BY created_at ASC",
                (task_id,),
            ) as cursor:
                rows = await cursor.fetchall()
        claims: List[ResearchClaim] = []
        for r in rows:
            excerpts = [SourceExcerpt(**e) for e in json.loads(r["excerpts_json"] or "[]")]
            claims.append(
                ResearchClaim(
                    id=r["id"],
                    task_id=r["task_id"],
                    claim_text=r["claim_text"],
                    topic_key=r["topic_key"],
                    support_type=EvidenceSupportType(r["support_type"]),
                    verification_status=ClaimStatus(r["verification_status"]),
                    supporting_source_ids=json.loads(r["supporting_source_ids_json"] or "[]"),
                    contradicting_source_ids=json.loads(r["contradicting_source_ids_json"] or "[]"),
                    excerpts=excerpts,
                    verification_note=r["verification_note"],
                    created_at=r["created_at"],
                )
            )
        return claims

    @staticmethod
    async def get_report(task_id: str) -> Optional[ResearchReport]:
        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM research_reports WHERE task_id = ? ORDER BY generated_at DESC LIMIT 1",
                (task_id,),
            ) as cursor:
                row = await cursor.fetchone()
        if not row:
            return None
        sources = await ResearchRepository.get_sources(task_id)
        claims = await ResearchRepository.get_claims(task_id)
        contradictions = [ContradictionRecord(**c) for c in json.loads(row["contradictions_json"] or "[]")]
        return ResearchReport(
            id=row["id"],
            task_id=row["task_id"],
            research_question=row["research_question"],
            search_queries=json.loads(row["search_queries_json"] or "[]"),
            sources=sources,
            claims=claims,
            contradictions=contradictions,
            limitations=json.loads(row["limitations_json"] or "[]"),
            summary_markdown=row["summary_markdown"],
            metrics=json.loads(row["metrics_json"] or "{}"),
            generated_at=row["generated_at"],
        )
