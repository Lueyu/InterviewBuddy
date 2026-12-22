"""仓库检出与分析快照源码检索匹配、片段窗口截取与项目证据汇总。"""
from __future__ import annotations

from app.domains.study.project_evidence.checkout_reader import _redact
import sys

import asyncio
import hashlib
from collections import Counter
from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.orm import lazyload

from app.platform.i18n.core import message as localized_message
from app.models.project import Project
from app.models.project_analysis import ProjectAnalysis
from app.models.skill import Skill
from app.domains.project.context import PROFILE_LABELS, project_profile
from app.domains.study.evidence_search import Search

from app.domains.study.project_evidence.checkout_reader import (
    _CALL,
    _DEFINITION,
    _REVISION,
    _TEST,
    _allowed_path,
    _checkout,
    _gap,
    _source,
    _source_lines,
)

def _pkg():
    return sys.modules[__package__]

@dataclass(frozen=True)
class Match:
    score: int
    index: int
    role: str
    symbol: str | None


def _file_matches(path, lines, search):
    max_excerpt_bytes = _pkg().MAX_EXCERPT_BYTES
    folded = path.casefold()
    name = folded.rsplit("/", 1)[-1]
    documentation = name.endswith((".md", ".rst")) or name == "readme" or folded.startswith(("docs/", "portal/content/"))
    test = bool(_TEST.search(path))
    best = {}
    for index, line in enumerate(lines):
        score = search.score(line)
        if not score:
            continue
        definition = _DEFINITION.match(line)
        symbol = definition[1] if definition else None
        if documentation:
            role, symbol = "documentation", None
        elif test:
            role = "test"
        elif symbol:
            role, score = "definition", score + (7 if search.score(symbol) else 2)
        else:
            symbol = next((name for name in _CALL.findall(line) if search.score(name)), None)
            role = "caller" if symbol and not definition else "reference"
            score += 4 * (role == "caller")
        current = best.get(role)
        if current is None or score > current.score:
            if len(line.encode("utf-8")) < max_excerpt_bytes:
                best[role] = Match(score, index, role, symbol)
    if not best and search.named_path(path) and not search.has_terms():
        first = next((index for index, line in enumerate(lines)
                      if line.strip() and len(line.encode("utf-8")) < max_excerpt_bytes), None)
        if first is not None:
            role = "documentation" if documentation else "test" if test else "reference"
            return [Match(1, first, role, None)]
    return list(best.values())


def _window(lines, match):
    max_excerpt_bytes = _pkg().MAX_EXCERPT_BYTES
    index = match.index
    start = index if match.role == "definition" else max(0, index - 3)
    size = len(lines[index].encode("utf-8"))
    while start < index:
        before = sum(len(line.encode("utf-8")) + 1 for line in lines[start:index])
        if size + before <= max_excerpt_bytes:
            size += before
            break
        start += 1
    end = index + 1
    for line in lines[end:index + (24 if match.role == "definition" else 9)]:
        size += len(line.encode("utf-8")) + 1
        if size > max_excerpt_bytes:
            break
        end += 1
    return start, end


def _select_sources(project_id, files, search, analysis_id=None):
    candidates = []
    for path, (revision, lines) in files.items():
        path_rank = min(10, search.path_rank(path))
        for match in _file_matches(path, lines, search):
            start, end = _window(lines, match)
            candidates.append((-(match.score + path_rank), path, start, end, match, revision, lines))
    candidates.sort(key=lambda row: row[:4])
    distinct = []
    distinct_windows = {}
    for candidate in candidates:
        _, path, start, end, *_ = candidate
        windows = distinct_windows.setdefault(path, [])
        if any(start < prior_end and prior_start < end for prior_start, prior_end in windows):
            continue
        distinct.append(candidate)
        windows.append((start, end))
    selected = distinct[:1]
    for role in ("definition", "caller", "test"):
        support = next((row for row in distinct if row[4].role == role and row[0] <= distinct[0][0] + 14), None)
        if support is not None and support not in selected:
            selected.append(support)
    max_excerpts = _pkg().MAX_EXCERPTS
    selected.extend(row for row in distinct[:max_excerpts] if row not in selected)
    sources = []
    for _, path, start, end, match, revision, lines in selected[:max_excerpts]:
        namespace = f"A{analysis_id}" if analysis_id is not None else revision.removeprefix("sha256:")
        kind = {"test": "project_test", "caller": "project_caller",
                "documentation": "project_documentation"}.get(match.role, "project_code")
        provenance = "repository_documentation" if match.role == "documentation" else "repository_observation"
        sources.append(_source(kind, f"P{project_id}:{namespace}:{path}:{start + 1}",
                               f"{path}:{start + 1}-{end}", "\n".join(lines[start:end]), provenance,
                               revision=revision, path=path, line_start=start + 1, line_end=end,
                               symbol=match.symbol))
    return sources, len(distinct) > max_excerpts


def _search_gaps(project_id, sources, limits, scope, revision=None):
    gaps = []
    has_code = any(item["provenance"] == "repository_observation" for item in sources)
    if not has_code:
        gaps.append(_gap(project_id, "no-matches", f"{scope}中未找到足以支持本题的源码摘录。", revision))
    if limits:
        gaps.append(_gap(project_id, "search-limits", scope + "检索范围有限（" + "、".join(sorted(limits)) + "）。",
                         revision))
    if has_code:
        for kind, label in (("project_test", "测试"), ("project_caller", "上游调用")):
            if not any(item["kind"] == kind for item in sources):
                gaps.append(_gap(project_id, kind, f"{scope}未找到与本题匹配的{label}摘录。", revision))
        gaps.append(_gap(project_id, "static-search", f"{scope}仅作静态检索，间接调用和运行结果未验证。", revision))
    return gaps


def _local_sources(root, project_id, search, hints):
    if not search:
        return [_gap(project_id, "no-search-terms", "提问缺少可用于定位源码的术语、标识符或路径。")]
    files, limits = _pkg()._read_checkout(root, search, hints)
    sources, exceeds_limit = _select_sources(project_id, files, search)
    if exceeds_limit:
        limits.add("达到摘录上限")
    return sources + _search_gaps(project_id, sources, limits, "绑定目录")


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _revision(value):
    return value.lower() if isinstance(value, str) and _REVISION.fullmatch(value) else None


def _snapshot_matches(analysis, project, snapshot, revision):
    versions = (snapshot.get("source_revision"), getattr(analysis, "target_sha", None))
    provenance = _mapping(snapshot.get("provenance"))
    return (all(value is None or (revision is not None and _revision(value) == revision) for value in versions)
            and _same_project(provenance, project))


def _same_project(record, project):
    expected = {"workspace_id": getattr(project, "workspace_id", None), "project_id": project.id}
    return all(key not in record or (type(record[key]) is int and record[key] == identifier)
               for key, identifier in expected.items())


def _analysis_context(project, analysis, has_checkout, search):
    if analysis is None:
        return [_gap(project.id, "no-analysis", "没有已完成并保存的项目分析。")], set()
    revision = _revision(analysis.source_revision)
    baseline = getattr(project, "last_seen_sha", None)
    stale = analysis.generation != project.generation or (
        baseline and revision and _revision(baseline) != revision
    )
    sources = []
    if stale:
        sources.append(_gap(project.id, "stale-analysis", "Stored analysis is stale relative to the recorded project version.",
                            revision))
    elif not revision or not baseline:
        sources.append(_gap(project.id, "unknown-analysis-version", "无法核实已保存分析与当前仓库版本的一致性。", revision))
    if has_checkout and not stale and revision:
        sources.append(_gap(project.id, "checkout-version", "已保存分析使用仓库提交号；绑定目录使用文件哈希，两者的一致性未验证。",
                            revision))

    report = _mapping(analysis.report)
    snapshot = _mapping(analysis.snapshot)
    if not _snapshot_matches(analysis, project, snapshot, revision):
        sources.append(_gap(project.id, "analysis-mismatch", "已保存分析的来源版本或项目身份不一致。", revision))
        return sources, set()
    coverage = _mapping(snapshot.get("coverage")) or _mapping(report.get("coverage"))
    if analysis.coverage_status != "COMPLETE" or coverage.get("tree_truncated"):
        sources.append(_gap(project.id, "analysis-coverage", "已保存分析的覆盖范围不完整或未经核实。", revision))
    missing = []
    for field in ("unread_files", "truncated_files", "failed_files", "unread_paths",
                  "truncated_paths", "failed_paths", "deferred_paths"):
        values = coverage.get(field)
        if isinstance(values, list) and values:
            paths = [path for path in values[:20] if _allowed_path(path)][:3]
            detail = f" ({', '.join(paths)})" if paths else ""
            missing.append(f"{len(values)} {field.replace('_', ' ')}{detail}")
    if missing:
        sources.append(_gap(project.id, "analysis-omissions", "Stored analysis lists " + " · ".join(missing) + ".", revision))

    hints = set()
    for field in ("architecture", "issues"):
        entries = report.get(field)
        for entry in entries[:20] if isinstance(entries, list) else []:
            citations = _mapping(entry).get("citations")
            for cite in citations[:10] if isinstance(citations, list) else []:
                path = _mapping(cite).get("path")
                if _allowed_path(path):
                    hints.add(path)
    unknowns = report.get("unknowns")
    if isinstance(unknowns, list):
        notes = [_redact(note[:500]) for note in unknowns[:4] if isinstance(note, str) and note[:500].strip()]
        if notes:
            sources.append(_gap(project.id, "analysis-unknowns", "已保存分析的限制：\n" + "\n".join(notes), revision))
    summary = report.get("summary")
    if revision and not stale and isinstance(summary, str) and search.score(summary[:1200]):
        sources.append(_source("project_analysis", analysis.id, "已保存的项目分析",
                               _redact(summary[:1200]), "project_report", revision=revision))
    return sources, hints if not stale and revision else set()


def _snapshot_files(analysis, project, search):
    limits = set()
    if not analysis or analysis.generation != project.generation:
        return {}, limits
    revision = _revision(analysis.source_revision)
    baseline = getattr(project, "last_seen_sha", None)
    if not revision or (baseline and _revision(baseline) != revision):
        return {}, limits
    snapshot = _mapping(analysis.snapshot)
    if not _snapshot_matches(analysis, project, snapshot, revision):
        return {}, {"快照与分析版本或项目身份不一致"}
    records = snapshot.get("files")
    if not isinstance(records, list):
        return {}, limits
    registry = snapshot.get("source_registry")
    legacy = (
        snapshot.get("schema_version") == 1 and _revision(snapshot.get("source_revision")) == revision
        and getattr(analysis, "pipeline_version", "legacy") == "legacy" and registry is None
    )

    max_file_bytes = _pkg().MAX_FILE_BYTES
    max_total_bytes = _pkg().MAX_TOTAL_BYTES
    max_snapshot_records = _pkg().MAX_SNAPSHOT_RECORDS
    max_snapshot_files = _pkg().MAX_SNAPSHOT_FILES
    chosen = []
    for record in records[:max_snapshot_records]:
        record = _mapping(record)
        path = record.get("path")
        if _allowed_path(path) and (not search.paths or search.named_path(path)):
            raw_content = record.get("content")
            content_hit = (
                isinstance(raw_content, str)
                and len(raw_content) <= max_file_bytes
                and record.get("truncated", False) is False
                and search.might_match(raw_content)
            )
            chosen.append((-search.path_rank(path), not content_hit, path, record))
    if len(records) > max_snapshot_records or len(chosen) > max_snapshot_files:
        limits.add("达到文件候选上限")
    counts = Counter(path for _, _, path, _ in chosen)

    files = {}
    remaining = max_total_bytes
    for _, _, path, record in sorted(chosen, key=lambda item: item[:3])[:max_snapshot_files]:
        expected_hash = record.get("content_sha256")
        record_revision = _revision(record.get("source_revision"))
        if legacy and "source_revision" not in record and "content_sha256" not in record:
            expected_hash, record_revision = record.get("sha256"), revision
        value = record.get("content")
        if (counts[path] != 1 or record.get("truncated", False) is not False or record_revision != revision
                or not isinstance(expected_hash, str) or len(expected_hash) != 64
                or not isinstance(value, str) or len(value) > max_file_bytes
                or not _same_project(record, project)):
            limits.add("存在未完整保存或不可验证的记录")
            continue
        try:
            raw = value.encode("utf-8")
        except UnicodeError:
            limits.add("存在无效文本记录")
            continue
        if len(raw) > min(max_file_bytes, remaining):
            limits.add("达到源码字节上限")
            continue
        remaining -= len(raw)
        source_id = record.get("source_id")
        if (registry is not None and (
                not isinstance(registry, dict) or not isinstance(source_id, str)
                or len(source_id) > 128 or registry.get(source_id) != record)):
            limits.add("快照记录与来源登记不一致")
            continue
        if hashlib.sha256(raw).hexdigest() != expected_hash:
            limits.add("存在内容哈希不匹配的记录")
            continue
        if not search.might_match(value):
            continue
        lines = _source_lines(value, limits)
        if lines:
            files[path] = (revision, lines)
    return files, limits


def snapshot_excerpts(analysis, project, terms):
    """Return revision-pinned excerpts from the existing direct search entry point."""
    search = Search.from_question(" ".join(terms))
    if not search:
        return []
    files, _ = _snapshot_files(analysis, project, search)
    return _select_sources(project.id, files, search, analysis.id)[0] if files else []


def _is_edge_deep_card_project(project) -> bool:
    meta = project.meta if isinstance(getattr(project, "meta", None), dict) else {}
    return bool(
        meta.get("source_kind") == "edge_wss_deep_card"
        or meta.get("fetch_mode") == "edge_wss_deep"
        or meta.get("kind") == "local_edge"
        or meta.get("latest_card_id")
    )


async def collect_project_evidence(session, workspace_id, skill_ids, project_id, question, *, online_wss: bool = False):
    """Collect scoped, revision-labeled sources and coverage gaps for a project turn."""
    if project_id is None:
        return []
    project = await session.scalar(select(Project).options(lazyload("*")).where(
        Project.id == project_id, Project.workspace_id == workspace_id, Project.archived_at.is_(None),
    ))
    if project is None:
        raise HTTPException(404, localized_message("errors.project_not_found"))

    analysis_query = select(ProjectAnalysis).where(
        ProjectAnalysis.workspace_id == workspace_id, ProjectAnalysis.project_id == project_id,
        or_((ProjectAnalysis.status == "SUCCESS") & (ProjectAnalysis.pipeline_version == "legacy"),
            ProjectAnalysis.report_status.in_(("VALID", "PARTIAL"))),
    ).order_by((ProjectAnalysis.generation == project.generation).desc())
    if project.last_seen_sha:
        analysis_query = analysis_query.order_by(
            (func.lower(ProjectAnalysis.source_revision) == project.last_seen_sha.lower()).desc().nulls_last())
    if project.latest_valid_analysis_id is not None:
        analysis_query = analysis_query.order_by(
            (ProjectAnalysis.id == project.latest_valid_analysis_id).desc())
    analysis = await session.scalar(analysis_query.order_by(ProjectAnalysis.id.desc()).limit(1))

    skills = []
    if skill_ids:
        rows = await session.execute(select(Skill.key, Skill.name).where(Skill.id.in_(skill_ids[:32])))
        skills = [value for row in rows for value in row]
    search = Search.from_question(question or "", skills)
    root = await asyncio.to_thread(_checkout, workspace_id, project_id)
    is_edge_project = _is_edge_deep_card_project(project)
    if root is None and is_edge_project and analysis is None:
        context, hints = [], set()
        if online_wss:
            records = []
        else:
            records = [
                _gap(
                    project_id,
                    "edge-offline",
                    "该项目为本机授权仓库（已有脱敏项目档案），但本地电脑当前离线，本次无法读取实时源码；"
                    "请在本机终端运行 `interviewbuddy daemon start` 后重试。",
                    _revision(getattr(project, "last_commit_sha", None)),
                )
            ]
    else:
        context, hints = _analysis_context(project, analysis, root is not None, search)

        if root is not None:
            records = await asyncio.to_thread(_local_sources, root, project_id, search, hints)
        elif search:
            records = await asyncio.to_thread(_snapshot_sources, project, analysis, search)
        else:
            records = [_gap(project_id, "no-search-terms", "提问缺少可用于定位源码的术语、标识符或路径。")]
        if root is None and not (is_edge_project and online_wss):
            scope = "已保存分析的固定版本"
            records.append(_gap(project_id, "no-checkout", f"未绑定本地目录。本次检索范围为{scope}，未读取仓库最新改动。"))

    # Group the profile so a full set of fields uses one material slot. It remains
    # a user statement even alongside source code and reports.
    fields = [f"{PROFILE_LABELS[key]}：{_redact(value[:750])[:250]}"
              for key, value in project_profile(project).items() if value]
    profile = [_source("project_profile", project.id, "项目资料", "\n".join(fields), "user_statement")] if fields else []
    return records + profile + context


def _snapshot_sources(project, analysis, search):
    files, limits = _snapshot_files(analysis, project, search)
    sources, exceeds_limit = _select_sources(project.id, files, search, analysis.id) if files else ([], False)
    if exceeds_limit:
        limits.add("达到摘录上限")
    revision = _revision(analysis.source_revision) if analysis is not None else None
    return sources + _search_gaps(project.id, sources, limits, "已保存快照", revision)
