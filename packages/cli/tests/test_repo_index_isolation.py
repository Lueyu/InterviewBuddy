"""Zero-index search isolates sibling checkouts and always reads live disk with zero SQLite index files."""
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
    assert not any((state / "index").glob("*.sqlite"))


@pytest.mark.asyncio
async def test_local_search_detects_a_new_revision_of_the_same_checkout(tmp_path, checkouts):
    state = ensure_ib_layout(tmp_path / "state")
    first, _ = checkouts
    assert await _search(state, first, "SettlementBook")
    (first / "app.py").write_text("class ArchivedBook:\n    pass\n", encoding="utf-8")
    assert not await _search(state, first, "SettlementBook")
    assert await _search(state, first, "ArchivedBook")


@pytest.mark.asyncio
async def test_edge_live_grep_separates_equal_directory_names_without_sqlite(tmp_path, checkouts):
    client = EdgeDaemonWsClient(ib_home=tmp_path / "state", device_token="fixture", server_url="http://127.0.0.1:18001")
    first, second = checkouts
    try:
        r1 = client._live_grep(first, "SettlementBook", 5)
        r2 = client._live_grep(first, "ShipmentBook", 5)
        r3 = client._live_grep(second, "ShipmentBook", 5)
        r4 = client._live_grep(second, "SettlementBook", 5)
        assert r1["ok"] and r1["matches"]
        assert r2["ok"] and not r2["matches"]
        assert r3["ok"] and r3["matches"]
        assert r4["ok"] and not r4["matches"]
        idx_dir = tmp_path / "state" / "index"
        assert not (idx_dir.exists() and any(idx_dir.glob("*.sqlite")))
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_text_search_returns_the_matched_line_instead_of_the_file_header(tmp_path, checkouts):
    state = ensure_ib_layout(tmp_path / "state")
    first, _ = checkouts
    (first / "app.py").write_text("# Overview\n\n# Restock needs reconciliation\n", encoding="utf-8")
    hits = await _search(state, first, "reconciliation")
    assert [(h["line"], h["snippet"]) for h in hits] == [(3, "# Restock needs reconciliation")]
