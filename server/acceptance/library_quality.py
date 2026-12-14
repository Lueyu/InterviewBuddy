"""Offline stratified benchmark evaluator for InterviewBuddy library retrieval (KNOWN_ISSUES A4).

Evaluates `study_chat_context.library_sources` over the SHA-256-locked 72-query
`library_quality_v1.json` fixture across 4 strata (`exact_term`,
`colloquial_paraphrase`, `cross_source_synthesis`, `unanswerable`) against an
isolated PostgreSQL `*_test` database, blocking all non-loopback network calls.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import json
import math
import os
import socket
import statistics
import subprocess
import sys
import tempfile
import zipfile
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter
from unittest.mock import patch
from urllib.parse import urlparse
from uuid import uuid4

import asyncpg
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

FIXTURE_FILENAME = "library_quality_v1.json"
FIXTURE_SHA256 = "a159bb5a2a8386eb40245aa0ee7c391476d3405624babb01fbce649cb15ad68e"
STRATA = ("exact_term", "colloquial_paraphrase", "cross_source_synthesis", "unanswerable")
SOURCE_KINDS = ("library_question", "library_interview_set", "library_note")
K_VALUES = (5, 12)
RETRIEVAL_FILES = (
    "server/app/services/study_chat_context.py",
    "server/app/services/study_evidence_search.py",
    "server/app/services/study_project_evidence.py",
)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_fixture(path: Path | None = None, expected_sha256: str = FIXTURE_SHA256) -> dict:
    fixture_path = path or (Path(__file__).resolve().parent / FIXTURE_FILENAME)
    raw = fixture_path.read_bytes()
    actual = digest(raw)
    if actual != expected_sha256:
        raise ValueError(
            f"Fixture SHA-256 mismatch: expected {expected_sha256}, got {actual}"
        )
    fixture = json.loads(raw.decode("utf-8"))
    if fixture.get("format") != 1:
        raise ValueError("Unsupported library fixture format")
    ids = [q["id"] for q in fixture["queries"]]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate query ID in library fixture")
    return fixture


def _is_loopback_host(host: object) -> bool:
    if not isinstance(host, str) or not host.strip():
        return False
    return host.strip().lower() in {"127.0.0.1", "localhost", "::1"}


def _is_loopback_address(address: object) -> bool:
    if isinstance(address, tuple) and address:
        return _is_loopback_host(address[0])
    return False


@contextmanager
def block_outbound_network():
    """Permit only loopback connections (for isolated PG *_test DB), reject all external I/O."""
    orig_connect = socket.socket.connect
    orig_connect_ex = socket.socket.connect_ex
    orig_create = socket.create_connection
    orig_async_create = asyncio.BaseEventLoop.create_connection
    orig_base_sock_connect = asyncio.BaseEventLoop.sock_connect

    def guarded_connect(self, address):
        if not _is_loopback_address(address):
            raise RuntimeError(f"Outbound network blocked during offline evaluation: {address!r}")
        return orig_connect(self, address)

    def guarded_connect_ex(self, address):
        if not _is_loopback_address(address):
            raise RuntimeError(f"Outbound network blocked during offline evaluation: {address!r}")
        return orig_connect_ex(self, address)

    def guarded_create(address, *args, **kwargs):
        if not _is_loopback_address(address):
            raise RuntimeError(f"Outbound network blocked during offline evaluation: {address!r}")
        return orig_create(address, *args, **kwargs)

    async def guarded_async_create(self, protocol_factory, host=None, port=None, *args, **kwargs):
        if host is not None and not _is_loopback_host(host):
            raise RuntimeError(f"Outbound async network blocked during offline evaluation: {(host, port)!r}")
        return await orig_async_create(self, protocol_factory, host=host, port=port, *args, **kwargs)

    async def guarded_base_sock_connect(self, sock, address):
        if not _is_loopback_address(address):
            raise RuntimeError(f"Outbound async socket blocked during offline evaluation: {address!r}")
        return await orig_base_sock_connect(self, sock, address)

    with ExitStack() as stack:
        stack.enter_context(patch.object(socket.socket, "connect", guarded_connect))
        stack.enter_context(patch.object(socket.socket, "connect_ex", guarded_connect_ex))
        stack.enter_context(patch.object(socket, "create_connection", guarded_create))
        stack.enter_context(patch.object(asyncio.BaseEventLoop, "create_connection", guarded_async_create))
        stack.enter_context(patch.object(asyncio.BaseEventLoop, "sock_connect", guarded_base_sock_connect))
        proactor_events = getattr(asyncio, "proactor_events", None)
        base_proactor = getattr(proactor_events, "BaseProactorEventLoop", None) if proactor_events else None
        if base_proactor is not None and hasattr(base_proactor, "sock_connect"):
            orig_proactor_sock_connect = base_proactor.sock_connect

            async def guarded_proactor_sock_connect(self, sock, address):
                if not _is_loopback_address(address):
                    raise RuntimeError(f"Outbound async socket blocked during offline evaluation: {address!r}")
                return await orig_proactor_sock_connect(self, sock, address)

            stack.enter_context(patch.object(base_proactor, "sock_connect", guarded_proactor_sock_connect))
        yield


def _dcg(rels: list[int], k: int) -> float:
    total = 0.0
    for idx, rel in enumerate(rels[:k], start=1):
        if rel > 0:
            total += (2**rel - 1) / math.log2(idx + 1)
    return total


def score_query_result(
    case: dict,
    sources: list[dict],
    key_by_item: dict[tuple[str, str], str],
    foreign_items: set[tuple[str, str]],
    latency_ms: float,
) -> dict:
    """Score one `library_sources` output against gold relevance annotations."""
    gold_by_pair: dict[tuple[str, str], dict] = {
        (rel["kind"], rel["key"]): rel for rel in case["relevant"]
    }
    summary = {}
    ranked_items: list[dict] = []
    foreign_leaks = 0
    seen_pairs: set[tuple[str, str]] = set()

    for src in sources:
        kind = src.get("kind")
        if kind == "library_summary":
            try:
                summary = json.loads(src.get("text") or "{}")
            except Exception:
                summary = {}
            continue
        if kind not in SOURCE_KINDS:
            continue
        raw_id = str(src.get("id"))
        if (kind, raw_id) in foreign_items:
            foreign_leaks += 1
        logical_key = key_by_item.get((kind, raw_id))
        pair = (kind, logical_key) if logical_key else (kind, f"unknown:{raw_id}")
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        rel = gold_by_pair.get(pair)
        grade = int(rel["grade"]) if rel else 0
        span_hit = bool(
            rel and rel["span"].casefold() in str(src.get("text") or "").casefold()
        )
        ranked_items.append(
            {
                "kind": kind,
                "key": logical_key or raw_id,
                "grade": grade,
                "relevant": bool(rel),
                "span_hit": span_hit,
            }
        )

    is_positive = bool(gold_by_pair)
    rels = [item["grade"] for item in ranked_items]
    ideal_rels = sorted((int(r["grade"]) for r in gold_by_pair.values()), reverse=True)

    hits_at: dict[str, int] = {}
    recall_at: dict[str, float | None] = {}
    ndcg_at: dict[str, float | None] = {}
    for k in K_VALUES:
        hits = sum(1 for item in ranked_items[:k] if item["relevant"])
        hits_at[str(k)] = hits
        if is_positive:
            recall_at[str(k)] = hits / len(gold_by_pair)
            idcg = _dcg(ideal_rels, k)
            ndcg_at[str(k)] = (_dcg(rels, k) / idcg) if idcg > 0 else 0.0
        else:
            recall_at[str(k)] = None
            ndcg_at[str(k)] = None

    first_rank = next(
        (idx for idx, item in enumerate(ranked_items, start=1) if item["relevant"]),
        None,
    )
    rr = (1.0 / first_rank) if (is_positive and first_rank is not None) else (0.0 if is_positive else None)

    retrieved_gold = [item for item in ranked_items if item["relevant"]]
    span_hits = sum(1 for item in retrieved_gold if item["span_hit"])

    empty_ok = (not ranked_items) and ("提示" in summary) if not is_positive else None

    return {
        "id": case["id"],
        "stratum": case["stratum"],
        "query": case["query"],
        "is_positive": is_positive,
        "relevant_count": len(gold_by_pair),
        "returned_count": len(ranked_items),
        "hits_at": hits_at,
        "recall_at": recall_at,
        "ndcg_at": ndcg_at,
        "first_hit_rank": first_rank,
        "reciprocal_rank": rr,
        "retrieved_gold_count": len(retrieved_gold),
        "span_hits": span_hits,
        "unanswerable_empty_ok": empty_ok,
        "foreign_leaks": foreign_leaks,
        "latency_ms": round(latency_ms, 3),
        "terms": summary.get("检索词", []),
        "ranked_keys": [f"{it['kind']}:{it['key']}" for it in ranked_items[:12]],
    }


def aggregate_metrics(rows: list[dict], fixture: dict) -> dict:
    def _summarize(subset: list[dict]) -> dict:
        pos = [r for r in subset if r["is_positive"]]
        neg = [r for r in subset if not r["is_positive"]]
        latencies = sorted(r["latency_ms"] for r in subset)
        p50 = round(statistics.median(latencies), 3) if latencies else 0.0
        p95_idx = min(len(latencies) - 1, max(0, math.ceil(0.95 * len(latencies)) - 1))
        p95 = round(latencies[p95_idx], 3) if latencies else 0.0

        recall_summary: dict[str, dict] = {}
        ndcg_summary: dict[str, float | None] = {}
        for k in K_VALUES:
            ks = str(k)
            if pos:
                macro = sum(r["recall_at"][ks] for r in pos) / len(pos)
                pooled_hits = sum(r["hits_at"][ks] for r in pos)
                pooled_rel = sum(r["relevant_count"] for r in pos)
                recall_summary[ks] = {
                    "macro": round(macro, 4),
                    "pooled": round(pooled_hits / pooled_rel, 4) if pooled_rel else None,
                    "pooled_hits": pooled_hits,
                    "pooled_relevant": pooled_rel,
                }
                ndcg_summary[ks] = round(sum(r["ndcg_at"][ks] for r in pos) / len(pos), 4)
            else:
                recall_summary[ks] = {"macro": None, "pooled": None, "pooled_hits": 0, "pooled_relevant": 0}
                ndcg_summary[ks] = None

        mrr = round(sum(r["reciprocal_rank"] for r in pos) / len(pos), 4) if pos else None
        tot_ret_gold = sum(r["retrieved_gold_count"] for r in pos)
        tot_span_hits = sum(r["span_hits"] for r in pos)
        span_rate = round(tot_span_hits / tot_ret_gold, 4) if tot_ret_gold else None
        empty_prec = (
            round(sum(1 for r in neg if r["unanswerable_empty_ok"]) / len(neg), 4)
            if neg
            else None
        )
        return {
            "count": len(subset),
            "positives": len(pos),
            "unanswerable": len(neg),
            "recall_at": recall_summary,
            "mrr": mrr,
            "ndcg_at": ndcg_summary,
            "span_hit_rate": span_rate,
            "unanswerable_empty_precision": empty_prec,
            "foreign_workspace_leak_count": sum(r["foreign_leaks"] for r in subset),
            "latency_ms_p50": p50,
            "latency_ms_p95": p95,
        }

    # Source-kind recall across all positive queries.
    case_by_id = {q["id"]: q for q in fixture["queries"]}
    row_by_id = {r["id"]: r for r in rows}
    by_source_kind: dict[str, dict] = {}
    for kind in SOURCE_KINDS:
        gold_total = 0
        hit_total = 0
        for qid, case in case_by_id.items():
            targets = [f"{r['kind']}:{r['key']}" for r in case["relevant"] if r["kind"] == kind]
            if not targets:
                continue
            gold_total += len(targets)
            returned = set(row_by_id[qid]["ranked_keys"])
            hit_total += sum(1 for t in targets if t in returned)
        by_source_kind[kind] = {
            "hits": hit_total,
            "relevant": gold_total,
            "recall_at_12": round(hit_total / gold_total, 4) if gold_total else None,
        }

    return {
        "overall": _summarize(rows),
        "by_stratum": {
            stratum: _summarize([r for r in rows if r["stratum"] == stratum])
            for stratum in STRATA
        },
        "by_source_kind": by_source_kind,
    }


async def seed_fixture_corpus(session, fixture: dict) -> tuple[int, dict[tuple[str, str], str], set[tuple[str, str]]]:
    """Seed deterministic benchmark corpus into an isolated DB session."""
    from app.models import (
        ImportSession,
        Question,
        Skill,
        StudyNote,
        StudyNoteVersion,
        StudySession,
        Workspace,
    )

    tag = uuid4().hex[:8]
    ws = Workspace(slug=f"a4-eval-{tag}", name="A4 Eval Workspace", is_eval=True)
    other_ws = Workspace(slug=f"a4-foreign-{tag}", name="A4 Foreign Workspace", is_eval=True)
    session.add_all([ws, other_ws])
    await session.flush()

    existing_skills = {
        s.key: s for s in (await session.scalars(select(Skill))).all()
    }
    skills_by_key: dict[str, Skill] = dict(existing_skills)
    for sk in fixture["corpus"]["skills"]:
        if sk["key"] not in skills_by_key:
            row = Skill(key=sk["key"], name=sk["name"], description=sk["name"], dimensions=[])
            session.add(row)
            skills_by_key[sk["key"]] = row
    await session.flush()

    key_by_item: dict[tuple[str, str], str] = {}
    foreign_items: set[tuple[str, str]] = set()

    for q in fixture["corpus"]["questions"]:
        row = Question(
            workspace_id=ws.id,
            short_code=f"A4-{tag}-{q['key']}",
            title=q["title"],
            qtype="open",
            topic=q["topic"],
            skill_id=skills_by_key[q["skill"]].id,
            difficulty=q["difficulty"],
            tags=q.get("tags", []),
            keywords=q.get("keywords", []),
            company=q.get("company"),
            source_type="USER_PRIVATE",
        )
        session.add(row)
        await session.flush()
        key_by_item[("library_question", str(row.id))] = q["key"]

    for fq in fixture["corpus"]["foreign_questions"]:
        row = Question(
            workspace_id=other_ws.id,
            short_code=f"A4F-{tag}-{fq['key']}",
            title=fq["title"],
            qtype="open",
            topic=fq["topic"],
            skill_id=skills_by_key[fq["skill"]].id,
            difficulty=fq["difficulty"],
            tags=fq.get("tags", []),
            keywords=fq.get("keywords", []),
            source_type="USER_PRIVATE",
        )
        session.add(row)
        await session.flush()
        foreign_items.add(("library_question", str(row.id)))

    for idx, iset in enumerate(fixture["corpus"]["interview_sets"]):
        set_id = f"a4-{tag}-{iset['key']}"
        imp = ImportSession(
            short_code=f"IMA4-{tag}-{idx}",
            workspace_id=ws.id,
            status=ImportSession.STATUS_APPROVED,
            meta={
                "interview_sets": [
                    {
                        "id": set_id,
                        "title": iset["title"],
                        "project_name": iset["project_name"],
                        "questions": iset["questions"],
                    }
                ]
            },
        )
        session.add(imp)
        key_by_item[("library_interview_set", set_id)] = iset["key"]

    for idx, fset in enumerate(fixture["corpus"]["foreign_interview_sets"]):
        set_id = f"a4f-{tag}-{fset['key']}"
        imp = ImportSession(
            short_code=f"IMA4F-{tag}-{idx}",
            workspace_id=other_ws.id,
            status=ImportSession.STATUS_APPROVED,
            meta={
                "interview_sets": [
                    {
                        "id": set_id,
                        "title": fset["title"],
                        "project_name": fset["project_name"],
                        "questions": fset["questions"],
                    }
                ]
            },
        )
        session.add(imp)
        foreign_items.add(("library_interview_set", set_id))

    for n in fixture["corpus"]["notes"]:
        st = StudySession(workspace_id=ws.id, title=n["title"], status="active", context={})
        session.add(st)
        await session.flush()
        note = StudyNote(workspace_id=ws.id, origin_session_id=st.id, title=n["title"])
        session.add(note)
        await session.flush()
        ver = StudyNoteVersion(
            note_id=note.id,
            title=n["title"],
            body=n["body"],
            author="user",
            sources=[],
            session_ids=[st.id],
            coverage=[],
        )
        session.add(ver)
        await session.flush()
        note.current_version_id = ver.id
        key_by_item[("library_note", str(note.id))] = n["key"]

    for fn in fixture["corpus"]["foreign_notes"]:
        st = StudySession(workspace_id=other_ws.id, title=fn["title"], status="active", context={})
        session.add(st)
        await session.flush()
        note = StudyNote(workspace_id=other_ws.id, origin_session_id=st.id, title=fn["title"])
        session.add(note)
        await session.flush()
        ver = StudyNoteVersion(
            note_id=note.id,
            title=fn["title"],
            body=fn["body"],
            author="user",
            sources=[],
            session_ids=[st.id],
            coverage=[],
        )
        session.add(ver)
        await session.flush()
        note.current_version_id = ver.id
        foreign_items.add(("library_note", str(note.id)))

    await session.flush()
    return ws.id, key_by_item, foreign_items


async def evaluate_library_suite(session, fixture: dict, *, library_sources_fn=None) -> dict:
    """Evaluate all 72 queries in `fixture` against `session` (isolated *_test DB)."""
    if library_sources_fn is None:
        from app.domains.study.context_snapshot import library_sources as library_sources_fn

    ws_id, key_by_item, foreign_items = await seed_fixture_corpus(session, fixture)
    rows: list[dict] = []
    from app.ai.llm.adapter.telemetry_sink import eval_context

    with eval_context(), block_outbound_network():
        for case in fixture["queries"]:
            t0 = perf_counter()
            result = await library_sources_fn(session, ws_id, case["query"])
            elapsed_ms = (perf_counter() - t0) * 1000.0
            rows.append(
                score_query_result(case, result["sources"], key_by_item, foreign_items, elapsed_ms)
            )
    return {
        "fixture_version": fixture["version"],
        "fixture_sha256": FIXTURE_SHA256,
        "metrics": aggregate_metrics(rows, fixture),
        "cases": rows,
    }


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout


def _source_manifest(repo: Path) -> dict[str, str]:
    out = {}
    for rel in RETRIEVAL_FILES:
        p = repo / rel
        if p.is_file():
            out[rel] = digest(p.read_bytes())
    return out


def _scrub_provider_env() -> None:
    for key in tuple(os.environ):
        if (
            key.endswith("_API_KEY")
            or key.startswith(("FEEDBACK_", "SMTP_"))
            or key
            in {
                "GITHUB_TOKEN",
                "GITCODE_TOKEN",
                "LLM_PROVIDER",
                "STUDY_STRONG_API_KEY",
            }
        ):
            os.environ[key] = ""
    os.environ["PORTAL_AUTO_MERGE"] = "false"


async def _prepare_isolated_db(base_url: str, server_dir: Path) -> tuple[str, str, str]:
    source = make_url(base_url)
    if not _is_loopback_host(source.host):
        raise RuntimeError(f"Isolated evaluation DB host must be loopback, got {source.host!r}")
    db_name = f"interviewbuddy_a4_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}_test"
    test_url = source.set(database=db_name).render_as_string(hide_password=False)
    if not urlparse(test_url).path.endswith("_test"):
        raise RuntimeError("Isolated evaluation DB must end with _test")
    admin_dsn = source.set(database="postgres").render_as_string(hide_password=False).replace("+asyncpg", "")
    conn = await asyncpg.connect(admin_dsn)
    try:
        await conn.execute(f'CREATE DATABASE "{db_name}"')
    finally:
        await conn.close()
    if str(server_dir) not in sys.path:
        sys.path.insert(0, str(server_dir))
    engine = create_async_engine(test_url, poolclass=NullPool)
    from app.models import Base

    async with engine.begin() as c:
        await c.run_sync(Base.metadata.create_all)
    await engine.dispose()

    migrations_dir = server_dir / "migrations"
    mig_conn = await asyncpg.connect(test_url.replace("+asyncpg", ""))
    try:
        for path in sorted(migrations_dir.glob("*.sql")):
            await mig_conn.execute(path.read_text(encoding="utf-8"))
    finally:
        await mig_conn.close()
    return test_url, admin_dsn, db_name


async def _drop_isolated_db(admin_dsn: str, db_name: str) -> None:
    if not db_name.endswith("_test"):
        return
    conn = await asyncpg.connect(admin_dsn)
    try:
        await conn.execute(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
    finally:
        await conn.close()


async def _run_single_eval(server_dir: Path, fixture_path: Path, db_url: str) -> dict:
    _scrub_provider_env()
    os.environ["DATABASE_URL"] = db_url
    if str(server_dir) not in sys.path:
        sys.path.insert(0, str(server_dir))
    fixture = read_fixture(fixture_path)
    engine = create_async_engine(db_url, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    try:
        async with factory() as session:
            report = await evaluate_library_suite(session, fixture)
            await session.rollback()
            return report
    finally:
        await engine.dispose()


def _eval_auto_quality_retrieval(server_dir: Path) -> dict:
    """Run auto_quality_v1 project-evidence retrieval metrics offline for A7 ablation."""
    helper = (
        "import asyncio, json, os, sys, tempfile\n"
        "from pathlib import Path\n"
        "from unittest.mock import patch\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "from acceptance import auto_quality as aq\n"
        "from app.domains.study import chat as study_chat, project_evidence as study_project_evidence\n"
        "async def run():\n"
        "    fname, sha = aq.FIXTURE_SUITES['primary']\n"
        "    fixture = aq.read_fixture(Path(sys.argv[1]) / 'acceptance' / fname, sha)\n"
        "    with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, aq.offline_environment(), clear=True):\n"
        "        roots = Path(tmp) / 'roots'\n"
        "        for proj, files in fixture['projects'].items():\n"
        "            for rel, content in files.items():\n"
        "                dest = roots / proj / rel\n"
        "                dest.parent.mkdir(parents=True, exist_ok=True)\n"
        "                dest.write_bytes(content.encode('utf-8'))\n"
        "        rows = [await aq.run_retrieval(study_chat, study_project_evidence, c, roots, fixture['projects']) for c in fixture['retrieval']]\n"
        "        print(json.dumps({'fixture_sha256': sha, 'metrics': aq.retrieval_metrics(rows)}, ensure_ascii=False))\n"
        "asyncio.run(run())\n"
    )
    out = subprocess.check_output([sys.executable, "-c", helper, str(server_dir)], text=True)
    return json.loads(out)


def _eval_library_in_subprocess(server_dir: Path, fixture_path: Path, db_url: str) -> dict:
    helper = (
        "import asyncio, json, sys\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "sys.path.insert(0, sys.argv[2])\n"
        "from acceptance.library_quality import _run_single_eval\n"
        "res = asyncio.run(_run_single_eval(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]))\n"
        "print(json.dumps(res, ensure_ascii=False))\n"
    )
    evaluator_root = str(Path(__file__).resolve().parents[1])
    out = subprocess.check_output(
        [sys.executable, "-c", helper, evaluator_root, str(server_dir), str(fixture_path), db_url],
        text=True,
    )
    return json.loads(out)


def _materialize_ref(repo: Path, ref: str, target_dir: Path) -> str:
    rev = _git(repo, "rev-parse", f"{ref}^{{commit}}").decode().strip()
    archive = _git(repo, "archive", "--format=zip", rev, "server")
    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        zf.extractall(target_dir)
    return rev


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate InterviewBuddy library retrieval offline (A4).")
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--baseline", type=str, default=None, help="Optional git ref for pre-A7 baseline comparison.")
    parser.add_argument("--database-url", type=str, default=os.environ.get("DATABASE_URL", ""))
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()

    repo = args.repo.resolve()
    server_dir = repo / "server"
    fixture_path = server_dir / "acceptance" / FIXTURE_FILENAME
    read_fixture(fixture_path)  # fail-closed SHA-256 verification

    if not args.database_url:
        raise SystemExit("DATABASE_URL (pointing to an isolated PG instance) is required")

    candidate_sha = _git(repo, "rev-parse", "HEAD").decode().strip()
    db_url, admin_dsn, db_name = asyncio.run(_prepare_isolated_db(args.database_url, server_dir))
    try:
        candidate_lib = _eval_library_in_subprocess(server_dir, fixture_path, db_url)
        candidate_proj = _eval_auto_quality_retrieval(server_dir)

        report: dict = {
            "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            "benchmark": "library_retrieval_lexical_baseline_v1",
            "fixture": FIXTURE_FILENAME,
            "fixture_sha256": FIXTURE_SHA256,
            "candidate_sha": candidate_sha,
            "source_manifest_sha256": _source_manifest(repo),
            "candidate": {
                "library": candidate_lib["metrics"],
                "project_retrieval": candidate_proj,
            },
            "per_case_summary": [
                {
                    "id": c["id"],
                    "stratum": c["stratum"],
                    "recall_at_5": c["recall_at"]["5"],
                    "recall_at_12": c["recall_at"]["12"],
                    "reciprocal_rank": c["reciprocal_rank"],
                    "unanswerable_empty_ok": c["unanswerable_empty_ok"],
                    "latency_ms": c["latency_ms"],
                }
                for c in candidate_lib["cases"]
            ],
        }

        if args.baseline:
            with tempfile.TemporaryDirectory(prefix="a4-baseline-") as tmp:
                base_root = Path(tmp)
                baseline_sha = _materialize_ref(repo, args.baseline, base_root)
                base_server = base_root / "server"
                baseline_lib = _eval_library_in_subprocess(base_server, fixture_path, db_url)
                baseline_proj = _eval_auto_quality_retrieval(base_server)
                report["baseline_sha"] = baseline_sha
                report["baseline"] = {
                    "library": baseline_lib["metrics"],
                    "project_retrieval": baseline_proj,
                }
                c_ov = candidate_lib["metrics"]["overall"]
                b_ov = baseline_lib["metrics"]["overall"]
                c_pr = candidate_proj["metrics"]
                b_pr = baseline_proj["metrics"]
                report["delta_candidate_minus_baseline"] = {
                    "library_recall_at_5_macro": round(c_ov["recall_at"]["5"]["macro"] - b_ov["recall_at"]["5"]["macro"], 4),
                    "library_recall_at_12_macro": round(c_ov["recall_at"]["12"]["macro"] - b_ov["recall_at"]["12"]["macro"], 4),
                    "library_mrr": round(c_ov["mrr"] - b_ov["mrr"], 4),
                    "library_ndcg_at_12": round(c_ov["ndcg_at"]["12"] - b_ov["ndcg_at"]["12"], 4),
                    "library_unanswerable_empty_precision": round(
                        c_ov["unanswerable_empty_precision"] - b_ov["unanswerable_empty_precision"], 4
                    ),
                    "library_latency_p50_ms": round(c_ov["latency_ms_p50"] - b_ov["latency_ms_p50"], 3),
                    "project_recall_at_5_pooled": round(
                        c_pr["recall_at"]["5"]["pooled"] - b_pr["recall_at"]["5"]["pooled"], 4
                    ),
                    "project_recall_at_8_macro": round(
                        c_pr["recall_at"]["8"]["macro"] - b_pr["recall_at"]["8"]["macro"], 4
                    ),
                }
    finally:
        asyncio.run(_drop_isolated_db(admin_dsn, db_name))

    encoded = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(encoded, encoding="utf-8", newline="\n")
    print(json.dumps({
        "fixture_sha256": report["fixture_sha256"],
        "candidate_library_overall": report["candidate"]["library"]["overall"],
        "candidate_library_by_stratum": {
            k: {
                "recall_at_5": v["recall_at"]["5"]["macro"],
                "recall_at_12": v["recall_at"]["12"]["macro"],
                "mrr": v["mrr"],
                "ndcg_at_12": v["ndcg_at"]["12"],
                "empty_precision": v["unanswerable_empty_precision"],
            }
            for k, v in report["candidate"]["library"]["by_stratum"].items()
        },
        "delta": report.get("delta_candidate_minus_baseline"),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
