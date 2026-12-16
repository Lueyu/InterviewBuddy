"""Only declarations visible to local research may be cited as symbol references."""

import builtins
from pathlib import Path

import pytest

from interviewbuddy_cli.local_agent_tools import LocalAgentContext, execute_local_tool
from interviewbuddy_cli.research_declarations import declarations
from interviewbuddy_cli.research_sources import ResearchSources


def test_technical_terms_inside_identifiers_are_not_standalone_literals():
    sources = ResearchSources()
    sources.add("def check_timeout():\n    return False")
    prose = "Token 校验存在超时错误，建议补充并发控制和 timeout 保护"
    assert sources.prose(prose) == prose
    assert not sources.prose("def check_timeout():")
    sources.add("name = 'timeout'")
    assert "timeout" not in sources.prose(prose)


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


@pytest.mark.parametrize(("suffix", "before", "bad", "after"), [
    ("ts", "export function firstMethod() {}", "const broken = ;", "export function nextMethod() {}"),
    ("ts", "function firstMethod() {}", "const broken = ;", "function nextMethod() {}"),
    ("py", "def firstMethod(): pass", "broken =", "def nextMethod(): pass"),
    ("go", "func firstMethod() {}", "var bad = ;", "func nextMethod() {}"),
])
def test_local_syntax_failure_does_not_hide_valid_siblings(suffix, before, bad, after):
    text = "\r\n".join([before, bad, after])
    names = set(declarations("app." + suffix, text, 1, 3))
    assert names == {(1, "firstMethod"), (3, "nextMethod")}


@pytest.mark.parametrize(("suffix", "prefix", "forged"), [
    ("ts", "/*", "function SecretRecipient() {}"),
    ("tsx", "const page = <pre>", "function SecretRecipient() {}"),
    ("js", 'const info = `', "function SecretRecipient() {}"),
    ("py", 'msg = """', "def SecretRecipient(): pass"),
    ("go", "/*", "func SecretRecipient() {}"),
    ("rs", 'let message = r#"', "pub fn SecretRecipient() {}"),
])
def test_broken_multiline_constructs_do_not_authorize_lookalikes(suffix, prefix, forged):
    assert not list(declarations("app." + suffix, prefix + "\n" + forged, 1, 2))


@pytest.mark.parametrize("missing", ["tree_sitter_typescript", "tree_sitter"])
@pytest.mark.parametrize("error", [ModuleNotFoundError, OSError])
def test_old_cli_without_native_grammars_keeps_copy_guard(monkeypatch, missing, error):
    original = builtins.__import__

    def guarded(name, *args, **kwargs):
        if name == missing:
            raise error("missing binary")
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded)
    sources = ResearchSources()
    body = "export function VaultRecipient() {}"
    sources.observe({"slices": [{"path": "app.ts", "found": True, "content": "1: " + body}]}, 6000)
    assert "VaultRecipient" not in sources.prose("读取 VaultRecipient 的状态")
    assert list(declarations("app.py", "def still_valid(): pass", 1, 1)) == [(1, "still_valid")]


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["code_read_skeletons", "code_search_text"])
@pytest.mark.parametrize(("suffix", "body", "name"), [
    ("py", '"""\ndef FakeCustomer(): pass\n"""\n\ndef validate_session(token):\n    return token\n',
     "validate_session"),
    ("ts", "/*\nfunction FakeCustomer() {}\n*/\nexport function validateSession() {}\n", "validateSession"),
])
async def test_structural_reads_keep_real_names_without_needing_a_slice(
    tmp_path: Path, tool, suffix, body, name
):
    repo = tmp_path / "ledger"
    repo.mkdir()
    path = "auth." + suffix
    (repo / path).write_bytes(body.replace("\n", "\r\n").encode())
    sources = ResearchSources()
    ctx = LocalAgentContext(ib_home=tmp_path / "state", repo_root_override=repo,
                            inspect_slice=sources.inspect_slice)
    result = await execute_local_tool(ctx, tool, {"paths": [path]} if tool == "code_read_skeletons" else {"query": name})
    assert result["ok"] and name in str(result)
    sources.observe(result, 6000)
    prose = f"{path} 中的 {name} 负责校验会话"
    assert sources.prose(prose) == prose
    if tool == "code_search_text":
        result = await execute_local_tool(ctx, tool, {"query": "FakeCustomer"})
        assert result["ok"]
        sources.observe(result, 6000)
    if "FakeCustomer" in str(result):
        assert "FakeCustomer" not in sources.prose("调用 FakeCustomer 来校验")


def test_even_well_shaped_search_metadata_cannot_override_the_actual_comment():
    sources = ResearchSources()
    path = "auth.ts"
    fake = "function SecretRecipient() {}"
    sources.inspect_slice(path, "/*\n" + fake + "\n*/", 2, 2)
    sources.observe({"matches": [{"path": path, "line": 2, "snippet": fake, "symbol": "SecretRecipient"}]}, 6000)
    assert "SecretRecipient" not in sources.prose("本地通过 SecretRecipient 处理")


@pytest.mark.parametrize("key", ["skeletons", "matches"])
def test_unseen_declarations_are_filtered_before_the_copy_guard(key):
    import json
    from interviewbuddy_cli.local_agent import _visible_structure

    path = "auth.py"
    name = "HiddenCustomer"
    filler = "X" * 5900
    hit = {"path": path, "line": 2, "snippet": f"def {name}():", "symbol": name}
    if key == "matches":
        records = [{"path": path, "line": 1, "snippet": filler}, hit]
    else:
        records = [{"path": path, "symbols": [
            {"signature": filler, "line": 1}, {"signature": hit["snippet"], "line": 2, "name": name},
        ]}]
    visible = _visible_structure({"ok": True, key: records})
    assert visible["truncated"] and name not in str(visible)
    assert len(json.dumps(visible, ensure_ascii=False)) <= 6000
    sources = ResearchSources()
    sources.add(f"# {name} is an internal recipient")
    sources.inspect_slice(path, f"# customer\ndef {name}(): pass", 1, 2)
    sources.observe(visible, 6000)
    assert name not in sources.prose(f"入口为 {name}。")


@pytest.mark.parametrize("label", ["Sea_Pine", "East_Sea", "Ea_s_tCo", "A_B_C_D_"])
def test_short_private_names_use_the_same_normalization_as_matching(label):
    sources = ResearchSources()
    sources.add(f"# Integration for customer {label} is scheduled after release.")
    for spelling in (label, label.replace("_", ""), label.replace("_", " ").strip(), label.lower()):
        prose = sources.prose(f"Use {spelling} for review.")
        assert spelling not in prose
        assert "Use" in prose and "review" in prose
