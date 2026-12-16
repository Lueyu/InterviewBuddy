"""Local research must cite only visible lines and never echo excerpts through free text."""

import json
from pathlib import Path

from interviewbuddy_cli.grill import run_research
from interviewbuddy_cli.local_agent import LocalLlmResponse, LocalLlmToolCall
from interviewbuddy_cli.research_sources import ResearchSources


def test_multiline_prose_cannot_bypass_the_copy_check_when_slices_start_mid_block():
    body = "Integration for customer LakeNine is scheduled after the next release."
    for start, lines in [(1, ['"""', body, '"""']), (1, ["/*", body, "*/"]), (2, [body])]:
        sources = ResearchSources()
        sources.observe({"slices": [{
            "found": True, "path": "app.py", "start_line": start,
            "content": "\n".join(f"{i}: {line}" for i, line in enumerate(lines, start)),
        }]}, 6000)
        assert "LakeNine" not in sources.prose("该实现面向 LakeNine 客户。")


def test_project_terms_and_declared_fields_remain_readable_without_exposing_values():
    sources = ResearchSources()
    sources.observe({"repo": "sample-lru", "slices": [{
        "path": "src/storage.py", "found": True, "start_line": 1,
        "content": '1: """Bounded LRU cache."""\n2: class Index:\n3:     def __init__(self):\n'
                   '4:         self.members = set()\n5:         self.limit = 12536\n'
                   '6:         self.name = "LakeNine"\n7:         # LRU',
    }]}, 6000)
    text = "这个 LRU 的 members 受 limit 限制。"
    assert sources.prose(text) == text
    assert not sources.prose("self.limit = 12536")
    assert not sources.prose("LakeNine")
    assert not sources.prose("self.members = set()")


def test_copy_check_preserves_observed_references_without_permitting_raw_statements():
    sources = ResearchSources()
    sources.observe({"slices": [{
        "path": "src/account.py", "found": True, "start_line": 1,
        "content": "1: from collections import deque\n2: class AccountStore:\n"
                   "3:     def acknowledge(self):\n4:         return False",
    }]}, 6000)
    text = "src/account.py 的 AccountStore 用 collections.deque 存储，acknowledge 返回 False。"
    assert sources.prose(text) == text
    assert not sources.prose("return False")
    assert not sources.prose("def acknowledge(self):")


def test_free_text_guard_covers_signatures_search_results_and_history():
    sources = ResearchSources()
    sources.observe({
        "skeletons": [{"symbols": [{"signature": "function send(x='Northern_Pavilion')"}]}],
        "matches": [{"snippet": "x = 'LIME_38' # external ID"}],
        "stdout": "7bc0a70 复查预付款交接人信息和流程",
    }, 6000)
    assert sources.prose("交接时需要复核") == "交接时需要复核"
    assert not sources.prose("Northern Pavilion")
    assert not sources.prose("ｌｉｍｅ 38")
    assert not sources.prose("复查预付款交接人信息和流程")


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


def test_deep_report_drops_overrides_and_redacts_copied_passages(tmp_path: Path):
    repo = tmp_path / "accounts"
    repo.mkdir()
    (repo / "ledger.py").write_text(
        "def dispatch(order):\n    # Iberia_Batch_Seventeen planned for October\n"
        "    return order.confirm_once()\n", encoding="utf-8",
    )
    attachment = tmp_path / "notes.txt"
    attachment.write_text("清算岗的业务联系人叫青梧", encoding="utf-8")
    ref = {"path": "ledger.py", "line_start": 1, "line_end": 3}
    private = "Iberia_Batch_Seventeen"

    async def caller(messages, tools):
        if messages[-1]["role"] == "user":
            assert "清算岗" in messages[-1]["content"]
            return LocalLlmResponse(ok=True, tool_calls=(LocalLlmToolCall(
                id="read", name="code_read_slices", arguments={"slices": [{"path": "ledger.py"}]},
            ),))
        assert private in messages[-1]["content"]
        return LocalLlmResponse(ok=True, content=json.dumps({
            "summary": f"按订单分派。注释写了 {private}。清算岗的业务联系人叫青梧。",
            "decisions": [
                {"title": f"单次确认 {private.lower()}", "rationale": "执行 return order.confirm_once()。",
                 "tradeoff": {"untrusted": "mutable"}, "citations": [{**ref, "excerpt": "injected"}]},
                {"title": "保持单一职责", "text": "alias", "citations": [ref]},
            ],
            "issues": [{
                "title": "需验证重试", "detail": f"需核实 Iberia Batch Seventeen 的幂等语义。",
                "followups": [f"失败如何处理？ {private}", {"bad": "not a question"}],
                "interview_questions": ["untrusted override"],
                "citations": [{"path": "notes.txt", "line_start": 22, "line_end": 23}],
                "evidence": [ref],
            }],
        }, ensure_ascii=False))

    dest = tmp_path / "report.json"
    result = run_research(repo, ib_home=tmp_path / "state", deep=True, llm_caller=caller,
                          attach_files=[attachment], export_card_path=dest)
    assert result["generation_mode"] == "llm"
    card = json.loads(dest.read_text(encoding="utf-8"))
    assert "按订单分派" in card["summary"]
    assert "保持单一职责" in str(card["decisions"])
    assert "需验证重试" in card["weak_points"][0]["claim"]
    assert card["weak_points"][0]["evidence"] == [ref]
    body = json.dumps([card, result["agent_trace"]], ensure_ascii=False).casefold()
    for forbidden in ("iberia", "青梧", "confirm_once", "injected", "untrusted", "alias", "not a question"):
        assert forbidden not in body


def test_copied_summary_alone_cannot_qualify_as_analysis(tmp_path: Path):
    repo = tmp_path / "delivery"
    repo.mkdir()
    (repo / "app.py").write_text("# 仅供内部核对的临时说明\n", encoding="utf-8")

    async def caller(messages, tools):
        if messages[-1]["role"] == "user":
            return LocalLlmResponse(ok=True, tool_calls=(LocalLlmToolCall(
                id="read", name="code_read_slices", arguments={"slices": [{"path": "app.py"}]},
            ),))
        return LocalLlmResponse(ok=True, content=json.dumps({
            "summary": "仅供内部核对的临时说明。",
            "decisions": [{"title": "设计", "citations": [{"path": "app.py", "line_start": 1, "line_end": 1}]}],
        }))

    dest = tmp_path / "report.json"
    result = run_research(repo, ib_home=tmp_path / "state", deep=True, llm_caller=caller, export_card_path=dest)
    assert result["generation_mode"] == "insufficient_evidence"
    assert not dest.exists()


def test_private_names_inside_long_comments_and_attachments_are_not_exported(tmp_path: Path):
    repo = tmp_path / "scheduler"
    repo.mkdir()
    (repo / "app.py").write_text(
        '# Integration for customer "LakeNine" is scheduled after the next release.\n'
        'def dispatch():\n    pass\n', encoding="utf-8",
    )
    notes = tmp_path / "plan.md"
    notes.write_text("Follow up with SeaPine after the maintenance window.", encoding="utf-8")

    async def caller(messages, tools):
        if messages[-1]["role"] == "user":
            assert "SeaPine" in messages[-1]["content"]
            return LocalLlmResponse(ok=True, tool_calls=(LocalLlmToolCall(
                id="read", name="code_read_slices", arguments={"slices": [{"path": "app.py"}]},
            ),))
        assert "LakeNine" in messages[-1]["content"]
        return LocalLlmResponse(ok=True, content=json.dumps({
            "summary": "该实现面向 LakeNine 客户。",
            "decisions": [{"title": "核对调度入口", "rationale": "与 SeaPine 分批对接。",
                           "citations": [{"path": "app.py", "line_start": 2, "line_end": 3}]}],
        }))

    dest = tmp_path / "report.json"
    result = run_research(repo, ib_home=tmp_path / "state", deep=True, llm_caller=caller,
                          attach_files=[notes], export_card_path=dest)
    assert result["generation_mode"] == "llm"
    assert not result["preview"]["excerpts_included"]
    assert "核对调度入口" in dest.read_text(encoding="utf-8")
    assert "LakeNine" not in dest.read_text(encoding="utf-8")
    assert "SeaPine" not in dest.read_text(encoding="utf-8")


def test_literals_do_not_consume_adjacent_words_or_join_unrelated_windows():
    sources = ResearchSources()
    # Two unquoted source terms can overlap in natural prose. Quoted customer
    # values are protected separately even when embedded in Chinese text.
    sources.add('locale = "en"\nstatus = "ok"\nmsg = "错误"\nfirst = 缓存失效\nsecond = 失效处理')
    for clean in ("agent 登录流程", "token 校验流程", "错误恢复策略", "缓存失效处理"):
        assert sources.prose(clean) == clean
    for literal in ("en", "ok", "错误", "缓存失效", 'locale = "en"', 'msg = "错误"'):
        assert not sources.prose(literal)
    assert "en" not in sources.prose("配置值为 en。")


def test_observed_declarations_in_partial_slices_are_not_copied_statements():
    for path, line, ref in [
        ("api.py", "    async def validate_session(self):", "validate_session"),
        ("api.ts", "export async function validateSession(req: Request) {", "validateSession"),
        ("api.tsx", "export const openDialog = (node: Node) => {", "openDialog"),
        ("api.go", "func (s *Service) ReindexCache(ctx context.Context) error {", "ReindexCache"),
        ("Store.java", "    public static boolean verifyCache(String id) {", "verifyCache"),
        ("worker.rs", "pub(crate) async fn drain_queue() {", "drain_queue"),
    ]:
        sources = ResearchSources()
        prefix = {"api.py": "class Validator:", "Store.java": "class Store {", "api.go": "package api"}.get(path, "")
        indent = "        " if path.endswith(".py") else "    "
        ending = "" if path.endswith((".py", ".go")) else ";"
        content = line + "\n" + indent + 'value = "LakeNine"' + ending
        closing = {"api.py": "", "Store.java": "\n}\n}"}.get(path, "\n}")
        sources.inspect_slice(path, "\n" * 17 + prefix + "\n" + content + closing, 19, 20)
        sources.observe({"slices": [{
            "found": True, "start_line": 19, "path": path, "content": f'19: {line}\n20: {indent}value = "LakeNine"{ending}',
        }]}, 6000)
        summary = f"通过 {ref} 核对入口。"
        assert sources.prose(summary) == summary, path
        assert not sources.prose(line), path
        assert "LakeNine" not in sources.prose("客户 LakeNine。")


def test_symbol_exceptions_do_not_trust_comments_literals_or_failed_reads():
    sources = ResearchSources()
    sources.observe({"slices": [
        {"found": True, "start_line": 9, "path": "x.ts",
         "content": '9: // function VaultRecipient() {\n10: const label = "function PrivateLabel() {}";'},
        {"found": False, "path": "x.py", "content": "def ForgedReference(): pass"},
    ]}, 6000)
    for secret in ("VaultRecipient", "PrivateLabel", "ForgedReference"):
        assert secret not in sources.prose(f"执行 {secret}。")


def test_quoted_customer_name_is_not_disclosed_between_cjk_words():
    sources = ResearchSources()
    sources.add('client = "北星客户"\nstatus = "ok"\nlocale = "en"\nmsg = "错误"')
    assert "北星客户" not in sources.prose("需要为北星客户安排发布")
    assert "北星客户" not in sources.prose("北星客户正在核对")
    assert sources.prose("agent 登录流程和错误恢复策略") == "agent 登录流程和错误恢复策略"


def test_declarations_inside_literals_comments_or_unknown_slices_cannot_be_references():
    for path, lines in [
        ("api.py", ['NOTES = """', "def VaultRecipient(): pass", '"""']),
        ("api.ts", ["/*", "function VaultRecipient() {}", "*/"]),
        ("api.js", ["const message = \x60", "function VaultRecipient() {}", "\x60;"]),
        ("api.go", ["var message = \x60", "func VaultRecipient() {}", "\x60"]),
        ("api.rs", ['const MSG: &str = r##"', "pub fn VaultRecipient() {}", '"##;']),
        ("Api.java", ['String message = """', "public void VaultRecipient() {}", '""";']),
    ]:
        for start, visible in [(1, lines), (2, lines[1:2])]:
            sources = ResearchSources()
            sources.observe({"slices": [{
                "found": True, "start_line": start, "path": path,
                "content": "\n".join(f"{i}: {v}" for i, v in enumerate(visible, start)),
            }]}, 6000)
            assert "VaultRecipient" not in sources.prose("通过 VaultRecipient 完成核对。"), (path, start)


def test_untrusted_outline_or_search_hit_does_not_grant_a_declaration():
    sources = ResearchSources()
    sources.observe({
        "skeletons": [{"symbols": [{"signature": "function VaultRecipient() {}", "name": "VaultRecipient"}]}],
        "matches": [{"snippet": "/* function PrivateLabel() */", "symbol": "PrivateLabel"}],
    }, 6000)
    for leaked in ("VaultRecipient", "PrivateLabel"):
        assert leaked not in sources.prose(f"通过 {leaked} 完成核对。")


def test_real_slice_uses_full_lexical_context_without_granting_unread_symbols(tmp_path: Path):
    repo = tmp_path / "slice"
    repo.mkdir()
    (repo / "api.ts").write_text(
        'const data = \x60\nfunction VaultRecipient() {}\n\x60;\n'
        'export function validateSession() {}\n// PrivateLabel\nfunction PrivateLabel() {}\n',
        encoding="utf-8",
    )

    async def caller(messages, tools):
        if messages[-1]["role"] == "user":
            return LocalLlmResponse(ok=True, tool_calls=(LocalLlmToolCall(
                id="read", name="code_read_slices",
                arguments={"slices": [{"path": "api.ts", "start_line": 2, "end_line": 5}]},
            ),))
        assert "const data" not in messages[-1]["content"]
        assert "function PrivateLabel" not in messages[-1]["content"]
        return LocalLlmResponse(ok=True, content=json.dumps({
            "summary": "通过 validateSession 处理登录。另有 VaultRecipient 和 PrivateLabel。",
            "decisions": [{"title": "入口", "citations": [{"path": "api.ts", "line_start": 4, "line_end": 4}]}],
        }, ensure_ascii=False))

    dest = tmp_path / "report.json"
    result = run_research(repo, ib_home=tmp_path / "state", deep=True, llm_caller=caller, export_card_path=dest)
    assert result["generation_mode"] == "llm"
    summary = json.loads(dest.read_text(encoding="utf-8"))["summary"]
    assert "validateSession" in summary
    assert "VaultRecipient" not in summary and "PrivateLabel" not in summary


def test_jsx_text_attributes_and_comments_never_grant_symbol_exemptions():
    lines = [
        'const page = <><pre title="',
        'class PrivateAttribute',
        '">',
        'class VaultRecipient',
        'function PrivatePreview()',
        '</pre></>;',
        '/* function PrivateComment() {} */',
        'export class VisibleStore {}',
        'export function validateSession() { return <div />; }',
        'export const handleSubmit = () => <span />;',
    ]
    for path in ("panel.jsx", "panel.tsx", "panel.js"):
        sources = ResearchSources()
        sources.inspect_slice(path, "\n".join(lines), 2, len(lines))
        sources.observe({"slices": [{
            "found": True, "start_line": 2, "path": path, "total_lines": len(lines),
            "content": "\n".join(f"{i}: {line}" for i, line in enumerate(lines[1:], 2)),
        }]}, 6000)
        for private in ("PrivateAttribute", "VaultRecipient", "PrivatePreview", "PrivateComment"):
            assert private not in sources.prose(f"通过 {private} 完成核对。"), path
        for name in ("VisibleStore", "validateSession", "handleSubmit"):
            assert sources.prose(f"通过 {name} 完成核对。") == f"通过 {name} 完成核对。", path
