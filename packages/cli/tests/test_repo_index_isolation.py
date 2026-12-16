"""An index built for one checkout is never evidence about a different checkout."""
from pathlib import Path

import pytest

from interviewbuddy_cli.daemon_ws import EdgeDaemonWsClient
from interviewbuddy_cli.local_agent_tools import LocalAgentContext, execute_local_tool
from interviewbuddy_cli.state_db import ensure_ib_layout


@pytest.fixture
def checkouts(tmp_path: Path) -> tuple[Path, Path]:
    first, second = (tmp_path / team / "service" for team in ("one", "two"))
    for root, name in ((first, "SettlementBook"), (second, "ShipmentBook")):
        root.mkdir(parents=True)
        (root / "app.py").write_text(f"class {name}:\n    pass\n", encoding="utf-8")
    return first, second


async def _search(state: Path, root: Path, name: str):
    ctx = LocalAgentContext(ib_home=state, mode="local_cli", repo_root_override=root)
    result = await execute_local_tool(ctx, "code_search_text", {"query": name})
    assert result["ok"], result
    return result["matches"]


@pytest.mark.asyncio
async def test_local_research_does_not_return_symbols_from_another_checkout(tmp_path, checkouts):
    state = ensure_ib_layout(tmp_path / "state")
    first, second = checkouts
    assert await _search(state, first, "SettlementBook")
    assert not await _search(state, second, "SettlementBook")
    assert await _search(state, second, "ShipmentBook")


@pytest.mark.asyncio
async def test_local_search_detects_a_new_revision_of_the_same_checkout(tmp_path, checkouts):
    state = ensure_ib_layout(tmp_path / "state")
    first, _ = checkouts
    assert await _search(state, first, "SettlementBook")
    (first / "app.py").write_text("class ArchivedBook:\n    pass\n", encoding="utf-8")
    assert not await _search(state, first, "SettlementBook")
    assert await _search(state, first, "ArchivedBook")


@pytest.mark.asyncio
async def test_edge_index_cache_separates_equal_directory_names(tmp_path, checkouts):
    client = EdgeDaemonWsClient(ib_home=tmp_path / "state", device_token="fixture", server_url="http://127.0.0.1:18001")
    first, second = checkouts
    try:
        a = client._get_or_build_repo_index(first)
        b = client._get_or_build_repo_index(second)
        assert a.find_definitions("SettlementBook")
        assert not a.find_definitions("ShipmentBook")
        assert b.find_definitions("ShipmentBook")
        assert not b.find_definitions("SettlementBook")
        assert a.db_path != b.db_path
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_text_search_returns_the_matched_line_instead_of_the_file_header(tmp_path, checkouts):
    state = ensure_ib_layout(tmp_path / "state")
    first, _ = checkouts
    (first / "app.py").write_text("# Overview\n\n# Restock needs reconciliation\n", encoding="utf-8")
    hits = await _search(state, first, "reconciliation")
    assert [(h["line"], h["snippet"]) for h in hits] == [(3, "# Restock needs reconciliation")]


@pytest.mark.asyncio
async def test_cached_hit_cannot_mix_an_old_symbol_with_a_new_source_file(tmp_path, checkouts):
    from codekit.indexer import RepoStructuralIndex

    state = ensure_ib_layout(tmp_path / "state")
    first, _ = checkouts
    db = state / "index" / "current.sqlite"
    with RepoStructuralIndex(db) as index:
        index.build_full(first)
    (first / "app.py").write_text("class RevisedBook:\n    pass\n", encoding="utf-8")
    ctx = LocalAgentContext(ib_home=state, repo_root_override=first, prebuilt_index=db)
    result = await execute_local_tool(ctx, "code_search_text", {"query": "SettlementBook"})
    assert not result["ok"] and "changed" in result["message"].lower()
    assert "RevisedBook" not in str(result)
