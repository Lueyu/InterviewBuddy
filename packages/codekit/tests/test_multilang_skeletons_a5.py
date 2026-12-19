"""TDD tests for A5 multi-language skeleton extraction (Python, TypeScript, Go, Rust) & secret redaction safety."""
from __future__ import annotations

from pathlib import Path

from codekit.fast_repo import build_zero_index_repo_map
from codekit.sources import EphemeralUploadProvider, LocalRepoSourceProvider


def test_python_skeleton_survives_token_named_parameters_and_never_leaks_secret_values(tmp_path: Path) -> None:
    src = tmp_path / "ranking.py"
    src.write_text(
        'API_KEY = "sk-live-supersecret1234567890abcdef"\n\n'
        "def rank_items(q_tokens: list[str] | None = None, api_key: str = 'sk-proj-9999999999999999') -> list[str]:\n"
        "    return q_tokens or []\n\n"
        "class MemoryRanker:\n"
        "    async def score_async(self, max_tokens: int = 600) -> float:\n"
        "        return 1.0\n",
        encoding="utf-8",
    )
    prov = LocalRepoSourceProvider(tmp_path)
    sk = prov.read_skeletons(paths=["ranking.py"])["skeletons"][0]
    names = [s["name"] for s in sk["symbols"]]
    assert names == ["rank_items", "MemoryRanker"]
    assert sk["symbols"][1]["methods"] == ["score_async"]
    # Zero secret values ever appear in emitted skeleton
    rendered = str(sk)
    assert "sk-live-supersecret" not in rendered
    assert "sk-proj-9999999999999999" not in rendered

    # EphemeralUploadProvider (already redacted) still extracts symbols cleanly via SyntaxError fallback!
    eph = EphemeralUploadProvider({"ranking.py": src.read_text(encoding="utf-8")})
    eph_sk = eph.read_skeletons(paths=["ranking.py"])["skeletons"][0]
    assert "rank_items" in [s["name"] for s in eph_sk["symbols"]]
    assert "MemoryRanker" in [s["name"] for s in eph_sk["symbols"]]


def test_go_skeleton_extracts_receiver_methods_free_funcs_and_types(tmp_path: Path) -> None:
    (tmp_path / "raft.go").write_text(
        "package raft\n\n"
        "type Raft struct {\n"
        "    term uint64\n"
        "}\n\n"
        "type LogStore interface {\n"
        "    FirstIndex() (uint64, error)\n"
        "}\n\n"
        "func NewRaft() *Raft { return &Raft{} }\n\n"
        "func (r *Raft) runLeader() {}\n\n"
        "func (r *Raft) appendEntries(req int) error { return nil }\n",
        encoding="utf-8",
    )
    prov = LocalRepoSourceProvider(tmp_path)
    sk = prov.read_skeletons(paths=["raft.go"])["skeletons"][0]
    by_name = {s["name"]: s for s in sk["symbols"]}
    assert {"Raft", "LogStore", "NewRaft", "runLeader", "appendEntries"} <= set(by_name)
    assert by_name["runLeader"]["kind"] == "method"
    assert by_name["runLeader"]["receiver"] == "Raft"
    assert by_name["LogStore"]["kind"] == "interface"

    rmap = build_zero_index_repo_map(tmp_path)
    all_hints = [s for item in rmap["symbol_hints"] for s in item["symbols"]]
    assert "Raft.runLeader" in all_hints


def test_rust_skeleton_extracts_pub_crate_enums_traits_impls_and_macros(tmp_path: Path) -> None:
    (tmp_path / "shutdown.rs").write_text(
        "pub(crate) struct Shutdown {\n"
        "    is_shutdown: bool,\n"
        "}\n\n"
        "pub enum Frame {\n"
        "    Simple(String),\n"
        "}\n\n"
        "pub trait Codec {\n"
        "    fn decode(&self);\n"
        "}\n\n"
        "impl Shutdown {\n"
        "    pub(crate) fn new() -> Self { Self { is_shutdown: false } }\n"
        "    pub(crate) async fn recv(&mut self) {}\n"
        "}\n\n"
        "macro_rules! trace_frame { () => {}; }\n",
        encoding="utf-8",
    )
    prov = LocalRepoSourceProvider(tmp_path)
    sk = prov.read_skeletons(paths=["shutdown.rs"])["skeletons"][0]
    names = [s["name"] for s in sk["symbols"]]
    assert {"Shutdown", "Frame", "Codec", "new", "recv", "trace_frame"} <= set(names)
    assert any(s["kind"] == "impl" and "Shutdown" in s["name"] for s in sk["symbols"])
    assert any(s["kind"] == "enum" and s["name"] == "Frame" for s in sk["symbols"])


def test_typescript_skeleton_extracts_arrow_hooks_enums_abstract_and_methods(tmp_path: Path) -> None:
    (tmp_path / "useChat.ts").write_text(
        "export enum StreamPhase { Idle = 'idle', Streaming = 'streaming' }\n"
        "export interface ChatConfig { apiKey?: string }\n"
        "export const useChatStream = (sessionId: number) => {\n"
        "  return sessionId;\n"
        "};\n"
        "export const ChatPanel = React.memo(() => null);\n"
        "export abstract class BaseTransport {\n"
        "  public async sendFrame(payload: string): Promise<void> {\n"
        "    if (payload) { return; }\n"
        "  }\n"
        "  public async closeStream(): Promise<void> {\n"
        "    return;\n"
        "  }\n"
        "}\n",
        encoding="utf-8",
    )
    prov = LocalRepoSourceProvider(tmp_path)
    sk = prov.read_skeletons(paths=["useChat.ts"])["skeletons"][0]
    names = [s["name"] for s in sk["symbols"]]
    assert {
        "StreamPhase", "ChatConfig", "useChatStream", "ChatPanel",
        "BaseTransport", "sendFrame", "closeStream",
    } <= set(names)
    assert "if" not in names


def test_skeleton_and_repo_map_redact_col140_secrets_token_identifiers_and_skip_nul(tmp_path: Path) -> None:
    pad = "x" * 125
    (tmp_path / "straddle.ts").write_text(
        f'export function connectUrl({pad}: string, u = "https://svc_prod_user:TopSecretPass2026!@db.internal/app") {{}}\n'
        f'export function checkJwt({pad}: string, j = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.sigValue1234567890") {{}}\n'
        f'export function checkTok({pad}: string, k = "sk-live-abcdef1234567890abcdef") {{}}\n'
        f'export function checkBearer({pad}: string, b = "Bearer AbCdEfGhIjKlMnOpQrStUvWx") {{}}\n'
        f'export function checkPem({pad}: string, p = "-----BEGIN PRIVATE KEY-----MIIEvQIBADANBgkqhkiG9w0BAQEFA-----END PRIVATE KEY-----") {{}}\n',
        encoding="utf-8",
    )
    (tmp_path / "weird.rs").write_text(
        "impl api_key:SuperSecret99999 {\n"
        "    pub fn ghp_1234567890abcdef1234() {}\n"
        "}\n",
        encoding="utf-8",
    )
    (tmp_path / "ident.py").write_text(
        "def cp_dev_live_1234567890abcdef12(ghp_abcdef1234567890abcd=None):\n"
        "    return 1\n",
        encoding="utf-8",
    )
    (tmp_path / "binary_like.py").write_bytes(b"def secret_bin():\n\x00return 1\n")

    prov = LocalRepoSourceProvider(tmp_path)
    res = prov.read_skeletons(paths=["straddle.ts", "weird.rs", "ident.py"])
    rendered = str(res)
    for secret in (
        "TopSecretPass2026!",
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9",
        "sk-live-abcdef1",
        "Bearer AbCdEfG",
        "MIIEvQIBADANBgkqhkiG9w0BAQEFA",
        "SuperSecret99999",
        "ghp_1234567890abcdef1234",
        "cp_dev_live_1234567890abcdef12",
        "ghp_abcdef1234567890abcd",
    ):
        assert secret not in rendered, f"Secret leaked in skeleton: {secret}"

    rmap = build_zero_index_repo_map(tmp_path)
    rmap_rendered = str(rmap["symbol_hints"])
    for secret in (
        "SuperSecret99999",
        "ghp_1234567890abcdef1234",
        "cp_dev_live_1234567890abcdef12",
        "secret_bin",
    ):
        assert secret not in rmap_rendered, f"Secret or NUL binary leaked in repo map hints: {secret}"
