"""Fail-closed source anchor & code provenance verification for coach cards and visual blocks (IB-06)."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import re
from typing import Any

VERIFIED_CODE_SOURCE_KINDS: frozenset[str] = frozenset(
    {
        "project_code",
        "project_test",
        "project_caller",
        "code",
        "repo_file",
        "code_slice",
        "code_ast",
    }
)
NON_CODE_PROVENANCES: frozenset[str] = frozenset(
    {
        "user_statement",
        "oral_transcript",
        "voice_transcript",
        "study_note",
        "note",
        "memory",
        "inferred",
        "learning_record",
        "unverified",
        "scope_limitation",
        "imported_jd",
    }
)
DOC_FILE_SUFFIXES: tuple[str, ...] = (".md", ".rst", ".txt")
_META_SOURCE_KINDS: frozenset[str] = frozenset({"coach_context", "turn_context"})
_LINE_SUFFIX_RE = re.compile(r"(?::L?\d|#L?\d)", re.I)


def is_verified_code_source(src: Mapping[str, Any]) -> bool:
    """Return True only when a turn source is a verified repo/code source (never notes/transcripts/docs)."""
    if not isinstance(src, Mapping):
        return False
    kind = str(src.get("kind") or "").strip().lower()
    if kind not in VERIFIED_CODE_SOURCE_KINDS:
        return False
    prov = str(src.get("provenance") or "").strip().lower()
    if prov in NON_CODE_PROVENANCES:
        return False
    path = str(src.get("path") or "").strip().lower()
    if path and path.endswith(DOC_FILE_SUFFIXES):
        return False
    return True


def _non_code_badge(src: Mapping[str, Any]) -> str:
    kind = str(src.get("kind") or "").strip().lower()
    prov = str(src.get("provenance") or "").strip().lower()
    if kind in ("voice_transcript", "oral_transcript", "transcript", "retake_practice") or prov in (
        "oral_transcript",
        "voice_transcript",
        "user_statement",
    ):
        return "transcript"
    if kind in ("note", "study_note", "knowledge", "knowledge_doc") or prov in ("note", "study_note"):
        return "note"
    if kind in ("user_memory", "memory"):
        return "memory"
    if kind in ("exam_question", "exam_answer", "exam_evidence"):
        return "exam"
    if kind in ("project_card", "project_dossier", "project_summary", "project_documentation"):
        return "doc"
    if kind == "jd" or prov == "imported_jd":
        return "jd"
    return "reference"


def _anchor_matches_source(anchor: str, src: Mapping[str, Any]) -> bool:
    clean = anchor.strip()
    if not clean:
        return False
    a_low = clean.replace("\\", "/").lower()
    a_base = _LINE_SUFFIX_RE.split(a_low, maxsplit=1)[0].strip()

    for field in ("id", "source_ref", "label", "path"):
        raw = str(src.get(field) or "").strip()
        if not raw:
            continue
        norm = raw.replace("\\", "/").lower()
        if a_low == norm or (a_base and a_base == norm):
            return True

    path = str(src.get("path") or "").strip().replace("\\", "/").lower()
    if path and a_base:
        if "/" in a_base and path.endswith("/" + a_base.lstrip("/")):
            return True
        if "/" not in a_base and "." in a_base and path.rsplit("/", 1)[-1] == a_base:
            return True
    return False


def verify_evidence_anchors(
    anchors: Sequence[str],
    sources: Sequence[Mapping[str, Any]] | None,
) -> dict[str, Any]:
    """Validate anchors against the turn's actual trusted sources; never grant 'code' badge to unverified/non-code."""
    trusted_sources = [
        s
        for s in (sources or ())
        if isinstance(s, Mapping) and str(s.get("kind") or "").strip().lower() not in _META_SOURCE_KINDS
    ]
    code_sources = [s for s in trusted_sources if is_verified_code_source(s)]
    other_sources = [s for s in trusted_sources if not is_verified_code_source(s)]

    entries: list[dict[str, Any]] = []
    for raw_anchor in anchors:
        clean = str(raw_anchor or "").strip()
        if not clean:
            continue
        matched_code = next((s for s in code_sources if _anchor_matches_source(clean, s)), None)
        if matched_code is not None:
            entries.append(
                {
                    "anchor": clean,
                    "verified": True,
                    "is_code_evidence": True,
                    "badge": "code",
                    "source_id": matched_code.get("id"),
                    "source_kind": str(matched_code.get("kind") or ""),
                    "provenance": str(matched_code.get("provenance") or "repository_observation"),
                }
            )
            continue
        matched_other = next((s for s in other_sources if _anchor_matches_source(clean, s)), None)
        if matched_other is not None:
            entries.append(
                {
                    "anchor": clean,
                    "verified": True,
                    "is_code_evidence": False,
                    "badge": _non_code_badge(matched_other),
                    "source_id": matched_other.get("id"),
                    "source_kind": str(matched_other.get("kind") or ""),
                    "provenance": str(matched_other.get("provenance") or matched_other.get("kind") or "reference"),
                }
            )
            continue
        entries.append(
            {
                "anchor": clean,
                "verified": False,
                "is_code_evidence": False,
                "badge": None,
                "source_id": None,
                "source_kind": None,
                "provenance": "unverified",
            }
        )

    resolved_anchors = [e["anchor"] for e in entries if e["verified"]]
    code_anchors = [e["anchor"] for e in entries if e["is_code_evidence"]]
    has_code = bool(code_anchors)
    source_badge = "code" if has_code else next((e["badge"] for e in entries if e["badge"]), None)
    anchor_metadata = [
        {
            "anchor": e["anchor"],
            "verified": e["verified"],
            "kind": e["badge"] or e["source_kind"] or "unverified",
            "source": e["provenance"],
        }
        for e in entries
    ]
    return {
        "verified_anchors": entries,
        "anchor_metadata": anchor_metadata,
        "resolved_anchors": resolved_anchors,
        "code_evidence_anchors": code_anchors,
        "verified_code_anchors": code_anchors,
        "has_code_evidence": has_code,
        "source_badge": source_badge,
    }


def sanitize_block_code_provenance(
    block: dict[str, Any],
    sources: Sequence[Mapping[str, Any]] | None,
) -> dict[str, Any]:
    """Ensure no visual block keeps a 'code' badge without a resolved verified code source in this turn."""
    if not isinstance(block, dict):
        return block
    out = dict(block)
    target = dict(out["data"]) if isinstance(out.get("data"), dict) else out
    trusted_sources = [
        s
        for s in (sources or ())
        if isinstance(s, Mapping) and str(s.get("kind") or "").strip().lower() not in _META_SOURCE_KINDS
    ]

    has_verified_code = False
    raw_anchors = target.get("evidence_anchors")
    if isinstance(raw_anchors, list) and raw_anchors:
        ver = verify_evidence_anchors([str(a) for a in raw_anchors if str(a).strip()], trusted_sources)
        target["verified_anchors"] = ver["verified_anchors"]
        target["anchor_metadata"] = ver["anchor_metadata"]
        target["code_evidence_anchors"] = ver["code_evidence_anchors"]
        target["verified_code_anchors"] = ver["verified_code_anchors"]
        target["has_code_evidence"] = ver["has_code_evidence"]
        target["source_badge"] = ver["source_badge"]
        has_verified_code = ver["has_code_evidence"]

    # Also check integer source indices or explicit source_ids/file_path claims
    if not has_verified_code and isinstance(target.get("sources"), list):
        for idx in target["sources"]:
            if type(idx) is int and 0 <= idx < len(trusted_sources) and is_verified_code_source(trusted_sources[idx]):
                has_verified_code = True
                break
    if not has_verified_code:
        candidate_refs = []
        if isinstance(target.get("source_ids"), list):
            candidate_refs.extend(str(x) for x in target["source_ids"] if str(x).strip())
        for path_key in ("file_path", "path", "source_id"):
            val = target.get(path_key)
            if isinstance(val, str) and val.strip():
                candidate_refs.append(val.strip())
        if candidate_refs:
            ver_refs = verify_evidence_anchors(candidate_refs, trusted_sources)
            has_verified_code = ver_refs["has_code_evidence"]

    claims_code = (
        str(target.get("badge") or "").strip().lower() in ("code", "code_ast")
        or str(target.get("source_badge") or "").strip().lower() in ("code", "code_ast")
        or str(target.get("provenance") or "").strip().lower() in ("code_ast", "repository_observation")
    )
    if claims_code and not has_verified_code:
        if str(target.get("badge") or "").strip().lower() in ("code", "code_ast"):
            target["badge"] = None
        if str(target.get("source_badge") or "").strip().lower() in ("code", "code_ast"):
            target["source_badge"] = None
        if str(target.get("provenance") or "").strip().lower() in ("code_ast", "repository_observation"):
            target["provenance"] = "unverified"
        target["has_code_evidence"] = False
        target["code_evidence_verified"] = False

    if isinstance(out.get("data"), dict):
        out["data"] = target
        return out
    return target


__all__ = [
    "DOC_FILE_SUFFIXES",
    "NON_CODE_PROVENANCES",
    "VERIFIED_CODE_SOURCE_KINDS",
    "is_verified_code_source",
    "sanitize_block_code_provenance",
    "verify_evidence_anchors",
]
