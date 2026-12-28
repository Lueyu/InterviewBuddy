"""Constrained decoding (`json_schema` strict) + 1-shot path-error repair helper (B8).

Provides `compile_strict_response_format(schema)` and `run_structured_completion(...)`:
1. Compiles a Pydantic v2 `BaseModel` into an OpenAI-strict-compatible JSON Schema
   (`additionalProperties: false` on every object node, all object properties listed in
   `required` without coercing non-null defaulted fields into `null`, `$ref` sibling stripping,
   and strict rejection of untyped `Any` / open maps / unsupported keywords while retaining
   full Pydantic `model_validate_json` enforcement locally).
2. Dispatches `response_format={"type": "json_schema", ...}` on dialects declaring
   `supports_json_schema=True`, automatically falling back to `json_mode=True` (`json_object`)
   ONLY when an upstream relay explicitly rejects `response_format`/`json_schema` with HTTP 400
   (settling the unexecuted parameter-rejection call at zero tokens and caching the negative
   endpoint capability so subsequent calls skip `json_schema` directly).
3. Supports optional bounded `repair_shots` carrying sanitized Pydantic `ValidationError`
   field paths + error types, preserving strict grammar on repair when supported and aggregating
   total `usage` across all metered attempts.
"""
from __future__ import annotations

import copy
import inspect
import json
import re
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ValidationError

from app.ai.llm.billing import BillingScope
from app.ai.llm.dialect import resolve_dialect

T = TypeVar("T", bound=BaseModel)

_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n?(.*?)\n?```\s*$", re.DOTALL | re.IGNORECASE)
_INNER_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*\n?(\{.*?\}|\[.*?\])\n?```", re.DOTALL | re.IGNORECASE)
_LEADING_THINK_RE = re.compile(r"^\s*<think>.*?</think>\s*", re.DOTALL | re.IGNORECASE)
_CONTROL_WS_RE = re.compile(r"[\x00-\x1f\x7f<>]+")
MIN_STRUCTURED_OUTPUT_TOKENS = 2048

_STRIPPED_STRICT_CONSTRAINT_KEYS = frozenset({
    "default", "minLength", "maxLength", "minItems", "maxItems", "minimum", "maximum",
    "exclusiveMinimum", "exclusiveMaximum", "multipleOf", "pattern", "format", "examples",
})

_INCOMPATIBLE_STRICT_STRUCTURAL_KEYS = frozenset({
    "oneOf", "allOf", "not", "if", "then", "else", "prefixItems", "uniqueItems",
    "patternProperties", "unevaluatedProperties", "dependentSchemas", "discriminator",
})

_VALID_SCHEMA_NODE_ANCHORS = frozenset({"type", "$ref", "anyOf", "enum", "const"})
_MAX_NEG_CACHE_ENTRIES = 256
_SCHEMA_UNSUPPORTED_ENDPOINTS: OrderedDict[tuple[str, str, str], bool] = OrderedDict()


def clear_schema_capability_cache() -> None:
    """Clear negative `json_schema` endpoint capability cache (used in tests)."""
    _SCHEMA_UNSUPPORTED_ENDPOINTS.clear()


def _endpoint_cache_key(cfg: Mapping[str, Any]) -> tuple[str, str, str]:
    return (
        str(cfg.get("provider") or "").strip().lower(),
        str(cfg.get("base_url") or "").strip().rstrip("/").lower(),
        str(cfg.get("model") or "").strip().lower(),
    )


def mark_endpoint_schema_unsupported(cfg: Mapping[str, Any]) -> None:
    key = _endpoint_cache_key(cfg)
    _SCHEMA_UNSUPPORTED_ENDPOINTS[key] = True
    _SCHEMA_UNSUPPORTED_ENDPOINTS.move_to_end(key)
    while len(_SCHEMA_UNSUPPORTED_ENDPOINTS) > _MAX_NEG_CACHE_ENTRIES:
        _SCHEMA_UNSUPPORTED_ENDPOINTS.popitem(last=False)


def is_endpoint_schema_unsupported(cfg: Mapping[str, Any]) -> bool:
    return _endpoint_cache_key(cfg) in _SCHEMA_UNSUPPORTED_ENDPOINTS


def unwrap_json_text(raw_text: str) -> str:
    """Strip leading `<think>` block and a single outer Markdown JSON fence when present."""
    stripped = _LEADING_THINK_RE.sub("", raw_text).strip()
    fence = _CODE_FENCE_RE.match(stripped)
    return fence.group(1).strip() if fence else stripped


def loads_strict_json(raw_text: str) -> tuple[str, Any]:
    """Unwrap optional `<think>`/fence and decode JSON strictly (no duplicate keys or NaN/Infinity)."""
    unwrapped = unwrap_json_text(raw_text)

    def _no_dup_pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        obj: dict[str, Any] = {}
        for key, val in items:
            if key in obj:
                raise ValueError("duplicate")
            obj[key] = val
        return obj

    parsed = json.loads(
        unwrapped,
        object_pairs_hook=_no_dup_pairs,
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite")),
    )
    return unwrapped, parsed


_mark_endpoint_schema_unsupported = mark_endpoint_schema_unsupported
_is_endpoint_schema_unsupported = is_endpoint_schema_unsupported


@dataclass(frozen=True)
class StructuredCallResult(Generic[T]):
    ok: bool
    parsed: T | None = None
    raw_content: str | None = None
    mode: str = "json_object"
    repair_used: bool = False
    calls: int = 0
    validation_errors: tuple[str, ...] = ()
    usage: dict[str, int] | None = None
    cost_cny: float = 0.0
    last_result: Any = None


def _extract_result_cost_cny(res: Any) -> float:
    meta = getattr(res, "meta", None)
    if isinstance(meta, Mapping):
        raw = meta.get("cost_cny")
        if isinstance(raw, (int, float)) and raw > 0:
            return float(raw)
    direct = getattr(res, "cost_cny", None)
    if isinstance(direct, (int, float)) and direct > 0:
        return float(direct)
    return 0.0


def _accumulate_usage(acc: dict[str, int] | None, attempt_usage: Any) -> dict[str, int] | None:
    if not isinstance(attempt_usage, Mapping):
        return acc
    p = attempt_usage.get("prompt_tokens")
    c = attempt_usage.get("completion_tokens")
    if type(p) is not int or type(c) is not int or p < 0 or c < 0:
        return acc
    t_raw = attempt_usage.get("total_tokens")
    t = t_raw if (type(t_raw) is int and t_raw >= 0) else (p + c)
    if acc is None:
        return {"prompt_tokens": p, "completion_tokens": c, "total_tokens": t}
    return {
        "prompt_tokens": acc["prompt_tokens"] + p,
        "completion_tokens": acc["completion_tokens"] + c,
        "total_tokens": acc["total_tokens"] + t,
    }


def _sanitize_strict_node(node: Any, *, is_root: bool = False) -> tuple[Any, bool]:
    """Recursively normalize a JSON Schema AST for strict CFG/FSM constrained decoding.

    Returns `(normalized_node, is_strict_compatible)`. Open dictionary maps (`dict[str, T]`),
    untyped `Any` nodes, `prefixItems` tuples, or unsupported combinators return
    `is_strict_compatible=False` so the caller cleanly selects `json_object` mode.
    """
    if isinstance(node, list):
        out_list = []
        for item in node:
            norm, ok = _sanitize_strict_node(item, is_root=False)
            if not ok:
                return node, False
            out_list.append(norm)
        return out_list, True
    if not isinstance(node, dict):
        return node, not is_root

    if any(k in node for k in _INCOMPATIBLE_STRICT_STRUCTURAL_KEYS):
        return node, False

    # OpenAI Strict JSON Schema forbids sibling keywords alongside `$ref` (e.g. `title`, `description`, `default`).
    ref_val = node.get("$ref")
    if isinstance(ref_val, str):
        if is_root:
            return node, False
        return {"$ref": ref_val}, True

    cleaned: dict[str, Any] = {}
    for key, val in node.items():
        if key in _STRIPPED_STRICT_CONSTRAINT_KEYS:
            continue
        if key in ("$defs", "definitions") and isinstance(val, dict):
            defs_out = {}
            for def_name, def_schema in val.items():
                norm_def, ok = _sanitize_strict_node(def_schema, is_root=False)
                if not ok:
                    return node, False
                defs_out[def_name] = norm_def
            cleaned[key] = defs_out
            continue
        if key == "properties" and isinstance(val, dict):
            props_out = {}
            for prop_name, prop_schema in val.items():
                if not isinstance(prop_schema, dict):
                    return node, False
                norm_prop, ok = _sanitize_strict_node(prop_schema, is_root=False)
                if not ok:
                    return node, False
                props_out[prop_name] = norm_prop
            cleaned[key] = props_out
            continue
        norm_val, ok = _sanitize_strict_node(val, is_root=False)
        if not ok:
            return node, False
        cleaned[key] = norm_val

    if cleaned.get("type") == "object" or "properties" in cleaned:
        extra = cleaned.get("additionalProperties")
        if isinstance(extra, dict) or extra is True:
            return node, False
        props = cleaned.get("properties")
        if not isinstance(props, dict):
            return node, False
        # Do NOT wrap non-null defaulted fields in `{"type": "null"}`!
        # Truly nullable fields (`T | None`) already include `{"type": "null"}` in `anyOf`
        # from Pydantic; non-null defaulted fields (`str = "Preference"`) must emit `str`.
        cleaned["type"] = "object"
        cleaned["properties"] = props
        cleaned["required"] = list(props.keys())
        cleaned["additionalProperties"] = False

    if is_root and cleaned.get("type") != "object":
        return node, False

    if not any(anchor in cleaned for anchor in _VALID_SCHEMA_NODE_ANCHORS):
        # Rejects untyped `{}` / `{"title": "X"}` produced by `typing.Any`.
        return node, False

    any_of = cleaned.get("anyOf")
    if isinstance(any_of, list):
        if not any_of or any(not isinstance(branch, dict) for branch in any_of):
            return node, False

    return cleaned, True


def compile_strict_response_format(schema: type[BaseModel]) -> dict[str, Any] | None:
    """Compile a Pydantic `BaseModel` into `{"type": "json_schema", "json_schema": ...}`."""
    raw_schema = copy.deepcopy(schema.model_json_schema())
    normalized, compatible = _sanitize_strict_node(raw_schema, is_root=True)
    if not compatible or not isinstance(normalized, dict):
        return None
    raw_name = re.sub(r"[^A-Za-z0-9_-]", "_", schema.__name__)[:64] or "structured_output"
    return {
        "type": "json_schema",
        "json_schema": {
            "name": raw_name,
            "strict": True,
            "schema": normalized,
        },
    }


def _strict_json_loads(text: str) -> Any:
    return json.loads(
        text,
        parse_constant=lambda c: (_ for _ in ()).throw(ValueError(f"non-finite JSON constant: {c}")),
    )


def extract_json_text(raw_text: str) -> str:
    """Extract clean JSON text (stripping `<think>` blocks & outer Markdown fences) and reject NaN/Infinity."""
    stripped = _LEADING_THINK_RE.sub("", raw_text).strip()
    fence = _CODE_FENCE_RE.match(stripped)
    candidate = fence.group(1).strip() if fence else stripped
    _strict_json_loads(candidate)
    return candidate


def extract_json_object(raw_text: str) -> Any:
    """Decode a JSON value strictly (rejecting NaN/Infinity), stripping outer Markdown fences if present."""
    return _strict_json_loads(extract_json_text(raw_text))


def _clean_diag_token(raw: object, max_len: int) -> str:
    cleaned = _CONTROL_WS_RE.sub(" ", str(raw or "")).strip()
    return cleaned[:max_len]


def format_validation_diagnostics(exc: ValidationError, *, max_items: int = 8) -> list[str]:
    """Extract safe, deterministic, control-char-sanitized field-path diagnostics."""
    diagnostics: list[str] = []
    for err in exc.errors()[:max_items]:
        parts = [_clean_diag_token(part, 48) for part in err.get("loc", ())]
        loc = ".".join(p for p in parts if p)[:120] or "root"
        err_type = _clean_diag_token(err.get("type") or "validation_error", 64) or "validation_error"
        msg = _clean_diag_token(err.get("msg") or "invalid value", 120) or "invalid value"
        diagnostics.append(f"{loc} [{err_type}]: {msg}")
    return diagnostics


def _child_scope(scope: BillingScope | None, suffix: str) -> BillingScope | None:
    if scope is None:
        return None
    op = f"{scope.operation}:{suffix}"[:160]
    return BillingScope(scope.workspace_id, op)


async def _deliver_final_callback(cb: Any, text: str) -> None:
    if cb is None:
        return
    maybe = cb(text)
    if inspect.isawaitable(maybe):
        await maybe


def _inject_json_schema_tail(messages: Sequence[Mapping[str, Any]], schema: type[BaseModel]) -> list[dict[str, Any]]:
    """Append compact target JSON Schema to the final user message for `json_object` dialects (keeps messages[0] byte-constant)."""
    copied = [dict(m) for m in messages]
    if not copied or copied[-1].get("role") != "user" or not isinstance(copied[-1].get("content"), str):
        return copied
    if "<required_json_schema>" in copied[-1]["content"]:
        return copied
    compact_schema = json.dumps(schema.model_json_schema(), ensure_ascii=False, separators=(",", ":"))
    copied[-1]["content"] = (
        f"{copied[-1]['content']}\n\n<required_json_schema>\n"
        f"Return ONLY one valid JSON object strictly conforming to this JSON Schema:\n{compact_schema}\n"
        "</required_json_schema>"
    )
    return copied


async def run_structured_completion(
    adapter: Any,
    messages: Sequence[Mapping[str, Any]],
    schema: type[T],
    *,
    cfg: dict[str, Any] | None = None,
    repair_shots: int = 0,
    billing_scope: BillingScope | None = None,
    prompt_bundle: str | None = None,
    inject_schema_hint: bool = False,
    **kwargs: Any,
) -> StructuredCallResult[T]:
    """Execute a schema-constrained completion with automatic dialect fallback & bounded path repair."""
    if repair_shots < 0 or repair_shots > 2:
        raise ValueError("repair_shots must be between 0 and 2")

    # Never forward unvalidated/intermediary chunks to caller stream callbacks across fallback/repair.
    caller_on_content = kwargs.pop("on_content", None)
    kwargs.pop("on_reasoning", None)
    if prompt_bundle is not None:
        kwargs["prompt_bundle"] = prompt_bundle

    effective_cfg = await adapter._effective() if cfg is None else cfg
    dialect = resolve_dialect(effective_cfg.get("provider"), effective_cfg.get("model"))
    can_try_schema = dialect.supports_json_schema and not _is_endpoint_schema_unsupported(effective_cfg)
    strict_format = compile_strict_response_format(schema) if can_try_schema else None
    json_object_msgs = _inject_json_schema_tail(messages, schema) if inject_schema_hint else messages

    calls = 0
    total_usage: dict[str, int] | None = None
    total_cost_cny = 0.0
    if strict_format is not None:
        mode = "json_schema"
        res = await adapter.complete(
            messages,
            cfg=effective_cfg,
            response_format=strict_format,
            billing_scope=billing_scope,
            **kwargs,
        )
        calls += 1
        total_usage = _accumulate_usage(total_usage, getattr(res, "usage", None))
        total_cost_cny += _extract_result_cost_cny(res)
        err_dict = res.error or {}
        if not res.ok and err_dict.get("kind") == "http" and err_dict.get("status") == 400 and err_dict.get("schema_rejected"):
            _mark_endpoint_schema_unsupported(effective_cfg)
            mode = "json_object_fallback"
            res = await adapter.complete(
                json_object_msgs,
                cfg=effective_cfg,
                json_mode=True,
                billing_scope=_child_scope(billing_scope, "schema_fallback"),
                **kwargs,
            )
            calls += 1
            total_usage = _accumulate_usage(total_usage, getattr(res, "usage", None))
            total_cost_cny += _extract_result_cost_cny(res)
    else:
        mode = "json_object"
        res = await adapter.complete(
            json_object_msgs,
            cfg=effective_cfg,
            json_mode=True,
            billing_scope=billing_scope,
            **kwargs,
        )
        calls += 1
        total_usage = _accumulate_usage(total_usage, getattr(res, "usage", None))
        total_cost_cny += _extract_result_cost_cny(res)

    if not res.ok or not isinstance(res.content, str) or not res.content.strip():
        return StructuredCallResult(
            ok=False,
            mode=mode,
            calls=calls,
            usage=total_usage,
            cost_cny=round(total_cost_cny, 9),
            last_result=res,
        )

    def _validate_text(text: str) -> tuple[T | None, list[str]]:
        try:
            clean_json = extract_json_text(text)
        except (ValueError, TypeError, RecursionError):
            return None, ["json_decode [json_invalid]: Output is not a valid JSON object"]
        try:
            return schema.model_validate_json(clean_json), []
        except ValidationError as verr:
            return None, format_validation_diagnostics(verr)

    parsed, diag = _validate_text(res.content)
    if parsed is not None:
        await _deliver_final_callback(caller_on_content, res.content)
        return StructuredCallResult(
            ok=True,
            parsed=parsed,
            raw_content=res.content,
            mode=mode,
            repair_used=False,
            calls=calls,
            usage=total_usage,
            cost_cny=round(total_cost_cny, 9),
            last_result=res,
        )

    last_raw = res.content
    last_res = res
    for shot in range(1, repair_shots + 1):
        if last_res.finish_reason == "length":
            break
        # Respect private_model_billing's hard 256-message ceiling before constructing repair turn.
        if len(messages) + 2 > 256:
            break
        repair_instruction = (
            "Your previous JSON output failed schema validation at the following field paths:\n"
            + "\n".join(f"- {line}" for line in diag)
            + "\nReturn ONLY one corrected JSON object conforming strictly to the required schema."
        )
        base_msgs = messages if (mode == "json_schema" and strict_format is not None) else json_object_msgs
        repair_messages = [
            *base_msgs,
            {"role": "assistant", "content": last_raw[:4000]},
            {"role": "user", "content": repair_instruction},
        ]
        if mode == "json_schema" and strict_format is not None:
            repair_res = await adapter.complete(
                repair_messages,
                cfg=effective_cfg,
                response_format=strict_format,
                billing_scope=_child_scope(billing_scope, f"repair_{shot}"),
                **kwargs,
            )
        else:
            repair_res = await adapter.complete(
                repair_messages,
                cfg=effective_cfg,
                json_mode=True,
                billing_scope=_child_scope(billing_scope, f"repair_{shot}"),
                **kwargs,
            )
        calls += 1
        total_usage = _accumulate_usage(total_usage, getattr(repair_res, "usage", None))
        total_cost_cny += _extract_result_cost_cny(repair_res)
        last_res = repair_res
        if not repair_res.ok or not isinstance(repair_res.content, str) or not repair_res.content.strip():
            break
        last_raw = repair_res.content
        parsed, diag = _validate_text(last_raw)
        if parsed is not None:
            await _deliver_final_callback(caller_on_content, last_raw)
            return StructuredCallResult(
                ok=True,
                parsed=parsed,
                raw_content=last_raw,
                mode=mode,
                repair_used=True,
                calls=calls,
                usage=total_usage,
                cost_cny=round(total_cost_cny, 9),
                last_result=repair_res,
            )

    return StructuredCallResult(
        ok=False,
        raw_content=last_raw,
        mode=mode,
        repair_used=calls > 1,
        calls=calls,
        validation_errors=tuple(diag),
        usage=total_usage,
        cost_cny=round(total_cost_cny, 9),
        last_result=last_res,
    )
