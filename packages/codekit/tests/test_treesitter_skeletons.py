"""Tests for Tree-sitter AST skeleton extraction & graceful regex fallback (Slice 2A)."""
from __future__ import annotations

import pytest

from codekit.skeletons import (
    extract_file_skeleton,
    tree_sitter_languages_available,
)
from codekit.ts_skeletons import extract_treesitter_skeleton


def test_treesitter_or_fallback_extracts_ts_go_rust_java_cleanly() -> None:
    ts_code = (
        "export interface PipelineOpts { retries: number; }\n"
        "export type Mode = 'fast' | 'deep';\n"
        "export enum Status { Ready = 'ready' }\n"
        "export const useRunner = (id: string) => id;\n"
        "export const Card = React.memo(() => null);\n"
        "export abstract class BaseEngine {\n"
        "  public async runStep(input: string): Promise<void> {\n"
        "    if (input) { return; }\n"
        "  }\n"
        "}\n"
    )
    ts_syms = extract_file_skeleton(ts_code, "src/engine.ts")
    ts_names = {s["name"] for s in ts_syms}
    assert {"PipelineOpts", "Mode", "Status", "useRunner", "Card", "BaseEngine", "runStep"} <= ts_names
    assert "if" not in ts_names

    go_code = (
        "package consensus\n\n"
        "type (\n"
        "    Node[T any] struct { id T }\n"
        "    Transport interface { Send() error }\n"
        ")\n\n"
        "func StartCluster() error { return nil }\n"
        "func (n *Node[T]) AppendLog(term uint64) error { return nil }\n"
    )
    go_syms = extract_file_skeleton(go_code, "pkg/consensus.go")
    by_go = {s["name"]: s for s in go_syms}
    assert {"StartCluster", "AppendLog"} <= set(by_go)
    assert by_go["AppendLog"]["kind"] == "method"
    assert by_go["AppendLog"]["receiver"] == "Node"

    rs_code = (
        "pub struct Router { count: usize }\n"
        "pub trait Handler { fn handle(&self); }\n"
        "impl Handler for Router {\n"
        "    fn handle(&self) {}\n"
        "}\n"
        "macro_rules! trace_it { () => {}; }\n"
    )
    rs_syms = extract_file_skeleton(rs_code, "src/router.rs")
    rs_names = {s["name"] for s in rs_syms}
    assert {"Router", "Handler", "handle", "trace_it"} <= rs_names
    assert any(s["kind"] == "impl" and "Handler for Router" in s["name"] for s in rs_syms)

    java_code = (
        "public class Scheduler {\n"
        "    public Scheduler() {}\n"
        "    public void dispatch(String jobId) {}\n"
        "}\n"
    )
    java_syms = extract_file_skeleton(java_code, "src/Scheduler.java")
    assert any(s["name"] == "Scheduler" for s in java_syms)


def test_treesitter_ast_ignores_fake_declarations_in_multiline_strings_and_emits_end_lines() -> None:
    avail = tree_sitter_languages_available()
    if not all(avail.values()):
        pytest.skip(f"Tree-sitter grammars not installed in this Python env: {avail}")

    ts_tricky = (
        "const DOC = `\n"
        "export function fakeInsideTemplateString() {}\n"
        "class FakeCommentClass {}\n"
        "`;\n"
        "/*\n"
        "export function fakeInsideBlockComment() {}\n"
        "*/\n"
        "export function realHandler(\n"
        "  a: string,\n"
        "  b: number,\n"
        "): boolean {\n"
        "  return Boolean(a && b);\n"
        "}\n"
        "export abstract class MultiLineClass {\n"
        "  public async runStep(\n"
        "    input: string,\n"
        "  ): Promise<void> {\n"
        "    if (input) { return; }\n"
        "  }\n"
        "}\n"
    )
    syms = extract_treesitter_skeleton(ts_tricky, path="src/tricky.ts")
    assert syms is not None
    names = [s["name"] for s in syms]
    assert names == ["realHandler", "MultiLineClass", "runStep"]
    assert syms[0]["line"] == 8
    assert syms[0]["end_line"] == 13

    go_grouped = (
        "package p\n"
        "type (\n"
        "  Alpha struct { x int }\n"
        "  Beta interface { Run() }\n"
        ")\n"
        "/*\n"
        "func FakeGoFunc() {}\n"
        "*/\n"
        "func (a *Alpha) RealMethod() {\n"
        "}\n"
    )
    go_syms = extract_treesitter_skeleton(go_grouped, path="p.go")
    assert go_syms is not None
    by_name = {s["name"]: s for s in go_syms}
    assert set(by_name) == {"Alpha", "Beta", "RealMethod"}
    assert by_name["Alpha"]["kind"] == "struct"
    assert by_name["Beta"]["kind"] == "interface"
    assert by_name["RealMethod"]["receiver"] == "Alpha"
    assert by_name["RealMethod"]["end_line"] >= by_name["RealMethod"]["line"]

    java_code = (
        "public record TaskKey(String id) {}\n"
        "public class Worker {\n"
        "    public Worker() {}\n"
        "    public void execute(int n) {\n"
        "        /* public void fakeInComment() {} */\n"
        "    }\n"
        "}\n"
    )
    java_syms = extract_treesitter_skeleton(java_code, path="Worker.java")
    assert java_syms is not None
    j_names = [s["name"] for s in java_syms]
    assert "TaskKey" in j_names and "Worker" in j_names and "execute" in j_names
    assert "fakeInComment" not in j_names


def test_treesitter_missing_grammar_falls_back_gracefully_to_regex(monkeypatch) -> None:
    import codekit.ts_skeletons as ts_mod

    monkeypatch.setattr(ts_mod, "_load_parser", lambda _lang: None)
    assert extract_treesitter_skeleton("export function ok() {}", path="a.ts") is None
    syms = extract_file_skeleton("export function ok() {}", "a.ts")
    assert [s["name"] for s in syms] == ["ok"]


def test_treesitter_direct_redaction_and_nul_guard() -> None:
    from codekit.sources import redact_source

    assert extract_treesitter_skeleton("export function x() {}\x00", path="bin.ts", redact_fn=redact_source) is None

    avail = tree_sitter_languages_available()
    if not all(avail.values()):
        pytest.skip(f"Tree-sitter grammars not installed in this Python env: {avail}")

    pad = "x" * 125
    ts_secret = f'export function connectUrl({pad}: string, u = "https://svc_prod:TopSecretPass2026!@db.internal/app") {{}}\n'
    ts_syms = extract_treesitter_skeleton(ts_secret, path="straddle.ts", redact_fn=redact_source)
    assert ts_syms is not None and "TopSecretPass2026!" not in str(ts_syms)

    rs_weird = "impl api_key:SuperSecret99999 {\n    pub fn ghp_1234567890abcdef1234() {}\n}\n"
    rs_syms = extract_treesitter_skeleton(rs_weird, path="weird.rs", redact_fn=redact_source)
    if rs_syms is not None:
        assert "SuperSecret99999" not in str(rs_syms)
        assert "ghp_1234567890abcdef1234" not in str(rs_syms)
    full_rs = extract_file_skeleton(rs_weird, "weird.rs", redact_fn=redact_source)
    assert "SuperSecret99999" not in str(full_rs)
    assert "ghp_1234567890abcdef1234" not in str(full_rs)

