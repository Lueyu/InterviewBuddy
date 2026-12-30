"""Citations must always identify live authorized bytes on disk with zero stale SQLite cache."""
from pathlib import Path

import pytest

from codekit.fast_repo import fast_grep_repo
from codekit.sources import EphemeralUploadProvider, LocalRepoSourceProvider
from interviewbuddy_cli.daemon_ws import EdgeDaemonWsClient


def test_providers_and_fast_grep_filter_siblings_before_limit(tmp_path: Path):
    repo = tmp_path / "repo"
    files = {"app_legacy/old.py": "def Lookup(): pass", "app/core.py": "def Lookup(): pass"}
    for name, body in files.items():
        path = repo / name
        path.parent.mkdir(parents=True)
        path.write_text(body, encoding="utf-8")
    for prefix in ("app", "app/", "app/core.py"):
        hits = fast_grep_repo(repo, "Lookup", path_prefix=prefix, limit=20)["matches"]
        assert [x["path"] for x in hits] == ["app/core.py"]
        for provider in [EphemeralUploadProvider(files), LocalRepoSourceProvider(repo)]:
            assert [x["path"] for x in provider.list_tree(path=prefix)["entries"]] == ["app/core.py"]
            observed = provider.search_text(path_prefix=prefix, query="Lookup")["matches"]
            assert [x["path"] for x in observed] == ["app/core.py"]
    legacy_hits = fast_grep_repo(repo, "Lookup", path_prefix="app_legacy", limit=1)["matches"]
    assert legacy_hits[0]["path"] == "app_legacy/old.py"


@pytest.fixture
def device(tmp_path):
    repo = tmp_path / "fixture"
    repo.mkdir()
    path = repo / "code.py"
    path.write_text("def readTicket(): return 1\n", encoding="utf-8")
    device = EdgeDaemonWsClient.__new__(EdgeDaemonWsClient)
    device.ib_home, device.home_dir = tmp_path / "ib", tmp_path / "profile"

    async def granted(**kw):
        assert kw["repo"] == "fixture" and kw["action_kind"] in {"fast_search", "read_symbol_slice"}
        return repo, None, None

    device._check_repo_policy_and_ask = granted
    return device, path, tmp_path / "ib"


@pytest.mark.asyncio
@pytest.mark.parametrize("symbol", [True, False])
async def test_zero_index_edge_lookups_always_read_live_disk_with_zero_sqlite(device, symbol):
    daemon, path, ib_home = device
    path.write_text("# changed\n\ndef readTicket(): return 7\n", encoding="utf-8")
    if symbol:
        result = await daemon._rpc_read_symbol_slice("one", {"repo": "fixture", "symbol": "readTicket"})
        assert result["start_line"] == 3 and "return 7" in result["content"]
    else:
        result = await daemon._rpc_fast_search("one", {"repo": "fixture", "query": "readTicket"})
        hit = result["matches"][0]
        assert hit["citation"] == "code.py:3" and "return 7" in hit["snippet"]
    path.write_text("def newFunction(): return 3\n", encoding="utf-8")
    fresh = await daemon._rpc_fast_search("two", {"repo": "fixture", "query": "newFunction"})
    assert fresh["matches"][0]["line"] == 1
    assert not any(ib_home.rglob("*.sqlite")) if ib_home.exists() else True


def test_extract_decl_symbol_requires_whitespace_and_handles_ts_js():
    assert EdgeDaemonWsClient._extract_decl_symbol("default_timeout = 10") is None
    assert EdgeDaemonWsClient._extract_decl_symbol("classifier = Model()") is None
    assert EdgeDaemonWsClient._extract_decl_symbol("def build_fast_card(repo):") == "build_fast_card"
    assert EdgeDaemonWsClient._extract_decl_symbol("async def handle_rpc(self):") == "handle_rpc"
    assert EdgeDaemonWsClient._extract_decl_symbol("function helper() {") == "helper"
    assert EdgeDaemonWsClient._extract_decl_symbol("interface Config {") == "Config"
    assert EdgeDaemonWsClient._extract_decl_symbol("export default async function main() {") == "main"
    assert EdgeDaemonWsClient._extract_decl_symbol("func (s *Srv) Handle() {") == "Handle"
    assert EdgeDaemonWsClient._extract_decl_symbol("pub async fn execute() {") == "execute"


@pytest.mark.asyncio
@pytest.mark.parametrize("init_git", [False, True])
async def test_read_symbol_slice_prefers_definition_over_alphabetical_imports(tmp_path: Path, init_git: bool):
    import subprocess

    repo = tmp_path / f"symrepo_{int(init_git)}"
    repo.mkdir()
    for i in range(8):
        (repo / f"a_caller_{i:02d}.py").write_text("from zzz_impl import build_fast_card\nbuild_fast_card()\n", encoding="utf-8")
    (repo / "zzz_impl.py").write_text("# impl\ndef build_fast_card(repo):\n    return {'ok': True}\n", encoding="utf-8")
    if init_git:
        subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True)

    daemon = EdgeDaemonWsClient.__new__(EdgeDaemonWsClient)
    daemon.ib_home, daemon.home_dir = tmp_path / "ib", tmp_path / "profile"

    async def granted(**_kw):
        return repo, None, None

    daemon._check_repo_policy_and_ask = granted

    res = await daemon._rpc_read_symbol_slice("sym", {"repo": repo.name, "symbol": "build_fast_card"})
    assert res.get("_rpc_error") is not True
    assert res["path"] == "zzz_impl.py"
    assert res["start_line"] == 2
    assert "def build_fast_card" in res["content"]

    prefixed = await daemon._rpc_fast_search("pf", {"repo": repo.name, "query": "build_fast_card", "path_prefix": "zzz_impl.py"})
    assert [m["path"] for m in prefixed["matches"]] == ["zzz_impl.py"]


@pytest.mark.asyncio
async def test_fast_search_propagates_grep_error_honestly(tmp_path: Path, monkeypatch):
    repo = tmp_path / "errrepo"
    repo.mkdir()
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    daemon = EdgeDaemonWsClient.__new__(EdgeDaemonWsClient)
    daemon.ib_home, daemon.home_dir = tmp_path / "ib", tmp_path / "profile"

    async def granted(**_kw):
        return repo, None, None

    daemon._check_repo_policy_and_ask = granted
    monkeypatch.setattr(
        "interviewbuddy_cli.daemon_ws.fast_grep_repo",
        lambda *_a, **_kw: {"ok": False, "error_code": "GREP_TIMEOUT", "message": "timed out", "matches": []},
    )
    res = await daemon._rpc_fast_search("err", {"repo": repo.name, "query": "x"})
    assert res.get("_rpc_error") is True
    assert res.get("error_code") == "GREP_TIMEOUT"


@pytest.mark.asyncio
async def test_rpc_search_text_blocks_denied_files_before_reading(tmp_path: Path, monkeypatch):
    import subprocess

    from interviewbuddy_cli.privacy_guard import (
        PRIVACY_BLOCKLIST_ERROR_CODE,
        PrivacyCheckResult,
    )

    repo = tmp_path / "privrepo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    allowed_file = repo / "allowed_mod.py"
    allowed_file.write_text("MODE = 'ORM-free'\n", encoding="utf-8")
    blocked_file = repo / "blocked_mod.py"
    blocked_file.write_text("MODE = 'ORM-free'\n", encoding="utf-8")
    wechat_dir = repo / "wechat files"
    wechat_dir.mkdir()
    wechat_file = wechat_dir / "notes.md"
    wechat_file.write_text("MODE = 'ORM-free'\n", encoding="utf-8")

    daemon = EdgeDaemonWsClient.__new__(EdgeDaemonWsClient)
    daemon.ib_home, daemon.home_dir = tmp_path / "ib", tmp_path / "profile"

    async def granted(**_kw):
        return repo, None, None

    daemon._check_repo_policy_and_ask = granted

    from interviewbuddy_cli import daemon_ws
    from interviewbuddy_cli.privacy_guard import check_privacy_blocklist as real_check

    def _custom_blocklist(path: Path, *, home_dir: Path | None = None):
        if Path(path).name == "blocked_mod.py":
            return PrivacyCheckResult(
                allowed=False,
                error_code=PRIVACY_BLOCKLIST_ERROR_CODE,
                reason="blocked for test",
                matched_rule="test:blocked",
            )
        return real_check(path, home_dir=home_dir)

    monkeypatch.setattr(daemon_ws, "check_privacy_blocklist", _custom_blocklist)

    opened_blocked: list[str] = []
    real_open = Path.open
    real_read_bytes = Path.read_bytes

    def _spy_open(self: Path, *args, **kwargs):
        if self.name == "blocked_mod.py" or "wechat files" in str(self).lower():
            opened_blocked.append(str(self))
        return real_open(self, *args, **kwargs)

    def _spy_read_bytes(self: Path):
        if self.name == "blocked_mod.py" or "wechat files" in str(self).lower():
            opened_blocked.append(str(self))
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "open", _spy_open)
    monkeypatch.setattr(Path, "read_bytes", _spy_read_bytes)

    res = await daemon._rpc_search_text("priv", {"repo": repo.name, "query": "ORM-free"})
    assert res.get("_rpc_error") is not True
    assert [m["path"] for m in res["matches"]] == ["allowed_mod.py"]
    assert opened_blocked == []
