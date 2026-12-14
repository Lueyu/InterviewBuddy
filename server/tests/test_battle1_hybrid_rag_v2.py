"""TDD tests for Task 5: Pre-RAG Query Rewriter, Pure Read-Only 4-Stage Hybrid RAG v2, and Role-Split Knowledge API."""
from __future__ import annotations

import secrets

import pytest
from credential_fixtures import enroll_token
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event

from app.ai.rag import retrieve_knowledge_v2
from app.ai.rag.knowledge_indexer import ingest_knowledge_document_bytes
from app.ai.rag.providers import reset_default_rag_providers
from app.ai.rag.query_rewriter import rewrite_conversational_query
from app.main import app
from app.models import Workspace
from app.platform.auth.developer_tokens import issue_developer_token


@pytest.fixture(autouse=True)
def _opt_in_local_onnx(monkeypatch: pytest.MonkeyPatch):
    pytest.importorskip("fastembed")
    monkeypatch.setenv("RAG_DISABLE_LOCAL_ONNX", "0")
    reset_default_rag_providers()
    yield
    reset_default_rag_providers()


@pytest.mark.asyncio
async def test_prerag_query_rewriter_gates_turn1_and_resolves_multi_turn_anaphora():
    # Turn 1 self-contained query -> 0ms passthrough (`triggered=False`)
    r1 = await rewrite_conversational_query(
        "pgvector HNSW 索引的 ef_search 参数有什么作用？",
        prior_turns=[],
    )
    assert r1.triggered is False
    assert r1.rewritten_query == "pgvector HNSW 索引的 ef_search 参数有什么作用？"

    # Turn 2 with explicit standalone entities -> passthrough (`triggered=False`)
    r2 = await rewrite_conversational_query(
        "Raft 协议里的 PreVote 预投票怎么防止网络分区节点回来捣乱？",
        prior_turns=[{"role": "user", "content": "先聊聊分布式共识"}],
    )
    assert r2.triggered is False

    # Turn 2 with pronoun / ellipsis ("那把它的第二个参数调大呢？内存开销怎么算？") -> triggers entity carry-over!
    r3 = await rewrite_conversational_query(
        "那把它的 ef_construction 调大呢？它的内存开销怎么算？",
        prior_turns=[
            {"role": "user", "content": "请解释 PostgreSQL pgvector HNSW 索引的 m 与 ef_construction 参数"},
            {"role": "assistant", "content": "HNSW 每个节点维护多层近邻边，m 控制每层最大连接数。"},
        ],
    )
    assert r3.triggered is True
    assert "pgvector" in r3.rewritten_query.lower() or "hnsw" in r3.rewritten_query.lower()


@pytest.mark.asyncio
async def test_rewrite_requires_workspace_and_never_loses_query_terms(monkeypatch):
    from app.ai.llm import model_registry, workspace_resolver
    from app.ai.llm.adapter import AgentAdapter
    from app.ai.llm.structured_output import StructuredCallResult

    calls = []

    async def owner(session, workspace_id):
        calls.append(("identity", workspace_id))
        return False, 83

    async def config(workspace_id, **kwargs):
        calls.append((workspace_id, kwargs["is_owner"], kwargs["slot"]))
        return {"provider": "custom", "model": "fast", "api_key": "unit", "base_url": "https://unit.invalid"}

    async def structured(self, messages, schema, **kwargs):
        scope = kwargs["billing_scope"]
        calls.append((scope.workspace_id, scope.account_id, kwargs["stream"], kwargs["inject_schema_hint"],
                      kwargs["cfg"]["thinking"]))
        return StructuredCallResult(ok=True, parsed=schema(anchor="pgvector HNSW"))

    monkeypatch.setattr(workspace_resolver, "resolve_workspace_owner_context", owner)
    monkeypatch.setattr(model_registry, "resolve_effective_llm_config", config)
    monkeypatch.setattr(AgentAdapter, "complete_structured", structured)
    turns = [{"role": "user", "content": "如何选择 pgvector HNSW 的 m 值？"}]
    query = "那把它调大但不增加 ef_search 有何影响？"
    missing = await rewrite_conversational_query(query, prior_turns=turns)
    disabled = await rewrite_conversational_query(query, prior_turns=turns, workspace_id=71, allow_llm=False)
    assert missing.fallback_reason == "workspace_required"
    assert disabled.fallback_reason == "disabled" and not calls
    actual = await rewrite_conversational_query(query, prior_turns=turns, workspace_id=71)
    assert calls == [("identity", 71), (71, False, "fast"), (71, 83, True, True, "disabled")]
    assert actual.method == "llm_structured" and actual.fallback_reason is None
    assert actual.rewritten_query == f"pgvector HNSW {query}"

    # An answer, imaginary referent, or a truncated history may not replace the user's text.
    rejected = await rewrite_conversational_query(query, prior_turns=[{"content": "Kafka 复制"}], workspace_id=71)
    assert rejected.fallback_reason == "ungrounded_anchor"
    assert "pgvector" not in rejected.rewritten_query and query in rejected.rewritten_query

    count = len(calls)
    private = await rewrite_conversational_query(
        query, prior_turns=[{"content": "Redis password=unit-placeholder"}], workspace_id=71
    )
    assert private.fallback_reason == "sensitive_context"
    assert len(calls) == count and private.rewritten_query == query

    async def timeout(*args, **kwargs):
        from types import SimpleNamespace

        error = {"kind": "timeout", "detail": "private content"}
        return StructuredCallResult(ok=False, last_result=SimpleNamespace(error=error))

    monkeypatch.setattr(AgentAdapter, "complete_structured", timeout)
    failure = await rewrite_conversational_query(query, prior_turns=turns, workspace_id=71)
    assert failure.method == "entity_carryover" and failure.fallback_reason == "timeout"
    assert query in failure.rewritten_query and "private content" not in repr(failure)
    long_query = "那把它调大" + "计算" * 130 + "且不要增加 ef_search"
    intact = await rewrite_conversational_query(long_query, prior_turns=turns, workspace_id=71)
    assert intact.rewritten_query == long_query and not intact.triggered


@pytest.mark.asyncio
async def test_pure_read_only_4stage_rag_okapi_bm25_negation_small_to_big_and_refusal(db_session, test_workspace):
    foreign_ws = Workspace(slug=f"ragv2-foreign-{secrets.token_hex(4)}", name="Foreign Tenant")
    db_session.add(foreign_ws)
    await db_session.flush()

    # Document 1: Multi-section technical manual with negation contrast + multi-section details
    hnsw_doc_md = (
        "<!-- cp:loc=第 3 页 -->\n"
        "# PostgreSQL 向量检索生产手册\n\n"
        "## 3.1 何时不建议直接使用默认 HNSW\n\n"
        "当多租户查询携带高过滤比 WHERE workspace_id 条件且目标租户仅占全表 0.1% 时，不建议直接使用默认无迭代的 HNSW，"
        "因为后过滤（Post-filtering）会在固定 ef_search 候选集内把绝大多数非本租户节点剔除，导致返回结果不足甚至零召回。"
        "必须在事务内开启 SET LOCAL hnsw.iterative_scan = 'relaxed_order'。\n\n"
        "<!-- cp:loc=第 4 页 -->\n"
        "## 3.2 HNSW 内存容量估算公式\n\n"
        "512 维 float32 向量单条数据体量为 2048 字节，加上 HNSW 图结构邻接表（约 1.3 倍开销），"
        "每百万条分块约需占用 3.2 GB 共享缓冲区内存（shared_buffers / maintenance_work_mem）。\n"
    ).encode("utf-8")

    affirmative_distractor_md = (
        "<!-- cp:loc=第 1 页 -->\n"
        "# 全表无过滤近邻搜索指南\n\n"
        "## 1.1 为什么建议优先采用默认 HNSW\n\n"
        "在没有任何 WHERE 过滤条件的全表百万级稠密向量搜索场景下，强烈建议优先采用默认 HNSW 索引以获得 2ms 级延迟。\n"
    ).encode("utf-8")

    foreign_secret_md = (
        "# 外租户机密文档\n\n"
        "外租户独有的 iterative_scan 内部压测密钥 SECRET_TENANT_999。\n"
    ).encode("utf-8")

    d1 = await ingest_knowledge_document_bytes(
        db_session, workspace_id=test_workspace.id, file_name="pgvector_manual.md", raw_bytes=hnsw_doc_md
    )
    await ingest_knowledge_document_bytes(
        db_session, workspace_id=test_workspace.id, file_name="unfiltered_ann.md", raw_bytes=affirmative_distractor_md
    )
    await ingest_knowledge_document_bytes(
        db_session, workspace_id=foreign_ws.id, file_name="foreign_secret.md", raw_bytes=foreign_secret_md
    )

    # Assert ZERO SQL writes (`INSERT` / `UPDATE` / `DELETE`) occur on the retrieval read path!
    write_statements: list[str] = []

    def _sql_guard(_conn, _cursor, statement, _parameters, _context, _executemany):
        verb = statement.lstrip().split(None, 1)[0].upper() if statement.strip() else ""
        if verb in {"INSERT", "UPDATE", "DELETE"}:
            write_statements.append(statement)

    sync_engine = db_session.bind.sync_engine
    event.listen(sync_engine, "before_cursor_execute", _sql_guard)
    try:
        # 1. Negation query ranks `pgvector_manual.md` ("何时不建议直接使用默认 HNSW") #1 above affirmative distractor!
        res_std = await retrieve_knowledge_v2(
            db_session,
            workspace_id=test_workspace.id,
            query="为什么在苛刻过滤条件下不建议直接用默认 HNSW？同时内存开销怎么估算？",
            include_debug=False,
        )
        assert write_statements == [], f"Read path executed unexpected writes: {write_statements}"
        assert res_std["results"], "Expected answerable results"
        top_hit = res_std["results"][0]
        assert top_hit["document_id"] == d1.id
        assert "iterative_scan" in top_hit["excerpt"]
        # Complementary multi-parent assembly keeps BOTH section 3.1 and section 3.2 in ascending parent order!
        assert "3.2 GB" in top_hit["excerpt"]
        # Standard User payload strips all internal `_debug` telemetry & `cp:loc=` comments
        assert "_debug" not in top_hit
        assert "diagnostics" not in res_std
        assert "cp:loc=" not in top_hit["excerpt"]
        assert all("SECRET_TENANT_999" not in r["excerpt"] for r in res_std["results"])

        # 2. Developer payload includes full 4-stage telemetry
        res_dev = await retrieve_knowledge_v2(
            db_session,
            workspace_id=test_workspace.id,
            query="为什么在苛刻过滤条件下不建议直接用默认 HNSW？",
            include_debug=True,
        )
        assert "diagnostics" in res_dev
        assert "_debug" in res_dev["results"][0]
        assert res_dev["results"][0]["_debug"]["ce_score"] > 0.10

        # 3. Pure Chinese out-of-domain unanswerable query (no Latin identifiers!) -> clean refusal (`results == []`)!
        res_ood = await retrieve_knowledge_v2(
            db_session,
            workspace_id=test_workspace.id,
            query="增值税留抵退税的进项构成比例怎么计算？",
            include_debug=False,
        )
        assert res_ood["results"] == []
        assert write_statements == []
    finally:
        event.remove(sync_engine, "before_cursor_execute", _sql_guard)


@pytest.mark.asyncio
async def test_knowledge_api_role_split_permissions_and_cross_tenant_isolation(db_session):
    owner_pat = f"owner-kb-pat-{secrets.token_urlsafe(28)}"
    await enroll_token(db_session, owner_pat)
    tok_row, dev_token = await issue_developer_token(db_session, note="RAG Dev", days=30)
    await db_session.commit()

    transport = ASGITransport(app=app)

    # Register Standard User (first account -> personal owner, tier='standard') and Developer User (second account -> tier='developer')
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as std_client, AsyncClient(
        transport=transport, base_url="http://127.0.0.1:8000"
    ) as dev_client:
        r1 = await std_client.post(
            "/api/v1/auth/register",
            json={"username": "std_learner", "password": "safe-learner-pass-2026", "account_tier": "standard"},
        )
        assert r1.status_code == 201, r1.text

        r2 = await dev_client.post(
            "/api/v1/auth/register",
            json={
                "username": "rag_engineer",
                "password": "safe-engineer-pass-2026",
                "account_tier": "developer",
                "developer_token": dev_token,
            },
        )
        assert r2.status_code == 201, r2.text

        # Standard user uploads a CSV knowledge file (?sync=true for deterministic test completion)
        up_std = await std_client.post(
            "/api/v1/knowledge/documents?sync=true",
            files=[("files", ("latency_slo.csv", b"Service,P99_ms\ngateway,15\nreranker,38\n", "text/csv"))],
        )
        assert up_std.status_code == 201, up_std.text
        std_doc = up_std.json()["items"][0]
        std_doc_id = std_doc["id"]
        # Standard user list/detail MUST NOT leak `_debug`, `parser_meta`, or `active_embedding_model`
        assert "_debug" not in std_doc
        assert "parser_meta" not in std_doc

        detail_std = await std_client.get(f"/api/v1/knowledge/documents/{std_doc_id}")
        assert detail_std.status_code == 200
        assert "cp:loc=" not in detail_std.json()["clean_markdown"]
        assert "_debug" not in detail_std.json()

        # Standard user calling developer-only `/diagnostics` or `/sandbox-query` -> rejected 403!
        diag_forbidden = await std_client.get(f"/api/v1/knowledge/documents/{std_doc_id}/diagnostics")
        assert diag_forbidden.status_code == 403
        sbx_forbidden = await std_client.post(
            "/api/v1/knowledge/sandbox-query", json={"query": "gateway P99"}
        )
        assert sbx_forbidden.status_code == 403

        # Developer cannot inspect Standard User's document (`std_doc_id` belongs to another workspace -> 404)!
        cross_diag = await dev_client.get(f"/api/v1/knowledge/documents/{std_doc_id}/diagnostics")
        assert cross_diag.status_code == 404

        # Developer uploads to their OWN workspace -> gets `_debug` telemetry, `/diagnostics`, and `/sandbox-query`!
        up_dev = await dev_client.post(
            "/api/v1/knowledge/documents?sync=true",
            files=[
                (
                    "files",
                    (
                        "raft_prevote.md",
                        "# Raft 共识\n\n## PreVote 预投票\n\n网络分区恢复节点通过 PreVote 避免打断当前合法 Leader。\n".encode(
                            "utf-8"
                        ),
                        "text/markdown",
                    ),
                )
            ],
        )
        assert up_dev.status_code == 201, up_dev.text
        dev_doc = up_dev.json()["items"][0]
        dev_doc_id = dev_doc["id"]
        assert "_debug" in dev_doc
        assert dev_doc["_debug"]["child_chunk_count"] >= 1

        diag_ok = await dev_client.get(f"/api/v1/knowledge/documents/{dev_doc_id}/diagnostics")
        assert diag_ok.status_code == 200
        assert len(diag_ok.json()["parent_chunks"]) >= 1
        assert len(diag_ok.json()["child_chunks"]) >= 1

        sbx_ok = await dev_client.post(
            "/api/v1/knowledge/sandbox-query",
            json={"query": "PreVote 怎么防止分区恢复节点打断 Leader"},
        )
        assert sbx_ok.status_code == 200, sbx_ok.text
        sbx_data = sbx_ok.json()
        assert "diagnostics" in sbx_data
        assert sbx_data["results"][0]["document_id"] == dev_doc_id
