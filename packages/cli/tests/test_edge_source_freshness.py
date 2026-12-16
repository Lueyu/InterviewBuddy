"""Citations must identify the authorized bytes, even inside the WSS cache window."""
from pathlib import Path

import pytest

from codekit.indexer import RepoStructuralIndex
from codekit.sources import EphemeralUploadProvider, LocalRepoSourceProvider
from interviewbuddy_cli.daemon_ws import EdgeDaemonWsClient


def test_index_and_providers_filter_siblings_before_limit(tmp_path: Path):
    repo = tmp_path / "repo"
    files = {"app_legacy/old.py": "def Lookup(): pass", "app/core.py": "def Lookup(): pass"}
    for name, body in files.items():
        path = repo / name
        path.parent.mkdir(parents=True)
        path.write_text(body, encoding="utf-8")
    idx = RepoStructuralIndex(tmp_path / "index.db")
    try:
        idx.build_full(repo, commit_sha="working-tree", repo_key="fixture")
        for prefix in ("app", "app/", "app/core.py"):
            hits = idx.source_hits(repo, "Lookup", limit=20, allowed=lambda _: True, path_prefix=prefix)
            assert [x["path"] for x, _ in hits] == ["app/core.py"]
            for provider in [EphemeralUploadProvider(files), LocalRepoSourceProvider(repo)]:
                assert [x["path"] for x in provider.list_tree(path=prefix)["entries"]] == ["app/core.py"]
                observed = provider.search_text(path_prefix=prefix, query="Lookup")["matches"]
                assert [x["path"] for x in observed] == ["app/core.py"]
        for method in (idx.search, idx.find_definitions):
            assert method("Lookup", limit=1, path_prefix="app_legacy")[0]["path"] == "app_legacy/old.py"
    finally:
        idx.close()


@pytest.fixture
def device(tmp_path):
    repo = tmp_path / "fixture"
    repo.mkdir()
    path = repo / "code.py"
    path.write_text("def readTicket(): return 1\n", encoding="utf-8")
    device = EdgeDaemonWsClient.__new__(EdgeDaemonWsClient)
    device.ib_home, device.home_dir = tmp_path / "ib", tmp_path / "profile"
    device._index_cache = {}

    async def granted(**kw):
        assert kw["repo"] == "fixture" and kw["action_kind"] in {"fast_search", "read_symbol_slice"}
        return repo, None, None

    device._check_repo_policy_and_ask = granted
    idx = device._get_or_build_repo_index(repo)
    try:
        yield device, path, idx
    finally:
        idx.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("symbol", [True, False])
async def test_cached_edge_lookups_refresh_changed_lines_and_new_names(device, symbol):
    daemon, path, _ = device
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


@pytest.mark.asyncio
@pytest.mark.parametrize("symbol", [True, False])
async def test_still_changing_file_returns_retryable_failure_without_mixed_results(device, monkeypatch, symbol):
    daemon, path, idx = device
    path.write_text("def readTicket(): return 2\n", encoding="utf-8")
    refresh = idx.update_incremental
    attempts = []

    def race(*args, **kwargs):
        refresh(*args, **kwargs)
        attempts.append(True)
        path.write_text("def readTicket(): return 3\n", encoding="utf-8")

    monkeypatch.setattr(idx, "update_incremental", race)
    if symbol:
        result = await daemon._rpc_read_symbol_slice("race", {"repo": "fixture", "symbol": "readTicket"})
    else:
        result = await daemon._rpc_fast_search("race", {"repo": "fixture", "query": "readTicket"})
    assert len(attempts) == 1
    assert result["_rpc_error"] and result["error_code"] == "SOURCE_CHANGED"
    assert not result.get("matches") and not result.get("content")
