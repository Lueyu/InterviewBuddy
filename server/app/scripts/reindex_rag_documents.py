"""Idempotent CLI to re-chunk & re-embed existing KnowledgeDocument rows after token-chunker or model upgrades."""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from sqlalchemy import select

SERVER_DIR = Path(__file__).resolve().parents[2]
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from app.ai.rag.knowledge_indexer.store import reindex_knowledge_document
from app.ai.rag.providers import get_optional_embedding_provider
from app.db import SessionLocal
from app.models import KnowledgeDocument

log = logging.getLogger(__name__)


async def reindex_documents(
    *,
    workspace_id: int | None = None,
    force: bool = False,
    limit: int = 0,
) -> dict[str, int]:
    """Reindex READY documents whose `active_embedding_model` differs from current provider (or all when `force=True`)."""
    embedder = get_optional_embedding_provider()
    target_model = embedder.model_id if embedder is not None else "bm25-lexical-fallback"

    async with SessionLocal() as session:
        stmt = select(KnowledgeDocument.id, KnowledgeDocument.active_embedding_model).where(
            KnowledgeDocument.status == KnowledgeDocument.STATUS_READY
        )
        if workspace_id is not None:
            stmt = stmt.where(KnowledgeDocument.workspace_id == workspace_id)
        stmt = stmt.order_by(KnowledgeDocument.id.asc())
        if limit > 0:
            stmt = stmt.limit(limit)
        rows = (await session.execute(stmt)).all()

    total = len(rows)
    reindexed = 0
    skipped = 0
    failed = 0

    for doc_id, active_model in rows:
        if not force and (active_model or "") == target_model:
            skipped += 1
            continue
        try:
            async with SessionLocal() as session:
                doc = await session.get(KnowledgeDocument, int(doc_id))
                if doc is None or not (doc.parsed_markdown or "").strip():
                    skipped += 1
                    continue
                await reindex_knowledge_document(session, doc)
                await session.commit()
                reindexed += 1
        except Exception as exc:
            failed += 1
            log.warning("reindex_doc_failed doc_id=%s err=%s", doc_id, type(exc).__name__)

    return {
        "total_scanned": total,
        "reindexed": reindexed,
        "skipped": skipped,
        "failed": failed,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Idempotently reindex KnowledgeDocument chunks and embeddings.")
    parser.add_argument("--workspace-id", type=int, default=None, help="Limit reindex to a single workspace ID.")
    parser.add_argument("--force", action="store_true", help="Reindex even when active_embedding_model already matches.")
    parser.add_argument("--limit", type=int, default=0, help="Optional maximum number of documents to scan.")
    args = parser.parse_args()
    summary = asyncio.run(reindex_documents(workspace_id=args.workspace_id, force=args.force, limit=args.limit))
    print(summary)
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
