"""Declaration extraction and prose passthrough contract for local research (Option B)."""

from pathlib import Path

import pytest

from interviewbuddy_cli.local_agent_tools import LocalAgentContext, execute_local_tool
from interviewbuddy_cli.research_declarations import declarations
from interviewbuddy_cli.research_sources import ResearchSources


def test_research_sources_keeps_identifiers_and_prose_intact():
    sources = ResearchSources()
    sources.add("def check_timeout():\n    return False")
    prose = "Token 校验存在超时错误，def check_timeout() 建议补充并发控制和 timeout 保护"
    assert sources.prose(prose) == prose
    assert "〔原文省略〕" not in sources.prose(prose)


def test_crlf_declaration_and_lone_carriage_return_have_different_line_semantics():
    sources = ResearchSources()
    text = "class Probe:\r\n    def heartbeat_status(self):\r\n        pass\r\n"
    sources.inspect_slice("src/hb.py", text, 2, 2)
    sources.observe({"slices": [{
        "path": "src/hb.py", "found": True, "start_line": 2, "total_lines": 3,
        "content": "2:     def heartbeat_status(self):",
    }]}, 6000)
    prose = "src/hb.py 的 heartbeat_status 返回状态"
    assert sources.prose(prose) == prose
    assert not list(declarations("probe.py", text.replace("\r\n", "\r"), 1, 3))


def test_python_ast_declarations_ignore_multiline_strings_and_recover_valid_siblings():
    text = "\r\n".join(["def firstMethod(): pass", "broken =", "def nextMethod(): pass"])
    names = set(declarations("app.py", text, 1, 3))
    assert names == {(1, "firstMethod"), (3, "nextMethod")}
    assert not list(declarations("app.py", 'msg = """\ndef SecretRecipient(): pass', 1, 2))


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["code_read_skeletons", "code_search_text"])
async def test_structural_reads_keep_real_names_without_redaction(tmp_path: Path, tool):
    repo = tmp_path / "ledger"
    repo.mkdir()
    path = "auth.py"
    body = '"""\ndef FakeCustomer(): pass\n"""\n\ndef validate_session(token):\n    return token\n'
    (repo / path).write_bytes(body.replace("\n", "\r\n").encode())
    sources = ResearchSources()
    ctx = LocalAgentContext(ib_home=tmp_path / "state", repo_root_override=repo, inspect_slice=sources.inspect_slice)
    result = await execute_local_tool(ctx, tool, {"paths": [path]} if tool == "code_read_skeletons" else {"query": "validate_session"})
    assert result["ok"] and "validate_session" in str(result)
    sources.observe(result, 6000)
    prose = f"{path} 中的 validate_session 负责校验会话"
    assert sources.prose(prose) == prose
