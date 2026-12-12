"""One reconnect drains all complete batches without a second wake-up."""
import asyncio
from types import SimpleNamespace

import pytest
from interviewbuddy_cli import daemon_ws


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [0, 10, 11, 23])
async def test_reconnect_consumes_entire_backlog(monkeypatch, tmp_path, size):
    claimed = []

    class Worker:
        def __init__(self, **kwargs):
            pass

        def poll_once(self, *, wait):
            assert wait == 0
            if len(claimed) == size:
                return False
            claimed.append(len(claimed))
            return True

        def close(self):
            pass

    monkeypatch.setattr(daemon_ws, "DeviceAgentWorker", Worker)
    daemon = SimpleNamespace(
        enable_offline_drain=True, _stop_event=asyncio.Event(),
        _drain_lock=asyncio.Lock(), ib_home=tmp_path,
        device_token="test-device", server_url="http://127.0.0.1:9",
    )
    drained = await daemon_ws.EdgeDaemonWsClient._drain_offline_mailbox_tasks(daemon)
    assert drained == size and claimed == list(range(size))
