"""Citation validation, fact-boundary normalization, path/change context, and incremental reuse helpers."""
from __future__ import annotations

import re
import sys
from copy import deepcopy

from codekit.autopilot.chunking import chunk_source_line_ranges
from codekit.autopilot.i18n import Locale, report_message, saved_language
from codekit.autopilot.schemas import (
    StageError,
    _json,
    _matches_provenance,
    fingerprint,
)


def _pkg():
    return sys.modules[__package__]


def _validate_refs(refs, chunks):
    result = []
    for ref in refs:
        if ref["start_line"] > ref["end_line"]:
            raise StageError("INVALID_CITATION", "引用行号范围无效")
        candidates = [c for c in chunks if c["source_id"] == ref["source_id"]]
        identities = {(c["path"], c["source_version"]) for c in candidates}
        cursor = ref["start_line"]
        if len(identities) == 1:
            for chunk in sorted(candidates, key=lambda c: (c["start_line"], c["end_line"])):
                if chunk["end_line"] < cursor:
                    continue
                if chunk["start_line"] > cursor:
                    break
                cursor = chunk["end_line"] + 1
                if cursor > ref["end_line"]:
                    break
        if len(identities) != 1 or cursor <= ref["end_line"]:
            raise StageError("INVALID_CITATION", "引用不属于本阶段实际读取的版本或行号范围")
        source = candidates[0]
        result.append({**ref, "path": source["path"], "source_version": source["source_version"]})
    return result


def _normalize_fact_boundaries(artifact, source_records):
    derived = deepcopy(artifact)
    categories = {}
    for source in source_records:
        identity = (source.get("source_id"), source.get("source_revision"), source.get("path"))
        if all(isinstance(value, str) and value for value in identity):
            categories.setdefault(identity, set()).add(source.get("category"))
    adjustments = derived.setdefault("boundary_adjustments", [])
    for claim in derived.get("claims", []):
        refs = claim.get("citations") or []
        if claim.get("kind") != "CODE_OBSERVED" or not refs or not all(isinstance(ref, dict) for ref in refs):
            continue
        identities = [(ref.get("source_id"), ref.get("source_version"), ref.get("path")) for ref in refs]
        if not all(categories.get(identity) == {"documentation"} for identity in identities):
            continue
        claim["kind"] = "DOC_CLAIM"
        claim.pop("technology", None)
        adjustment = {
            "claim_id": claim["id"],
            "from": "CODE_OBSERVED",
            "to": "DOC_CLAIM",
            "reason": "all_citations_are_documentation",
            "sources": [
                {"source_id": source_id, "source_version": version, "path": path}
                for source_id, version, path in sorted(set(identities))
            ],
        }
        if adjustment not in adjustments:
            adjustments.append(adjustment)
    return derived


def _apply_claim_reviews(artifact, context, target_sha):
    claim_map = {c["id"]: c for c in artifact.get("claims", [])}
    reviews = [r for r in context.get("claim_reviews", []) if r.get("claim_id") in claim_map]
    if not reviews:
        return artifact
    sources_by_id = {s["source_id"]: s for s in artifact.get("sources", [])}
    chunks = [
        {"source_id": s["source_id"], "path": s["path"], "source_version": s["source_revision"], "start_line": 1, "end_line": s["line_count"]}
        for s in sources_by_id.values()
    ]
    seen = set()
    for review in reviews:
        if (
            review.get("action") != "QUARANTINE"
            or not review.get("review_id")
            or not review.get("reason")
            or review.get("workspace_id") != context["workspace_id"]
            or review.get("project_id") != context["project_id"]
            or review.get("target_sha") != target_sha
            or not review.get("citations")
            or review["claim_id"] in seen
        ):
            raise StageError("INVALID_CITATION", "结论复核记录缺少依据、重复或不属于当前项目版本")
        checked = _validate_refs([{k: r[k] for k in ("source_id", "start_line", "end_line")} for r in review["citations"]], chunks)
        if checked != review["citations"]:
            raise StageError("INVALID_CITATION", "结论复核引用与实际读取来源不一致")
        seen.add(review["claim_id"])
    result = deepcopy(artifact)
    result["quarantined_claims"] = [
        *result.get("quarantined_claims", []),
        *[
            {
                "original_claim": deepcopy(claim_map[r["claim_id"]]),
                "claim_snapshot_scope": "derived_before_quarantine; raw_model_stage_preserved",
                "review": deepcopy(r),
            }
            for r in reviews
        ],
    ]
    result["claims"] = [c for c in result["claims"] if c["id"] not in seen]
    result["issues"] = [i for i in result.get("issues", []) if i.get("claim_id") not in seen]
    language = saved_language(context.get("generation_language"))
    result["unknowns"] = [*result.get("unknowns", []), *[_quarantine_notice(r, language) for r in reviews]]
    result["claim_review_fingerprint"] = fingerprint(reviews)
    return result


def _quarantine_notice(review, language):
    return report_message("quarantine", language, review_id=review["review_id"], reason=review["reason"])


def _validate_claim_links(entries, claims):
    available = {c["id"] for c in claims}
    if any(not set(e["claim_ids"]) <= available or len(e["claim_ids"]) != len(set(e["claim_ids"])) for e in entries):
        raise StageError("INVALID_CITATION", "解释引用了本阶段未提供或重复的结论编号")


def _path_context(manifest, module, limit, language):
    all_paths = [e["path"] for e in manifest["entries"] if e.get("included")]
    parents = {p.rsplit("/", 1)[0] if "/" in p else "" for p in module["paths"]}
    candidates = sorted(
        all_paths,
        key=lambda p: (p not in module["paths"], (p.rsplit("/", 1)[0] if "/" in p else "") not in parents, p),
    )
    selected, size = [], 2
    for path in candidates:
        amount = len(_json(path)) + 1
        if size + amount > limit:
            break
        selected.append(path)
        size += amount
    partial = len(selected) < len(all_paths)
    note = report_message("paths.partial" if partial else "paths.complete", language)
    return {"available_paths": selected, "path_catalog_partial": partial, "path_catalog_note": note}


def _check_module_paths(value, manifest, language):
    eligible = {entry["path"] for entry in manifest["entries"] if entry.get("included")}
    for key in ("dependencies", "read_requests"):
        accepted = []
        for item in value[key]:
            path = item["path"]
            if _pkg().sources.classify_path(path)[1] == "unsafe_path" or any(ord(c) < 32 or ord(c) == 127 for c in path):
                raise StageError("INVALID_CITATION", "模块依赖或补读请求包含无效的仓库相对路径")
            if path in eligible:
                accepted.append(item)
        omitted = len(value[key]) - len(accepted)
        if omitted:
            value[key] = accepted
            value["dependency_scope_complete"] = False
            value["unknowns"].append(report_message(f"paths.omitted.{key}", language, count=omitted))


def _change_context(diff, claims, language):
    changes = diff.get("changes") or []
    paths = {c["path"] for claim in claims for c in claim["citations"]}
    related = [c for c in changes if c["path"] in paths or c.get("previous_path") in paths]
    selected, size = [], 0
    for change in related:
        if size + len(_json(change)) > 4000:
            break
        selected.append(change)
        size += len(_json(change))
    counts = {s: sum(c["status"] == s for c in changes) for s in ("added", "modified", "deleted", "renamed")}
    return {
        "complete_manifest_diff": diff.get("complete", False),
        "counts": counts,
        "related_changes": selected,
        "related_changes_truncated": len(selected) < len(related),
        "note": report_message("changes.prompt_scope", language),
    }


def _split_source(source, limit=8000, *, language: Locale = "zh-CN"):
    def _raise_too_large(_line_no: int, _line: str) -> None:
        raise StageError("INPUT_TOO_LARGE", "源码包含超过阶段预算的单行，请调整读取预算；未截断行号证据")

    chunks = chunk_source_line_ranges(
        source["path"],
        source["content"],
        limit=limit,
        on_line_too_large=_raise_too_large,
    )
    return [
        {
            "start_line": chunk["start_line"],
            "end_line": chunk["end_line"],
            "content": chunk["content"],
            "symbols": chunk.get("symbols", []),
            "source_id": source["source_id"],
            "source_version": source["source_revision"],
            "path": source["path"],
            "encoding": source.get("encoding", "utf-8"),
            "normalizations": [n for n in source.get("normalizations", []) if chunk["start_line"] <= n["line"] <= chunk["end_line"]],
            "normalization_note": report_message("paths.normalization_note", language),
        }
        for chunk in chunks
    ]


def _baseline_artifacts(context):
    baseline = context.get("baseline") or {}
    return baseline.get("artifacts") or baseline.get("artifact_mapping") or {}


def _downloaded_bytes(artifacts):
    downloads = {}
    for key, value in artifacts.items():
        if key.startswith("read:") and isinstance(value, dict) and value.get("source"):
            source = value["source"]
            count = source.get("download_bytes")
            if type(count) is not int or count < 0:
                raise StageError("BUDGET_EXHAUSTED", "旧源码检查点缺少原始读取字节计量，不能按脱敏后长度推算剩余额度")
            downloads.setdefault(source["source_id"], count)
    return sum(downloads.values())


def _impact_input(context, manifest):
    baseline = context.get("baseline") or {}
    modules = (baseline.get("snapshot") or {}).get("modules") or []
    if not modules or any(not m.get("dependency_scope_complete") for m in modules):
        return None
    value = {
        "changes": manifest["diff"]["changes"],
        "known_modules": [{"module_key": m["key"], "paths": m["paths"], "dependency_paths": m["dependencies"]} for m in modules],
    }
    budget = int((context.get("budget") or {}).get("input_chars") or 40000)
    return value if len(_json(value)) < budget // 2 else None


def _effective_manifest(artifacts, language):
    manifest = artifacts["manifest"]
    impact = artifacts.get("impact")
    if not impact:
        return manifest
    diff = dict(manifest["diff"])
    if impact.get("unknown_dependencies"):
        diff.update(requires_full=True, reason=report_message("changes.unknown_impact", language))
    return {**manifest, "diff": diff, "impact": impact}


def _reusable_module(context, manifest, module):
    if not _reuse_allowed(context, manifest):
        return None
    baseline = context.get("baseline") or {}
    modules = (baseline.get("snapshot") or {}).get("modules") or [
        v for k, v in _baseline_artifacts(context).items() if k.startswith("module:")
    ]
    original = next((m for m in modules if m.get("key") == module.get("key") and m.get("paths") == module.get("paths")), None)
    if not original or not _matches_provenance(context, original.get("provenance")) or original.get("coverage_status") != "COMPLETE":
        return None
    if any(not m.get("dependency_scope_complete") for m in modules):
        return None
    old_manifest = (baseline.get("snapshot") or {}).get("manifest") or _baseline_artifacts(context).get("manifest") or {}
    before = {e["path"]: e for e in old_manifest.get("entries", [])}
    after = {e["path"]: e for e in manifest["entries"]}
    changed = manifest["diff"]["changes"]
    impacted = set(manifest.get("impact", {}).get("affected_paths", []))
    shared = re.compile(
        r"(^|/)(?:[^/]*(?:schema|interface|config)|(?:package|requirements|pyproject|cargo|go\.mod|pnpm|yarn|uv\.lock|poetry\.lock)[^/]*|main\.[^/]+|types\.[^/]+)$",
        re.IGNORECASE,
    )
    if any(shared.search(c["path"]) or shared.search(c.get("previous_path", "")) for c in changed):
        return None
    if any(c["status"] in ("added", "deleted", "renamed") for c in changed):
        return None
    owners = {p: m for m in modules for p in m["paths"]}
    todo, checked = [original], set()
    while todo:
        current = todo.pop()
        if current["key"] in checked:
            continue
        checked.add(current["key"])
        for path in set(current["paths"]) | set(current.get("dependencies", [])):
            if path in impacted:
                return None
            if path not in before or path not in after or not before[path].get("blob_oid"):
                return None
            if any(before[path].get(k) != after[path].get(k) for k in ("blob_oid", "type", "mode")):
                return None
            if path in owners and owners[path]["key"] != current["key"]:
                todo.append(owners[path])
    legacy = "generation_language" not in original["provenance"]
    if original.get("fingerprint") != _pkg()._module_fingerprint(context, manifest, module, original.get("dependencies", []), legacy=legacy):
        return None
    return original


def _reuse_allowed(context, manifest):
    baseline = context.get("baseline") or {}
    stored = (baseline.get("snapshot") or {}).get("provenance") or {}
    language = saved_language(baseline.get("generation_language", stored.get("generation_language")))
    return (
        language == saved_language(context.get("generation_language"))
        and context.get("mode") == "incremental"
        and manifest.get("complete")
        and manifest.get("diff", {}).get("complete")
        and not manifest["diff"].get("requires_full")
    )


def _reusable_plan(context, manifest, paths):
    if not _reuse_allowed(context, manifest):
        return None
    return next(
        (
            v
            for k, v in _baseline_artifacts(context).items()
            if k.startswith("plan:") and v.get("paths") == paths and _matches_provenance(context, v.get("provenance"))
        ),
        None,
    )


__all__ = [
    "_apply_claim_reviews",
    "_baseline_artifacts",
    "_change_context",
    "_check_module_paths",
    "_downloaded_bytes",
    "_effective_manifest",
    "_impact_input",
    "_normalize_fact_boundaries",
    "_path_context",
    "_quarantine_notice",
    "_reusable_module",
    "_reusable_plan",
    "_reuse_allowed",
    "_split_source",
    "_validate_claim_links",
    "_validate_refs",
]
