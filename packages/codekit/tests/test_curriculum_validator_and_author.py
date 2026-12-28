"""Tests for shared curriculum validator, re-anchorer, drift detector, sanitizer, and author engine."""
from __future__ import annotations

import json
from pathlib import Path
import pytest

from codekit.curriculum_author_engine import AuthorLlmReply, author_curriculum_lesson
from codekit.curriculum_validator import (
    REDACTED_WALKTHROUGH_MARKER,
    auto_reanchor_code_walkthroughs,
    build_task_pack_markdown,
    detect_lesson_drift,
    merge_updated_sections,
    sanitize_lesson_for_cloud_policy,
    validate_curriculum_lesson,
)


def _sample_code_file(repo: Path) -> Path:
    target = repo / "server" / "app" / "demo_loop.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# header comment",
        "from __future__ import annotations",
        "import time",
        "",
        "DEFAULT_TIMEOUT = 90.0",
        "MAX_TOKENS = 256_000",
        "",
        "class DemoFuse:",
        "    def __init__(self, timeout_s: float = DEFAULT_TIMEOUT) -> None:",
        "        self.deadline = time.monotonic() + timeout_s",
        "        self.tokens_used = 0",
        "",
        "    def remaining(self) -> float:",
        "        return max(0.0, self.deadline - time.monotonic())",
        "",
        "    def exhausted(self) -> bool:",
        "        return self.remaining() <= 0.5 or self.tokens_used >= MAX_TOKENS",
    ]
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


def _make_valid_lesson(code_path: str = "server/app/demo_loop.py", start_line: int = 8) -> dict:
    snippet = "\n".join([
        "class DemoFuse:",
        "    def __init__(self, timeout_s: float = DEFAULT_TIMEOUT) -> None:",
        "        self.deadline = time.monotonic() + timeout_s",
        "        self.tokens_used = 0",
        "",
        "    def remaining(self) -> float:",
        "        return max(0.0, self.deadline - time.monotonic())",
        "",
        "    def exhausted(self) -> bool:",
        "        return self.remaining() <= 0.5 or self.tokens_used >= MAX_TOKENS",
    ])
    pad = "本段详细说明生产环境中的超时、令牌预算、幂等保护与单调时钟工程权衡。" * 90

    def tb(obj: dict) -> str:
        return "```teaching-block\n" + json.dumps(obj, ensure_ascii=False, indent=2) + "\n```"

    def cw(idx: int) -> str:
        return "```code-walkthrough\n" + json.dumps({
            "title": f"走读 {idx}",
            "language": "python",
            "start_line": start_line,
            "code_ref": {"repo": "demo", "path": code_path, "symbol": "DemoFuse", "start_line": start_line, "end_line": start_line + 9},
            "code": snippet,
            "annotations": [
                {"lines": f"{start_line}-{start_line + 2}", "title": "单调时钟", "body": "使用 monotonic 免疫 NTP 校时跳变。", "tone": "accent"},
                {"lines": f"{start_line + 8}-{start_line + 9}", "title": "双物理保险丝", "body": "剩余墙钟低于 0.5 秒或 Token 达上限即熔断。", "tone": "pass"},
            ],
        }, ensure_ascii=False, indent=2) + "\n```"

    body = "\n\n".join([
        "## 一、痛点与全局架构 {#pain}",
        pad,
        tb({
            "id": "diag-1", "type": "diagram", "kind": "flow", "title": "架构图", "summary": "核心链路",
            "nodes": ["入口", "熔断器", "执行器"], "edges": [[0, 1, "建表"], [1, 2, "夹紧"]],
            "node_details": [{"label": "熔断器", "code_ref": {"path": code_path, "start_line": start_line, "end_line": start_line + 9}}],
        }),
        "## 二、底层原理 {#principle}",
        tb({"id": "ana-1", "type": "analogy_card", "title": "类比", "summary": "总电闸类比", "core_intuition": "只留外层物理熔断", "analogy": "实验室总配电箱"}),
        tb({"id": "for-1", "type": "formula_breakdown", "title": "公式", "summary": "墙钟夹紧", "latex": "T = D - t", "terms": [{"symbol": "D", "title": "死线", "explanation": "单调截止时间"}]}),
        tb({"id": "stp-1", "type": "step_stepper", "title": "推演", "summary": "三步演化", "steps": [
            {"label": "步1", "note": "初始化"}, {"label": "步2", "note": "检查余额"}, {"label": "步3", "note": "熔断收口"},
        ]}),
        tb({"id": "tbl-1", "type": "table", "title": "对比", "summary": "方案权衡", "columns": ["维度", "朴素", "本项目"], "rows": [["超时", "散落", "单调统一"], ["缓存", "击穿", "恒定前缀"]]}),
        tb({"id": "cht-1", "type": "chart", "title": "指标", "summary": "实测趋势", "unit": "%", "points": [["改造前", 42], ["改造后", 96]]}),
        tb({"id": "mc-1", "type": "micro_check", "kind": "single_choice", "title": "辨析", "summary": "单调时钟", "prompt": "为何不用 wall clock？", "options": ["慢", "受 NTP 回拨影响", "内存大"], "answer_index": 1, "explanation": "NTP 校时会导致 wall clock 回拨。"}),
        "## 三、源码走读 {#code_flow}",
        '```mermaid\nflowchart LR\n  A["入口 (HTTP)"] --> B["DemoFuse (单调熔断)"]\n```',
        cw(1), cw(2), cw(3),
        "## 四、踩坑与沙盘 {#pitfalls}",
        tb({
            "id": "lab-1", "type": "interactive_lab", "title": "沙盘", "summary": "切换配置",
            "controls": [{"id": "mode", "label": "模式", "kind": "segmented", "options": ["fast", "deep"], "default": "fast"}],
            "scenarios": [
                {"when": {"mode": "fast"}, "outcome": "50s 收口", "metrics": [{"label": "上限", "value": "50s"}]},
                {"when": {"mode": "deep"}, "outcome": "120s 收口", "metrics": [{"label": "上限", "value": "120s"}]},
            ],
        }),
        tb({
            "id": "mc-2", "type": "micro_check", "kind": "fill_blank", "title": "填空", "summary": "核心原语",
            "prompt": "使用 ___ 免疫时间回拨，并通过 ___ 控制预算上限。",
            "blanks": [{"accepted_keywords": ["monotonic", "单调时钟"]}, {"accepted_keywords": ["MAX_TOKENS", "Token"]}],
            "explanation": "单调时钟防回拨，Token 上限防失控。",
        }),
        '```self-check\n{"title": "自测 1", "prompt": "超时能否直接重试写工具？", "answer": "不能，须标 outcome_unknown。"}\n```',
        "## 五、面试实战 {#interview}",
        tb({
            "id": "pb-1", "type": "interview_playbook", "title": "答法", "summary": "面试四层结构",
            "opening_pitch": "30 秒直击外层物理保险丝。",
            "answer_layers": ["痛点", "单调时钟", "源码锚点", "量化权衡"],
            "red_flags": ["漏说样本量", "把 wall clock 当单调时钟"],
        }),
        tb({
            "id": "rt-1", "type": "coach_retake_card", "title": "重练卡", "summary": "90s 重练",
            "content_points": ["讲清 monotonic", "报出 256K 上限"],
            "script_90s": "我在项目里用 DemoFuse 统一单调截止时钟...",
            "evidence_anchors": [f"{code_path}:L{start_line}-L{start_line + 9}"],
        }),
        '```self-check\n{"title": "自测 2", "prompt": "如何保 Prefix KV-Cache？", "answer": "收口仅切 tool_choice=none。"}\n```',
        tb({"id": "mm-1", "type": "mindmap", "title": "脑图", "summary": "知识结构", "root": {"label": "DemoFuse"}, "branches": [{"label": "墙钟"}, {"label": "Token"}]}),
    ])

    cards = [
        {
            "external_card_key": f"demo_c{i:02d}",
            "question": f"问题 {i}：DemoFuse 的边界机制是什么？",
            "answer": f"答案 {i}：采用单调时钟与 256K Token 外层熔断。",
            "knowledge_point": f"知识点 {i}",
            "card_kind": ["concept", "tradeoff", "code_mechanism", "failure_mode", "metric"][i % 5],
            "requires_dimensions": ["mechanism", "tradeoffs_or_cost"],
        }
        for i in range(1, 11)
    ]
    return {
        "external_key": "demo_fuse_lesson",
        "title": "DemoFuse 单调熔断精讲",
        "domain_id": "D2_AGENT_ORCH",
        "topic_id": "demo_fuse_lesson",
        "order_no": 1,
        "source_repo": "demo",
        "body_markdown": body,
        "cards": cards,
    }


def test_validate_reanchor_drift_and_sanitize(tmp_path: Path) -> None:
    target = _sample_code_file(tmp_path)
    lesson = _make_valid_lesson()
    res = validate_curriculum_lesson(lesson, tmp_path, mode="repo_lesson")
    assert res["ok"], res["errors"]

    # Insert 5 comment lines at top of file to simulate real line shift
    target.write_text("# shift\n" * 5 + target.read_text(encoding="utf-8"), encoding="utf-8")
    drift = detect_lesson_drift(lesson, tmp_path)
    assert drift["has_drift"] is True
    assert "code_flow" in drift["drifted_section_ids"]

    # Auto-reanchor fixes pure line shift deterministically
    fixed, adjs = auto_reanchor_code_walkthroughs(lesson, tmp_path)
    assert len(adjs) == 3
    assert adjs[0]["new_start"] == 13
    res_fixed = validate_curriculum_lesson(fixed, tmp_path, mode="repo_lesson")
    assert res_fixed["ok"], res_fixed["errors"]

    # Disk hydration sentinel fills exact verbatim source lines deterministically
    hyd_in = json.loads(json.dumps(fixed))
    hyd_in["body_markdown"] = hyd_in["body_markdown"].replace("class DemoFuse:", "__HYDRATE_FROM_DISK__", 1)
    hydrated, hyd_adjs = auto_reanchor_code_walkthroughs(hyd_in, tmp_path)
    assert any(a.get("hydrated") for a in hyd_adjs)
    assert validate_curriculum_lesson(hydrated, tmp_path, mode="repo_lesson")["ok"]

    # Zero-source privacy sanitization preserves annotations & code_ref while redacting body
    # AND must never corrupt JSON strings containing token/key assignments!
    fixed_with_tok = json.loads(json.dumps(fixed))
    fixed_with_tok["body_markdown"] = fixed_with_tok["body_markdown"].replace(
        '"note": "初始化"', '"note": "parent_remaining_tokens=256000; api_key=sk-1234567890abcdef12345678"'
    )
    redacted = sanitize_lesson_for_cloud_policy(fixed_with_tok, source_disclosure_allowed=False)
    assert REDACTED_WALKTHROUGH_MARKER in redacted["body_markdown"]
    assert "self.deadline = time.monotonic()" not in redacted["body_markdown"]
    assert "sk-1234567890abcdef12345678" not in redacted["body_markdown"]
    res_redacted = validate_curriculum_lesson(
        redacted, tmp_path, mode="repo_lesson", allow_redacted_code=True
    )
    assert res_redacted["ok"], res_redacted["errors"]

    # Section merge replaces only target section
    merged = merge_updated_sections(fixed["body_markdown"], {"pitfalls": "## 四、更新后的踩坑 {#pitfalls}\n新内容"})
    assert "更新后的踩坑" in merged
    assert "## 五、面试实战 {#interview}" in merged

    # Task pack export works cleanly
    pack_md = build_task_pack_markdown({"task_id": 7, "topic": "DemoFuse", "external_key": "demo_fuse_lesson", "mode": "create"})
    assert "Task #7" in pack_md and "CurriculumLessonIn" in pack_md


@pytest.mark.asyncio
async def test_author_engine_degraded_no_llm_honest(tmp_path: Path) -> None:
    res = await author_curriculum_lesson(
        llm_caller=None,
        mode="create",
        topic="DemoFuse",
        external_key="demo_fuse",
        repo_root=tmp_path,
    )
    assert res["ok"] is False
    assert res["generation_mode"] == "degraded_no_llm"
    assert res["telemetry"]["llm_calls"] == 0
    assert res["lesson"] is None


@pytest.mark.asyncio
async def test_author_engine_full_create_and_self_heal(tmp_path: Path) -> None:
    _sample_code_file(tmp_path)
    valid = _make_valid_lesson()
    # Split valid lesson into Pass A / B / C sections so mocked LLM caller exercises the full 5-stage pipeline
    secs = valid["body_markdown"].split("\n\n## ")
    pass_a = secs[0] + "\n\n## " + secs[1]
    pass_b = "## " + secs[2]
    # Intentionally introduce a fixable error in pass_c (empty evidence_anchors) to verify Stage 4 self-healing!
    pass_c_broken = ("## " + secs[3] + "\n\n## " + secs[4]).replace(
        '"evidence_anchors": [\n    "server/app/demo_loop.py:L8-L17"\n  ]',
        '"evidence_anchors": []',
    )
    pass_c_fixed_interview = "## " + secs[4]

    call_idx = 0

    async def fake_llm(messages: list[dict], max_tokens: int) -> AuthorLlmReply:
        nonlocal call_idx
        call_idx += 1
        last = messages[-1]["content"]
        if "挑选出最能完整讲透" in last:
            return AuthorLlmReply(ok=True, content=json.dumps({"selected_files": [{"path": "server/app/demo_loop.py"}]}), tokens_used=200, model="stub-llm")
        if "阶段 1：结构大纲" in last:
            return AuthorLlmReply(ok=True, content=json.dumps({"title": valid["title"], "stale_memory_proposals": [{"memory_id": 9, "old_claim": "old", "verified_code_fact": "new"}]}), tokens_used=300, model="stub-llm")
        if "阶段 2A" in last:
            return AuthorLlmReply(ok=True, content=pass_a, tokens_used=1200, model="stub-llm")
        if "阶段 2B" in last:
            return AuthorLlmReply(ok=True, content=pass_b, tokens_used=1200, model="stub-llm")
        if "阶段 2C" in last:
            return AuthorLlmReply(ok=True, content=pass_c_broken, tokens_used=1200, model="stub-llm")
        if "阶段 2D" in last:
            return AuthorLlmReply(ok=True, content=json.dumps({"cards": valid["cards"], "stale_memory_proposals": []}), tokens_used=800, model="stub-llm")
        if "定点自愈修复" in last:
            return AuthorLlmReply(ok=True, content=pass_c_fixed_interview, tokens_used=900, model="stub-llm")
        return AuthorLlmReply(ok=False, error="unexpected prompt")

    res = await author_curriculum_lesson(
        llm_caller=fake_llm,
        mode="create",
        topic="DemoFuse 单调熔断",
        external_key="demo_fuse_lesson",
        repo_root=tmp_path,
        source_repo="demo",
        personalization_packet={"target_role": "AI Agent Engineer", "pinned_habits": ["漏说样本量"]},
    )
    assert res["ok"] is True, res["validation"]["errors"]
    assert res["generation_mode"] == "real_llm"
    assert res["telemetry"]["llm_calls"] >= 6
    assert res["telemetry"]["tokens_used"] > 0
    assert res["telemetry"]["repair_rounds"] == 1
    assert len(res["stale_memory_proposals"]) == 1
    assert res["stale_memory_proposals"][0]["memory_id"] == 9


def test_p0_path_traversal_and_secret_file_hydration_blocked(tmp_path: Path) -> None:
    """P0 regression: auto_reanchor & validator must refuse .. traversal and .env files."""
    outside = tmp_path / "secret.txt"
    outside.write_text("TOP_SECRET_VALUE=123456\n", encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".env").write_text("API_KEY=sk-secret-env-token-999999\n", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("def ok():\n    return 1\n", encoding="utf-8")

    lesson = {
        "external_key": "sec_test",
        "title": "Security Test",
        "body_markdown": (
            "## 1. Test {#t1}\n\n"
            "```code-walkthrough\n"
            + json.dumps({
                "id": "cw1",
                "title": "Traversal attempt",
                "language": "text",
                "start_line": 1,
                "code": "__HYDRATE_FROM_DISK__",
                "code_ref": {"path": "../secret.txt", "symbol": "s", "start_line": 1, "end_line": 1},
                "annotations": [{"lines": "1", "text": "x"}],
            })
            + "\n```\n\n"
            "```code-walkthrough\n"
            + json.dumps({
                "id": "cw2",
                "title": "Env secret attempt",
                "language": "text",
                "start_line": 1,
                "code": "__HYDRATE_FROM_DISK__",
                "code_ref": {"path": ".env", "symbol": "s", "start_line": 1, "end_line": 1},
                "annotations": [{"lines": "1", "text": "x"}],
            })
            + "\n```\n"
        ),
        "cards": [],
    }
    reanchored, adjs = auto_reanchor_code_walkthroughs(lesson, repo)
    assert adjs == []
    assert "TOP_SECRET_VALUE" not in reanchored["body_markdown"]
    assert "sk-secret-env-token" not in reanchored["body_markdown"]

    val = validate_curriculum_lesson(reanchored, repo, mode="repo_lesson", check_disk=True)
    assert not val["ok"]
    assert any("blocked" in e or "not found" in e for e in val["errors"])


def test_p0_sanitize_redacts_code_block_and_ordinary_fences_when_disclosure_off() -> None:
    """P0 regression: privacy sanitizer redacts code-walkthrough, teaching code_block, and ordinary ```python fences."""
    lesson = {
        "external_key": "priv_test",
        "title": "Privacy Test",
        "body_markdown": (
            "## 1. Sec {#s1}\n\n"
            "```python\n"
            "def private_algo():\n"
            "    return 'PROPRIETARY_SECRET_LOGIC'\n"
            "```\n\n"
            "```teaching-block\n"
            + json.dumps({"id": "tb1", "type": "code_block", "title": "Snippet", "code": "PRIVATE_BLOCK_IMPL = 42"})
            + "\n```\n\n"
            "```teaching-block\n"
            + json.dumps({"id": "tb2", "type": "callout", "title": "Auth", "body": "Check device_token: abcdef123456 safely"})
            + "\n```\n"
        ),
        "cards": [],
    }
    sanitized = sanitize_lesson_for_cloud_policy(lesson, source_disclosure_allowed=False)
    md = sanitized["body_markdown"]
    assert "PROPRIETARY_SECRET_LOGIC" not in md
    assert "PRIVATE_BLOCK_IMPL" not in md
    # JSON fences remain strictly valid JSON even when containing token-like keys in strings
    from codekit.curriculum_blocks import parse_markdown_blocks

    parsed = parse_markdown_blocks(md)
    assert parsed["parse_errors"] == []


def test_p1_task_pack_update_and_inline_path_section_mapping(tmp_path: Path) -> None:
    """P1/P2 regressions: update task pack uses section_id, validator maps inline path to H2, info-string fence redacted."""
    from codekit.curriculum_tools import build_task_pack_markdown

    pack = build_task_pack_markdown({
        "task_id": 7,
        "mode": "update",
        "topic": "Incremental Update",
        "external_key": "upd_01",
        "existing_lesson": {
            "title": "Old Title",
            "body_markdown": "## 1. Architecture {#sec_arch}\n\nBody\n\n## 2. Tradeoffs {#sec_tradeoffs}\n\nMore\n",
            "cards": [{"external_card_key": "upd_01::c1"}],
        },
    })
    assert "`#sec_arch`" in pack and "`#sec_tradeoffs`" in pack and "`upd_01::c1`" in pack

    lesson = {
        "external_key": "map_test",
        "title": "Section Map Test",
        "body_markdown": (
            "## 1. Arch {#sec_arch}\n\n"
            "See `packages/codekit/codekit/nonexistent_module.py:42` for details.\n\n"
            "```python title=\"secret.py\"\n"
            "SECRET_WITH_INFO_STRING = 999\n"
            "```\n"
        ),
        "cards": [],
    }
    val = validate_curriculum_lesson(lesson, tmp_path, mode="repo_lesson", check_disk=True)
    inline_errs = [it for it in val["error_items"] if it.get("kind") == "inline_path"]
    assert inline_errs and inline_errs[0]["section_id"] == "sec_arch"

    sanitized = sanitize_lesson_for_cloud_policy(lesson, source_disclosure_allowed=False)
    assert "SECRET_WITH_INFO_STRING" not in sanitized["body_markdown"]


def test_table_highlight_col_and_mindmap_children_validation() -> None:
    """Validator enforces table highlight_col/row/badge bounds and mindmap children list shape."""
    bad_lesson = {
        "external_key": "tbl_mm_val",
        "title": "Table & Mindmap Validation",
        "body_markdown": (
            "## 一、痛点 {#s1}\n\n" + ("内容说明" * 600) + "\n\n"
            "## 二、对比 {#s2}\n\n"
            "```teaching-block\n"
            + json.dumps({
                "id": "t1",
                "type": "table",
                "title": "对比",
                "summary": "摘要",
                "columns": ["对比维度", "方案A", "方案B"],
                "rows": [["延迟", "10ms", "5ms"], ["成本", "高", "低"]],
                "highlight_col": 9,
                "badges": [{"row": 5, "col": 0, "tone": "pass"}],
            })
            + "\n```\n\n"
            "```teaching-block\n"
            + json.dumps({
                "id": "m1",
                "type": "mindmap",
                "title": "导图",
                "summary": "摘要",
                "root": {"label": "Root"},
                "branches": [{"label": "Branch1", "children": "not-a-list"}, {"label": "Branch2", "children": []}],
            })
            + "\n```\n"
        ),
        "cards": [],
    }
    val = validate_curriculum_lesson(bad_lesson, None, mode="plan_doc", check_disk=False)
    assert not val["ok"]
    assert any("highlight_col" in e for e in val["errors"])
    assert any("badges[0]" in e for e in val["errors"])
    assert any("branches[0]" in e for e in val["errors"])
