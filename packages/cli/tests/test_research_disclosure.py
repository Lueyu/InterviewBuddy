"""Local research must cite only visible lines and never echo excerpts through free text."""

import json
from pathlib import Path

from interviewbuddy_cli.grill import run_research
from interviewbuddy_cli.local_agent import LocalLlmResponse, LocalLlmToolCall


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
