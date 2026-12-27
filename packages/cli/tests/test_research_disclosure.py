"""Local research must cite only visible lines and scrub secrets without 〔原文省略〕 text shredding (Option B)."""

import json
from pathlib import Path

from interviewbuddy_cli.grill import run_research
from interviewbuddy_cli.local_agent import LocalLlmResponse, LocalLlmToolCall
from interviewbuddy_cli.research_sources import ResearchSources


def test_research_sources_preserves_technical_prose_without_redaction_shredding():
    sources = ResearchSources()
    sources.observe({"repo": "sample-lru", "slices": [{
        "path": "src/storage.py", "found": True, "start_line": 1,
        "content": '1: """Bounded LRU cache."""\n2: class Index:\n3:     def __init__(self):\n'
                   '4:         self.members = set()\n5:         self.limit = 12536\n'
                   '6:         self.name = "LakeNine"\n',
    }]}, 6000)
    prose = "src/storage.py 的 Index 用 self.limit = 12536 限制容量，面向 LakeNine 客户。"
    out = sources.prose(prose)
    assert out == prose
    assert "〔原文省略〕" not in out


def test_research_sources_still_scrubs_secrets_and_credentials():
    sources = ResearchSources()
    raw = "配置了 API Key sk-proj-ABCDEFGHIJKLMNOPQRSTUVWXYZ123456 与 GitHub PAT ghp_abcdefghijklmnopqrstuvwxyz1234567890。"
    out = sources.prose(raw)
    assert "sk-proj-ABCDEFGHIJKLMNOPQRSTUVWXYZ123456" not in out
    assert "ghp_abcdefghijklmnopqrstuvwxyz1234567890" not in out
    assert "〔原文省略〕" not in out
    assert "配置了 API Key" in out


def test_truncated_source_does_not_grant_unseen_line_citations(tmp_path: Path):
    repo = tmp_path / "ledger"
    repo.mkdir()
    (repo / "app.py").write_text("def start():\n    pass\n#" + "x" * 6100 + "\nfinish()\n", encoding="utf-8")
    (repo / "extra.py").write_text("def ignored(): pass\n", encoding="utf-8")
    observations = []

    async def caller(messages, tools):
        if messages[-1]["role"] == "user":
            return LocalLlmResponse(ok=True, tool_calls=(LocalLlmToolCall(
                id="read", name="code_read_slices", arguments={"slices": [
                    {"path": "app.py", "start_line": 1}, {"path": "extra.py", "start_line": 1},
                ]},
            ),))
        observations.append(messages[-1]["content"])
        return LocalLlmResponse(ok=True, content=json.dumps({
            "summary": "启动与结束",
            "decisions": [
                {"title": "结束", "citations": [{"path": "app.py", "line_start": 4, "line_end": 4}]},
                {"title": "额外入口", "citations": [{"path": "extra.py", "line_start": 1, "line_end": 1}]},
            ],
        }))

    dest = tmp_path / "report.json"
    result = run_research(repo, ib_home=tmp_path / "state", deep=True, llm_caller=caller, export_card_path=dest)
    assert result["generation_mode"] == "insufficient_evidence"
    assert not dest.exists()
    assert result["agent_trace"][0]["read_ranges"] == [("app.py", 1, 2)]
    assert len(observations[0]) <= 6000
    visible = json.loads(observations[0])
    assert visible["truncated"] and len(visible["slices"]) == 1
    assert visible["slices"][0]["end_line"] == 2
    assert visible["slices"][0]["content"].endswith("2:     pass")


def test_deep_report_drops_untrusted_overrides_and_keeps_readable_grounded_prose(tmp_path: Path):
    repo = tmp_path / "accounts"
    repo.mkdir()
    (repo / "ledger.py").write_text(
        "def dispatch(order):\n    # Batch order confirmation\n"
        "    return order.confirm_once()\n", encoding="utf-8",
    )
    ref = {"path": "ledger.py", "line_start": 1, "line_end": 3}

    async def caller(messages, tools):
        if messages[-1]["role"] == "user":
            return LocalLlmResponse(ok=True, tool_calls=(LocalLlmToolCall(
                id="read", name="code_read_slices", arguments={"slices": [{"path": "ledger.py"}]},
            ),))
        return LocalLlmResponse(ok=True, content=json.dumps({
            "summary": "按订单分派并调用 order.confirm_once() 保证单次确认。",
            "decisions": [
                {"title": "单次确认", "rationale": "执行 return order.confirm_once()，防止重复扣款。",
                 "tradeoff": {"untrusted": "mutable"}, "citations": [{**ref, "excerpt": "injected"}]},
                {"title": "保持单一职责", "text": "alias", "citations": [ref]},
            ],
            "issues": [{
                "title": "需验证重试", "detail": "需核实失败重试的幂等语义。",
                "followups": ["失败如何处理？", {"bad": "not a question"}],
                "interview_questions": ["untrusted override"],
                "citations": [{"path": "notes.txt", "line_start": 22, "line_end": 23}],
                "evidence": [ref],
            }],
        }, ensure_ascii=False))

    dest = tmp_path / "report.json"
    result = run_research(repo, ib_home=tmp_path / "state", deep=True, llm_caller=caller, export_card_path=dest)
    assert result["generation_mode"] == "llm"
    card = json.loads(dest.read_text(encoding="utf-8"))
    assert "order.confirm_once()" in card["summary"]
    assert "〔原文省略〕" not in json.dumps(card, ensure_ascii=False)
    assert "保持单一职责" in str(card["decisions"])
    assert "需验证重试" in card["weak_points"][0]["claim"]
    assert card["weak_points"][0]["evidence"] == [ref]
    body = json.dumps([card, result["agent_trace"]], ensure_ascii=False).casefold()
    for forbidden in ("injected", "untrusted", "alias", "not a question"):
        assert forbidden not in body
