"""Extract and reconcile live code-evidence citations produced during ReAct tool rounds (Zero-ORM)."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

_MAX_REACT_CODE_SOURCES = 12
_MAX_SOURCE_TEXT_CHARS = 2400
_SUPERSEDED_GAP_SUFFIXES: tuple[str, ...] = (
    ":no-matches",
    ":no-checkout",
    ":no-analysis",
    ":no-search-terms",
    ":edge-offline",
)


def _norm_path(raw: Any) -> str:
    return str(raw or "").replace("\\", "/").strip().lstrip("/")


def _coerce_line_range(raw_start: Any, raw_end: Any) -> tuple[int, int]:
    try:
        ls = max(1, int(raw_start or 1))
    except (TypeError, ValueError):
        ls = 1
    try:
        le = max(ls, int(raw_end or ls))
    except (TypeError, ValueError):
        le = ls
    return ls, le


def _build_code_source(
    *,
    namespace: str,
    path: str,
    line_start: int,
    line_end: int,
    text: str,
    revision: str,
    symbol: str | None = None,
) -> dict[str, Any]:
    clean_text = text.strip()[:_MAX_SOURCE_TEXT_CHARS]
    return {
        "kind": "project_code",
        "id": f"{namespace}:{path}:{line_start}-{line_end}",
        "label": f"{path}:{line_start}-{line_end}",
        "text": clean_text,
        "provenance": "repository_observation",
        "revision": revision,
        "path": path,
        "line_start": line_start,
        "line_end": line_end,
        "symbol": symbol or None,
    }


def extract_tool_evidence_sources(
    tc_name: str,
    raw_out: Any,
    *,
    project_id: int | None = None,
) -> list[dict[str, Any]]:
    """Extract verified `project_code` source records from live ReAct code-reading tool outputs."""
    if not isinstance(raw_out, Mapping):
        return []
    if raw_out.get("ok") is False or str(raw_out.get("status") or "").strip().lower() in ("error", "failed"):
        return []

    out: list[dict[str, Any]] = []
    if (
        tc_name == "run_workflow"
        and str(raw_out.get("workflow") or "").strip() == "edge_code"
        and str(raw_out.get("action") or "").strip() == "query_evidence"
    ):
        repo_tag = str(project_id) if project_id is not None else str(raw_out.get("repo") or "local").strip() or "local"
        revision = "edge-live" if str(raw_out.get("transport") or "") == "wss" else "local-live"
        for cite in (raw_out.get("citations") or ())[:_MAX_REACT_CODE_SOURCES]:
            if not isinstance(cite, Mapping):
                continue
            path = _norm_path(cite.get("path"))
            if not path:
                continue
            ls, le = _coerce_line_range(cite.get("line_start"), cite.get("line_end"))
            claim = str(cite.get("claim") or "").strip()
            excerpt = str(cite.get("excerpt") or "").strip()
            symbol = str(cite.get("symbol") or "").strip() or None
            if claim and excerpt:
                body = f"{claim}\n\n{excerpt}"
            else:
                body = excerpt or claim or f"{path}:{ls}-{le}"
            out.append(
                _build_code_source(
                    namespace=f"edge:{repo_tag}",
                    path=path,
                    line_start=ls,
                    line_end=le,
                    text=body,
                    revision=revision,
                    symbol=symbol,
                )
            )
        return out

    if tc_name == "code_read_slices":
        repo_tag = str(project_id) if project_id is not None else "local"
        revision = "edge-live" if str(raw_out.get("transport") or "") == "wss" else "code-slice"
        for sl in (raw_out.get("slices") or ())[:_MAX_REACT_CODE_SOURCES]:
            if not isinstance(sl, Mapping) or sl.get("found") is False or sl.get("excerpt_omitted"):
                continue
            path = _norm_path(sl.get("path"))
            content = str(sl.get("content") or "").strip()
            if not path or not content:
                continue
            ls, le = _coerce_line_range(sl.get("start_line"), sl.get("end_line"))
            symbol = str(sl.get("symbol") or "").strip() or None
            out.append(
                _build_code_source(
                    namespace=f"slice:{repo_tag}",
                    path=path,
                    line_start=ls,
                    line_end=le,
                    text=content,
                    revision=revision,
                    symbol=symbol,
                )
            )
        return out

    return out


def merge_react_evidence_sources(
    existing_sources: Sequence[Mapping[str, Any]],
    react_sources: Sequence[Mapping[str, Any]],
    *,
    project_id: int | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Merge live ReAct code citations into turn sources and strip superseded pre-retrieval scope gaps."""
    del project_id
    if not react_sources:
        return [dict(s) for s in existing_sources], False

    deduped_new: list[dict[str, Any]] = []
    seen_spans: set[tuple[str, int | None, int | None]] = set()
    for s in existing_sources:
        if s.get("provenance") == "repository_observation" and s.get("path"):
            seen_spans.add((_norm_path(s.get("path")), s.get("line_start"), s.get("line_end")))

    for raw in react_sources:
        if not isinstance(raw, Mapping):
            continue
        path = _norm_path(raw.get("path"))
        if not path:
            continue
        key = (path, raw.get("line_start"), raw.get("line_end"))
        if key in seen_spans:
            continue
        seen_spans.add(key)
        deduped_new.append(dict(raw))
        if len(deduped_new) >= _MAX_REACT_CODE_SOURCES:
            break

    if not deduped_new:
        return [dict(s) for s in existing_sources], False

    kept_existing: list[dict[str, Any]] = []
    for s in existing_sources:
        if s.get("kind") == "scope_gap" and str(s.get("id") or "").endswith(_SUPERSEDED_GAP_SUFFIXES):
            continue
        kept_existing.append(dict(s))

    return [*deduped_new, *kept_existing], True


def update_evidence_telemetry(trace: dict[str, Any], sources: Sequence[Mapping[str, Any]]) -> None:
    """Recompute trace evidence & conditional_workflow counters after live ReAct citations are merged."""
    code_paths = {
        _norm_path(s.get("path"))
        for s in sources
        if s.get("provenance") == "repository_observation"
        and s.get("path")
        and s.get("text")
        and not _norm_path(s.get("path")).lower().endswith((".md", ".rst"))
    }
    if not code_paths:
        return
    version_gap = any(
        s.get("kind") == "scope_gap"
        and str(s.get("id") or "").endswith((":stale-analysis", ":revision-mismatch"))
        for s in sources
    )
    trace["evidence"] = {
        "status": "code_with_version_gap" if version_gap else "code_available",
        "code_files": len(code_paths),
    }
    cond = trace.get("conditional_workflow")
    if isinstance(cond, dict) and isinstance(cond.get("signals"), dict):
        cond["signals"]["code_span_count"] = sum(
            1 for s in sources if s.get("provenance") == "repository_observation"
        )
        cond["signals"]["scope_gap_count"] = sum(
            1 for s in sources if s.get("kind") == "scope_gap"
        )


__all__ = [
    "extract_tool_evidence_sources",
    "merge_react_evidence_sources",
    "update_evidence_telemetry",
]
