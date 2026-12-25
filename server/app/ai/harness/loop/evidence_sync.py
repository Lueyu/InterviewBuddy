"""Extract and reconcile live code-evidence citations produced during ReAct tool rounds (Zero-ORM)."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

_MAX_REACT_CODE_SOURCES = 12
_MAX_SOURCE_TEXT_CHARS = 2400
_DOC_EXTENSIONS: tuple[str, ...] = (".md", ".rst")
_SUPERSEDED_CODE_GAP_SUFFIXES: tuple[str, ...] = (
    ":no-matches",
    ":no-checkout",
    ":no-analysis",
    ":no-search-terms",
    ":edge-offline",
)
_LIVE_CHECKOUT_GAP_SUFFIXES: tuple[str, ...] = (":no-checkout", ":edge-offline")


def _norm_path(raw: Any) -> str:
    return str(raw or "").replace("\\", "/").strip().lstrip("/")


def _is_doc_path(path: str) -> bool:
    return path.lower().endswith(_DOC_EXTENSIONS)


def _is_sequence_list(raw: Any) -> bool:
    return isinstance(raw, Sequence) and not isinstance(raw, (str, bytes, bytearray))


def _safe_int_or_none(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError, OverflowError):
        return None


def _coerce_line_range(raw_start: Any, raw_end: Any) -> tuple[int, int]:
    ls_raw = _safe_int_or_none(raw_start)
    ls = max(1, ls_raw) if ls_raw is not None else 1
    le_raw = _safe_int_or_none(raw_end)
    le = max(ls, le_raw) if le_raw is not None else ls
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
        raw_citations = raw_out.get("citations")
        if not _is_sequence_list(raw_citations):
            return []
        repo_tag = str(project_id) if project_id is not None else str(raw_out.get("repo") or "local").strip() or "local"
        revision = "edge-live" if str(raw_out.get("transport") or "") == "wss" else "local-live"
        for cite in raw_citations:
            if not isinstance(cite, Mapping):
                continue
            path = _norm_path(cite.get("path"))
            if not path:
                continue
            claim = str(cite.get("claim") or "").strip()
            excerpt = str(cite.get("excerpt") or "").strip()
            if not (claim or excerpt):
                continue
            ls, le = _coerce_line_range(cite.get("line_start"), cite.get("line_end"))
            symbol = str(cite.get("symbol") or "").strip() or None
            body = f"{claim}\n\n{excerpt}" if (claim and excerpt) else (excerpt or claim)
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
            if len(out) >= _MAX_REACT_CODE_SOURCES:
                break
        return out

    if tc_name == "code_read_slices":
        raw_slices = raw_out.get("slices")
        if not _is_sequence_list(raw_slices):
            return []
        repo_tag = str(project_id) if project_id is not None else "local"
        revision = "edge-live" if str(raw_out.get("transport") or "") == "wss" else "code-slice"
        for sl in raw_slices:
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
            if len(out) >= _MAX_REACT_CODE_SOURCES:
                break
        return out

    return out


def _matches_project_gap(source_id: str, project_id: int | None, suffixes: tuple[str, ...]) -> bool:
    if not source_id.endswith(suffixes):
        return False
    if project_id is not None and source_id.startswith("P") and ":" in source_id:
        return source_id.startswith(f"P{project_id}:")
    return True


def merge_react_evidence_with_index_map(
    existing_sources: Sequence[Mapping[str, Any]],
    react_sources: Sequence[Mapping[str, Any]],
    *,
    project_id: int | None = None,
) -> tuple[list[dict[str, Any]], bool, dict[int, int]]:
    """Append live ReAct code citations, strip superseded gaps, and return `(merged, changed, old->new index_map)`."""
    identity_map = {idx: idx for idx in range(len(existing_sources))}
    if not react_sources:
        return [dict(s) for s in existing_sources], False, identity_map

    deduped_new: list[dict[str, Any]] = []
    seen_spans: set[tuple[str, int | None, int | None]] = set()
    for s in existing_sources:
        if isinstance(s, Mapping) and s.get("provenance") == "repository_observation" and s.get("path"):
            seen_spans.add((
                _norm_path(s.get("path")),
                _safe_int_or_none(s.get("line_start")),
                _safe_int_or_none(s.get("line_end")),
            ))

    has_live_code_observation = False
    has_live_edge_verification = False
    for raw in react_sources:
        if not isinstance(raw, Mapping):
            continue
        path = _norm_path(raw.get("path"))
        text = str(raw.get("text") or "").strip()
        if not path or not text:
            continue
        if not _is_doc_path(path):
            has_live_code_observation = True
        if str(raw.get("revision") or "") in ("edge-live", "local-live"):
            has_live_edge_verification = True
        ls = _safe_int_or_none(raw.get("line_start"))
        le = _safe_int_or_none(raw.get("line_end"))
        key = (path, ls, le)
        if key in seen_spans:
            continue
        seen_spans.add(key)
        deduped_new.append(dict(raw))
        if len(deduped_new) >= _MAX_REACT_CODE_SOURCES:
            break

    strip_suffixes: tuple[str, ...] = (
        _SUPERSEDED_CODE_GAP_SUFFIXES
        if has_live_code_observation
        else (_LIVE_CHECKOUT_GAP_SUFFIXES if has_live_edge_verification else ())
    )

    kept_existing: list[dict[str, Any]] = []
    index_map: dict[int, int] = {}
    stripped_any = False
    for old_idx, s in enumerate(existing_sources):
        src_dict = dict(s) if isinstance(s, Mapping) else {}
        is_superseded_project_gap = (
            (has_live_code_observation or has_live_edge_verification)
            and src_dict.get("kind") == "project_gap"
        )
        if is_superseded_project_gap or (
            strip_suffixes
            and src_dict.get("kind") == "scope_gap"
            and _matches_project_gap(str(src_dict.get("id") or ""), project_id, strip_suffixes)
        ):
            stripped_any = True
            continue
        index_map[old_idx] = len(kept_existing)
        kept_existing.append(src_dict)

    if not deduped_new and not stripped_any:
        return [dict(s) for s in existing_sources], False, identity_map

    return [*kept_existing, *deduped_new], True, index_map


def merge_react_evidence_sources(
    existing_sources: Sequence[Mapping[str, Any]],
    react_sources: Sequence[Mapping[str, Any]],
    *,
    project_id: int | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Merge live ReAct code citations into turn sources and strip superseded pre-retrieval scope gaps."""
    merged, changed, _ = merge_react_evidence_with_index_map(
        existing_sources, react_sources, project_id=project_id,
    )
    return merged, changed


def remap_block_source_indices(
    blocks: Sequence[Mapping[str, Any]],
    index_map: Mapping[int, int] | None,
) -> list[dict[str, Any]]:
    """Remap 0-based `sources` and observed metric `points[*][2]` indices after pre-ReAct gaps are stripped."""
    if not blocks:
        return []
    if index_map is None:
        return [dict(b) for b in blocks]
    remapped: list[dict[str, Any]] = []
    for raw in blocks:
        if not isinstance(raw, Mapping):
            continue
        blk = dict(raw)
        if isinstance(blk.get("sources"), list):
            new_refs: list[int] = []
            for idx in blk["sources"]:
                if type(idx) is int and idx in index_map:
                    mapped = index_map[idx]
                    if mapped not in new_refs:
                        new_refs.append(mapped)
            blk["sources"] = new_refs
        if isinstance(blk.get("points"), list):
            new_points: list[Any] = []
            for pt in blk["points"]:
                if isinstance(pt, list) and len(pt) >= 3 and type(pt[2]) is int:
                    pt_copy = list(pt)
                    if pt_copy[2] in index_map:
                        pt_copy[2] = index_map[pt_copy[2]]
                    new_points.append(pt_copy)
                else:
                    new_points.append(pt)
            blk["points"] = new_points
        remapped.append(blk)
    return remapped


def update_evidence_telemetry(trace: dict[str, Any], sources: Sequence[Mapping[str, Any]]) -> None:
    """Recompute trace evidence & conditional_workflow counters after live ReAct citations are merged."""
    code_paths = {
        _norm_path(s.get("path"))
        for s in sources
        if isinstance(s, Mapping)
        and s.get("provenance") == "repository_observation"
        and s.get("path")
        and s.get("text")
        and not _is_doc_path(_norm_path(s.get("path")))
    }
    if code_paths:
        version_gap = any(
            isinstance(s, Mapping)
            and s.get("kind") == "scope_gap"
            and str(s.get("id") or "").endswith((":stale-analysis", ":revision-mismatch"))
            for s in sources
        )
        trace["evidence"] = {
            "status": "code_with_version_gap" if version_gap else "code_available",
            "code_files": len(code_paths),
        }
        reason_codes = trace.get("reason_codes")
        if isinstance(reason_codes, list) and "project_evidence_gap" in reason_codes:
            updated_codes = list(dict.fromkeys(
                "project_synthesis" if rc == "project_evidence_gap" else rc
                for rc in reason_codes
            ))
            trace["reason_codes"] = updated_codes
            if trace.get("mode", "auto") == "auto":
                from app.platform.i18n.core import message as _localized_message

                parts: list[str] = []
                for rc in updated_codes:
                    if not isinstance(rc, str) or not rc:
                        continue
                    try:
                        parts.append(_localized_message(f"route.{rc}"))
                    except KeyError:
                        parts.append(rc)
                if parts:
                    try:
                        sep = _localized_message("route.separator")
                    except KeyError:
                        sep = "；"
                    trace["reason"] = sep.join(parts)
    cond = trace.get("conditional_workflow")
    if isinstance(cond, dict) and isinstance(cond.get("signals"), dict):
        code_span_count = sum(
            1
            for s in sources
            if isinstance(s, Mapping)
            and s.get("provenance") == "repository_observation"
            and s.get("path")
            and not _is_doc_path(_norm_path(s.get("path")))
        )
        cond["signals"]["code_span_count"] = code_span_count
        cond["signals"]["scope_gap_count"] = sum(
            1 for s in sources if isinstance(s, Mapping) and s.get("kind") == "scope_gap"
        )
        if code_span_count > 0 and cond.get("transition") == "REQUIRE_PROJECT_BINDING":
            cond["signals"]["project_bound"] = True
            cond["transition"] = "SYNTHESIZE_STAR_DEFENSE"
            cond["badge_code"] = "EDGE_CODE -> VERIFIED"


__all__ = [
    "extract_tool_evidence_sources",
    "merge_react_evidence_sources",
    "merge_react_evidence_with_index_map",
    "remap_block_source_indices",
    "update_evidence_telemetry",
]
