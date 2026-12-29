"""LLM caller, budget fuse, response parsing, and observation helpers for the Local ReAct Agent."""
from __future__ import annotations

import asyncio
import json
import re
import time
import urllib.parse
import urllib.request
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from interviewbuddy_cli.byok_sync import ModelExecutionPlan, NoModelKeyError, resolve_model_execution_plan
from interviewbuddy_cli.keychain import KeychainStore
from interviewbuddy_cli.local_llm_sse import read_openai_sse_stream
from interviewbuddy_cli.privacy_guard import scrub_outbound_payload
from interviewbuddy_cli.state_db import ensure_ib_layout

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)
_MAX_TOOL_OBSERVATION_CHARS = 6000
_EDGE_TOOL_OBSERVATION_CHARS = 24_000
_CONTEXT_COMPACT_CHAR_THRESHOLD = 180_000
_DEEP_SCAN_WALL_FUSE_SECONDS = 900.0
_DEEP_SCAN_TOKEN_FUSE = 900_000
_LIVE_EVIDENCE_WALL_FUSE_SECONDS = 60.0
_LIVE_EVIDENCE_TOKEN_FUSE = 120_000
_TOOL_TIMEOUT_SECONDS = 15.0
_MAX_CONCURRENT_SUBAGENTS = 3
_SUBAGENT_RESERVE_RATIO = 0.25


@dataclass
class AgentBudgetFuse:
    """Shared outer physical safety fuse across Lead Agent and any spawned subagents (zero internal magic caps)."""

    max_wall_seconds: float = _DEEP_SCAN_WALL_FUSE_SECONDS
    max_total_tokens: int = _DEEP_SCAN_TOKEN_FUSE
    tool_timeout_seconds: float = _TOOL_TIMEOUT_SECONDS
    subagent_reserve_ratio: float = _SUBAGENT_RESERVE_RATIO
    finalize_timeout_seconds: float | None = None
    started_monotonic: float = field(default_factory=time.monotonic)
    tokens_used: int = 0
    llm_calls: int = 0
    active_subagents: int = 0
    subagent_seq: int = 0
    files_read: set[str] = field(default_factory=set)
    read_ranges: list[tuple[str, int, int]] = field(default_factory=list)

    def elapsed_seconds(self) -> float:
        return max(0.0, time.monotonic() - self.started_monotonic)

    def remaining_seconds(self) -> float:
        return max(0.0, self.max_wall_seconds - self.elapsed_seconds())

    def exhausted_reason(self, *, is_subagent: bool = False) -> str | None:
        scale = (1.0 - max(0.0, min(0.5, float(self.subagent_reserve_ratio)))) if is_subagent else 1.0
        if self.elapsed_seconds() >= self.max_wall_seconds * scale:
            return "subagent_wall_reserved" if is_subagent else "wall_timeout"
        if self.max_total_tokens > 0 and self.tokens_used >= int(self.max_total_tokens * scale):
            return "subagent_token_reserved" if is_subagent else "token_budget"
        return None

    def resolve_finalize_timeout(self) -> float:
        """Compute path-appropriate finalization timeout (fast evidence 12-20s; deep scan up to 120s)."""
        if self.finalize_timeout_seconds is not None:
            return max(5.0, float(self.finalize_timeout_seconds))
        if self.max_wall_seconds <= 45.0:
            return min(20.0, max(12.0, round(self.max_wall_seconds * 0.6, 1)))
        if self.max_wall_seconds <= 90.0:
            return min(50.0, max(30.0, round(self.max_wall_seconds * 0.85, 1)))
        return 120.0

    def record_read_range(self, path: str, start_line: int, end_line: int) -> None:
        norm = str(path or "").replace("\\", "/").strip().lstrip("/")
        if not norm:
            return
        self.files_read.add(norm)
        lo, hi = int(start_line), int(end_line)
        merged: list[tuple[str, int, int]] = []
        for p, a, b in self.read_ranges:
            if p == norm and not (hi < a - 1 or lo > b + 1):
                lo = min(lo, a)
                hi = max(hi, b)
            else:
                merged.append((p, a, b))
        merged.append((norm, lo, hi))
        self.read_ranges = merged

    def telemetry(self) -> dict[str, Any]:
        return {
            "files_read_count": len(self.files_read),
            "active_subagents": self.active_subagents,
            "tokens_used": self.tokens_used,
            "llm_calls": self.llm_calls,
            "elapsed_s": round(self.elapsed_seconds(), 1),
        }


@dataclass(frozen=True)
class LocalLlmToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class LocalLlmResponse:
    ok: bool
    content: str = ""
    tool_calls: tuple[LocalLlmToolCall, ...] = ()
    tokens_used: int = 0
    model: str = ""
    error: str | None = None
    finish_reason: str | None = None
    reasoning_chars: int = 0


LocalLlmCaller = Callable[
    [list[dict[str, Any]], list[dict[str, Any]]],
    Awaitable[LocalLlmResponse],
]


def _should_bypass_proxy(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    raw_no = urllib.request.getproxies().get("no", "")
    no_suffixes = tuple(
        s.strip().lstrip("*.").lower()
        for s in raw_no.replace(";", ",").split(",")
        if s.strip()
    ) + ("127.0.0.1", "localhost", "::1", "volceapi.com", "aliyuncs.com", "deepseek.com")
    return any(host == suf or host.endswith(f".{suf}") for suf in no_suffixes if suf)


def _extract_json_object(raw_text: str) -> dict[str, Any] | None:
    text = str(raw_text or "").strip()
    if not text:
        return None
    candidates: list[str] = [text]
    for m in _JSON_FENCE_RE.finditer(text):
        inner = m.group(1).strip()
        if inner:
            candidates.insert(0, inner)
    for cand in candidates:
        try:
            parsed = json.loads(cand)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
        lo = cand.find("{")
        hi = cand.rfind("}")
        if lo != -1 and hi > lo:
            try:
                parsed = json.loads(cand[lo : hi + 1])
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                pass
    return None


def _parse_openai_response(body: Mapping[str, Any], default_model: str) -> LocalLlmResponse:
    usage = body.get("usage") if isinstance(body.get("usage"), Mapping) else {}
    tokens = int(usage.get("total_tokens") or 0)
    if tokens <= 0:
        tokens = int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0)
    choices = body.get("choices") if isinstance(body.get("choices"), list) else []
    if not choices or not isinstance(choices[0], Mapping):
        return LocalLlmResponse(ok=False, error="Empty choices from LLM response.", model=default_model)
    msg = choices[0].get("message") if isinstance(choices[0].get("message"), Mapping) else {}
    content = str(msg.get("content") or "")
    reasoning_text = str(msg.get("reasoning_content") or msg.get("reasoning") or "")
    finish_reason = str(choices[0].get("finish_reason") or "").strip() or None
    raw_tcs = msg.get("tool_calls") if isinstance(msg.get("tool_calls"), list) else []
    parsed_tcs: list[LocalLlmToolCall] = []
    for idx, tc in enumerate(raw_tcs):
        if not isinstance(tc, Mapping):
            continue
        fn = tc.get("function") if isinstance(tc.get("function"), Mapping) else {}
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        raw_args = fn.get("arguments")
        if isinstance(raw_args, Mapping):
            args_dict = dict(raw_args)
        elif isinstance(raw_args, str) and raw_args.strip():
            try:
                loaded = json.loads(raw_args)
                args_dict = loaded if isinstance(loaded, dict) else {}
            except ValueError:
                args_dict = {}
        else:
            args_dict = {}
        tc_id = str(tc.get("id") or f"call_{idx}_{int(time.time() * 1000)}")
        parsed_tcs.append(LocalLlmToolCall(id=tc_id, name=name, arguments=args_dict))
    resolved_model = str(body.get("model") or default_model)
    if not content.strip() and not parsed_tcs and (finish_reason == "length" or bool(reasoning_text.strip())):
        return LocalLlmResponse(
            ok=False,
            content="",
            tool_calls=(),
            tokens_used=max(0, tokens),
            model=resolved_model,
            finish_reason=finish_reason,
            reasoning_chars=len(reasoning_text),
            error="模型深度思考耗尽了单次输出上限，未产出有效正文。",
        )
    return LocalLlmResponse(
        ok=True,
        content=content,
        tool_calls=tuple(parsed_tcs),
        tokens_used=max(0, tokens),
        model=resolved_model,
        finish_reason=finish_reason,
        reasoning_chars=len(reasoning_text),
    )


def _read_openai_sse_stream(
    resp: httpx.Response,
    default_model: str,
    *,
    wall_deadline: float | None = None,
    on_heartbeat: Callable[[int, int], None] | None = None,
) -> LocalLlmResponse:
    parsed = read_openai_sse_stream(
        resp,
        default_model,
        wall_deadline=wall_deadline,
        on_heartbeat=on_heartbeat,
    )
    tcs = tuple(
        LocalLlmToolCall(id=tc["id"], name=tc["name"], arguments=tc["arguments"])
        for tc in (parsed.get("tool_calls") or ())
    )
    return LocalLlmResponse(
        ok=bool(parsed.get("ok")),
        content=str(parsed.get("content") or ""),
        tool_calls=tcs,
        tokens_used=int(parsed.get("tokens_used") or 0),
        model=str(parsed.get("model") or default_model),
        error=parsed.get("error"),
        finish_reason=parsed.get("finish_reason"),
        reasoning_chars=int(parsed.get("reasoning_chars") or 0),
    )


def build_byok_llm_caller(
    plan: ModelExecutionPlan,
    *,
    http_client: httpx.Client | None = None,
    timeout: float = 150.0,
    max_tokens: int | None = None,
    disable_thinking: bool = False,
    stream: bool = False,
    stream_idle_timeout: float = 90.0,
    on_heartbeat: Callable[[int, int], None] | None = None,
) -> LocalLlmCaller:
    """Create a real OpenAI-compatible function-calling async caller backed by local/synced BYOK."""
    if not plan.direct_vendor_call or not plan.api_key or not plan.base_url or not plan.model:
        raise NoModelKeyError("Direct BYOK vendor credentials are required for local ReAct agent.")
    url = plan.base_url.rstrip("/") + "/chat/completions"
    model_name = plan.model
    api_key = plan.api_key
    low_model = model_name.lower()
    low_url = url.lower()
    supports_enable_thinking = any(
        tok in low_model or tok in low_url for tok in ("qwen", "dashscope", "aliyuncs", "deepseek", "glm")
    )
    supports_volc_thinking = any(
        tok in low_model or tok in low_url for tok in ("volces", "ark", "doubao")
    )

    def _call_sync(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LocalLlmResponse:
        own = http_client is None
        read_timeout = max(10.0, float(stream_idle_timeout)) if stream else max(10.0, float(timeout))
        client = http_client or httpx.Client(
            timeout=httpx.Timeout(connect=15.0, read=read_timeout, write=30.0, pool=15.0),
            trust_env=not _should_bypass_proxy(url),
        )
        try:
            req_body: dict[str, Any] = {
                "model": model_name,
                "messages": messages,
                "temperature": 0.2,
            }
            if isinstance(max_tokens, int) and max_tokens > 0:
                req_body["max_tokens"] = max_tokens
            if disable_thinking and supports_enable_thinking:
                req_body["enable_thinking"] = False
            elif disable_thinking and supports_volc_thinking:
                req_body["thinking"] = {"type": "disabled"}
            if tools:
                req_body["tools"] = tools
                req_body["tool_choice"] = "auto"
            headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
            if stream:
                req_body["stream"] = True
                req_body["stream_options"] = {"include_usage": True}
                wall_deadline = (time.monotonic() + float(timeout)) if timeout and timeout > 0 else None
                with client.stream("POST", url, headers=headers, json=req_body) as resp:
                    if resp.status_code >= 400:
                        err_text = resp.read().decode("utf-8", errors="replace")[:300]
                        return LocalLlmResponse(
                            ok=False,
                            model=model_name,
                            error=f"HTTP {resp.status_code}: {scrub_outbound_payload(err_text)}",
                        )
                    return _read_openai_sse_stream(
                        resp,
                        model_name,
                        wall_deadline=wall_deadline,
                        on_heartbeat=on_heartbeat,
                    )
            resp = client.post(url, headers=headers, json=req_body)
            if resp.status_code >= 400:
                return LocalLlmResponse(
                    ok=False,
                    model=model_name,
                    error=f"HTTP {resp.status_code}: {scrub_outbound_payload(resp.text[:300])}",
                )
            body = resp.json()
            if not isinstance(body, Mapping):
                return LocalLlmResponse(ok=False, model=model_name, error="Non-object JSON from LLM endpoint.")
            return _parse_openai_response(body, model_name)
        except Exception as exc:
            return LocalLlmResponse(
                ok=False,
                model=model_name,
                error=scrub_outbound_payload(f"{type(exc).__name__}: {str(exc)[:260]}"),
            )
        finally:
            if own:
                client.close()

    async def _caller(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LocalLlmResponse:
        return await asyncio.to_thread(_call_sync, messages, tools)

    return _caller


def _resolve_caller(
    ib_home: Path,
    *,
    llm_caller: LocalLlmCaller | None = None,
    http_client: httpx.Client | None = None,
    max_tokens: int = 4096,
) -> tuple[LocalLlmCaller | None, str | None]:
    if llm_caller is not None:
        return llm_caller, "injected"
    kc = KeychainStore(fallback_path=ensure_ib_layout(ib_home) / ".credentials")
    try:
        plan = resolve_model_execution_plan(ib_home, kc)
    except NoModelKeyError:
        return None, None
    if not plan.direct_vendor_call or not plan.api_key or not plan.base_url:
        return None, None
    return build_byok_llm_caller(plan, http_client=http_client, max_tokens=max_tokens), plan.model


def _visible_source_slices(result: Mapping[str, Any], *, max_chars: int = _MAX_TOOL_OBSERVATION_CHARS) -> dict[str, Any]:
    """Fit complete numbered lines into a valid tool message before recording evidence."""
    clean = scrub_outbound_payload(dict(result))
    if len(json.dumps(clean, ensure_ascii=False)) <= max_chars:
        return clean
    visible = {**clean, "slices": [], "truncated": True}
    for item in clean.get("slices", ()):
        visible["slices"].append(item)
        if len(json.dumps(visible, ensure_ascii=False)) <= max_chars:
            continue
        visible["slices"].pop()
        if item.get("found") and item.get("content"):
            partial = {**item, "content": ""}
            visible["slices"].append(partial)
            lines = []
            # Keep room for JSON escaping, newlines and the original end_line.
            space = max_chars - len(json.dumps(visible, ensure_ascii=False))
            for line in item["content"].split("\n"):
                if len(line) > space:
                    break
                escaped = len(json.dumps(line, ensure_ascii=False)) - 2
                space -= escaped + (2 if lines else 0)  # JSON encodes a newline as two characters
                if space < 0:
                    break
                lines.append(line)
            if lines:
                partial.update(content="\n".join(lines), end_line=item["start_line"] + len(lines) - 1)
            else:
                visible["slices"].pop()
        break
    return visible


def _visible_structure(result: Mapping[str, Any], *, max_chars: int = _MAX_TOOL_OBSERVATION_CHARS) -> dict[str, Any]:
    """Fit complete search hits and declarations before granting references."""
    clean = scrub_outbound_payload(dict(result))
    if len(json.dumps(clean, ensure_ascii=False)) <= max_chars:
        return clean
    key = "skeletons" if "skeletons" in clean else "matches"
    visible = {**clean, key: [], "truncated": True}
    # A pathological query can itself exceed the available response budget.
    visible.pop("query", None)
    for item in clean.get(key, ()):
        visible[key].append(item)
        if len(json.dumps(visible, ensure_ascii=False)) <= max_chars:
            continue
        visible[key].pop()
        if key == "skeletons":
            partial = {**item, "symbols": []}
            visible[key].append(partial)
            for symbol in item.get("symbols", ()):
                partial["symbols"].append(symbol)
                if len(json.dumps(visible, ensure_ascii=False)) > max_chars:
                    partial["symbols"].pop()
                    break
            if not partial["symbols"]:
                visible[key].pop()
        break
    return visible


def _format_observation(result: Mapping[str, Any], *, max_chars: int = _EDGE_TOOL_OBSERVATION_CHARS) -> str:
    clean = scrub_outbound_payload(dict(result))
    raw = json.dumps(clean, ensure_ascii=False)
    if len(raw) <= max_chars:
        return raw
    return raw[: max_chars - 80] + ' ... [TRUNCATED_OBSERVATION]"}'


def _compact_messages_if_needed(
    messages: list[dict[str, Any]],
    threshold: int = _CONTEXT_COMPACT_CHAR_THRESHOLD,
    *,
    keep_tail: int = 12,
    keep_indices: set[int] | None = None,
) -> None:
    """Prune bulky historical tool outputs when context approaches threshold while preserving recent turns & subagent briefs."""
    total = sum(len(str(m.get("content") or "")) for m in messages)
    if total <= threshold or len(messages) <= keep_tail + 2:
        return
    protected = keep_indices or set()
    for idx in range(2, len(messages) - keep_tail):
        if idx in protected:
            continue
        msg = messages[idx]
        if msg.get("role") != "tool":
            continue
        tname = str(msg.get("name") or "tool")
        if tname == "explore_subagent":
            continue
        content = str(msg.get("content") or "")
        if len(content) <= 400 or content.startswith("[compacted:"):
            continue
        msg["content"] = f"[compacted: {tname} output ({len(content)} chars) already inspected and recorded in read ledger]"
        total -= len(content) - len(msg["content"])
        if total <= int(threshold * 0.75):
            break


def _summarize_tool_call(tc: LocalLlmToolCall) -> str:
    args = tc.arguments or {}
    if tc.name == "code_read_slices":
        slices = args.get("slices") if isinstance(args.get("slices"), list) else []
        paths = [str(s.get("path") or "").rsplit("/", 1)[-1] for s in slices[:3] if isinstance(s, Mapping) and s.get("path")]
        extra = f" 等 {len(slices)} 处" if len(slices) > 3 else ""
        return f"精读源码({', '.join(paths)}{extra})" if paths else "精读源码片段"
    if tc.name == "code_read_skeletons":
        paths = [str(p).rsplit("/", 1)[-1] for p in (args.get("paths") or [])[:3]]
        return f"提取AST骨架({', '.join(paths)})" if paths else "提取AST骨架"
    if tc.name == "code_search_text":
        q = str(args.get("query") or "")[:36]
        return f"检索「{q}」"
    if tc.name == "code_list_tree":
        sub = str(args.get("path") or "").strip() or "根目录"
        return f"浏览目录({sub})"
    if tc.name == "code_git_history":
        return "查看 Git 演进记录"
    if tc.name == "update_plan":
        steps = args.get("steps") if isinstance(args.get("steps"), list) else []
        return f"更新执行计划({len(steps)} 步)"
    if tc.name == "explore_subagent":
        goal = str(args.get("goal") or "")[:48]
        return f"派发子代理「{goal}」"
    return tc.name


__all__ = [
    "AgentBudgetFuse",
    "LocalLlmCaller",
    "LocalLlmResponse",
    "LocalLlmToolCall",
    "_CONTEXT_COMPACT_CHAR_THRESHOLD",
    "_DEEP_SCAN_TOKEN_FUSE",
    "_DEEP_SCAN_WALL_FUSE_SECONDS",
    "_EDGE_TOOL_OBSERVATION_CHARS",
    "_JSON_FENCE_RE",
    "_LIVE_EVIDENCE_TOKEN_FUSE",
    "_LIVE_EVIDENCE_WALL_FUSE_SECONDS",
    "_MAX_CONCURRENT_SUBAGENTS",
    "_MAX_TOOL_OBSERVATION_CHARS",
    "_SUBAGENT_RESERVE_RATIO",
    "_TOOL_TIMEOUT_SECONDS",
    "_compact_messages_if_needed",
    "_extract_json_object",
    "_format_observation",
    "_parse_openai_response",
    "_resolve_caller",
    "_should_bypass_proxy",
    "_summarize_tool_call",
    "_visible_source_slices",
    "_visible_structure",
    "build_byok_llm_caller",
]
