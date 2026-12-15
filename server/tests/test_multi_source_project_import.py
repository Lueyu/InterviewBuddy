"""TDD suite for multi-source project ingestion (GitHub/Gitee/GitLab/GitCode/LinkedIn/CN job sites/text/resume)."""
from __future__ import annotations

import base64
import json

import httpx
import pytest


def test_classify_all_supported_project_source_platforms():
    from app.domains.project.source_ingest import classify_project_source_url

    cases = [
        ("https://github.com/Lueyu/lueyu.github.io", "github", "code_repo", "Lueyu", "lueyu.github.io", ""),
        ("https://github.com/Lueyu/CareerPilot/tree/dev/server", "github", "code_repo", "Lueyu", "CareerPilot", "dev"),
        ("https://github.com/Lueyu", "github", "code_profile", "Lueyu", "", ""),
        ("https://gitee.com/mindspore/mindspore", "gitee", "code_repo", "mindspore", "mindspore", ""),
        ("https://gitlab.com/org/sub/service-api/-/tree/main", "gitlab", "code_repo", "org/sub", "service-api", "main"),
        ("https://gitcode.com/eBackup/open-eBackup", "gitcode", "code_repo", "eBackup", "open-eBackup", ""),
        ("https://bitbucket.org/teamx/core-engine", "bitbucket", "code_repo", "teamx", "core-engine", ""),
        ("https://www.linkedin.com/in/lueyu-ai/", "linkedin", "recruitment", "lueyu-ai", "", ""),
        ("https://www.zhipin.com/web/geek/resume", "zhipin", "recruitment", "", "", ""),
        ("https://www.liepin.com/resume/12345", "liepin", "recruitment", "", "", ""),
        ("https://maimai.cn/contact/share/card?u=abc", "maimai", "recruitment", "", "", ""),
        ("https://www.lagou.com/wn/jobs/123.html", "lagou", "recruitment", "", "", ""),
        ("https://www.zhaopin.com/resume/abc", "zhaopin", "recruitment", "", "", ""),
        ("https://jobs.51job.com/all/co123.html", "51job", "recruitment", "", "", ""),
        ("https://www.nowcoder.com/users/12345", "nowcoder", "recruitment", "", "", ""),
        ("https://juejin.cn/post/731234567890", "juejin", "showcase", "", "", ""),
        ("https://www.yuque.com/team/doc/arch", "yuque", "showcase", "", "", ""),
        ("https://lueyu.github.io/", "portfolio", "showcase", "", "", ""),
    ]
    for url, provider, category, owner, repo, branch in cases:
        parsed = classify_project_source_url(url)
        assert parsed["provider"] == provider, f"provider mismatch for {url}: {parsed}"
        assert parsed["category"] == category, f"category mismatch for {url}: {parsed}"
        assert parsed["owner"] == owner, f"owner mismatch for {url}: {parsed}"
        assert parsed["repo"] == repo, f"repo mismatch for {url}: {parsed}"
        assert parsed["branch"] == branch, f"branch mismatch for {url}: {parsed}"


@pytest.mark.asyncio
async def test_safe_fetch_blocks_ssrf_redirect_to_private_ip(monkeypatch):
    from app.domains.project import source_ingest

    async def _allow_public(endpoint, policy, timeout=3.0):
        if endpoint.origin.host in ("127.0.0.1", "169.254.169.254", "localhost"):
            from app.platform.security.outbound import OutboundPolicyError
            raise OutboundPolicyError("OUTBOUND_PRIVATE_IP_BLOCKED")
        return None

    monkeypatch.setattr(source_ingest, "vetted_target", _allow_public)

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "evil.example.com":
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})
        return httpx.Response(200, text="should never be reached")

    transport = httpx.MockTransport(_handler)
    outcome = await source_ingest.safe_fetch_external_url(
        "https://evil.example.com/start",
        transport=transport,
    )
    assert outcome.ok is False
    assert outcome.error_kind == "ssrf_blocked"


@pytest.mark.asyncio
@pytest.mark.usefixtures('self_hosted_source_runtime')
async def test_scan_github_repo_fetches_readme_languages_tree_and_manifest(monkeypatch):
    from app.domains.project import ephemeral_scanner, source_ingest

    async def _noop_vetted(endpoint, policy, timeout=3.0):
        return None

    async def _fake_gh_token():
        return "ghp_test_token_123456"

    monkeypatch.setattr(source_ingest, "vetted_target", _noop_vetted)
    monkeypatch.setattr(source_ingest, "_resolve_github_token", _fake_gh_token)

    seen_auth: list[str | None] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers.get("Authorization"))
        path = request.url.path
        if path == "/repos/Lueyu/lueyu.github.io":
            return httpx.Response(
                200,
                json={
                    "name": "lueyu.github.io",
                    "description": "Pixel-style personal homepage with browser-side multi-turn tool-calling Agent",
                    "language": "TypeScript",
                    "topics": ["typescript", "agent", "react"],
                    "default_branch": "main",
                    "stargazers_count": 42,
                },
            )
        if path == "/repos/Lueyu/lueyu.github.io/readme":
            return httpx.Response(
                200,
                text=(
                    "# Lueyu's homepage\n\n"
                    "Pixel-style personal homepage with a browser-side multi-turn Agent built with React and TypeScript.\n"
                    "Serverless FC backend validates tool whitelists and rate limits.\n"
                ),
            )
        if path == "/repos/Lueyu/lueyu.github.io/languages":
            return httpx.Response(200, json={"TypeScript": 45000, "JavaScript": 6000, "CSS": 3000})
        if path == "/repos/Lueyu/lueyu.github.io/git/trees/main":
            return httpx.Response(
                200,
                json={
                    "tree": [
                        {"path": "README.md", "type": "blob", "size": 1200},
                        {"path": "package.json", "type": "blob", "size": 500},
                        {"path": "src/lib/agentRuntime.ts", "type": "blob", "size": 4000},
                        {"path": "src/lib/agentTools.ts", "type": "blob", "size": 3200},
                        {"path": "fc/index.js", "type": "blob", "size": 2500},
                    ],
                    "truncated": False,
                },
            )
        if path == "/repos/Lueyu/lueyu.github.io/contents/package.json":
            raw_pkg = json.dumps({"name": "lueyu-homepage", "dependencies": {"react": "^18.3.0", "vite": "^5.0.0"}})
            return httpx.Response(
                200,
                json={"encoding": "base64", "content": base64.b64encode(raw_pkg.encode()).decode()},
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)
    dossier = await _scan_local_adapter(
        "https://github.com/Lueyu/lueyu.github.io",
        role_hint="AI Agent 应用开发工程师",
        transport=transport,
    )
    assert dossier["fetch_status"] == "live"
    assert dossier["fetch_mode"] == "live"
    assert dossier["provider"] == "github"
    assert dossier["default_branch"] == "main"
    assert "TypeScript" in dossier["stack"]
    assert "React" in dossier["stack"]
    assert "src/lib/agentRuntime.ts" in dossier["file_tree_sample"]
    assert "Pixel-style" in dossier["summary"] or "Agent" in dossier["summary"]
    assert any(a == "Bearer ghp_test_token_123456" for a in seen_auth)


@pytest.mark.asyncio
@pytest.mark.usefixtures('self_hosted_source_runtime')
async def test_scan_gitee_and_gitlab_live_api(monkeypatch):
    from app.domains.project import ephemeral_scanner, source_ingest

    async def _noop_vetted(endpoint, policy, timeout=3.0):
        return None

    monkeypatch.setattr(source_ingest, "vetted_target", _noop_vetted)

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "gitee.com" and request.url.path == "/api/v5/repos/acme/rag-hub":
            return httpx.Response(
                200,
                json={"name": "rag-hub", "description": "企业级 Hybrid RAG 知识检索引擎", "language": "Python", "default_branch": "master"},
            )
        if request.url.host == "gitee.com" and request.url.path == "/api/v5/repos/acme/rag-hub/readme":
            txt = "# RAG Hub\n使用 FastAPI + pgvector + Redis 构建混合检索与重排流水线，召回率提升 28%。"
            return httpx.Response(200, json={"content": base64.b64encode(txt.encode("utf-8")).decode("ascii")})
        if request.url.host == "gitlab.com" and "/api/v4/projects/" in request.url.path and request.url.path.endswith("/languages"):
            return httpx.Response(200, json={"Go": 82.5, "Python": 17.5})
        if request.url.host == "gitlab.com" and "/api/v4/projects/" in request.url.path and "/repository/files/" in request.url.path:
            return httpx.Response(200, text="# Order Gateway\nGo gRPC 分布式订单网关，支持幂等限流与灰度发布。")
        if request.url.host == "gitlab.com" and "/api/v4/projects/" in request.url.path:
            return httpx.Response(
                200,
                json={"name": "order-gateway", "description": "Go 订单网关", "default_branch": "main", "topics": ["golang", "grpc"]},
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)
    gitee_d = await _scan_local_adapter("https://gitee.com/acme/rag-hub", transport=transport)
    assert gitee_d["fetch_status"] == "live"
    assert gitee_d["provider"] == "gitee"
    assert "FastAPI" in gitee_d["stack"]
    assert "pgvector" in gitee_d["stack"]

    gitlab_d = await _scan_local_adapter("https://gitlab.com/team/order-gateway", transport=transport)
    assert gitlab_d["fetch_status"] == "live"
    assert gitlab_d["provider"] == "gitlab"
    assert "gRPC" in gitlab_d["stack"]


@pytest.mark.asyncio
async def test_linkedin_and_zhipin_authwall_detected_honestly_without_fake_text(monkeypatch):
    from app.domains.project import ephemeral_scanner, source_ingest

    async def _noop_vetted(endpoint, policy, timeout=3.0):
        return None

    monkeypatch.setattr(source_ingest, "vetted_target", _noop_vetted)

    def _handler(request: httpx.Request) -> httpx.Response:
        if "linkedin.com" in request.url.host:
            return httpx.Response(999, text="<html><title>Sign Up | LinkedIn</title><body>authwall</body></html>", headers={"content-type": "text/html"})
        if "zhipin.com" in request.url.host:
            return httpx.Response(
                200,
                text="<html><title>BOSS直聘-安全验证</title><body><script>var __zp_stoken__='';</script>请先扫码登录查看简历</body></html>",
                headers={"content-type": "text/html"},
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)

    li = await ephemeral_scanner.scan_external_project_url("https://www.linkedin.com/in/zhangsan/", transport=transport)
    assert li["provider"] == "linkedin"
    assert li["fetch_status"] in ("auth_required", "anti_bot_blocked", "login_wall_requires_capture")
    assert li["needs_manual_supplement"] is True
    assert "PDF" in li["platform_guidance"]
    assert "paste_text" in li["fallback_actions"]
    assert "upload_resume" in li["fallback_actions"]

    zp = await ephemeral_scanner.scan_external_project_url("https://www.zhipin.com/web/geek/resume", transport=transport)
    assert zp["provider"] == "zhipin"
    assert zp["fetch_status"] in ("auth_required", "anti_bot_blocked", "login_wall_requires_capture")
    assert zp["needs_manual_supplement"] is True
    assert "Boss" in zp["platform_guidance"] or "粘贴" in zp["platform_guidance"]


def test_extract_multiple_projects_from_pasted_chinese_and_linkedin_resume_text():
    from app.domains.project.source_ingest import extract_projects_from_text

    resume_text = """
项目经历

1. 智能客服多 Agent 编排平台（2024.06 - 2025.10）
角色：核心后端与 Agent 架构负责人
项目背景：面向百万日活电商客服场景，基于 Python、FastAPI、PostgreSQL、Redis 与 MCP 协议构建多轮工具调用工作流。
核心职责：主导 ReAct 工具调度网关、幂等审批流与混合 RAG 知识库检索重排。
项目成果：工具调用成功率提升至 98.4%，P95 首字延迟下降 45%，日均处理 35 万次会话。

2. 高并发实时风控特征网关（2023.02 - 2024.05）
角色：资深后端工程师
项目背景：基于 Go、Kafka、Redis 与 ClickHouse 打造毫秒级风控规则评估与实时特征计算服务。
核心职责：设计异步降级与布隆过滤器去重方案，解决大促峰值流量雪崩问题。
项目成果：峰值 QPS 达到 18000，P99 耗时稳定在 15ms 以内。
"""
    dossiers = extract_projects_from_text(
        resume_text,
        source_platform="zhipin",
        role_hint="AI Agent 应用开发工程师",
    )
    assert len(dossiers) == 2
    assert "智能客服" in dossiers[0]["name"]
    assert "FastAPI" in dossiers[0]["stack"]
    assert "98.4%" in dossiers[0]["profile"]["outcomes"] or "45%" in dossiers[0]["profile"]["outcomes"]
    assert dossiers[0]["provider"] == "zhipin"

    assert "风控" in dossiers[1]["name"]
    assert "Redis" in dossiers[1]["stack"]
    assert dossiers[1]["provider"] == "zhipin"


def test_extract_json_resume_and_html_upload_in_memory():
    from app.domains.project.ephemeral_scanner import extract_text_from_upload_bytes
    from app.domains.project.source_ingest import extract_projects_from_text

    json_resume = json.dumps({
        "basics": {"name": "Alex", "label": "AI Engineer"},
        "projects": [
            {
                "name": "VectorSearch Pro",
                "description": "Hybrid BM25 + pgvector search engine built with Python and FastAPI.",
                "highlights": ["Cut P95 latency by 38% via HNSW tuning"],
                "keywords": ["Python", "FastAPI", "pgvector"],
            },
            {
                "name": "EvalBench Studio",
                "description": "Automated LLM judge and regression benchmark harness in TypeScript and React.",
                "highlights": ["300+ regression scenarios in CI"],
                "keywords": ["TypeScript", "React"],
            },
        ],
    }).encode("utf-8")

    text, tree, file_kind = extract_text_from_upload_bytes("linkedin_resume.json", json_resume)
    assert file_kind == "json"
    assert "VectorSearch Pro" in text
    assert "EvalBench Studio" in text
    dossiers = extract_projects_from_text(text, source_platform="linkedin")
    assert len(dossiers) == 2
    assert dossiers[0]["name"] == "VectorSearch Pro"
    assert dossiers[1]["name"] == "EvalBench Studio"


async def _scan_local_adapter(url, *, role_hint=None, transport=None):
    """Exercise legacy local parsing adapters without routing a repository through the server ingress gate."""
    from app.domains.project import ephemeral_scanner, source_ingest, source_codehosts
    parsed = source_ingest.classify_project_source_url(url)
    fetch = {'github':source_codehosts._fetch_github_bundle,'gitee':source_codehosts._fetch_gitee_bundle,'gitlab':source_codehosts._fetch_gitlab_bundle}[parsed['provider']]
    bundle = await fetch(parsed, transport=transport)
    dossier = ephemeral_scanner._distill_dossier(name=parsed['repo'],text=bundle['text'],file_tree=bundle['file_tree'],source_kind='local_adapter_unit',role_hint=role_hint,extra={'provider':parsed['provider'],'fetch_status':bundle['fetch_status'],'fetch_mode':bundle['fetch_mode'],'default_branch':bundle['default_branch']})
    dossier['stack'] = list(dict.fromkeys([*dossier['stack'],*bundle.get('stack_hints',[])]))
    return dossier


@pytest.mark.asyncio
@pytest.mark.parametrize('profile',['cloud','self_hosted'])
@pytest.mark.parametrize('url',['https://github.com/acme/repo','https://gitee.com/acme/repo','https://gitlab.com/acme/repo'])
async def test_repository_url_server_ingress_never_calls_local_adapter(monkeypatch,profile,url):
    from app.domains.project import ephemeral_scanner
    monkeypatch.setenv('DEPLOYMENT_PROFILE',profile)
    calls=[]
    def forbidden(request):
        calls.append(request)
        raise AssertionError('server URL ingress must use consent-aware WSS, not code host HTTP')
    with pytest.raises(ValueError,match='DEVICE_REQUIRED'):
        await ephemeral_scanner.scan_external_project_url(url,transport=httpx.MockTransport(forbidden))
    assert calls==[]


@pytest.mark.parametrize("split", [True, False])
def test_single_project_uses_its_title_and_never_assigns_the_target_role(split):
    from app.domains.project.source_text import extract_projects_from_text

    for prefix in ("", "项目名称：", "## ", "Project: "):
        dossier, = extract_projects_from_text(
            f"{prefix}淡竹检索服务\n我负责应用层检索和引用核对，运维由同事负责。",
            role_hint="架构负责人", split_multiple=split,
        )
        assert dossier["name"] == "淡竹检索服务"
        assert not dossier["profile"]["role"]
        assert "架构负责人" not in str(dossier["memories"])
    declared, = extract_projects_from_text("项目：梧桐对账\n角色：后台开发\n我负责索引设计，对账由同事负责。")
    assert declared["profile"]["role"] == "后台开发"
    title_only, = extract_projects_from_text("项目名称：梧桐异步对账服务\n我负责对账任务的失败恢复，由同事处理财务核算。")
    assert "项目名称" not in title_only["summary"]
    assert not title_only["profile"]["decisions"]
    assert len(title_only["memories"]) == 1
    goal, = extract_projects_from_text("项目：梧桐对账\n目标职位：架构师\n我负责索引设计，对账由同事负责。")
    assert not goal["profile"]["role"]


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", ["部署由同事负责。", "我未上线。", "非本人", "Not mine."])
async def test_paste_short_limits_reach_project_evidence_without_inferring_ownership(
    db_session, test_workspace, limit,
):
    from app.domains.project.import_persistence import upsert_scanned_project_and_memories
    from app.domains.project.memory import active_project_memories
    from app.domains.project.source_text import extract_projects_from_text
    from app.domains.study.project_evidence import collect_project_evidence

    text = (
        "淡竹检索流程\n我负责应用层的检索和证据核对。把资料按章节切成小段，先用关键词和向量并行检索，再按排名融合并交给重排模型。\n"
        "我用试验数据核对租户边界。" + limit
    )
    dossier, = extract_projects_from_text(text, role_hint="部署负责人")
    project, _ = await upsert_scanned_project_and_memories(
        db_session, test_workspace, dossier, kind=dossier["provider"], commit=False,
    )
    sources = await collect_project_evidence(db_session, test_workspace.id, [], project.id, "部署由谁负责？")
    profile, = [x for x in sources if x["kind"] == "project_profile"]
    assert profile["provenance"] == "user_statement"
    assert limit in profile["text"] and "检索和证据核对" in profile["text"]
    assert "部署负责人" not in profile["text"] and "内存扫描生成" not in profile["text"]
    assert not dossier["profile"]["responsibilities"]
    assert not project.meta["raw_file_persisted"] and "raw_excerpt" not in project.meta
    memories = await active_project_memories(db_session, test_workspace.id, project.id)
    assert any(limit in memory.content for memory in memories)


def test_paste_short_segments_respect_project_boundaries_and_keep_non_text_noise_filter():
    from app.domains.project.ephemeral_scanner import _distill_dossier
    from app.domains.project.source_text import extract_projects_from_text

    first, second = extract_projects_from_text(
        "项目名称：青色账本\n我维护记录校验和历史差异核对。\n未上线。\n验证样本均为独立生成的测试数据。\n"
        "项目名称：紫色账本\n我负责核销前后的记录比对。\n已上线。\n" + "其余事项由当班维护组负责。" * 55
    )
    assert "未上线。" in first["summary"] and "已上线。" not in first["summary"]
    assert "已上线。" in second["summary"] and "未上线。" not in second["summary"]
    assert len(second["summary"]) <= 360 and len(second["key_highlights"]) <= 5
    scanned = _distill_dossier(
        name="sample", text="短标题。\nREADME\n这是扫描器已有的长句摘录。", file_tree=[],
        source_kind="ephemeral_upload", file_kind="zip",
    )
    assert scanned["summary"] == "这是扫描器已有的长句摘录。"


@pytest.mark.asyncio
async def test_paste_separates_same_title_and_memory_slots_but_repeating_is_idempotent(db_session, test_workspace):
    from app.domains.project.import_persistence import upsert_scanned_project_and_memories
    from app.domains.project.memory import active_project_memories
    from app.domains.project.source_text import extract_projects_from_text

    async def paste(text):
        dossier, = extract_projects_from_text(text)
        return await upsert_scanned_project_and_memories(
            db_session, test_workspace, dossier, kind=dossier["provider"], commit=False,
        )

    one = "项目名称：Echo 服务\n我负责调用链追溯和索引管理，核对引用来源并修复回归。"
    two = "项目名称：Echo 服务\n由我负责异步核账和入库校验，并记录脱敏后的流水摘要。"
    first, _ = await paste(one)
    second, _ = await paste(two)
    assert first.id != second.id
    original = await active_project_memories(db_session, test_workspace.id, first.id)
    assert original and all("异步核账" not in entry.content for entry in original)
    latest = await active_project_memories(db_session, test_workspace.id, second.id)
    assert latest and any("异步核账" in entry.content for entry in latest)
    assert {m.slot_key for m in original}.isdisjoint(m.slot_key for m in latest)
    repeated, changed = await paste(one.replace("\n", "\r\n"))
    assert repeated.id == first.id
    assert not changed
    assert "调用链追溯" in first.meta["description"]
    assert "异步核账" in second.meta["description"]
    assert len(await active_project_memories(db_session, test_workspace.id, first.id)) == len(original)


@pytest.mark.asyncio
async def test_undo_text_paste_archives_only_new_projects_and_retires_related_memories(db_session, test_workspace):
    from types import SimpleNamespace
    from app.domains.project.memory import active_project_memories
    from app.domains.project.plugin import import_text_op, undo_import_project
    from app.models import Project

    ctx = SimpleNamespace(workspace_id=test_workspace.id)
    params = {"pasted_text": "项目名称：月桂队列\n我负责服务端入队和去重，队列溢出有告警。"}
    original = await import_text_op(db_session, ctx, params)
    pid = original["project_id"]
    again = await import_text_op(db_session, ctx, params)
    assert again["project_id"] == pid
    assert original["undo_supported"] and not again["undo_supported"]
    assert not again["before"]["project_ids"]
    await undo_import_project(db_session, ctx, again["before"])
    assert (await db_session.get(Project, pid)).archived_at is None
    assert await active_project_memories(db_session, test_workspace.id, pid)
    await undo_import_project(db_session, ctx, original["before"])
    assert (await db_session.get(Project, pid)).archived_at is not None
    assert not await active_project_memories(db_session, test_workspace.id, pid)
    restored = await import_text_op(db_session, ctx, params)
    assert restored["project_id"] != pid
    assert await active_project_memories(db_session, test_workspace.id, restored["project_id"])
