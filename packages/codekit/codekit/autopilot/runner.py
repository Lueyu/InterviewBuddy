"""Stage executor (`execute_stage`) and full report assembler for codekit.autopilot."""
from __future__ import annotations

import sys
from copy import deepcopy
from dataclasses import replace

from codekit.autopilot.artifact_reuse import (
    _apply_claim_reviews,
    _baseline_artifacts,
    _change_context,
    _check_module_paths,
    _downloaded_bytes,
    _effective_manifest,
    _impact_input,
    _normalize_fact_boundaries,
    _path_context,
    _quarantine_notice,
    _reusable_module,
    _reusable_plan,
    _split_source,
    _validate_claim_links,
    _validate_refs,
)
from codekit.autopilot.i18n import generation_message, report_message, saved_language
from codekit.autopilot.schemas import (
    SAFETY_POLICY_VERSION,
    SCHEMA_VERSION,
    SECTIONS,
    CandidateResponse,
    CrossResponse,
    ImpactResponse,
    ModuleResponse,
    PlanResponse,
    RuntimeContext,
    SectionResponse,
    StageError,
    _aggregate_claim_contract,
    _attach_request,
    _claim_contract,
    _claim_material,
    _claims,
    _provenance,
    _read_key,
    fingerprint,
)


def _pkg():
    return sys.modules[__package__]


async def execute_stage(stage: str, inputs: dict, runtime: RuntimeContext) -> dict:
    context, payload, artifacts = inputs["context"], inputs.get("payload") or {}, inputs.get("artifacts") or {}
    language = saved_language(context.get("generation_language", runtime.language))
    context = {**context, "generation_language": language}
    runtime = replace(runtime, language=language)
    checkpoint_artifacts = artifacts
    _pkg().stage_splits.validate_splits(context, checkpoint_artifacts)
    split_plan = split_spec = None
    if payload.get("source_split") or stage == "merge_analysis_split":
        split_plan, split_spec = _pkg().stage_splits.stage_plan(context, payload, stage, checkpoint_artifacts)
    if inputs.get("repair_diagnostic"):
        runtime = replace(runtime, repair_diagnostic=str(inputs["repair_diagnostic"])[:600])
    if split_plan is not None and stage == "analyze_module" and split_plan["inherited_repair"] == "OUTPUT_TRUNCATED":
        compact = generation_message("project.prompt.truncated", language)
        repair = runtime.repair_diagnostic or ""
        runtime = replace(runtime, repair_diagnostic=repair if compact in repair else compact + " " + repair[:500])
    if context.get("workspace_id", runtime.workspace_id) != runtime.workspace_id or context.get("project_id", runtime.project_id) != runtime.project_id:
        raise StageError("AUTH_BLOCKED", "阶段所属工作区或项目不匹配")
    for value in artifacts.values():
        if isinstance(value, dict) and value.get("provenance"):
            p = value["provenance"]
            if p.get("workspace_id") != runtime.workspace_id or p.get("project_id") != runtime.project_id:
                raise StageError("AUTH_BLOCKED", "不能复用其他工作区或项目的阶段产物")
    project = context["project"]
    if "manifest" in artifacts:
        artifacts = {**artifacts, "manifest": _effective_manifest(artifacts, language)}
    provenance = _provenance(context, runtime)
    usage, request_meta = {"known": False, "model_calls": 0}, {}
    try:
        if stage == "resolve":
            artifact = await _pkg().sources.probe_repository(
                {**project, **({"target_sha": context["target_sha"]} if context.get("target_sha") else {})},
                runtime.credentials,
            )
            base = context.get("base_sha")
            artifact["base_is_ancestor"] = (
                await _pkg().sources.check_ancestry(project, base, artifact, runtime.credentials) if base else None
            )
        elif stage == "manifest_page":
            artifact = await _pkg().sources.fetch_manifest_page(
                project, artifacts["resolve"], payload.get("cursor"), runtime.credentials
            )
        elif stage == "manifest":
            entries = {}
            for key in payload["page_keys"]:
                for entry in artifacts[key]["entries"]:
                    if entry["path"] in entries and entries[entry["path"]] != entry:
                        raise StageError("MANIFEST_INCOMPLETE", "目录页对同一路径返回不同版本，不能合并为完整清单")
                    entries[entry["path"]] = entry
            artifact = {
                "entries": [entries[p] for p in sorted(entries)],
                "complete": bool(artifacts[payload["page_keys"][-1]]["complete"]),
                "target_sha": artifacts["resolve"]["target_sha"],
                "branch": artifacts["resolve"]["branch"],
                "repository_id": artifacts["resolve"]["repository_id"],
            }
            baseline = context.get("baseline") or {}
            old = (baseline.get("snapshot") or {}).get("manifest") or _baseline_artifacts(context).get("manifest")
            diff = (
                _pkg().sources.diff_manifests(old, artifact, language=language)
                if old
                else {"complete": False, "changes": [], "requires_full": True, "reason": report_message("changes.no_baseline", language)}
            )
            if context.get("mode") == "incremental" and (
                artifacts["resolve"].get("base_is_ancestor") is not True or (old and old.get("branch") != artifact["branch"])
            ):
                diff = {**diff, "requires_full": True, "reason": report_message("changes.unverified_history", language)}
            artifact["diff"] = diff
        elif stage == "plan_modules":
            paths = payload["paths"]
            selected = [e for e in artifacts["manifest"]["entries"] if e["path"] in paths]
            cached = _reusable_plan(context, artifacts["manifest"], paths)
            if cached:
                value = {"modules": [{k: m[k] for k in ("name", "purpose", "paths")} for m in cached["modules"]]}
                request_meta = {"cache_reused": True, "cache_kind": "module_plan"}
            else:
                planning_entries = [{key: entry.get(key) for key in ("path", "category", "size")} for entry in selected]
                value, usage, request_meta = await _pkg()._ask("plan_modules", {"entries": planning_entries}, PlanResponse, runtime)
            planned = [p for m in value["modules"] for p in m["paths"]]
            if sorted(planned) != sorted(paths) or len(planned) != len(set(planned)):
                raise StageError("INVALID_SCHEMA", "模块计划没有恰好覆盖本分区的全部合法路径")
            artifact = {
                "modules": [{**m, "key": "m" + fingerprint(sorted(m["paths"]))[:20], "paths": sorted(m["paths"])} for m in value["modules"]],
                "paths": paths,
                "plan_fingerprint": fingerprint(paths),
            }
        elif stage == "analyze_change_impact":
            material = _impact_input(context, artifacts["manifest"])
            if material is None:
                artifact = {
                    "affected_paths": [],
                    "unknown_dependencies": True,
                    "reasons": [],
                    "fallback_reason": report_message("changes.impact_fallback", language),
                }
            else:
                artifact, usage, request_meta = await _pkg()._ask("analyze_change_impact", material, ImpactResponse, runtime)
                available = {e["path"] for e in artifacts["manifest"]["entries"]}
                if any(p not in available for p in artifact["affected_paths"]) or any(
                    r["path"] not in available for r in artifact["reasons"]
                ):
                    raise StageError("INVALID_CITATION", "影响分析引用了目标清单之外的路径")
        elif stage == "read_source":
            entry = next((e for e in artifacts["manifest"]["entries"] if e["path"] == payload["path"] and e.get("included")), None)
            if not entry:
                raise StageError("SOURCE_UNAVAILABLE", "读取路径没有列在本次授权清单中")
            remaining = None if runtime.max_source_bytes is None else runtime.max_source_bytes - _downloaded_bytes(artifacts)
            declared = entry.get("size")
            if remaining is not None and (remaining <= 0 or (type(declared) is int and declared > remaining)):
                raise StageError("BUDGET_EXHAUSTED", "本次分析的累计源码读取预算不足，已保存成功读取；提高预算后可继续")
            read_limit = min(remaining, _pkg().sources.MAX_RESPONSE_BYTES) if remaining is not None else _pkg().sources.MAX_RESPONSE_BYTES
            if type(declared) is int and declared > read_limit:
                raise StageError("SOURCE_UNAVAILABLE", "单个文件超过安全读取范围，无法完整读取")
            source = await _pkg().sources.read_source(project, artifacts["resolve"], entry, runtime.credentials, max_bytes=read_limit)
            if type(source.get("download_bytes")) is not int or not 0 <= source["download_bytes"] <= read_limit:
                raise StageError("BUDGET_EXHAUSTED", "源码读取字节超出剩余预算或缺少实际计量，未继续发送模型")
            if source["source_revision"] != artifacts["resolve"]["target_sha"] or source["path"] != entry["path"] or source.get("blob_oid") != entry.get("blob_oid"):
                raise StageError("INVALID_CITATION", "读取到的源码身份与固定提交或清单不一致")
            source["source_id"] = "s" + fingerprint(
                [
                    runtime.workspace_id,
                    runtime.project_id,
                    artifacts["resolve"]["repository_id"],
                    source["source_revision"],
                    source["path"],
                    source.get("blob_oid"),
                    source["content_sha256"],
                    SAFETY_POLICY_VERSION,
                ]
            )[:48]
            source["workspace_id"], source["project_id"] = runtime.workspace_id, runtime.project_id
            source["safety_policy_version"] = SAFETY_POLICY_VERSION
            artifact = {"source": source, "chunks": _split_source(source, min(8000, max(500, runtime.input_chars // 5)), language=language)}
        elif stage == "analyze_module":
            selected = []
            for ref in payload["sources"]:
                item = next((c for c in artifacts[_read_key(ref["path"])]["chunks"] if all(c[k] == ref[k] for k in ref)), None)
                if item is None:
                    raise StageError("INVALID_CITATION", "源码块版本或读取范围与阶段输入不一致")
                selected.append(item)
            value, usage, request_meta = await _pkg()._ask(
                "analyze_module",
                {
                    "module": {k: payload["module"][k] for k in ("key", "name", "purpose")},
                    "sources": selected,
                    **_path_context(artifacts["manifest"], payload["module"], min(4000, runtime.input_chars // 10), language),
                },
                ModuleResponse,
                runtime,
            )
            _check_module_paths(value, artifacts["manifest"], language)
            ids = [c["id"] for c in value["claims"]]
            if len(ids) != len(set(ids)):
                raise StageError("INVALID_SCHEMA", "模块结论编号重复")
            prefix = payload["analysis_key"]
            for claim in value["claims"]:
                if claim["kind"] != "UNASSESSED" and not claim["citations"]:
                    raise StageError("INVALID_CITATION", "有内容的项目观察必须引用实际读取来源")
                if claim.get("technology") is None or claim["kind"] != "CODE_OBSERVED":
                    claim.pop("technology", None)
                claim["citations"] = _validate_refs(claim["citations"], selected)
                claim["id"] = prefix + ":" + claim["id"]
            for index, issue in enumerate(value["issues"]):
                issue["citations"] = _validate_refs(issue["citations"], selected)
                issue["claim_id"] = prefix + f":issue{index}"
                value["claims"].append(
                    {
                        "id": issue["claim_id"],
                        "title": issue["title"],
                        "text": issue["detail"],
                        "kind": "CODE_OBSERVED" if issue["status"] == "observed" else "INFERRED",
                        "citations": issue["citations"],
                    }
                )
            artifact = {
                **value,
                "module_key": payload["module"]["key"],
                "source_ids": sorted({s["source_id"] for s in selected}),
                "validation": "schema_and_actual_source_ranges",
            }
            artifact = _normalize_fact_boundaries(
                artifact, [artifacts[_read_key(ref["path"])]["source"] for ref in payload["sources"]]
            )
            if split_plan is not None:
                artifact["source_split"] = _pkg().stage_splits.child_audit(split_plan, split_spec, checkpoint_artifacts)
        elif stage == "merge_analysis_split":
            artifact = _pkg().stage_splits.merge(split_plan, split_spec, checkpoint_artifacts)
        elif stage == "module":
            parts = [artifacts[k] for k in payload["analysis_keys"]]
            module = payload["module"]
            artifact = {
                **module,
                "module_key": module["key"],
                "analyzed_sha": artifacts["resolve"]["target_sha"],
                "claims": [c for p in parts for c in p["claims"]],
                "issues": [c for p in parts for c in p["issues"]],
                "unknowns": [c for p in parts for c in p["unknowns"]],
                "dependencies": sorted(
                    {d["path"] for p in parts for d in p["dependencies"]} | (set(payload["read_paths"]) - set(module["paths"]))
                ),
                "dependency_scope_complete": all(p["dependency_scope_complete"] for p in parts),
                "sources": [artifacts[_read_key(p)]["source"] for p in payload["read_paths"]],
                "coverage_status": "COMPLETE",
            }
            artifact["boundary_adjustments"] = [a for part in parts for a in part.get("boundary_adjustments", [])]
            split_fingerprints = {
                key: fingerprint(artifacts[key]) for key in payload["analysis_keys"] if artifacts[key].get("source_split")
            }
            if split_fingerprints:
                artifact["source_split_fingerprints"] = split_fingerprints
            artifact = _normalize_fact_boundaries(artifact, artifact["sources"])
            artifact = _apply_claim_reviews(artifact, context, artifacts["resolve"]["target_sha"])
            artifact["fingerprint"] = _module_fingerprint(context, artifacts["manifest"], module, artifact["dependencies"])
        elif stage == "reuse_module":
            original = _reusable_module(context, artifacts["manifest"], payload["module"])
            if not original:
                raise StageError("SOURCE_UNAVAILABLE", "缓存兼容条件已改变，需要重新分析该模块")
            artifact = deepcopy(original)
            artifact = _normalize_fact_boundaries(artifact, artifact.get("sources", []))
            artifact = _apply_claim_reviews(artifact, context, artifacts["resolve"]["target_sha"])
            artifact["fingerprint"] = _module_fingerprint(context, artifacts["manifest"], payload["module"], original["dependencies"])
            artifact["compatibility"] = {
                "target_sha": artifacts["resolve"]["target_sha"],
                "manifest_hash": fingerprint(artifacts["manifest"]["entries"]),
                "dependency_fingerprint": artifact["fingerprint"],
                "reused_from_sha": original["analyzed_sha"],
                "reason": report_message("reuse", language),
            }
        elif stage in ("cross_module", "explain_section"):
            contract = _claim_contract(context, checkpoint_artifacts)
            if payload.get("input_contract_version", "legacy") != contract:
                raise StageError("CONFIG_CHANGED", "阶段输入契约未被本次任务明确选择")
            claims = [c for c in _claims(artifacts, payload["module_keys"]) if c["id"] in payload["claim_ids"]]
            material = _claim_material(payload, claims)
            if stage == "cross_module":
                value, usage, request_meta = await _pkg()._ask("verify_cross_module", material, CrossResponse, runtime)
                _validate_claim_links(value["observations"] + value["conflicts"], claims)
            else:
                title = report_message(f"section.{payload['section']}", language)
                value, usage, request_meta = await _pkg()._ask(
                    "explain_project_section",
                    {
                        "section": title,
                        **material,
                        "changes": _change_context(artifacts["manifest"]["diff"], claims, language)
                        if payload["section"] == "changes"
                        else None,
                        "personal_contribution": generation_message("project.prompt.contribution", language),
                    },
                    SectionResponse,
                    runtime,
                )
                _validate_claim_links(value["paragraphs"], claims)
            artifact = {
                **value,
                "claim_ids": [c["id"] for c in claims],
                **({"section": payload["section"], "title": title} if stage == "explain_section" else {}),
            }
        elif stage == "report":
            contract = _claim_contract(context, checkpoint_artifacts)
            artifact = _assemble_report(context, artifacts, payload)
            if contract != "legacy":
                audit = _aggregate_claim_contract(checkpoint_artifacts, "report")
                artifact.update(deepcopy(audit))
                artifact["report"].update(deepcopy(audit))
                artifact["snapshot"].update(deepcopy(audit))
        elif stage == "extract_candidates":
            contract = _claim_contract(context, checkpoint_artifacts)
            if payload.get("input_contract_version", "legacy") != contract:
                raise StageError("CONFIG_CHANGED", "阶段输入契约未被本次任务明确选择")
            report = artifacts["report"]["report"]
            if artifacts["report"]["coverage_status"] != "COMPLETE":
                raise StageError("SOURCE_UNAVAILABLE", "部分报告不能生成长期记忆候选")
            claims = [c for c in report["claims"] if c["id"] in payload["claim_ids"]]
            material = _claim_material(payload, claims)
            value, usage, request_meta = await _pkg()._ask(
                "extract_memory_candidates",
                {
                    **material,
                    "issues": [{"id": i["id"], "claim_id": i["claim_id"]} for i in report["issues"] if i["claim_id"] in payload["claim_ids"]],
                    "confirmed_memories": context.get("confirmed_memories") or [],
                    "existing_candidates": context.get("existing_candidates") or [],
                },
                CandidateResponse,
                runtime,
            )
            _validate_claim_links(value["candidates"], claims)
            claim_map = {c["id"]: c for c in claims}
            issues = {i["id"]: i for i in report["issues"]}
            for candidate in value["candidates"]:
                kinds = {claim_map[k]["kind"] for k in candidate["claim_ids"]}
                if candidate["fact_type"] == "CODE_OBSERVED" and kinds != {"CODE_OBSERVED"}:
                    raise StageError("INVALID_CITATION", "记忆候选把推断或文档声明提升成了源码事实")
                related = [i["id"] for i in report["issues"] if i["claim_id"] in candidate["claim_ids"]]
                if not candidate.get("issue_id") and len(related) == 1:
                    candidate["issue_id"] = related[0]
                if candidate.get("issue_id") and (
                    candidate["issue_id"] not in issues or issues[candidate["issue_id"]]["claim_id"] not in candidate["claim_ids"]
                ):
                    raise StageError("INVALID_CITATION", "记忆候选的问题与来源结论不一致")
                candidate["mtype"] = "ProjectIssue" if candidate.get("issue_id") else "ProjectUnderstanding"
                candidate["citations"] = [ref for k in candidate["claim_ids"] for ref in claim_map[k]["citations"]]
            artifact = value
        elif stage == "candidates":
            contract = _claim_contract(context, checkpoint_artifacts)
            candidates = [c for k in payload["candidate_keys"] for c in artifacts[k]["candidates"]]
            unique = {}
            for c in candidates:
                key = fingerprint([c["content"], sorted(c["claim_ids"]), c["fact_type"]])
                unique.setdefault(key, c)
            artifact = {"candidates": list(unique.values())}
            if contract != "legacy":
                artifact.update(_aggregate_claim_contract(checkpoint_artifacts, "candidates"))
        else:
            raise StageError("INVALID_SCHEMA", "未知分析阶段")
    except _pkg().sources.SourceError as exc:
        raise StageError(exc.category, str(exc), exc.retry_after, exc.request_id) from None
    except StageError as exc:
        raise _attach_request(exc, usage, request_meta) from None
    if payload.get("input_contract_version"):
        artifact["input_contract_version"] = payload["input_contract_version"]
        artifact["claim_input_fingerprint"] = payload["claim_input_fingerprint"]
        artifact["claim_input_claim_ids"] = [c["id"] for c in claims]
    artifact["provenance"] = provenance
    return {"artifact": artifact, "usage": usage, "request_meta": request_meta}


def _module_fingerprint(context, manifest, module, dependencies, *, legacy=False):
    paths = set(module["paths"]) | set(dependencies)
    by_path = {e["path"]: e for e in manifest["entries"]}
    scope = _provenance(context)
    if legacy:
        scope.pop("generation_language")
    return fingerprint(
        {"scope": scope, "paths": [(p, by_path.get(p, {}).get("blob_oid"), by_path.get(p, {}).get("mode")) for p in sorted(paths)]}
    )


def _assemble_report(context, artifacts, payload):
    language = saved_language(context.get("generation_language"))
    modules = [artifacts[k] for k in payload["module_keys"]]
    claims = [c for m in modules for c in m["claims"]]
    issues = [{**i, "id": f"I{n}"} for n, i in enumerate([i for m in modules for i in m["issues"]], 1)]
    source_map = {s["source_id"]: s for m in modules for s in m["sources"]}
    for claim in claims:
        chunks = [
            {
                "source_id": s["source_id"],
                "source_version": s["source_revision"],
                "path": s["path"],
                "start_line": 1,
                "end_line": s["line_count"],
            }
            for s in source_map.values()
        ]
        checked = _validate_refs([{k: r[k] for k in ("source_id", "start_line", "end_line")} for r in claim["citations"]], chunks)
        if checked != claim["citations"]:
            raise StageError("INVALID_CITATION", "报告来源版本与原始引用不一致")
    sections = []
    for name in SECTIONS:
        parts = [artifacts[k] for k in payload["section_keys"] if artifacts[k]["section"] == name]
        sections.append(
            {
                "id": name,
                "title": report_message(f"section.{name}", language),
                "paragraphs": [p for part in parts for p in part["paragraphs"]],
                "unknowns": [u for part in parts for u in part["unknowns"]],
            }
        )
    manifest = artifacts["manifest"]
    complete = bool(
        modules
        and claims
        and manifest["complete"]
        and all(s["paragraphs"] for s in sections)
        and all(m["coverage_status"] == "COMPLETE" for m in modules)
    )
    source_paths = {s["path"] for s in source_map.values()}
    eligible = {e["path"] for e in manifest["entries"] if e.get("included")}
    complete = complete and eligible <= source_paths
    coverage = {
        "files_read": len(source_paths),
        "eligible_files": len(eligible),
        "tree_truncated": not manifest["complete"],
        "unread_files": sorted(eligible - source_paths),
        "truncated_files": [],
        "failed_files": [],
        "scope": "planned_modules_read_without_repository_execution",
        "modules_read": len(modules),
        "source_download_bytes": _downloaded_bytes(artifacts),
    }
    unknowns = list(
        dict.fromkeys(
            [u for m in modules for u in m["unknowns"]]
            + [u for k in payload["cross_keys"] for u in artifacts[k]["unknowns"]]
            + [report_message("coverage.read_only", language)]
        )
    )
    normalized_sources = [
        {k: s[k] for k in ("source_id", "path", "source_revision", "encoding", "normalizations")}
        for s in source_map.values()
        if s.get("normalizations")
    ]
    quarantined = [q for m in modules for q in m.get("quarantined_claims", [])]
    if quarantined:
        review_notes = list(dict.fromkeys(_quarantine_notice(q["review"], language) for q in quarantined))
        next(s for s in sections if s["id"] == "limitations")["paragraphs"].extend({"text": note, "claim_ids": []} for note in review_notes)
    if normalized_sources:
        note = report_message("normalization", language, count=len(normalized_sources))
        unknowns.append(note)
        next(s for s in sections if s["id"] == "limitations")["paragraphs"].append({"text": note, "claim_ids": []})
    architecture = [
        {"title": c["title"], "detail": c["text"], "citations": c["citations"], "claim_id": c["id"], "fact_type": c["kind"]}
        for c in claims
        if c["citations"] and ":issue" not in c["id"]
    ]
    report = {
        "schema_version": SCHEMA_VERSION,
        "generation_language": language,
        "summary": "\n".join(p["text"] for p in sections[0]["paragraphs"]) if sections else "",
        "architecture": architecture,
        "issues": issues,
        "unknowns": unknowns,
        "sections": sections,
        "claims": claims,
        "technologies_assessed": True,
        "modules": [{k: v for k, v in m.items() if k != "sources"} for m in modules],
        "changes": manifest["diff"],
        "cross_module": [artifacts[k] for k in payload["cross_keys"]],
        "source_normalizations": normalized_sources,
        "quarantined_claims": quarantined,
    }
    return {
        "report": report,
        "source_revision": artifacts["resolve"]["target_sha"],
        "coverage_status": "COMPLETE" if complete else "PARTIAL",
        "snapshot": {
            "source_registry": source_map,
            "files": list(source_map.values()),
            "manifest": manifest,
            "coverage": coverage,
            "modules": modules,
            "provenance": _provenance(context),
        },
    }
