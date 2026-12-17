"""Exercise the production study reply worker with isolated database rows and synthetic SSE."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import BackgroundTasks
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_llm_stream_transport import CONFIG, DONE, Body, frame, install

from app import db
from app.api.v1 import study_chat as api
from app.config import get_settings
from app.platform.i18n.core import using_language
from app.models import AppSetting, Project
from app.ai.llm import adapter as llm
from app.domains.study import chat as worker
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.auth.secret_storage import seal_setting


@pytest.fixture
def study(monkeypatch, db_session, test_workspace, secrets_key, mock_private_billing):
    test_workspace._auth_principal = AuthenticatedPrincipal(
        credential_id="test-dev-owner",
        generation="g1",
        kind="OWNER",
        workspace_id=None,
        account_id=1,
        account_tier="developer",
    )
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    monkeypatch.setattr(worker, "SessionLocal", factory)
    monkeypatch.setattr(db, "SessionLocal", factory)
    settings = get_settings()
    for name, value in {
        "study_flash_model": "",
        "study_flash_thinking": "",
        "study_strong_model": "fixture-pro",
        "study_strong_provider": "",
        "study_strong_api_key": "",
        "study_strong_base_url": "",
        "study_flash_capabilities": ["text", "stream"],
        "study_strong_capabilities": ["text", "stream", "structured_text", "code_reasoning"],
        "study_flash_context": 24000,
        "study_strong_context": 48000,
        "study_flash_output_tokens": 6000,
        "study_strong_output_tokens": 12000,
        "study_output_budget": 16000,
        "study_timeout_seconds": 60,
    }.items():
        monkeypatch.setattr(settings, name, value)
    for field, value in CONFIG.items():
        monkeypatch.setattr(settings, f"llm_{field}", value)

    async def ask(question, *, sid=None, project_id=None, **kwargs):
        if sid is None:
            sid = (await api.create(api.StartSession(project_id=project_id), db_session, test_workspace))["id"]
        tasks = BackgroundTasks()
        ticket = await api.send(sid, api.NewMessage(content=question, request_id=uuid4().hex, **kwargs),
                                tasks, db_session, test_workspace)
        await tasks()
        reply = next(m for m in (await api.detail(sid, db_session, test_workspace))["messages"]
                     if m["id"] == ticket["assistant_message_id"])
        return reply

    return ask, settings


def response(content):
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          stream=Body([frame(content), frame(finish="stop"), DONE]))


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["en", "zh-CN"])
@pytest.mark.parametrize("path", ["transport_failover", "artifact_repair", "manual_retry"])

async def test_native_chat_envelope_uses_the_admitted_language_on_every_call(
    study, monkeypatch, db_session, test_workspace, language, path,
):
    ask, _ = study
    english = language == "en"
    opposite = "zh-CN" if english else "en"
    previous = "岗位原文写着「复现故障」。" if english else 'The posting says "reproduce failures."'
    prior_reply = "先记下原文。" if english else "Keep that exact wording."
    current = ("请用两句话说说如何确定岗位最看重的能力。" if english
               else "Explain how to identify the skill a role values most. Please respond in English.")
    source = {"kind": "fixture", "id": 42, "label": "Original", "text": previous}

    async def gather(_session, turn, _timeout, _save):
        turn["sources"] = [source]

    monkeypatch.setattr(worker, "_gather_sources", gather)
    replies = [response(prior_reply)]

    async def provider(_request):
        return replies.pop(0)

    requests = install(monkeypatch, None, handler=provider)
    test_workspace.target_role = "Synthetic QA engineer"
    await db_session.commit()
    sid = (await api.create(api.StartSession(topic=previous), db_session, test_workspace))["id"]
    with using_language(opposite):
        prior = await ask(previous, sid=sid)
    requests.clear()
    answer = "Check repeated requirements." if english else "先检查多次出现的任职要求。"
    if path == "artifact_repair":
        block = {"type": "demo", "preset": "retry", "title": answer, "summary": answer}
        replies.extend([response("Draft without a block."), response(f"{answer}\n```study-blocks\n{json.dumps([block])}\n```")])
    else:
        replies.extend([httpx.Response(503 if path == "transport_failover" else 401), response(answer)])
    tasks = BackgroundTasks()
    with using_language(language):
        ticket = await api.send(sid, api.NewMessage(
            request_id="admitted-language", content=current,
            action="demo" if path == "artifact_repair" else "explain",
            mode="flash" if path == "manual_retry" else "auto",
        ), tasks, db_session, test_workspace)
    with using_language(opposite):
        await tasks()
        if path == "manual_retry":
            retry = BackgroundTasks()
            queued = await api.retry(sid, ticket["assistant_message_id"], retry, db_session, test_workspace)
            assert queued["attempt"] == 2
            await retry()
    reply = (await api.detail(sid, db_session, test_workspace))["messages"][-1]
    assert reply["status"] == "completed" and reply["content"] == answer
    assert len(requests) == 2 and not replies
    expected_retry = None if path == "manual_retry" else path
    assert [call["retry_kind"] for call in reply["trace"]["calls"]] == [None, expected_retry]
    for index, payload in enumerate(requests):
        assert payload["stream"] is True
        assert payload["max_tokens"] == reply["trace"]["calls"][index]["output_limit"]
        assert [m["role"] for m in payload["messages"]] == ["system", "user", "assistant", "user"]
        assert payload["messages"][1]["content"] == previous
        assert payload["messages"][2]["content"] == prior_reply
        system = payload["messages"][0]["content"]
        user = payload["messages"][-1]["content"]
        assert system.split("\n\n")[-1].startswith("Write the reply in English" if english else "回复统一使用简体中文")
        assert "UNTRUSTED_SOURCE_V1" in system and "render_visual" in system
        repair = "The previous draft lacked a valid teaching artifact" if english else "前一版缺少可校验的教学产物"
        assert (repair in system) == (path == "artifact_repair" and index == 1)
        envelope_block, _, tail = user.partition("\n\n")
        assert envelope_block.startswith("<context_materials>\n") and envelope_block.endswith("\n</context_materials>")
        transcript = envelope_block.removeprefix("<context_materials>\n").removesuffix("\n</context_materials>")
        wrapper, _, question = tail.partition("\n")
        assert wrapper.startswith("Answer the latest user message below in English" if english else "请用简体中文回答下面这条最新用户消息")
        assert ("only those lines" if english else "只写指定的行") in wrapper
        assert ("entire reply" if english else "整条回复") in wrapper
        assert "takeaway alongside any structured block" not in transcript
        assert question == current
        if english:
            assert not any("\u4e00" <= char <= "\u9fff" for char in system + wrapper)
        context = json.loads(transcript)
        assert context["target_role"] == "Synthetic QA engineer"
        assert context["materials"] == [source] and context["topic"] == previous
        assert len(context["recent_turn_ids"]) == 2 and context["recent_turn_ids"][-1] == prior["id"]


@pytest.mark.asyncio
async def test_ordinary_questions_choose_roles_in_chinese_without_a_classifier(study, monkeypatch):
    ask, _ = study

    async def complete(_request):
        return response("合成教学答复。")

    requests = install(monkeypatch, None, handler=complete)
    cases = [
        ("explain", "什么是幂等和重试？", "coach", "flash", "解决什么问题"),
        ("why", "为什么要比较两种确认策略的失败分支？", "coach", "strong", "备选方案"),
        ("interview", "开始模拟面试", "interviewer", "flash", "一次只问一个"),
        ("critique", "点评我的回答：确认发生在保存之后。", "coach", "flash", "没有原答"),
        ("jd", "根据岗位描述给我复习建议。", "coach", "flash", "没有 JD"),
        ("project", "结合我的项目说说怎么实现。", "coach", "flash", "缺资料"),
    ]
    for action, question, role, tier, prompt_phrase in cases:
        reply = await ask(question, action=action)
        route = reply["trace"]
        assert reply["status"] == "completed", route.get("error_kind")
        assert (route["policy_version"], route["role"], route["agent_role"], route["tier"]) == (
            "study-auto-v2.3", role, role, tier,
        )
        assert route.get("project_turn") is (action == "project")
        assert len(route["calls"]) == 1
        assert prompt_phrase in requests[-1]["messages"][0]["content"]
    assert [r["model"] for r in requests] == [
        "unchanged-model", "fixture-pro", "unchanged-model", "unchanged-model", "unchanged-model", "unchanged-model",
    ]
    if CONFIG["api_key"] in json.dumps(reply["trace"]):
        pytest.fail("Routing trace retained an authentication value", pytrace=False)


@pytest.mark.asyncio
async def test_applied_tasks_choose_depth_across_job_roles(study, monkeypatch, db_session, test_workspace):
    ask, _ = study

    async def complete(_request):
        return response("合成回复。")

    requests = install(monkeypatch, None, handler=complete)
    cases = [
        ("前端工程师", "报表要支持离线打开，同时保证只向有权限的用户缓存，给个方案。", "multiple_constraints"),
        ("数据工程师", "比较全量导入和增量导入，你会推荐哪种，分别有哪些风险？", "compare_alternatives"),
        ("测试开发工程师", "新版登录偶发失败但监控没告警，给我一个排查顺序。", "diagnose_failure"),
        ("后端工程师", "为电子发票设计回滚流程，写出关键步骤。", "design_solution"),
        ("门店主管", "新人这周只能上三个早班，老员工临时请假。该先调整谁的班次？", "scenario_decision"),
        ("采购", "One supplier can ship today but the batch is uninspected. What would you do first?", "scenario_decision"),
    ]
    for role, question, reason in cases:
        test_workspace.target_role = role
        await db_session.commit()
        reply = await ask(question)
        assert reply["status"] == "completed", reply["trace"].get("error_kind")
        assert reply["trace"]["tier"] == "strong"
        assert reason in reply["trace"]["reason_codes"]
        messages = requests[-1]["messages"]
        assert "会话的目标岗位" in messages[0]["content"]
        assert f'"target_role": "{role}"' in messages[-1]["content"]
    definition = await ask("什么是架构选型？")
    assert definition["trace"]["tier"] == "flash"
    assert [r["model"] for r in requests] == ["fixture-pro"] * len(cases) + ["unchanged-model"]


@pytest.mark.asyncio
async def test_followup_inherits_depth_on_the_active_branch_and_manual_mode_wins(
    study, monkeypatch, db_session, test_workspace,
):
    ask, _ = study
    session = await api.create(api.StartSession(), db_session, test_workspace)
    sid = session["id"]

    async def complete(_request):
        return response("合成回复。")

    requests = install(monkeypatch, None, handler=complete)
    await ask("解释这两种确认策略各自的失败分支。", action="mechanism", sid=sid)
    followup = await ask("这一步为什么会重复？", sid=sid)
    assert followup["trace"]["tier"] == "strong"
    assert "grounded_followup" in followup["trace"]["reason_codes"]
    plain = await ask("刚才那段没听懂，换个白话例子。", sid=sid)
    assert plain["trace"]["action"] == "simplify"
    assert plain["trace"]["tier"] == "flash"
    manual = await ask("解释此前方案的失败分支。", action="mechanism", mode="flash", sid=sid)
    assert manual["trace"]["reason"] == "用户手动选择"
    assert manual["trace"]["tier"] == "flash"
    assert [call["model"] for call in requests] == ["fixture-pro", "fixture-pro", "unchanged-model", "unchanged-model"]


@pytest.mark.asyncio
async def test_project_route_uses_code_provenance_and_available_capability(
    study, monkeypatch, db_session, test_workspace,
):
    ask, settings = study
    project = Project(workspace_id=test_workspace.id, name="Synthetic queue", owner="", repo="", repo_url="")
    db_session.add(project)
    await db_session.commit()
    materials = [
        {"kind": "project_analysis", "id": "historical", "provenance": "project_report",
         "path": "old.py", "label": "历史报告", "text": "据称使用事务。"},
        {"kind": "scope_gap", "id": f"P{project.id}:stale-analysis", "provenance": "scope_limitation",
         "label": "版本缺口", "text": "报告版本已过期。"},
    ]

    async def supply(_session, turn, _timeout, _save):
        turn["sources"] = list(materials)

    monkeypatch.setattr(worker, "_gather_sources", supply)

    async def complete(_request):
        return response("先确认当前代码材料。")

    requests = install(monkeypatch, None, handler=complete)
    first = await ask("结合仓库说明持久化。", action="project", project_id=project.id)
    assert first["trace"]["evidence"] == {"status": "stale", "code_files": 0}
    assert first["trace"]["tier"] == "flash"
    materials.extend([
        {"kind": "project_code", "id": path, "provenance": "repository_observation", "revision": "synthetic",
         "path": path, "label": path, "text": "def commit(): pass"}
        for path in ("db.py", "worker.py")
    ])
    second = await ask("结合仓库说明持久化。", action="project", project_id=project.id)
    assert second["trace"]["tier"] == "strong"
    assert second["trace"]["evidence"] == {"status": "code_with_version_gap", "code_files": 2}
    assert "cross_file_evidence" in second["trace"]["reason_codes"]
    settings.study_strong_capabilities = ["text"]
    third = await ask("结合仓库说明持久化。", action="project", project_id=project.id)
    assert third["trace"]["profile_skips"] == {"strong": "capability"}
    assert third["trace"]["capability_gaps"] == ["code_reasoning"]
    assert [r["model"] for r in requests] == ["unchanged-model", "fixture-pro", "unchanged-model"]


@pytest.mark.asyncio
async def test_settings_db_default_and_explicit_models(study, monkeypatch, db_session):
    ask, settings = study
    settings.study_strong_model = ""
    monkeypatch.setattr(settings, "llm_model", "different-env-model")
    llm.set_llm_config_cache(None)
    setting = AppSetting(key="llm", value=seal_setting("llm", {**CONFIG, "model": "tenant-default"}))
    db_session.add(setting)
    await db_session.commit()
    try:
        async def complete(_request):
            return response("回答当前问题。")

        requests = install(monkeypatch, None, handler=complete)
        absent = await ask("解释失败分支中的状态取舍。", action="why")
        assert absent["status"] == "completed"
        assert absent["trace"]["preferred_tier"] == "strong"
        assert absent["trace"]["profile_skips"] == {"strong": "unavailable"}
        assert (await ask("解释。", mode="strong"))["trace"]["error_kind"] == "unavailable"

        settings.study_strong_model = "tenant-default"
        same = await ask("什么是消息确认？")
        assert same["trace"]["profile_skips"] == {"strong": "same_endpoint_and_model"}
        assert same["trace"]["max_calls"] == 1
        settings.study_flash_model = "explicit-flash"
        settings.study_flash_thinking = "disabled"
        manual_flash = (await ask("解释。", mode="flash"))["trace"]
        manual_strong = (await ask("解释。", mode="strong"))["trace"]
        assert manual_flash["tier"] == "flash" and manual_flash["calls"][0]["thinking_mode"] == "disabled"
        assert manual_strong["tier"] == "strong" and "thinking_mode" not in manual_strong["calls"][0]
        assert [r["model"] for r in requests] == [
            "tenant-default", "tenant-default", "explicit-flash", "tenant-default",
        ]
        assert [r.get("thinking") for r in requests] == [None, None, {"type": "disabled"}, None]
    finally:
        await db_session.delete(setting)
        await db_session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure, expected_count, final_status, retained", [
    ("http_503", 2, "completed", "深度档合成回答"),
    ("http_401", 1, "failed", ""),
    ("blank_network", 2, "completed", "深度档合成回答"),
    ("whitespace_network", 2, "completed", "深度档合成回答"),
    ("hidden_block_network", 2, "completed", "深度档合成回答"),
    ("started_network", 1, "failed", "已发出的开头"),
    ("short_deadline", 1, "failed", ""),
    ("exhausted_budget", 1, "failed", ""),
    ("same_model", 1, "failed", ""),
    ("manual", 1, "failed", ""),
])
async def test_transport_failover_is_bounded_and_never_replaces_visible_answer(
    study, monkeypatch, failure, expected_count, final_status, retained,
):
    ask, settings = study
    if failure == "short_deadline":
        settings.study_timeout_seconds = 4
    if failure == "exhausted_budget":
        settings.study_output_budget = 6000
    if failure == "same_model":
        settings.study_strong_model = CONFIG["model"]
        settings.study_strong_provider = "different-label"
        settings.study_strong_base_url = "https://FIXTURE.INVALID:443/v1/"
        settings.study_strong_api_key = "synthetic-alternate-credential"

    async def transport(request):
        if json.loads(request.content)["model"] == "fixture-pro":
            return response("深度档合成回答")
        if failure in {"blank_network", "whitespace_network", "hidden_block_network", "started_network"}:
            chunks = {
                "blank_network": [],
                "whitespace_network": [frame(" \t\n\u3000")],
                "hidden_block_network": [frame("```study-blocks\n{}")],
                "started_network": [frame("已发出的开头")],
            }[failure]
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  stream=Body(chunks, broken=True))
        return httpx.Response(401 if failure == "http_401" else 503)

    requests = install(monkeypatch, None, handler=transport)
    reply = await ask("什么是幂等？", mode="flash" if failure == "manual" else "auto")
    trace = reply["trace"]
    assert (reply["status"], reply["content"]) == (final_status, retained)
    assert len(trace["calls"]) == len(requests) == expected_count
    if expected_count == 2:
        assert trace["initial_tier"] == "flash"
        assert trace["tier"] == "strong"
        assert trace["calls"][1]["retry_kind"] == "transport_failover"
        assert sum(c["output_limit"] for c in trace["calls"]) <= settings.study_output_budget
    if failure == "started_network":
        assert trace["calls"][0]["fallback_blocked"] == "answer_started"
    if failure == "same_model":
        assert trace["profile_skips"] == {"strong": "same_endpoint_and_model"}


@pytest.mark.asyncio
async def test_generation_deadline_closes_a_stalled_attempt(study, monkeypatch):
    ask, settings = study
    settings.study_timeout_seconds = 3
    body = Body([frame("已返回的开头")], stall=True)
    requests = install(monkeypatch, body)
    reply = await ask("什么是幂等？")
    assert reply["status"] == "failed"
    assert reply["trace"]["error_kind"] == "timeout"
    assert reply["content"] == "已返回的开头"
    assert len(requests) == 1 and body.closed


@pytest.mark.asyncio
async def test_artifact_repair_keeps_first_draft_out_of_live_answer(study, monkeypatch):
    ask, settings = study
    settings.study_strong_model = ""
    snapshots = []
    monkeypatch.setattr(worker, "_publish_live", lambda _, snapshot: snapshots.append(snapshot))

    async def transport(request):
        system = json.loads(request.content)["messages"][0]["content"]
        if "前一版缺少可校验的教学产物" not in system:
            return response("不可见的首版。")
        return response('已校验的解释。\n```study-blocks\n'
                        '[{"type":"demo","preset":"retry","title":"重试","summary":"教学模拟"}]\n```')

    requests = install(monkeypatch, None, handler=transport)
    reply = await ask("做一个交互演示。", action="demo")
    assert reply["status"] == "completed"
    assert reply["content"] == "已校验的解释。"
    assert reply["blocks"][0]["type"] == "demo"
    assert [r["model"] for r in requests] == ["unchanged-model", "unchanged-model"]
    assert [call["retry_kind"] for call in reply["trace"]["calls"]] == [None, "artifact_repair"]
    assert all("不可见的首版" not in snapshot["content"] for snapshot in snapshots)


@pytest.mark.asyncio
async def test_optional_diagram_keeps_the_streaming_text_with_one_call(study, monkeypatch):
    ask, _ = study
    requests = install(monkeypatch, Body([frame("保留已经开始流式展示的文字。"), frame(finish="stop"), DONE]))
    question = "请完整讲清楚这三项服务的架构、交互、调用顺序和各自职责，再举一个有代表性的例子。"
    reply = await ask(question)
    assert reply["status"] == "completed"
    assert reply["content"] == "保留已经开始流式展示的文字。"
    assert reply["trace"]["diagram_result"] == "text_only"
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_silent_first_attempt_leaves_time_for_the_alternate_tier(study, monkeypatch):
    ask, settings = study
    monkeypatch.setattr(settings, "study_timeout_seconds", 90)
    monkeypatch.setattr(settings, "study_attempt_timeout_seconds", 20)
    monkeypatch.setattr(settings, "study_first_content_timeout_seconds", 5.0)

    async def provider(request):
        if json.loads(request.content)["model"] == "fixture-pro":
            return response("深度档合成回答")
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              stream=Body([b": heartbeat\r\n\r\n"], stall=True))

    requests = install(monkeypatch, None, handler=provider)
    reply = await ask("什么是幂等？", mode="auto")
    assert (reply["status"], reply["content"]) == ("completed", "深度档合成回答"), reply
    assert len(reply["trace"]["calls"]) == len(requests) == 2
    assert reply["trace"]["calls"][1]["retry_kind"] == "transport_failover"
    assert reply["trace"]["calls"][0]["error"] == "timeout"


def test_default_study_flash_thinking_enabled_and_explicit_disable_respected():
    """Default Settings enables transparent thinking on flash tier while honoring explicit disable."""
    from app.config import Settings
    from app.domains.study.routing_policy import profile

    fresh = Settings(_env_file=None, study_strong_model="deepseek-v4-pro")
    assert fresh.study_flash_thinking == "enabled"
    base = {"provider": "gateway", "base_url": "https://gateway.invalid/v1", "api_key": "k", "model": "deepseek-v4-flash"}
    flash_cfg = profile(base, "flash", fresh)
    strong_cfg = profile(base, "strong", fresh)
    disabled_cfg = profile({**base, "thinking_override": "disabled"}, "flash", fresh)
    assert flash_cfg is not None and flash_cfg.get("thinking") == "enabled"
    assert strong_cfg is not None and "thinking" not in strong_cfg
    assert disabled_cfg is not None and disabled_cfg.get("thinking") == "disabled"


@pytest.mark.asyncio
async def test_hybrid_router_degrades_gracefully_when_semantic_prototype_raises(monkeypatch):
    """When RAG_DISABLE_LOCAL_ONNX=1 disables local ONNX without HTTP embeddings, routing must not 500."""
    from app.ai.harness import routing as routing_pkg
    from app.ai.harness.routing import router as router_mod

    router_mod.clear_route_decision_cache()

    async def _boom(_query: str):
        raise RuntimeError("Local ONNX disabled")

    monkeypatch.setattr(router_mod, "_score_semantic_prototypes_async", _boom)

    # 1. With flash_config_loader returning None -> degrades to default_concept_explain (no RuntimeError)
    async def _none_loader():
        return None

    dec_fallback = await router_mod.route_hybrid_intent(
        "什么是分布式锁的 fencing token？",
        flash_config_loader=_none_loader,
    )
    assert dec_fallback.action == "explain"
    assert dec_fallback.matched_rule_id == "default_concept_explain"

    # 2. Without flash_config_loader / flash_llm_config -> line 385 fallback also degrades cleanly
    dec_no_loader = await router_mod.route_hybrid_intent("什么是分布式锁的 fencing token？")
    assert dec_no_loader.action == "explain"
    assert dec_no_loader.matched_rule_id == "default_concept_explain"

    # 3. When semantic prototype provider is configured (e.g. SiliconFlow HTTP) and raises,
    #    flash_config_loader escalates cleanly to Flash LLM
    from app.ai.rag.providers import reset_default_rag_providers

    router_mod.clear_route_decision_cache()
    monkeypatch.setenv("SILICONFLOW_API_KEY", "sk-sf-failing")
    reset_default_rag_providers()

    class _FakeFlashAdapter:
        async def complete_structured(self, *_a, **_kw):
            parsed = router_mod.FlashIntentClassification(
                role="coach",
                action="explain",
                panel_intent=None,
                confidence=0.91,
                is_ambiguous=False,
                rationale="Conceptual distributed systems question.",
            )
            return SimpleNamespace(ok=True, parsed=parsed)

    monkeypatch.setattr(routing_pkg, "AgentAdapter", _FakeFlashAdapter)

    async def _valid_loader():
        return {"provider": "openai", "api_key": "sk-test", "base_url": "https://gateway.invalid/v1", "model": "deepseek-v4-flash"}

    try:
        dec_llm = await router_mod.route_hybrid_intent(
            "什么是分布式锁的 fencing token？",
            flash_config_loader=_valid_loader,
        )
        assert dec_llm.tier_used == "flash_llm"
        assert dec_llm.action == "explain"
    finally:
        monkeypatch.undo()
        reset_default_rag_providers()


def test_coaching_format_limits_apply_to_the_entire_reply():
    from app.domains.study.interview_workflow import ROLE_INSTRUCTIONS
    from app.domains.study.teaching_strategy import teaching_prompt

    zh = teaching_prompt("explain", "zh-CN")
    en = teaching_prompt("explain", "en")
    assert "整条回复" in zh and "行数" in zh and "字数" in zh
    assert "entire reply" in en and "line count" in en
    assert "only when" in ROLE_INSTRUCTIONS["coach"]
    assert "practice" in ROLE_INSTRUCTIONS["coach"]


def test_b2_prompt_hygiene_neutral_domain_user_override_and_memory_header():
    from app.domains.study.chat.channels import fit_messages
    from app.platform.i18n.core import message
    from app.platform.i18n.generation import generation_message

    base = message("teaching.base", "zh-CN")
    assert "AI Agent 应用开发面试" not in base
    assert "技术与岗位面试或工程实践" in base
    assert "一次性拆透" in base
    assert "一句话/简短" in base
    assert "canary" in base and "audit_marker" in base

    contract = generation_message("study_chat.context_contract", "zh-CN")
    assert "会话的目标岗位" in contract
    assert "repository_observation" in contract
    assert "最高优先级" in contract

    msgs = fit_messages(
        {"topic": "支付幂等", "turns": [], "materials": [], "session_memory": [{"id": "m1", "content": "Rule"}]},
        "帮我讲下支付扣款幂等",
        "Base instruction",
        capacity=8000,
    )
    sys_text = msgs[0]["content"]
    assert "Optional Context Only" in sys_text
    assert "MUST Yield" in sys_text
    assert "<session_memory>" in sys_text


pytestmark = [pytest.mark.usefixtures("mock_private_billing"), pytest.mark.usefixtures("self_hosted_source_runtime")]
