"""Wave 4 C3 tests: Prefix Prompt Caching, multi-provider cached_tokens billing/metrics & D1-verified grading cache."""
from __future__ import annotations

import json

import httpx
import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import db as app_db
from app.api.v1 import ops
from app.api.v1 import study_chat as chat_api
from app.config import get_settings
from app.models import AgentMetric, PrivateModelCall
from app.models.assessment import AssessmentJudgeCache
from app.ai.llm import adapter as llm_service
from app.ai.llm import billing
from app.domains.study import chat as chat_worker
from app.ai.llm.adapter import AgentAdapter, prompt_messages
from app.ai.llm.dialect import extract_usage_metrics, resolve_dialect
from app.ai.eval.rubric_judge import judge_frozen_answer
from app.ai.llm.billing import BillingScope
from model_transport_fixtures import install_model_transport


class _SettingsProxy:
    def __init__(self, base, **overrides):
        self._base = base
        self._overrides = overrides

    def __getattr__(self, name):
        if name in self._overrides:
            return self._overrides[name]
        return getattr(self._base, name)


def _configure_metered(monkeypatch, db_session, *, provider="deepseek", model="deepseek-chat", base_url="https://api.deepseek.com"):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(billing, "SessionLocal", factory)
    monkeypatch.setattr(app_db, "SessionLocal", factory)
    settings = _SettingsProxy(
        get_settings(),
        private_llm_prices=[
            {
                "provider": provider,
                "base_url": base_url,
                "model": model,
                "input_cny_per_million": "2",
                "output_cny_per_million": "8",
            }
        ],
        private_llm_daily_budget_cny="100",
        private_llm_billing_mode="metered",
    )
    monkeypatch.setattr(billing, "get_settings", lambda: settings)
    monkeypatch.setattr(llm_service, "get_settings", lambda: settings)
    return factory


def test_dialect_splits_zhipu_from_anthropic_and_injects_cache_control_wire_only():
    zhipu = resolve_dialect("zhipu", "glm-4-plus")
    anthropic = resolve_dialect("anthropic", "claude-sonnet-4-6")
    assert zhipu.name == "zhipu" and zhipu.supports_prefix_cache is False
    assert anthropic.name == "anthropic" and anthropic.supports_prefix_cache is True

    msgs = [
        {"role": "system", "content": "System instruction"},
        {"role": "user", "content": "Turn 1"},
        {"role": "assistant", "content": "Reply 1"},
        {"role": "user", "content": "Turn 2 dynamic"},
    ]
    tools = [{"type": "function", "function": {"name": "search_bank", "parameters": {"type": "object"}}}]

    anth_payload = {"model": "claude-sonnet-4-6", "messages": [dict(m) for m in msgs]}
    anth_meta = anthropic.apply_request_options(
        anth_payload, cfg={"provider": "anthropic", "model": "claude-sonnet-4-6"},
        stream=False, json_mode=False, response_format=None, tools=tools, tool_choice="auto", reasoning_effort=None,
    )
    assert anth_meta["cache_control_applied"] is True
    assert anth_meta["cache_breakpoints"] == 3
    assert anth_payload["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert anth_payload["messages"][2]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert isinstance(anth_payload["messages"][3]["content"], str)  # Final dynamic turn remains raw str
    assert anth_payload["tools"][0]["cache_control"] == {"type": "ephemeral"}
    # Original inputs never mutated
    assert isinstance(msgs[0]["content"], str)
    assert "cache_control" not in tools[0]

    zhipu_payload = {"model": "glm-4-plus", "messages": [dict(m) for m in msgs]}
    zhipu_meta = zhipu.apply_request_options(
        zhipu_payload, cfg={"provider": "zhipu", "model": "glm-4-plus"},
        stream=False, json_mode=False, response_format=None, tools=tools, tool_choice="auto", reasoning_effort=None,
    )
    assert zhipu_meta["cache_control_applied"] is False
    assert isinstance(zhipu_payload["messages"][0]["content"], str)
    assert "cache_control" not in zhipu_payload["tools"][0]

    openai = resolve_dialect("openai", "gpt-4.1-mini")
    openai_official = {"model": "gpt-4.1-mini", "messages": [dict(m) for m in msgs]}
    openai.apply_request_options(
        openai_official, cfg={"provider": "openai", "model": "gpt-4.1-mini", "base_url": "https://api.openai.com/v1"},
        stream=False, json_mode=False, response_format=None, tools=None, tool_choice=None, reasoning_effort=None,
        prompt_cache_key="cp:study:1:2",
    )
    assert openai_official["prompt_cache_key"] == "cp:study:1:2"

    openai_relay = {"model": "gpt-4.1-mini", "messages": [dict(m) for m in msgs]}
    openai.apply_request_options(
        openai_relay, cfg={"provider": "openai", "model": "gpt-4.1-mini", "base_url": "http://relay.test/v1"},
        stream=False, json_mode=False, response_format=None, tools=None, tool_choice=None, reasoning_effort=None,
        prompt_cache_key="cp:study:1:2",
    )
    assert "prompt_cache_key" not in openai_relay

    spoofed = {"model": "gpt-4.1-mini", "messages": [dict(m) for m in msgs]}
    openai.apply_request_options(
        spoofed, cfg={"provider": "openai", "model": "gpt-4.1-mini", "base_url": "https://relay.example.com/api.openai.com/v1"},
        stream=False, json_mode=False, response_format=None, tools=None, tool_choice=None, reasoning_effort=None,
        prompt_cache_key="cp:study:1:2",
    )
    assert "prompt_cache_key" not in spoofed

    _, _, hybrid_cache = extract_usage_metrics(
        {"prompt_tokens": 5000, "completion_tokens": 500, "prompt_tokens_details": {"cached_tokens": 0}, "prompt_cache_hit_tokens": 4000}
    )
    assert hybrid_cache["cached_tokens"] == 4000


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider,model,base_url,usage_payload,expected_cached,expected_cost",
    [
        (
            "deepseek",
            "deepseek-chat",
            "https://api.deepseek.com",
            {"prompt_tokens": 5000, "completion_tokens": 500, "total_tokens": 5500, "prompt_cache_hit_tokens": 4000, "prompt_cache_miss_tokens": 1000},
            4000,
            0.0068,  # (1000*2 + 4000*0.2 + 500*8) / 1e6 = 0.0068 vs uncached 0.014 (savings 0.0072)
        ),
        (
            "openai",
            "gpt-4.1-mini",
            "https://api.openai.com/v1",
            {"prompt_tokens": 5000, "completion_tokens": 500, "total_tokens": 5500, "prompt_tokens_details": {"cached_tokens": 4000}},
            4000,
            0.010,   # (1000*2 + 4000*1 + 500*8) / 1e6 = 0.010 vs uncached 0.014 (savings 0.004)
        ),
        (
            "anthropic",
            "claude-sonnet-4-6",
            "https://api.anthropic.com/v1",
            {"input_tokens": 600, "output_tokens": 500, "cache_read_input_tokens": 4000, "cache_creation_input_tokens": 400},
            4000,
            0.007,   # (600*2 + 4000*0.2 + 400*2.5 + 500*8) / 1e6 = 0.007 vs uncached 0.014 (savings 0.007)
        ),
    ],
)
async def test_prefix_cache_usage_collection_billing_and_ops_summary(
    monkeypatch, db_session, test_workspace, provider, model, base_url, usage_payload, expected_cached, expected_cost
):
    factory = _configure_metered(monkeypatch, db_session, provider=provider, model=model, base_url=base_url)
    install_model_transport(
        monkeypatch,
        httpx.MockTransport(
            lambda _req: httpx.Response(
                200,
                json={"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}], "usage": usage_payload},
            )
        ),
    )
    cfg = {"provider": provider, "base_url": base_url, "model": model, "api_key": "sk-test", "output_limit": 2000}
    scope = BillingScope(test_workspace.id, f"c3:{provider}")
    res = await AgentAdapter().complete(prompt_messages("static system", "user query"), cfg=cfg, billing_scope=scope)
    assert res.ok
    assert res.meta["cached_tokens"] == expected_cached
    assert res.meta["cache_hit_rate"] == pytest.approx(0.8, rel=1e-4)
    assert res.meta["cost_basis"] == "token_only"
    assert res.meta["cost_cny"] is None

    async with factory() as db:
        metric = await db.scalar(select(AgentMetric).where(AgentMetric.billing_call_id == res.meta["billing_call_id"]))
        assert metric is not None
        assert metric.cached_tokens == expected_cached
        assert metric.cache_hit_rate == pytest.approx(0.8, rel=1e-4)
        call = await db.get(PrivateModelCall, res.meta["billing_call_id"])
        assert call is not None and call.state == "SETTLED"
        assert call.billing_mode == "token_only" and call.charged_nano_cny == 0

        summary = await ops._agent_block(db, days=7)
        assert set(summary["tokens"].keys()) == {"prompt", "completion", "total"}
        assert summary["cache"]["cached_tokens"] >= expected_cached
        assert summary["cache_hit_rate"] is not None and summary["cache_hit_rate"] > 0


@pytest.mark.asyncio
async def test_streaming_deepseek_cache_hit_tokens_collected(monkeypatch, db_session, test_workspace):
    factory = _configure_metered(monkeypatch, db_session)
    sse = (
        'data: {"id":"req-s1","model":"deepseek-chat","choices":[{"index":0,"delta":{"content":"hello"}}]}\n\n'
        'data: {"id":"req-s1","model":"deepseek-chat","choices":[{"index":0,"delta":{},"finish_reason":"stop"}],'
        '"usage":{"prompt_tokens":2000,"completion_tokens":100,"total_tokens":2100,"prompt_cache_hit_tokens":1600}}\n\n'
        "data: [DONE]\n\n"
    ).encode("utf-8")
    install_model_transport(
        monkeypatch,
        httpx.MockTransport(lambda _req: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)),
    )
    cfg = {"provider": "deepseek", "base_url": "https://api.deepseek.com", "model": "deepseek-chat", "api_key": "sk-test", "output_limit": 1000}
    res = await AgentAdapter().complete(
        prompt_messages("sys", "usr"), cfg=cfg, stream=True, billing_scope=BillingScope(test_workspace.id, "c3:stream")
    )
    assert res.ok and res.content == "hello"
    assert res.meta["cached_tokens"] == 1600
    assert res.meta["cache_hit_rate"] == pytest.approx(0.8, rel=1e-4)
    async with factory() as db:
        metric = await db.scalar(select(AgentMetric).where(AgentMetric.billing_call_id == res.meta["billing_call_id"]))
        assert metric is not None and metric.cached_tokens == 1600


def test_fit_messages_stable_session_memory_and_prefix_invariant():
    instruction = "Base system instruction.\n\n回复统一使用简体中文。"
    stable_mem = [{"id": 11, "kind": "CareerGoal", "text": "Target: Shanghai AI Agent Engineer"}]
    m1 = chat_worker.fit_messages(
        {"topic": "RAG", "session_memory": stable_mem, "materials": [{"id": 1, "text": "Turn 1 mat"}], "turns": []},
        "Q1?",
        instruction,
        32000,
    )
    m2 = chat_worker.fit_messages(
        {
            "topic": "RAG",
            "session_memory": stable_mem,
            "materials": [{"id": 2, "text": "Turn 2 completely different mat"}],
            "turns": [
                {"id": 1, "speaker": "user", "text": "Q1?"},
                {"id": 2, "speaker": "assistant", "text": "A1."},
            ],
        },
        "Q2?",
        instruction,
        32000,
    )
    # System + trailing language order intact and 100% identical across turns
    assert m1[0] == m2[0]
    assert "<session_memory>" in m2[0]["content"]
    assert m2[0]["content"].split("\n\n")[-1].startswith("回复统一使用简体中文")
    assert "Turn 2 completely different mat" in m2[-1]["content"]


@pytest.mark.asyncio
async def test_study_chat_prefix_cache_across_turns_keeps_system_byte_identical(monkeypatch, db_session, test_workspace):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(chat_worker, "SessionLocal", factory)
    monkeypatch.setattr(billing, "SessionLocal", factory)
    monkeypatch.setattr(app_db, "SessionLocal", factory)
    settings = _SettingsProxy(
        get_settings(),
        llm_provider="deepseek",
        llm_base_url="https://api.deepseek.com",
        llm_model="deepseek-chat",
        llm_api_key="sk-test",
        study_attempt_timeout_seconds=15,
        study_first_content_timeout_seconds=10,
        study_output_budget=2000,
        private_llm_prices=[
            {"provider": "deepseek", "base_url": "https://api.deepseek.com", "model": "deepseek-chat", "input_cny_per_million": "2", "output_cny_per_million": "8"}
        ],
        private_llm_daily_budget_cny="100",
        private_llm_billing_mode="metered",
    )
    monkeypatch.setattr(chat_worker, "get_settings", lambda: settings)
    monkeypatch.setattr(chat_worker, "get_llm_config", lambda: _async_cfg(settings))
    monkeypatch.setattr(llm_service, "get_settings", lambda: settings)
    monkeypatch.setattr(billing, "get_settings", lambda: settings)

    captured: list[dict] = []

    def handler(req: httpx.Request):
        payload = json.loads(req.content)
        captured.append(payload)
        idx = len(captured)
        cached = 120 if idx >= 2 else 0
        sse = (
            f'data: {{"id":"c3-{idx}","model":"deepseek-chat","choices":[{{"index":0,"delta":{{"content":"Reply {idx}"}}}}]}}\n\n'
            f'data: {{"id":"c3-{idx}","model":"deepseek-chat","choices":[{{"index":0,"delta":{{}},"finish_reason":"stop"}}],'
            f'"usage":{{"prompt_tokens":240,"completion_tokens":20,"total_tokens":260,"prompt_cache_hit_tokens":{cached}}}}}\n\n'
            "data: [DONE]\n\n"
        ).encode("utf-8")
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

    install_model_transport(monkeypatch, httpx.MockTransport(handler))
    sess = await chat_api.create(chat_api.StartSession(), db_session, test_workspace)
    from fastapi import BackgroundTasks
    from app.models import StudyMessage

    t1 = await chat_api.send(sess["id"], chat_api.NewMessage(request_id="c3-t1", content="什么是前缀缓存概念以及它主要解决什么开销？"), BackgroundTasks(), db_session, test_workspace)
    await chat_worker.generate_reply(t1["assistant_message_id"], 1)

    t2 = await chat_api.send(sess["id"], chat_api.NewMessage(request_id="c3-t2", content="那它和键值存取之间怎么配合减少输入成本？"), BackgroundTasks(), db_session, test_workspace)
    await chat_worker.generate_reply(t2["assistant_message_id"], 1)

    assert len(captured) >= 2
    assert captured[0]["messages"][0] == captured[1]["messages"][0]
    assert captured[1]["messages"][1]["content"].startswith("什么是前缀缓存概念")
    row2 = await db_session.get(StudyMessage, t2["assistant_message_id"])
    await db_session.refresh(row2)
    assert row2.coach["trace"]["prefix_cache"]["cached_tokens"] == 120
    assert row2.coach["trace"]["prefix_cache"]["cache_hit_rate"] == pytest.approx(0.5, rel=1e-4)


async def _async_cfg(settings):
    return {
        "provider": settings.llm_provider,
        "base_url": settings.llm_base_url,
        "model": settings.llm_model,
        "api_key": settings.llm_api_key,
        "source": "env",
    }


@pytest.mark.asyncio
async def test_grading_cache_4tuple_hit_miss_and_zero_accuracy_loss_on_d1_golden_set(monkeypatch, db_session, test_workspace):
    from acceptance import judge_meta_eval as d1

    factory = _configure_metered(monkeypatch, db_session)
    async with factory() as db:
        await db.execute(delete(AssessmentJudgeCache))
        await db.commit()
    try:
        await _run_grading_cache_d1_scenario(monkeypatch, test_workspace, factory, d1)
    finally:
        async with factory() as db:
            await db.execute(delete(AssessmentJudgeCache))
            await db.commit()


async def _run_grading_cache_d1_scenario(monkeypatch, test_workspace, factory, d1):
    golden = d1.load_golden_set()
    cases = golden["cases"]
    assert len(cases) == 36
    first_case = cases[0]
    rubric = first_case["rubric"]
    answer = first_case["answer_text"]
    qid = first_case["question_id"]
    cfg = {"provider": "deepseek", "base_url": "https://api.deepseek.com", "model": "deepseek-chat", "api_key": "sk-test", "output_limit": 1000}

    calls = 0

    case_by_qid = {c["question_id"]: c for c in cases}

    def judge_handler(req: httpx.Request):
        nonlocal calls
        calls += 1
        payload = json.loads(req.content)
        user_obj = json.loads(payload["messages"][1]["content"])
        target_case = case_by_qid[user_obj["question_id"]]
        syn = d1.build_canonical_judgement({**target_case, "answer_revision_id": user_obj["answer_revision_id"]})
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(syn, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 300, "completion_tokens": 120, "total_tokens": 420},
            },
        )

    install_model_transport(monkeypatch, httpx.MockTransport(judge_handler))

    # 1. Cold miss -> calls provider & stores in PG cache
    r1 = await judge_frozen_answer(
        AgentAdapter(),
        question_id=qid,
        answer_revision_id=1001,
        title=first_case["title"],
        skill_name=first_case["skill_name"],
        rubric=rubric,
        text=answer,
        llm_config=cfg,
        billing_scope=BillingScope(test_workspace.id, "judge:1"),
        language="zh-CN",
        use_cache=True,
        cache_factory=factory,
    )
    assert calls == 1 and r1["request_meta"]["request_started"] is True

    # 2. Warm hit across new answer_revision_id -> 0 provider calls, exact score match!
    r2 = await judge_frozen_answer(
        AgentAdapter(),
        question_id=qid,
        answer_revision_id=9999,
        title=first_case["title"],
        skill_name=first_case["skill_name"],
        rubric=rubric,
        text=answer,
        llm_config=cfg,
        billing_scope=BillingScope(test_workspace.id, "judge:2"),
        language="zh-CN",
        use_cache=True,
        cache_factory=factory,
    )
    assert calls == 1
    assert r2["points"] == r1["points"] and r2["answer_revision_id"] == 9999
    assert r2["usage"]["model_calls"] == 0
    assert r2["request_meta"]["grading_cache_hit"] is True

    # 3. Any tuple component change misses cache cleanly
    second_case = cases[1]
    r3 = await judge_frozen_answer(
        AgentAdapter(),
        question_id=second_case["question_id"],
        answer_revision_id=9999,
        title=second_case["title"],
        skill_name=second_case["skill_name"],
        rubric=second_case["rubric"],
        text=second_case["answer_text"],
        llm_config=cfg,
        billing_scope=BillingScope(test_workspace.id, "judge:3"),
        language="zh-CN",
        use_cache=True,
        cache_factory=factory,
    )
    assert calls == 2 and r3["request_meta"].get("grading_cache_hit") is not True

    # 4. Repair diagnostic bypasses cache
    r4 = await judge_frozen_answer(
        AgentAdapter(),
        question_id=qid,
        answer_revision_id=1001,
        title=first_case["title"],
        skill_name=first_case["skill_name"],
        rubric=rubric,
        text=answer,
        llm_config=cfg,
        repair_diagnostic="INVALID_QUOTE",
        billing_scope=BillingScope(test_workspace.id, "judge:4"),
        language="zh-CN",
        use_cache=True,
        cache_factory=factory,
    )
    assert calls == 3 and r4["request_meta"].get("grading_cache_hit") is not True

    # 5. D1 Golden Set (all 36 questions / 108 criteria): verify uncached vs cached = 0 accuracy loss!
    d1_calls = 0
    case_by_qid_rev = {(c["question_id"], idx): c for idx, c in enumerate(cases)}

    def d1_handler(req: httpx.Request):
        nonlocal d1_calls
        d1_calls += 1
        user_obj = json.loads(json.loads(req.content)["messages"][1]["content"])
        idx = int(user_obj["answer_revision_id"]) - 5000
        case = case_by_qid_rev[(user_obj["question_id"], idx)]
        syn = d1.build_canonical_judgement({**case, "answer_revision_id": user_obj["answer_revision_id"]})
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(syn, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 250, "completion_tokens": 110, "total_tokens": 360},
            },
        )

    install_model_transport(monkeypatch, httpx.MockTransport(d1_handler))
    uncached_preds = []
    for i, s in enumerate(cases):
        res = await judge_frozen_answer(
            AgentAdapter(),
            question_id=s["question_id"],
            answer_revision_id=5000 + i,
            title=s["title"],
            skill_name=s["skill_name"],
            rubric=s["rubric"],
            text=s["answer_text"],
            llm_config=cfg,
            billing_scope=BillingScope(test_workspace.id, f"d1-uncached:{i}"),
            language="zh-CN",
            use_cache=True,
            cache_factory=factory,
        )
        uncached_preds.append((s, res))
    assert d1_calls == 34  # 36 golden cases minus cases[0] & cases[1] already cached above

    cached_preds = []
    for i, s in enumerate(cases):
        res = await judge_frozen_answer(
            AgentAdapter(),
            question_id=s["question_id"],
            answer_revision_id=8000 + i,
            title=s["title"],
            skill_name=s["skill_name"],
            rubric=s["rubric"],
            text=s["answer_text"],
            llm_config=cfg,
            billing_scope=BillingScope(test_workspace.id, f"d1-cached:{i}"),
            language="zh-CN",
            use_cache=True,
            cache_factory=factory,
        )
        assert res["request_meta"]["grading_cache_hit"] is True
        assert res["usage"]["model_calls"] == 0
        cached_preds.append((s, res))

    # Zero new LLM calls on second pass across all 36 golden items & 0 score drift across all 108 criteria!
    assert d1_calls == 34
    human_scores = []
    uncached_scores = []
    cached_scores = []
    for (s, u_res), (_, c_res) in zip(uncached_preds, cached_preds):
        assert u_res["points"] == c_res["points"]
        assert u_res["verdict"] == c_res["verdict"]
        for hc, uc, cc in zip(s["rubric"]["criteria"], u_res["criterion_scores"], c_res["criterion_scores"]):
            assert uc["score"] == cc["score"]
            uncached_scores.append(uc["score"])
            cached_scores.append(cc["score"])
            human_scores.append(s["human_ground_truth"]["criterion_scores"][hc["criterion_id"]])
    assert len(uncached_scores) == 108
    assert d1.cohen_kappa_weighted(human_scores, uncached_scores) == d1.cohen_kappa_weighted(human_scores, cached_scores)
