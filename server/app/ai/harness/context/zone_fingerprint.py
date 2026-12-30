"""4-Zone context prefix fingerprinting & cross-turn/intra-turn cache-break attribution (Zero-ORM)."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import hashlib
import json
from typing import Any

from app.ai.harness.context.token_counter import DEFAULT_TOKEN_COUNTER

PREFIX_BREAK_ZONES: tuple[str, ...] = (
    "none",
    "cold_start",
    "z1_system_or_tools",
    "z2_epoch_compacted",
    "z3_observation_masked",
    "z3_shrink_refit",
    "z3_history_evicted",
    "provider_ttl_or_miss",
)

_EPOCH_MARKER = "<epoch_checkpoint>"
_EPOCH_ACK = "[epoch_checkpoint_acknowledged]"
_OBS_MASK_PREFIX = "[observation_masked"
_TAIL_MARKER = "<context_materials>"
_PROVIDER_MISS_MIN_TOKENS = 1024


def _short_sha(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:16]


def _normalize_msg(msg: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"role": str(msg.get("role") or "")}
    content = msg.get("content")
    if isinstance(content, str):
        out["content"] = content
    elif isinstance(content, Sequence) and not isinstance(content, (bytes, bytearray)):
        parts: list[Any] = []
        for item in content:
            if isinstance(item, Mapping):
                # Strip wire-only cache_control so fingerprint reflects semantic prefix bytes.
                parts.append({k: v for k, v in item.items() if k != "cache_control"})
            else:
                parts.append(item)
        out["content"] = parts
    elif content is not None:
        out["content"] = content
    if msg.get("tool_calls"):
        out["tool_calls"] = msg["tool_calls"]
    if msg.get("tool_call_id"):
        out["tool_call_id"] = msg["tool_call_id"]
    if msg.get("name"):
        out["name"] = msg["name"]
    return out


def _msg_text(msg: Mapping[str, Any]) -> str:
    content = msg.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, Sequence) and not isinstance(content, (bytes, bytearray)):
        return "\n".join(
            str(p.get("text") or "")
            for p in content
            if isinstance(p, Mapping) and isinstance(p.get("text"), str)
        )
    return ""


def _count_msgs_tokens(
    msgs: Sequence[Mapping[str, Any]],
    *,
    tools: Sequence[Mapping[str, Any]] | None = None,
    provider: str | None = None,
    model: str | None = None,
) -> int:
    if not msgs and not tools:
        return 0
    try:
        return max(
            0,
            int(
                DEFAULT_TOKEN_COUNTER.count_messages(
                    list(msgs),
                    tools=list(tools) if tools else None,
                    provider=provider,
                    model=model,
                ).tokens
            ),
        )
    except Exception:
        approx_chars = len(json.dumps({"m": list(msgs), "t": list(tools or ())}, ensure_ascii=False, default=str))
        return max(0, approx_chars // 4)


def _count_obs_masked(msgs: Sequence[Mapping[str, Any]]) -> int:
    count = 0
    for m in msgs:
        if m.get("role") == "tool" and _msg_text(m).lstrip().startswith(_OBS_MASK_PREFIX):
            count += 1
    return count


@dataclass(frozen=True)
class FourZoneTelemetry:
    """Compact 4-Zone prefix snapshot (<180 bytes serialized) for TraceSpan & AgentMetric attribution."""

    z1_static_sha: str
    z2_checkpoint_sha: str | None
    z3_history_sha: str | None
    z1_tokens: int
    z2_tokens: int
    z3_tokens: int
    z4_tail_tokens: int
    expected_cacheable_tokens: int
    prefix_break_zone: str
    # Internal rolling baseline fields for next call / next turn comparison
    provider: str = ""
    model: str = ""
    z3_msg_count: int = 0
    full_messages_sha: str = ""
    full_msg_count: int = 0
    full_tokens: int = 0
    obs_masked_count: int = 0

    def to_span_dict(self) -> dict[str, Any]:
        return {
            "z1_static_sha": self.z1_static_sha,
            "z2_checkpoint_sha": self.z2_checkpoint_sha,
            "z3_history_sha": self.z3_history_sha,
            "z1_tokens": self.z1_tokens,
            "z2_tokens": self.z2_tokens,
            "z3_tokens": self.z3_tokens,
            "z4_tail_tokens": self.z4_tail_tokens,
            "expected_cacheable_tokens": self.expected_cacheable_tokens,
            "prefix_break_zone": self.prefix_break_zone,
        }

    def to_intra_turn_fp(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "z1_static_sha": self.z1_static_sha,
            "z2_checkpoint_sha": self.z2_checkpoint_sha or "",
            "full_messages_sha": self.full_messages_sha,
            "full_msg_count": self.full_msg_count,
            "full_tokens": self.full_tokens,
            "z1_tokens": self.z1_tokens,
            "z2_tokens": self.z2_tokens,
            "z3_tokens": self.z3_tokens,
            "obs_masked_count": self.obs_masked_count,
        }

    def to_session_fp(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "z1_static_sha": self.z1_static_sha,
            "z2_checkpoint_sha": self.z2_checkpoint_sha or "",
            "z3_history_sha": self.z3_history_sha or "",
            "z3_msg_count": self.z3_msg_count,
            "z1_tokens": self.z1_tokens,
            "z2_tokens": self.z2_tokens,
            "z3_tokens": self.z3_tokens,
            "obs_masked_count": self.obs_masked_count,
        }


def compute_four_zone_telemetry(
    messages: Sequence[Mapping[str, Any]],
    tools: Sequence[Mapping[str, Any]] | None = None,
    *,
    prev_fp: Mapping[str, Any] | None = None,
    same_turn: bool = False,
    context_shrink: bool = False,
    provider: str | None = None,
    model: str | None = None,
) -> FourZoneTelemetry:
    """Partition wire messages + tools into 4 zones and classify any prefix break against `prev_fp`."""
    norm_msgs = [_normalize_msg(m) for m in (messages or ()) if isinstance(m, Mapping)]
    norm_tools = [
        {k: v for k, v in t.items() if k != "cache_control"}
        for t in (tools or ())
        if isinstance(t, Mapping)
    ]

    # Zone 1: leading system messages + constant tool schemas
    idx = 0
    z1_msgs: list[dict[str, Any]] = []
    while idx < len(norm_msgs) and norm_msgs[idx].get("role") == "system":
        z1_msgs.append(norm_msgs[idx])
        idx += 1
    z1_static_sha = _short_sha({"system": z1_msgs, "tools": norm_tools})
    z1_tokens = _count_msgs_tokens(z1_msgs, tools=norm_tools or None, provider=provider, model=model)

    # Zone 2: frozen Epoch checkpoint (messages[1] + optional ack; never matches the final user turn tail)
    z2_msgs: list[dict[str, Any]] = []
    if (
        idx < len(norm_msgs) - 1
        and norm_msgs[idx].get("role") == "user"
        and _msg_text(norm_msgs[idx]).lstrip().startswith(_EPOCH_MARKER)
    ):
        z2_msgs.append(norm_msgs[idx])
        idx += 1
        if idx < len(norm_msgs) - 1 and norm_msgs[idx].get("role") == "assistant" and _msg_text(norm_msgs[idx]).strip() == _EPOCH_ACK:
            z2_msgs.append(norm_msgs[idx])
            idx += 1
    z2_checkpoint_sha = _short_sha(z2_msgs) if z2_msgs else None
    z2_tokens = _count_msgs_tokens(z2_msgs, provider=provider, model=model) if z2_msgs else 0

    # Zone 3 vs Zone 4:
    # - In initial turn calls, the last message is the volatile user turn tail (<context_materials> + question).
    # - In intra-turn ReAct follow-ups, everything up to `prev_fp.full_msg_count` is prior append-only prefix,
    #   and newly appended assistant/tool messages are Zone 4 delta.
    rest = norm_msgs[idx:]
    z3_msgs: list[dict[str, Any]]
    z4_msgs: list[dict[str, Any]]
    if same_turn and isinstance(prev_fp, Mapping):
        prev_full_cnt = int(prev_fp.get("full_msg_count") or 0)
        z3_end_in_rest = max(0, min(len(rest), prev_full_cnt - idx))
        z3_msgs = rest[:z3_end_in_rest]
        z4_msgs = rest[z3_end_in_rest:]
    elif rest and rest[-1].get("role") == "user":
        z3_msgs = rest[:-1]
        z4_msgs = rest[-1:]
    else:
        z3_msgs = rest
        z4_msgs = []

    z3_history_sha = _short_sha(z3_msgs) if z3_msgs else None
    z3_tokens = _count_msgs_tokens(z3_msgs, provider=provider, model=model) if z3_msgs else 0
    z4_tail_tokens = _count_msgs_tokens(z4_msgs, provider=provider, model=model) if z4_msgs else 0
    full_tokens = z1_tokens + z2_tokens + z3_tokens + z4_tail_tokens
    full_messages_sha = _short_sha({"messages": norm_msgs, "tools": norm_tools})
    obs_masked_count = _count_obs_masked(norm_msgs)

    # Classify prefix stability & compute honest expected_cacheable_tokens.
    # Provider/model switches start a cold KV-cache namespace even within the same session.
    norm_prov = str(provider or "").strip().lower()
    norm_mod = str(model or "").strip().lower()
    prev_prov = str(prev_fp.get("provider") or "").strip().lower() if isinstance(prev_fp, Mapping) else ""
    prev_mod = str(prev_fp.get("model") or "").strip().lower() if isinstance(prev_fp, Mapping) else ""
    endpoint_changed = bool(
        isinstance(prev_fp, Mapping)
        and ((prev_prov and norm_prov and prev_prov != norm_prov) or (prev_mod and norm_mod and prev_mod != norm_mod))
    )

    if not isinstance(prev_fp, Mapping) or not prev_fp.get("z1_static_sha") or endpoint_changed:
        prefix_break_zone = "cold_start"
        expected_cacheable_tokens = 0
    elif str(prev_fp.get("z1_static_sha")) != z1_static_sha:
        # Warm-session Zone-1 break: keep the would-have-been-cacheable prefix in expected_cacheable_tokens
        # so broken calls remain in `warm_calls` and accurately depress `effective_cache_hit_rate`.
        prefix_break_zone = "z1_system_or_tools"
        prior_would_cache = (
            int(prev_fp.get("full_tokens") or 0)
            if same_turn
            else int(prev_fp.get("z1_tokens") or 0) + int(prev_fp.get("z2_tokens") or 0) + int(prev_fp.get("z3_tokens") or 0)
        )
        expected_cacheable_tokens = max(z1_tokens, prior_would_cache)
    elif str(prev_fp.get("z2_checkpoint_sha") or "") != (z2_checkpoint_sha or ""):
        prefix_break_zone = "z2_epoch_compacted"
        expected_cacheable_tokens = z1_tokens
    elif context_shrink:
        prefix_break_zone = "z3_shrink_refit"
        expected_cacheable_tokens = z1_tokens + z2_tokens
    elif same_turn:
        prev_full_cnt = int(prev_fp.get("full_msg_count") or 0)
        prev_full_sha = str(prev_fp.get("full_messages_sha") or "")
        prev_obs_masked = int(prev_fp.get("obs_masked_count") or 0)
        prefix_slice = norm_msgs[:prev_full_cnt] if prev_full_cnt <= len(norm_msgs) else norm_msgs
        prefix_matches = (
            prev_full_cnt > 0
            and len(norm_msgs) >= prev_full_cnt
            and _short_sha({"messages": prefix_slice, "tools": norm_tools}) == prev_full_sha
        )
        if prefix_matches:
            prefix_break_zone = "none"
            expected_cacheable_tokens = max(z1_tokens + z2_tokens, int(prev_fp.get("full_tokens") or (z1_tokens + z2_tokens + z3_tokens)))
        elif obs_masked_count > prev_obs_masked:
            prefix_break_zone = "z3_observation_masked"
            expected_cacheable_tokens = z1_tokens + z2_tokens
        else:
            prefix_break_zone = "z3_history_evicted"
            expected_cacheable_tokens = z1_tokens + z2_tokens
    else:
        prev_z3_cnt = int(prev_fp.get("z3_msg_count") or 0)
        prev_z3_sha = str(prev_fp.get("z3_history_sha") or "")
        prev_obs_masked = int(prev_fp.get("obs_masked_count") or 0)
        if prev_z3_cnt == 0:
            prefix_break_zone = "none"
            expected_cacheable_tokens = z1_tokens + z2_tokens
        elif len(z3_msgs) >= prev_z3_cnt and _short_sha(z3_msgs[:prev_z3_cnt]) == prev_z3_sha:
            prefix_break_zone = "none"
            prev_z3_tok = int(prev_fp.get("z3_tokens") or 0)
            expected_cacheable_tokens = z1_tokens + z2_tokens + min(z3_tokens, max(0, prev_z3_tok))
        elif obs_masked_count > prev_obs_masked:
            prefix_break_zone = "z3_observation_masked"
            expected_cacheable_tokens = z1_tokens + z2_tokens
        else:
            prefix_break_zone = "z3_history_evicted"
            expected_cacheable_tokens = z1_tokens + z2_tokens

    return FourZoneTelemetry(
        z1_static_sha=z1_static_sha,
        z2_checkpoint_sha=z2_checkpoint_sha,
        z3_history_sha=z3_history_sha,
        z1_tokens=z1_tokens,
        z2_tokens=z2_tokens,
        z3_tokens=z3_tokens,
        z4_tail_tokens=z4_tail_tokens,
        expected_cacheable_tokens=max(0, int(expected_cacheable_tokens)),
        prefix_break_zone=prefix_break_zone,
        provider=norm_prov,
        model=norm_mod,
        z3_msg_count=len(z3_msgs),
        full_messages_sha=full_messages_sha,
        full_msg_count=len(norm_msgs),
        full_tokens=full_tokens,
        obs_masked_count=obs_masked_count,
    )


def refine_prefix_break_zone(
    pre_call_zone: str | None,
    *,
    expected_cacheable_tokens: int | None,
    cached_tokens: int,
    cache_reported: bool,
) -> str | None:
    """Post-call refinement: flag `provider_ttl_or_miss` when our prefix was byte-identical yet provider cached 0."""
    if not pre_call_zone:
        return None
    if (
        pre_call_zone == "none"
        and (expected_cacheable_tokens or 0) >= _PROVIDER_MISS_MIN_TOKENS
        and cache_reported
        and int(cached_tokens or 0) <= 0
    ):
        return "provider_ttl_or_miss"
    return pre_call_zone


__all__ = [
    "FourZoneTelemetry",
    "PREFIX_BREAK_ZONES",
    "compute_four_zone_telemetry",
    "refine_prefix_break_zone",
]
