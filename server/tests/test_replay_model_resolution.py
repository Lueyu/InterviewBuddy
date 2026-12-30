"""Match a replay model to exactly one request-bound credential."""
import base64
import json
from types import SimpleNamespace

import pytest

from app.ai.harness.loop import replay_service as replay
from app.platform.runtime.local_byok import bind_local_byok, parse_local_byok_header


def _bundle():
    def entry(provider):
        return dict(provider=provider, model="same", base_url=f"https://{provider}.invalid/v1",
                    api_key=f"{provider}-fixture")

    wire = {"llm": entry("main"), "fast_llm": entry("fast"), "models": [entry("extra")]}
    return parse_local_byok_header(base64.b64encode(json.dumps(wire).encode()))


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["replay", "fork"])
@pytest.mark.parametrize("provider", ["main", "fast", "extra"])
async def test_override_reaches_adapter_with_real_wire_model_and_matching_slot(monkeypatch, action, provider):
    parent = SimpleNamespace(workspace_id=4, model="previous", provider="previous")
    calls = []

    class Adapter:
        async def complete(self, messages, *, cfg, tools, tool_choice):
            calls.append((cfg["model"], cfg["provider"], cfg["api_key"], cfg["base_url"]))

    async def load(*args):
        return parent, [SimpleNamespace()]

    async def execute(*args, **kwargs):
        await kwargs["effective_llm_caller"]([], [], None, 0)
        return kwargs["model_override"], kwargs["provider_override"]

    monkeypatch.setattr(replay, "_load_trajectory_with_steps", load)
    monkeypatch.setattr(replay, "_execute_and_finalize", execute)
    with bind_local_byok(_bundle()):
        options = dict(adapter_instance=Adapter(), model_override=f"local::{provider}::same")
        if action == "replay":
            identity = await replay.replay_trajectory(None, 1, replay_mode="frozen_tools", **options)
        else:
            identity = await replay.fork_trajectory_at_step(None, 1, fork_from_step=0, **options)
    assert calls == [("same", provider, f"{provider}-fixture", f"https://{provider}.invalid/v1")]
    assert identity == ("same", provider)


@pytest.mark.asyncio
@pytest.mark.parametrize(("target", "provider"), [
    ("local::removed::same", None), ("local::extra::same", "different"),
    ("local::missing::other", None), ("edge::unpaired::unknown", None),
])
async def test_unavailable_or_conflicting_override_never_uses_default(monkeypatch, target, provider):
    from app.ai.llm.adapter import config_store
    from app.platform.runtime import edge_llm_bridge

    async def forbidden(*args, **kwargs):
        pytest.fail("explicit model selection must not consult fallback credentials")

    monkeypatch.setattr(config_store, "get_workspace_llm_config", forbidden)
    monkeypatch.setattr(edge_llm_bridge, "resolve_edge_daemon_llm", lambda *a, **kw: None)
    parent = SimpleNamespace(provider="main", model="same")
    with bind_local_byok(_bundle()), pytest.raises(ValueError, match="replay_model_"):
        await replay._resolve_effective_replay_cfg(
            workspace_id=4, parent=parent, model_override=target,
            provider_override=provider, cfg_override=None,
        )
