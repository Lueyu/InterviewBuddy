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
