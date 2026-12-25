"""Wave 3 B3 + B4 + Wave 6 B9 Tests: Explicit Session Mode, Domain-Agnostic Semantic Signals & Dual-Audience Scrubbing."""
from __future__ import annotations

import json

import pytest
from fastapi import BackgroundTasks, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.ai.harness.workflow import (
    EXPLICIT_MODE_EXIT_RE,
    MOCK_SEMANTIC_SIGNAL_SYSTEM,
    MOCK_SEMANTIC_SIGNAL_VERSION,
    MockAnswerSemanticSignals,
    evaluate_mock_turn_signals,
    extract_mock_semantic_signals,
    fallback_structural_signals,
    mock_graph,
    normalize_active_mode,
    resolve_session_mode_on_send,
    sanitize_conditional_state_for_audience,
    session_mode,
)
from app.ai.llm.adapter import LLMCallResult
from app.api.v1 import study_chat as api
from app.domains.study import chat as worker
from app.domains.study.interview_workflow import WorkflowChange
from app.models.study_chat import StudyMessage
from app.platform.auth.local_credentials import AuthenticatedPrincipal


@pytest.mark.asyncio
async def test_b4_explicit_active_mode_prevents_regex_misexit_and_no_zombie_hijack_after_exit(
    monkeypatch, db_session, test_workspace
):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(worker, "SessionLocal", factory)

    class StubInterviewerAdapter:
        active = True

        async def _effective(self):
            return {
                "provider": "openai",
                "model": "gpt-4o-mini",
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-b4-test",
            }

        async def _effective_for_workspace(self, workspace_id: int):
            return await self._effective()

        async def complete(self, messages, *, on_content=None, **kwargs):
            txt = "请继续说明你在高并发冲突窗口下如何防止脏写？"
            if on_content:
                await on_content(txt)
            return LLMCallResult(ok=True, content=txt, finish_reason="stop", usage={"total_tokens": 80})

    monkeypatch.setattr(worker, "AgentAdapter", StubInterviewerAdapter)
    monkeypatch.setattr(worker, "get_llm_config", lambda: StubInterviewerAdapter()._effective())

    created = await api.create(api.StartSession(topic="缓存一致性面试"), db_session, test_workspace)
    sid = created["id"]
    assert created["active_mode"] == "free"

    # Rejects setting `active_mode="mock"` without a running workflow
    with pytest.raises(HTTPException) as bad_mock_exc:
        await api.edit(sid, api.EditSession(active_mode="mock"), db_session, test_workspace)
    assert bad_mock_exc.value.status_code == 409

    # Turn 1: Enter explicit `interview` mode
    t1 = await api.send(
        sid,
        api.NewMessage(
            request_id="b4-turn-1",
            content="扮演面试官面试我 Redis 与 MySQL 双写一致性",
            agent_role="interviewer",
            action="interview",
        ),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    await worker.generate_reply(t1["assistant_message_id"], 1)
    assert (await api.detail(sid, db_session, test_workspace))["active_mode"] == "interview"

    # Turn 2: Candidate asks clarifying question -> STAYS in `interview`!
    t2 = await api.send(
        sid,
        api.NewMessage(
            request_id="b4-turn-2",
            content="我解释一下刚才的思路，如果并发翻倍该怎么理解题意？",
            agent_role="coach",
            action="explain",
        ),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    await worker.generate_reply(t2["assistant_message_id"], 1)
    msg2 = await db_session.scalar(
        select(StudyMessage)
        .where(StudyMessage.id == t2["assistant_message_id"])
        .execution_options(populate_existing=True)
    )
    assert msg2 is not None and msg2.status == "completed"
    trace2 = (msg2.coach or {}).get("trace") or {}
    assert (trace2.get("action"), trace2.get("agent_role")) == ("interview", "interviewer")

    # Explicit exit via PATCH API (`{ active_mode: "free" }`)
    patched = await api.edit(sid, api.EditSession(active_mode="free"), db_session, test_workspace)
    assert patched["active_mode"] == "free"

    # Turn 3: Normal coaching question right after PATCH `free` MUST NOT be hijacked back into `interview`
    t3_free = await api.send(
        sid,
        api.NewMessage(
            request_id="b4-turn-3-free",
            content="帮我梳理一下 Cache Aside 的基本读写流程",
            agent_role="coach",
            action="explain",
        ),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    await worker.generate_reply(t3_free["assistant_message_id"], 1)
    msg3 = await db_session.scalar(
        select(StudyMessage)
        .where(StudyMessage.id == t3_free["assistant_message_id"])
        .execution_options(populate_existing=True)
    )
    trace3 = (msg3.coach or {}).get("trace") or {}
    assert trace3.get("action") == "explain"
    assert trace3.get("agent_role") == "coach"

    # Turn 4: `/coach 讲一下原理` prefix also exits `interview` mode cleanly
    await api.edit(sid, api.EditSession(active_mode="interview"), db_session, test_workspace)
    t4 = await api.send(
        sid,
        api.NewMessage(
            request_id="b4-turn-4-slash-coach",
            content="/coach 讲一下一致性哈希虚拟节点",
            agent_role="coach",
        ),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    await worker.generate_reply(t4["assistant_message_id"], 1)
    assert (await api.detail(sid, db_session, test_workspace))["active_mode"] == "free"


@pytest.mark.asyncio
async def test_b3_b9_mock_semantic_signals_multi_pair_report_early_converge_and_dual_audience(
    monkeypatch, db_session, test_workspace
):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(worker, "SessionLocal", factory)

    captured_prompts: list[str] = []
    captured_signal_cfgs: list[dict] = []

    class StubMockAdapter:
        active = True

        async def _effective(self):
            return {
                "provider": "openai",
                "model": "gpt-4o-mini",
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-b3-mock",
            }

        async def _effective_for_workspace(self, workspace_id: int):
            return await self._effective()

        async def complete(self, messages, *, on_content=None, **kwargs):
            full_txt = "\n".join(str(m.get("content", "")) for m in messages)
            captured_prompts.append(full_txt)
            reply = "收到，请继续围绕实验分组与核心指标取舍展开。"
            if on_content:
                await on_content(reply)
            return LLMCallResult(ok=True, content=reply, finish_reason="stop", usage={"total_tokens": 90})

    class StubSemanticSignalAdapter:
        async def _effective(self):
            return {
                "provider": "deepseek",
                "model": "deepseek-v4-flash",
                "base_url": "https://api.deepseek.com/v1",
                "api_key": "sk-b9-signal-stub",
            }

        async def complete(self, messages, *, cfg=None, **kwargs):
            captured_signal_cfgs.append(dict(cfg or {}))
            payload = json.loads(messages[-1]["content"])
            ans = payload["answer_text"]
            priors = payload.get("prior_stage_answers") or []
            if "请问" in ans and ans.endswith("？"):
                sig = {
                    "is_clarifying_question": True,
                    "is_stuck_or_asking_hint": False,
                    "core_mechanism_depth": "none",
                    "tradeoff_awareness": "none",
                    "ready_for_early_advance": False,
                    "missing_angle_hint": "",
                    "coaching_note_zh": "很好的前置确认，先明确活动人群与预算约束。",
                    "coaching_note_en": "Great scoping question — clarifying target segment and budget first.",
                    "confidence": 0.94,
                }
            elif "分层补贴" in ans and not priors:
                sig = {
                    "is_clarifying_question": False,
                    "is_stuck_or_asking_hint": False,
                    "core_mechanism_depth": "adequate",
                    "tradeoff_awareness": "none",
                    "ready_for_early_advance": False,
                    "missing_angle_hint": "补充毛利侵蚀与羊毛党防刷的取舍边界",
                    "coaching_note_zh": "分层激励与归因闭环清晰，可以再补充成本与风控权衡。",
                    "coaching_note_en": "Clear segmentation mechanics — add margin and abuse trade-offs.",
                    "confidence": 0.89,
                }
            elif priors and "毛利" in ans:
                sig = {
                    "is_clarifying_question": False,
                    "is_stuck_or_asking_hint": False,
                    "core_mechanism_depth": "adequate",
                    "tradeoff_awareness": "analyzed",
                    "ready_for_early_advance": True,
                    "missing_angle_hint": "",
                    "coaching_note_zh": "结合前轮方案与本轮毛利风控分析，整体思路已经完整。",
                    "coaching_note_en": "Combined mechanics and margin risk trade-offs are solid and complete.",
                    "confidence": 0.93,
                }
            elif "北极星指标" in ans:
                sig = {
                    "is_clarifying_question": False,
                    "is_stuck_or_asking_hint": False,
                    "core_mechanism_depth": "deep",
                    "tradeoff_awareness": "analyzed",
                    "ready_for_early_advance": True,
                    "missing_angle_hint": "",
                    "coaching_note_zh": "北极星指标、因果实验与长期留存权衡都交代得很扎实。",
                    "coaching_note_en": "Strong North-Star metrics, causal design, and retention trade-offs.",
                    "confidence": 0.95,
                }
            else:
                sig = {
                    "is_clarifying_question": False,
                    "is_stuck_or_asking_hint": False,
                    "core_mechanism_depth": "adequate",
                    "tradeoff_awareness": "mentioned",
                    "ready_for_early_advance": False,
                    "missing_angle_hint": "",
                    "coaching_note_zh": "背景清晰，可以继续推进。",
                    "coaching_note_en": "Clear context; ready to continue.",
                    "confidence": 0.88,
                }
            return LLMCallResult(
                ok=True,
                content=json.dumps(sig, ensure_ascii=False),
                finish_reason="stop",
                usage={"prompt_tokens": 120, "completion_tokens": 60, "total_tokens": 180},
            )

    async def _fake_resolve_signal_llm(ws_id: int, *, is_owner: bool = True):
        stub = StubSemanticSignalAdapter()
        return stub, await stub._effective()

    monkeypatch.setattr(worker, "AgentAdapter", StubMockAdapter)
    monkeypatch.setattr(worker, "get_llm_config", lambda: StubMockAdapter()._effective())
    monkeypatch.setattr(worker, "resolve_mock_signal_llm", _fake_resolve_signal_llm)

    sid = (await api.create(api.StartSession(topic="增长产品经理模拟面试"), db_session, test_workspace))["id"]
    wf = await api.edit_interview_workflow(
        sid,
        WorkflowChange(operation="start", workflow="mock", expected_revision=0),
        db_session,
        test_workspace,
    )

    # Complete stages 0 and 1 quickly so `completed_steps` has 2 stages
    for idx in (0, 1):
        qt = await api.send(
            sid,
            api.NewMessage(
                request_id=f"b3-q-{idx}",
                content="请提问",
                agent_role="interviewer",
                purpose="mock_question",
                workflow_run_id=wf["run_id"],
                workflow_step=idx,
                workflow_revision=wf["revision"],
            ),
            BackgroundTasks(),
            db_session,
            test_workspace,
        )
        await worker.generate_reply(qt["assistant_message_id"], 1)
        at = await api.send(
            sid,
            api.NewMessage(
                request_id=f"b3-a-{idx}",
                content="我目前冲刺高级增长产品经理岗位，负责过拉新裂变与会员留存体系。",
                agent_role="interviewer",
                purpose="mock_answer",
                workflow_run_id=wf["run_id"],
                workflow_step=idx,
                workflow_revision=wf["revision"],
            ),
            BackgroundTasks(),
            db_session,
            test_workspace,
        )
        await worker.generate_reply(at["assistant_message_id"], 1)
        wf = await api.edit_interview_workflow(
            sid, WorkflowChange(operation="advance", expected_revision=wf["revision"]), db_session, test_workspace
        )

    assert wf["current"] == 2 and wf["completed_steps"] == [0, 1]
    assert captured_signal_cfgs and captured_signal_cfgs[-1].get("thinking") == "disabled"

    # Ask stage 2 question
    q2 = await api.send(
        sid,
        api.NewMessage(
            request_id="b3-q-step2",
            content="请面试官提问",
            agent_role="interviewer",
            purpose="mock_question",
            workflow_run_id=wf["run_id"],
            workflow_step=2,
            workflow_revision=wf["revision"],
        ),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    await worker.generate_reply(q2["assistant_message_id"], 1)

    # Navigation / exit commands during `mock_answer` MUST be rejected with 409
    with pytest.raises(HTTPException) as nav_exc:
        await api.send(
            sid,
            api.NewMessage(
                request_id="b3-nav-reject",
                content="退出模拟面试",
                agent_role="interviewer",
                purpose="mock_answer",
                workflow_run_id=wf["run_id"],
                workflow_step=2,
                workflow_revision=wf["revision"],
            ),
            BackgroundTasks(),
            db_session,
            test_workspace,
        )
    assert nav_exc.value.status_code == 409

    # Answer 1 (PM clarifying question, zero backend jargon) -> `HOLD_FOR_CLARIFICATION`
    a1 = await api.send(
        sid,
        api.NewMessage(
            request_id="b3-a1-clarify",
            content="请问这次增长活动面向新客拉新还是老客召回？预算周期大概多久？",
            agent_role="interviewer",
            purpose="mock_answer",
            workflow_run_id=wf["run_id"],
            workflow_step=2,
            workflow_revision=wf["revision"],
        ),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    await worker.generate_reply(a1["assistant_message_id"], 1)
    assert "HOLD_FOR_CLARIFICATION" in captured_prompts[-1]

    # Answer 2 (PM mechanisms without tradeoffs yet) -> `PROBE_DEEP_FOLLOWUP`
    a2 = await api.send(
        sid,
        api.NewMessage(
            request_id="b3-a2-mech-only",
            content="我会按 RFM 分群做分层补贴，并用随机分流 A/B 实验观察 7 日复购漏斗与归因转化。",
            agent_role="interviewer",
            purpose="mock_answer",
            workflow_run_id=wf["run_id"],
            workflow_step=2,
            workflow_revision=wf["revision"],
        ),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    await worker.generate_reply(a2["assistant_message_id"], 1)
    assert "PROBE_DEEP_FOLLOWUP" in captured_prompts[-1]

    # Answer 3 (supplements PM tradeoffs) -> cumulative stage signals reach `READY_NEXT_STAGE`!
    a3 = await api.send(
        sid,
        api.NewMessage(
            request_id="b3-a3-tradeoff-supplement",
            content="核心取舍是短期 GMV 提升与毛利侵蚀之间的平衡，因此设单客补贴封顶和低自然转化人群定向发放，避免羊毛党套利。",
            agent_role="interviewer",
            purpose="mock_answer",
            workflow_run_id=wf["run_id"],
            workflow_step=2,
            workflow_revision=wf["revision"],
        ),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    await worker.generate_reply(a3["assistant_message_id"], 1)
    assert "READY_NEXT_STAGE" in captured_prompts[-1]

    # Advance to Stage 3 and verify BOTH substantive answers (a2 & a3, excluding clarifying a1) were recorded!
    wf = await api.edit_interview_workflow(
        sid, WorkflowChange(operation="advance", expected_revision=wf["revision"]), db_session, test_workspace
    )
    step2_accepted = [item for item in wf["accepted_answers"] if item["step"] == 2]
    assert [item["answer_message_id"] for item in step2_accepted] == [
        a2["user_message_id"],
        a3["user_message_id"],
    ]

    # Stage 3: Strong domain-agnostic PM answer unlocks `CONVERGE_TO_REPORT`!
    q3 = await api.send(
        sid,
        api.NewMessage(
            request_id="b3-q-step3",
            content="请提问系统设计",
            agent_role="interviewer",
            purpose="mock_question",
            workflow_run_id=wf["run_id"],
            workflow_step=3,
            workflow_revision=wf["revision"],
        ),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    await worker.generate_reply(q3["assistant_message_id"], 1)
    a4_strong = await api.send(
        sid,
        api.NewMessage(
            request_id="b3-a-step3-strong",
            content="我会以 30 日有效留存作为北极星指标，拆分激活路径并配合护栏指标监控投诉率与毛利回收周期。",
            agent_role="interviewer",
            purpose="mock_answer",
            workflow_run_id=wf["run_id"],
            workflow_step=3,
            workflow_revision=wf["revision"],
        ),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    await worker.generate_reply(a4_strong["assistant_message_id"], 1)

    # Dual-audience check 1: Developer principal sees full diagnostics & `_debug`
    dev_principal = AuthenticatedPrincipal(
        credential_id="dev-cred",
        generation="g1",
        kind="OWNER",
        workspace_id=None,
        account_id=1,
        account_tier="developer",
    )
    det_dev = await api.detail(sid, db_session, test_workspace, principal=dev_principal)
    assert det_dev["conditional_workflow"]["transition"] == "CONVERGE_TO_REPORT"
    assert det_dev["conditional_workflow"]["badge_code"] == "STRONG -> REPORT"
    assert det_dev["conditional_workflow"]["signal_source"] == "llm_structured"
    assert det_dev["conditional_workflow"]["_debug"]["transition"] == "CONVERGE_TO_REPORT"
    assert "prompt_directive" not in det_dev["conditional_workflow"]

    # Dual-audience check 2: Standard user principal gets scrubbed clean coaching state (ZERO internal codes!)
    std_principal = AuthenticatedPrincipal(
        credential_id="std-cred",
        generation="g1",
        kind="WORKSPACE",
        workspace_id=test_workspace.id,
        account_id=42,
        account_tier="standard",
    )
    det_std = await api.detail(sid, db_session, test_workspace, principal=std_principal)
    std_cw = det_std["conditional_workflow"]
    assert std_cw["can_converge"] is True
    assert std_cw["allow_same_stage_reanswer"] is False
    for forbidden_key in ("badge_code", "transition", "signals", "signal_source", "prompt_directive", "_debug"):
        assert forbidden_key not in std_cw
    assert "条件分支" not in std_cw["title_zh"]
    assert "确定性信号" not in std_cw["reason_zh"]
    # Also verify message-level and workflow-level nested conditional_state are scrubbed!
    wf_cs = det_std["context"]["interview_workflow"]["conditional_state"]
    assert "badge_code" not in wf_cs and "transition" not in wf_cs
    ans_msg = next(m for m in det_std["messages"] if m["id"] == a4_strong["user_message_id"])
    msg_cs = ans_msg["workflow"]["conditional_state"]
    assert "badge_code" not in msg_cs and "transition" not in msg_cs and "prompt_directive" not in msg_cs

    wf_conv = await api.edit_interview_workflow(
        sid, WorkflowChange(operation="converge", expected_revision=wf["revision"]), db_session, test_workspace
    )
    assert wf_conv["current"] == 5
    assert wf_conv["completed_steps"] == [0, 1, 2, 3]


def test_b9_legacy_regexes_removed_and_adversarial_fallback_fail_closed():
    # Legacy backend-jargon regexes MUST be completely deleted; EXPLICIT_MODE_EXIT_RE stays
    assert not hasattr(session_mode, "_MECHANISM_PRIMITIVES_RE")
    assert not hasattr(session_mode, "_TRADEOFF_BOUNDARY_RE")
    assert not hasattr(mock_graph, "_MECHANISM_PRIMITIVES_RE")
    assert not hasattr(mock_graph, "_TRADEOFF_BOUNDARY_RE")
    assert EXPLICIT_MODE_EXIT_RE.match("退出模拟面试")
    assert MOCK_SEMANTIC_SIGNAL_VERSION == "b9-v1"
    assert "我不懂幂等和事务" in MOCK_SEMANTIC_SIGNAL_SYSTEM

    # Adversarial keyword-stuffing negation trap MUST be classified as stuck, NEVER ready!
    trap_sig = fallback_structural_signals("我不懂幂等和事务，不知道有什么权衡和代价")
    assert trap_sig.is_stuck_or_asking_hint is True
    assert trap_sig.core_mechanism_depth == "none"
    assert trap_sig.tradeoff_awareness == "none"
    assert trap_sig.ready_for_early_advance is False

    trap_eval = evaluate_mock_turn_signals(
        "我不懂幂等和事务，不知道有什么权衡和代价",
        step_index=2,
        step_name="技术问答",
    )
    assert trap_eval.transition == "GIVE_SCAFFOLD_HINT"
    assert trap_eval.signal_source == "fallback_structural"

    # Offline fallback on substantive text stays fail-closed (surface/none -> bounded PROBE, then honest CAP)
    probe_ev = evaluate_mock_turn_signals(
        "采用多维度信用评分卡并结合规则引擎实时拦截欺诈交易。",
        step_index=2,
        step_name="技术问答",
    )
    assert probe_ev.transition == "PROBE_DEEP_FOLLOWUP"
    assert probe_ev.signal_source == "fallback_structural"
    assert probe_ev.signals["core_mechanism_depth"] == "surface"
    assert probe_ev.signals["tradeoff_awareness"] == "none"


@pytest.mark.asyncio
async def test_b9_extract_mock_semantic_signals_fallback_when_no_llm_config():
    sig, src = await extract_mock_semantic_signals(
        "请问这个场景的目标指标和约束范围是什么？",
        step_index=2,
        step_name="技术问答",
        llm_config=None,
    )
    assert src == "fallback_structural"
    assert sig.is_clarifying_question is True
    assert sig.core_mechanism_depth == "none"


def test_b3_b9_deterministic_evaluators_honest_cap_clarify_limit():
    # Clarifying question capped at 1 (second consecutive question does NOT loop forever)
    c1 = evaluate_mock_turn_signals("请问这里的目标范围和前提约束是什么？", step_index=2, step_name="技术问答", clarify_count=0)
    assert c1.transition == "HOLD_FOR_CLARIFICATION" and c1.clarify_count == 1
    assert "条件分支" not in c1.coach_title_zh and "确定性信号" not in c1.coach_reason_zh

    from app.ai.harness.workflow.session_mode import (
        MAX_STAGE_CLARIFICATIONS,
        MAX_STAGE_FOLLOWUPS,
        MAX_STAGE_HINTS,
    )
    c2 = evaluate_mock_turn_signals(
        "请问这里的目标范围和前提约束是什么？",
        step_index=2,
        step_name="技术问答",
        clarify_count=MAX_STAGE_CLARIFICATIONS,
        hints_given=MAX_STAGE_HINTS,
        followup_count=MAX_STAGE_FOLLOWUPS,
    )
    assert c2.transition == "STAGE_CAP_REACHED"
    assert c2.allow_same_stage_reanswer is False

    # Honest cap when follow-ups & hints are exhausted without mechanisms/trade-offs (never claims Criteria Met!)
    cap_ev = evaluate_mock_turn_signals(
        "还是不太清楚怎么做。",
        step_index=2,
        step_name="技术问答",
        hints_given=MAX_STAGE_HINTS,
        followup_count=MAX_STAGE_FOLLOWUPS,
    )
    assert cap_ev.transition == "STAGE_CAP_REACHED"
    assert cap_ev.badge_code == "CAP -> ADVANCE"
    assert "Stage 3/6 · Technical" in cap_ev.title_en
    assert "CAP -> ADVANCE" not in cap_ev.coach_title_en
    assert "条件分支" not in cap_ev.coach_title_zh

    # Non-backend strong answer (Finance/Risk) passes cleanly via structured signals!
    fin_ev = evaluate_mock_turn_signals(
        "通过 PD/LGD 违约模型结合压力测试校准拨备覆盖率，并权衡拒贷率与坏账损失。",
        step_index=3,
        step_name="系统设计",
        completed_steps_count=2,
        semantic_signals=MockAnswerSemanticSignals(
            is_clarifying_question=False,
            is_stuck_or_asking_hint=False,
            core_mechanism_depth="deep",
            tradeoff_awareness="analyzed",
            ready_for_early_advance=True,
            coaching_note_zh="模型校准与风险收益取舍清晰，表现扎实。",
            coaching_note_en="Clear risk modeling and approval-vs-loss trade-off analysis.",
            confidence=0.94,
        ),
        signal_source="llm_structured",
    )
    assert fin_ev.transition == "CONVERGE_TO_REPORT"
    assert fin_ev.signal_source == "llm_structured"

    # Sanitizer scrubs legacy pre-B9 internal strings for standard users
    legacy_raw = {
        "mode": "mock_adaptive",
        "step": 2,
        "transition": "STAGE_CAP_REACHED",
        "badge_code": "CAP -> ADVANCE",
        "signal_source": "fallback_structural",
        "title_zh": "第 3/6 阶段 · 技术问答 (条件分支: 本关追问封顶可推进)",
        "title_en": "Stage 3/6 · Technical (Branch: Probe Cap Reached)",
        "reason_zh": "确定性信号检测到缺少核心机制",
        "reason_en": "Branch: missing details",
        "allow_same_stage_reanswer": False,
        "signals": {"core_mechanism_depth": "surface"},
        "prompt_directive": "[SECRET PROMPT]",
    }
    clean_std = sanitize_conditional_state_for_audience(legacy_raw, is_developer=False)
    assert clean_std is not None
    assert "条件分支" not in clean_std["title_zh"]
    assert "Branch:" not in clean_std["title_en"]
    assert "确定性信号" not in clean_std["reason_zh"]
    assert "badge_code" not in clean_std and "transition" not in clean_std and "prompt_directive" not in clean_std
    clean_dev = sanitize_conditional_state_for_audience(legacy_raw, is_developer=True)
    assert clean_dev is not None
    assert clean_dev["badge_code"] == "CAP -> ADVANCE"
    assert clean_dev["_debug"]["transition"] == "STAGE_CAP_REACHED"
    assert "prompt_directive" not in clean_dev


@pytest.mark.asyncio
async def test_retired_project_sticky_mode_never_locks_session_and_normalizes_legacy_rows(
    monkeypatch, db_session, test_workspace
):
    from pydantic import ValidationError
    from app.models.study_chat import StudySession

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(worker, "SessionLocal", factory)

    class StubCoachAdapter:
        active = True

        async def _effective(self):
            return {
                "provider": "openai",
                "model": "gpt-4o-mini",
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-project-retire-test",
            }

        async def _effective_for_workspace(self, workspace_id: int):
            return await self._effective()

        async def complete(self, messages, *, on_content=None, **kwargs):
            txt = "好的，我来结合上下文为你解释。"
            if on_content:
                await on_content(txt)
            return LLMCallResult(ok=True, content=txt, finish_reason="stop", usage={"total_tokens": 50})

    monkeypatch.setattr(worker, "AgentAdapter", StubCoachAdapter)
    monkeypatch.setattr(worker, "get_llm_config", lambda: StubCoachAdapter()._effective())

    # 1. Pure mode resolver: project/resume questions stay in `free`, legacy `"project"` resets to `"free"`,
    #    and project phrasing inside an active `interview` does NOT hijack interview mode.
    assert normalize_active_mode("project") == "free"
    assert (
        resolve_session_mode_on_send(
            "free",
            explicit_action="project",
            agent_role="resume",
            has_running_mock_workflow=False,
            content="结合我的项目说下我的项目是如何防止这种问题的",
            inferred_teaching_action="project",
        )
        == "free"
    )
    assert (
        resolve_session_mode_on_send(
            "project",
            explicit_action="explain",
            agent_role="coach",
            has_running_mock_workflow=False,
            content="什么是 RRF 融合",
            inferred_teaching_action="explain",
        )
        == "free"
    )
    assert (
        resolve_session_mode_on_send(
            "interview",
            explicit_action="project",
            agent_role="resume",
            has_running_mock_workflow=False,
            content="结合我的项目解释一下",
            inferred_teaching_action="project",
        )
        == "interview"
    )

    # 2. Schema rejects setting `active_mode="project"`
    with pytest.raises(ValidationError):
        api.EditSession(active_mode="project")  # type: ignore[arg-type]

    # 3. End-to-end turn: asking about "我的项目" stays `free`, never writes `project_subagent_state`,
    #    and the next plain question stays `action="explain"`.
    created = await api.create(api.StartSession(topic="精讲伴学"), db_session, test_workspace)
    sid = created["id"]
    t1 = await api.send(
        sid,
        api.NewMessage(
            request_id="retire-proj-t1",
            content="结合我的项目说下我的项目是如何防止这种问题的",
            agent_role="resume",
            action="project",
        ),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    await worker.generate_reply(t1["assistant_message_id"], 1)
    det1 = await api.detail(sid, db_session, test_workspace)
    assert det1["active_mode"] == "free"
    assert det1["conditional_workflow"] is None
    assert "project_subagent_state" not in (det1["context"] or {})

    t2 = await api.send(
        sid,
        api.NewMessage(
            request_id="retire-proj-t2",
            content="再帮我用一句话概括一下前缀缓存",
            agent_role="coach",
            action="explain",
        ),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    await worker.generate_reply(t2["assistant_message_id"], 1)
    msg2 = await db_session.scalar(
        select(StudyMessage)
        .where(StudyMessage.id == t2["assistant_message_id"])
        .execution_options(populate_existing=True)
    )
    assert msg2 is not None and msg2.status == "completed"
    assert ((msg2.coach or {}).get("trace") or {}).get("action") == "explain"

    # 4. Legacy DB row with persisted `active_mode="project"` & `project_subagent_state` normalizes cleanly
    legacy = StudySession(
        workspace_id=test_workspace.id,
        title="Legacy Project Mode Session",
        active_mode="project",
        context={"project_subagent_state": {"mode": "project_subagent", "revision": 2}},
    )
    db_session.add(legacy)
    await db_session.flush()
    legacy_det = await api.detail(legacy.id, db_session, test_workspace)
    assert legacy_det["active_mode"] == "free"
    assert legacy_det["conditional_workflow"] is None
    assert "project_subagent_state" not in (legacy_det["context"] or {})


@pytest.mark.asyncio
async def test_study_quote_persisted_on_user_message_and_hydrated_for_legacy_turns(
    db_session, test_workspace
):
    from app.api.v1.study_chat_schemas import StudyCodeRefIn, StudyContextIn, StudyTocItemIn
    from app.models.study_notes import StudyNote

    note = StudyNote(
        workspace_id=test_workspace.id,
        title="05 · Bounded ReAct 执行循环",
        kind="curriculum",
        topic_id="agent-core",
        source_repo="agent-interview",
    )
    db_session.add(note)
    await db_session.flush()

    created = await api.create(api.StartSession(topic="精讲引用测试"), db_session, test_workspace)
    sid = created["id"]

    # 1. Quoted turn: persists compact `study_quote` on user message and exposes it in detail()
    quoted_excerpt = "1. 死循环预算事故（原地鬼打墙）：裸循环只设了 max_steps=15，消耗超过 60,000 Token。"
    t_quoted = await api.send(
        sid,
        api.NewMessage(
            request_id="quote-turn-1",
            content="结合我的项目说下我的项目是如何防止这种问题的",
            agent_role="coach",
            study_context=StudyContextIn(
                note_id=note.id,
                active_section_id="sec-1",
                toc_outline=[
                    StudyTocItemIn(id="sec-1", title="一、痛点现场与全局架构"),
                    StudyTocItemIn(id="sec-2", title="二、底层原理"),
                ],
                selected_excerpt=quoted_excerpt,
                code_ref=StudyCodeRefIn(path="server/app/ai/harness/loop/react.py", symbol="run_bounded_react_loop", start_line=42),
                action="explain_with_live_source",
            ),
        ),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    # Mark generating reply completed so we can submit a second turn in the same session
    reply1 = await db_session.get(StudyMessage, t_quoted["assistant_message_id"])
    assert reply1 is not None
    reply1.status = "completed"
    reply1.content = "你的项目用四层防线拦截死循环。"
    await db_session.commit()

    # 2. Plain split-pane turn (no `selected_excerpt`): MUST NOT attach `study_quote`
    t_plain = await api.send(
        sid,
        api.NewMessage(
            request_id="quote-turn-2-plain",
            content="这讲的整体目录结构是什么？",
            agent_role="coach",
            study_context=StudyContextIn(
                note_id=note.id,
                active_section_id="sec-1",
                toc_outline=[StudyTocItemIn(id="sec-1", title="一、痛点现场与全局架构")],
            ),
        ),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    reply2 = await db_session.get(StudyMessage, t_plain["assistant_message_id"])
    assert reply2 is not None
    reply2.status = "completed"
    reply2.content = "本讲分为四个部分。"

    # 3. Legacy historical turn: user.coach has NO `study_quote`, only paired assistant.coach has `study_context`
    legacy_user = StudyMessage(
        session_id=sid,
        request_id="quote-turn-3-legacy",
        role="user",
        action="explain",
        content="这段历史引用怎么理解？",
        status="completed",
        coach={"mode": "auto", "agent_role": "coach"},
    )
    legacy_reply = StudyMessage(
        session_id=sid,
        request_id="quote-turn-3-legacy",
        role="assistant",
        action="explain",
        content="这是历史回复。",
        status="completed",
        coach={
            "mode": "auto",
            "agent_role": "coach",
            "study_context": {
                "note_id": note.id,
                "note_title": note.title,
                "active_section_id": "sec-2",
                "toc_outline": [{"id": "sec-2", "title": "二、底层原理"}],
                "selected_excerpt": "外层物理保险丝与内层收口预算必须解耦。",
                "action": "ask_excerpt",
            },
        },
    )
    db_session.add_all([legacy_user, legacy_reply])
    await db_session.commit()

    det = await api.detail(sid, db_session, test_workspace)
    by_req_user = {m["request_id"]: m for m in det["messages"] if m["role"] == "user"}

    q1 = by_req_user["quote-turn-1"].get("study_quote")
    assert q1 is not None
    assert q1["note_id"] == note.id
    assert q1["note_title"] == "05 · Bounded ReAct 执行循环"
    assert q1["active_section_id"] == "sec-1"
    assert q1["section_title"] == "一、痛点现场与全局架构"
    assert q1["selected_excerpt"] == quoted_excerpt
    assert q1["code_ref"]["path"] == "server/app/ai/harness/loop/react.py"
    assert q1["code_ref"]["symbol"] == "run_bounded_react_loop"
    assert q1["action"] == "explain_with_live_source"
    assert "toc_outline" not in q1

    assert "study_quote" not in by_req_user["quote-turn-2-plain"]

    q3 = by_req_user["quote-turn-3-legacy"].get("study_quote")
    assert q3 is not None
    assert q3["selected_excerpt"] == "外层物理保险丝与内层收口预算必须解耦。"
    assert q3["section_title"] == "二、底层原理"
    assert q3["note_id"] == note.id
