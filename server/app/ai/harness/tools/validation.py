"""Strict JSON & Pydantic validation helpers for bounded Agent tool arguments."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
import re
import types
from typing import TYPE_CHECKING, Annotated, Any, Union, get_args, get_origin

from pydantic import BaseModel, ValidationError

from app.platform.security.chat_secret_guard import redact_telemetry_text, scrub_chat_secrets

if TYPE_CHECKING:
    from app.ai.harness.tools.registry import AgentToolSpec

_SAFE_TARGET_TOKEN_RE = re.compile(r"[^A-Za-z0-9_.:/-]+")
_HIGH_ENTROPY_TOKEN_RE = re.compile(r"(?:^|[:/._-])(?:[0-9a-fA-F]{24,}|[A-Za-z0-9_-]{32,})(?:$)")
_URL_USERINFO_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://[^/\s@]+@")


def _clean_target_segment(raw: Any, *, max_len: int = 48) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    text = text.split("?", 1)[0].split("#", 1)[0]
    if _URL_USERINFO_RE.search(text) or "@" in text or "://" in text:
        return "<redacted>"
    scrubbed = scrub_chat_secrets(text)
    if scrubbed.redacted:
        return "<redacted>"
    redacted = redact_telemetry_text(text, max_len=max_len * 2)
    if "[REDACTED" in redacted:
        return "<redacted>"
    txt = _SAFE_TARGET_TOKEN_RE.sub("_", redacted).strip("_")
    if not txt:
        return ""
    if _HIGH_ENTROPY_TOKEN_RE.search(txt):
        return "<redacted>"
    return txt[:max_len]


def _parse_arg_mapping(raw_arguments: str | Mapping[str, Any] | None) -> Mapping[str, Any]:
    if isinstance(raw_arguments, Mapping):
        return raw_arguments
    if isinstance(raw_arguments, str):
        s = raw_arguments.strip()
        if s.startswith("{"):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, Mapping):
                    return parsed
            except (json.JSONDecodeError, ValueError):
                return {}
    return {}


def extract_tool_target(
    tool_name: str,
    raw_arguments: str | Mapping[str, Any] | None = None,
    raw_result: Mapping[str, Any] | None = None,
) -> str:
    """Resolve a canonical low-cardinality target string (e.g. `run_workflow:edge_code.scan_status`)."""
    base = _clean_target_segment(tool_name, max_len=64) or "unknown"
    args = _parse_arg_mapping(raw_arguments)
    res = raw_result if isinstance(raw_result, Mapping) else {}

    def _pick(*keys: str) -> str:
        for k in keys:
            val = res.get(k) if res.get(k) not in (None, "") else args.get(k)
            if isinstance(val, str) and val.strip():
                return _clean_target_segment(val)
        return ""

    if base == "run_workflow":
        wf = _pick("workflow")
        act = _pick("action")
        if wf and act:
            return f"{base}:{wf}.{act}"[:120]
        if wf:
            return f"{base}:{wf}"[:120]
    elif base == "propose_resource_change":
        kind = _pick("kind")
        op = _pick("op")
        if kind and op:
            return f"{base}:{kind}.{op}"[:120]
        if kind:
            return f"{base}:{kind}"[:120]
    elif base in {"query_resources", "get_resource", "render_visual"}:
        kind = _pick("kind")
        if kind:
            return f"{base}:{kind}"[:120]
    elif base == "load_skill":
        skill = _pick("skill", "name")
        if skill:
            return f"{base}:{skill}"[:120]
    elif base == "propose_settings_patch":
        path = _pick("path", "setting_path")
        if not path and isinstance(args.get("patches"), list) and args["patches"]:
            first = args["patches"][0]
            if isinstance(first, Mapping) and first.get("path"):
                path = _clean_target_segment(first.get("path"))
        if path:
            return f"{base}:{path}"[:120]
    elif base == "get_settings":
        scope = _pick("scope")
        if not scope and isinstance(args.get("paths"), list) and args["paths"]:
            scope = _clean_target_segment(args["paths"][0])
        if scope:
            return f"{base}:{scope}"[:120]
    elif base == "ui_navigate":
        target = _pick("target", "route", "path")
        if target:
            return f"{base}:{target}"[:120]
    elif base == "call_local_plugin":
        plugin = _pick("plugin_id", "plugin")
        tool = _pick("tool_name", "action")
        if plugin and tool:
            return f"{base}:{plugin}.{tool}"[:120]
        if plugin:
            return f"{base}:{plugin}"[:120]
    return base


def _format_loc(loc: Sequence[Any]) -> str:
    parts = ["*" if isinstance(p, int) or str(p).isdigit() else _clean_target_segment(p, max_len=32) for p in loc]
    parts = [p for p in parts if p]
    return ".".join(parts)[:64] if parts else "<root>"


def extract_validation_fields(source: Any) -> list[str]:
    """Extract sorted unique low-cardinality field paths from a Pydantic error or tool error dict."""
    fields: list[str] = []

    def _add(raw_field: Any) -> None:
        raw_str = str(raw_field or "").strip()
        if not raw_str:
            return
        if raw_str in {"<root>", "<extra_field>"}:
            cleaned = raw_str
        else:
            cleaned = _format_loc(raw_str.split("."))
        if cleaned and cleaned not in fields:
            fields.append(cleaned)

    if isinstance(source, ValidationError):
        for err in source.errors():
            if str(err.get("type") or "") == "extra_forbidden":
                _add("<extra_field>")
            else:
                _add(_format_loc(err.get("loc", ())))
    elif isinstance(source, Mapping):
        vf = source.get("validation_fields")
        if isinstance(vf, Sequence) and not isinstance(vf, (str, bytes)):
            for item in vf:
                _add(item)
        errs = source.get("errors")
        if isinstance(errs, Sequence) and not isinstance(errs, (str, bytes)):
            for item in errs:
                if isinstance(item, Mapping):
                    if str(item.get("type") or "") == "extra_forbidden":
                        _add("<extra_field>")
                    elif item.get("field"):
                        _add(item.get("field"))
    elif isinstance(source, Sequence) and not isinstance(source, (str, bytes)):
        for item in source:
            if isinstance(item, Mapping):
                if str(item.get("type") or "") == "extra_forbidden":
                    _add("<extra_field>")
                elif item.get("field"):
                    _add(item.get("field"))
            elif isinstance(item, str):
                _add(item)
    return sorted(fields)[:6]


def format_validation_error_summary(exc: ValidationError, *, max_items: int = 3) -> str:
    """Render concise `field: message` validation summary so LLMs know which exact field failed."""
    parts: list[str] = []
    for err in exc.errors()[:max_items]:
        loc = ".".join(str(p) for p in err.get("loc", ()))
        msg = str(err.get("msg") or "invalid")
        parts.append(f"{loc}: {msg}" if loc else msg)
    return "；".join(parts) if parts else "invalid"


def _reject_nonfinite_json_constant(const: str) -> None:
    raise ValueError(f"Non-finite JSON constant {const!r} is not allowed")


def _expected_container_kind(annotation: Any) -> str | None:
    """Return 'dict' or 'list' if annotation expects a structured container (and not str/Any)."""
    if annotation is Any or annotation is str or annotation is None:
        return None
    origin = get_origin(annotation)
    if origin is Annotated:
        args = get_args(annotation)
        return _expected_container_kind(args[0]) if args else None
    if origin in (Union, types.UnionType):
        kinds: set[str] = set()
        for member in get_args(annotation):
            if member is type(None):
                continue
            if member is str or member is Any:
                return None
            k = _expected_container_kind(member)
            if k:
                kinds.add(k)
        return next(iter(kinds)) if len(kinds) == 1 else None
    if origin in (dict, Mapping) or annotation is dict:
        return "dict"
    if origin in (list, tuple, Sequence) or annotation in (list, tuple):
        return "list"
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return "dict"
    return None


def _unwrap_stringified_containers(args_model: type[BaseModel], payload: dict[str, Any]) -> dict[str, Any]:
    """Safely decode JSON-stringified dict/list tool arguments emitted by OpenAI-compatible gateways."""
    fields = getattr(args_model, "model_fields", None) or {}
    if not fields:
        return payload
    out: dict[str, Any] | None = None
    for name, field_info in fields.items():
        val = payload.get(name)
        if not isinstance(val, str):
            continue
        kind = _expected_container_kind(field_info.annotation)
        if kind is None:
            continue
        stripped = val.strip()
        if kind == "dict" and stripped.startswith("{") and stripped.endswith("}"):
            try:
                decoded = json.loads(stripped, parse_constant=_reject_nonfinite_json_constant)
            except (json.JSONDecodeError, ValueError):
                continue
            if isinstance(decoded, dict):
                if out is None:
                    out = dict(payload)
                out[name] = decoded
        elif kind == "list" and stripped.startswith("[") and stripped.endswith("]"):
            try:
                decoded = json.loads(stripped, parse_constant=_reject_nonfinite_json_constant)
            except (json.JSONDecodeError, ValueError):
                continue
            if isinstance(decoded, list):
                if out is None:
                    out = dict(payload)
                out[name] = decoded
    return out if out is not None else payload


def validate_tool_arguments(
    spec: AgentToolSpec, raw_arguments: str | Mapping[str, Any]
) -> tuple[BaseModel | None, dict[str, Any] | None]:
    """Parse & validate tool arguments with Pydantic, returning `(parsed, error_observation)`."""
    if isinstance(raw_arguments, str):
        raw_str = raw_arguments.strip() or "{}"
        try:
            payload = json.loads(raw_str, parse_constant=_reject_nonfinite_json_constant)
        except (json.JSONDecodeError, ValueError) as exc:
            return None, {
                "ok": False,
                "status": "error",
                "error_code": "malformed_json_arguments",
                "tool": spec.name,
                "errors": [str(exc)],
                "recovery_hint": f"Pass a valid JSON object matching {spec.name} parameters.",
            }
    elif isinstance(raw_arguments, Mapping):
        payload = dict(raw_arguments)
    else:
        return None, {
            "ok": False,
            "status": "error",
            "error_code": "invalid_argument_type",
            "tool": spec.name,
            "errors": ["Tool arguments must be a JSON object."],
            "recovery_hint": f"Pass a JSON object matching {spec.name} parameters.",
        }

    if not isinstance(payload, dict):
        return None, {
            "ok": False,
            "status": "error",
            "error_code": "invalid_argument_type",
            "tool": spec.name,
            "errors": ["Top-level tool arguments must be a JSON object, not array or scalar."],
            "recovery_hint": f"Pass a JSON object matching {spec.name} parameters.",
        }

    payload = _unwrap_stringified_containers(spec.args_model, payload)
    try:
        parsed = spec.args_model.model_validate(payload)
        return parsed, None
    except ValidationError as exc:
        formatted_errs = []
        for err in exc.errors():
            loc = ".".join(str(p) for p in err.get("loc", ())) or "<root>"
            formatted_errs.append({"field": loc, "message": err.get("msg", "invalid"), "type": err.get("type", "")})
        return None, {
            "ok": False,
            "status": "error",
            "error_code": "invalid_tool_arguments",
            "tool": spec.name,
            "errors": formatted_errs[:6],
            "recovery_hint": f"Fix the invalid fields in {spec.name} and retry only if needed.",
        }
