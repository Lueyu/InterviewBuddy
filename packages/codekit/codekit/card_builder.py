"""Phase 1 fast & Phase 2 deep ProjectCard v1 builder enforcing excerpt, size, and secret redaction contracts."""
from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from codekit.answerability import evaluate_answerability, generate_adversarial_questions
from codekit.authorship import analyze_git_authorship
from codekit.card_validation import (
    MAX_CARD_BYTES,
    MAX_CARD_TOTAL_EXCERPT_LINES,
    MAX_EXCERPT_LINES,
    SCHEMA_VERSION,
    _detect_git_head,
    _fit_card_size,
    _language_from_path,
    _normalize_evidence,
    _scan_secret_patterns,
    _utc_now,
    validate_project_card_v1,
)
from codekit.consistency import detect_contradictions
from codekit.coverage import assess_coverage
from codekit.fast_repo import list_repo_safe_files
from codekit.sources import LocalRepoSourceProvider, is_safe_source_path, redact_value


def build_fast_card(
    repo_root: str | Path,
    *,
    card_id: str | None = None,
    author_email: str | None = None,
    author_name: str | None = None,
    dimensions: Sequence[str] | None = None,
    user_statements: Mapping[str, str] | None = None,
    resume_claims: Sequence[str | Mapping[str, Any]] | None = None,
    allow_excerpts: bool = False,
    index_db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Build deterministic Phase 1 zero-index ProjectCard v1 from safe `.gitignore`-aware tree & on-demand skeletons."""
    _ = index_db_path  # Deprecated no-op: zero SQLite index is created.
    root = Path(repo_root).resolve()
    commit_sha, branch = _detect_git_head(root)
    safe_entries, _ = list_repo_safe_files(root, max_depth=12)
    included_paths = [rel for rel, _path, _sz in safe_entries]
    safe_by_rel = {rel: path for rel, path, _sz in safe_entries}
    code_paths = [p for p in included_paths if _language_from_path(p) is not None and not p.startswith(".github/")]
    sample_paths = (code_paths or included_paths)[:16]
    provider = LocalRepoSourceProvider(root, allow_excerpts=allow_excerpts)

    modules_by_dir: dict[str, list[str]] = {}
    for rel in included_paths:
        parts = rel.split("/")
        mod_name = parts[0] if len(parts) > 1 else "root"
        modules_by_dir.setdefault(mod_name, []).append(rel)
    modules = [
        {"key": f"m_{name}", "name": name, "purpose": f"Files under {name}", "paths": paths[:50], "dependencies": []}
        for name, paths in sorted(modules_by_dir.items())[:20]
    ]

    skel_res = provider.read_skeletons(paths=sample_paths)
    symbols_sample: list[dict[str, Any]] = []
    for sk in skel_res.get("skeletons") or ():
        rel = str(sk.get("path") or "")
        for sym in sk.get("symbols") or ():
            ln = int(sym.get("line") or 1)
            symbols_sample.append(
                {
                    "path": rel,
                    "name": str(sym.get("name") or ""),
                    "kind": str(sym.get("kind") or "symbol"),
                    "line_start": ln,
                    "line_end": int(sym.get("end_line") or ln),
                }
            )
            if len(symbols_sample) >= 40:
                break
        if len(symbols_sample) >= 40:
            break

    weak_points: list[dict[str, Any]] = []
    claims: list[dict[str, Any]] = []
    for idx, sym in enumerate(symbols_sample[:15]):
        ev_list = _normalize_evidence(
            root,
            [{"path": sym["path"], "line_start": sym["line_start"], "line_end": sym["line_end"]}],
            allow_excerpts=allow_excerpts,
        )
        claims.append(
            {
                "id": f"fast_{idx}",
                "title": f"{sym['kind']} {sym['name']}",
                "text": f"Defined in {sym['path']}:{sym['line_start']}-{sym['line_end']}.",
                "kind": "CODE_OBSERVED",
                "citations": ev_list,
            }
        )
        if idx < 8:
            weak_points.append(
                {
                    "claim": f"{sym['path']} 第 {sym['line_start']} 行定义了 {sym['name']}",
                    "kind": "CODE_OBSERVED",
                    "followups": [f"请结合 {sym['path']} 说明 `{sym['name']}` 的边界条件、错误处理与扩展性。"],
                    "evidence": ev_list,
                    "provenance": "repository_observation",
                }
            )

    authorship = analyze_git_authorship(root, author_email=author_email, author_name=author_name)
    cov = assess_coverage(
        modules=modules,
        claims=claims,
        weak_points=weak_points,
        user_statements=user_statements,
        dimensions=dimensions,
        indexed_paths=included_paths,
    )
    questions = generate_adversarial_questions(repo_name=root.name, modules=modules, claims=claims, coverage=cov)
    ans = evaluate_answerability(questions, claims=claims, weak_points=weak_points, user_statements=user_statements)
    risks = detect_contradictions(
        resume_claims_or_statements=resume_claims,
        claims=claims,
        index_stats={"indexed_paths": included_paths},
        authorship=authorship,
    )
    langs = sorted({lang for p in included_paths if (lang := _language_from_path(p))})
    sample_texts: list[str] = []
    for rel in sample_paths:
        full = safe_by_rel.get(rel)
        if full is None:
            continue
        try:
            if full.is_file() and full.stat().st_size <= 65_536:
                sample_texts.append(full.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            continue
    secret_count, patterns_matched = _scan_secret_patterns(sample_texts)
    resolved_id = card_id or ("card_" + hashlib.sha256(f"{root.name}:{commit_sha}".encode()).hexdigest()[:16])
    max_ex_lines = 0
    if allow_excerpts:
        for wp in weak_points:
            for ev in wp["evidence"]:
                if ev.get("excerpt"):
                    max_ex_lines = max(max_ex_lines, len(ev["excerpt"].splitlines()))

    card: dict[str, Any] = redact_value(
        {
            "card_id": resolved_id,
            "schema_version": SCHEMA_VERSION,
            "phase": "fast",
            "generated_at": _utc_now(),
            "repo": {
                "name": root.name,
                "commit_sha": commit_sha,
                "branch": branch,
                "languages": langs,
                "file_count": len(included_paths),
                "symbol_count": len(symbols_sample),
            },
            "summary": f"Fast zero-index local scan of {root.name} at {commit_sha[:12]} ({len(included_paths)} files, {len(symbols_sample)} symbols).",
            "modules": modules,
            "decisions": [],
            "weak_points": weak_points,
            "coverage": cov,
            "answerability": ans,
            "authorship": authorship,
            "risks": risks,
            "narratives": None,
            "redaction_report": {
                "secrets_redacted_count": secret_count,
                "patterns_matched": patterns_matched,
                "excerpts_included": bool(allow_excerpts and max_ex_lines > 0),
                "max_excerpt_lines": min(MAX_EXCERPT_LINES, max_ex_lines),
                "byte_size": 1,
            },
            "provenance": "repository_observation",
        }
    )
    return validate_project_card_v1(_fit_card_size(card))


def build_deep_card(
    repo_root: str | Path,
    *,
    autopilot_report: Mapping[str, Any] | None = None,
    card_id: str | None = None,
    author_email: str | None = None,
    author_name: str | None = None,
    dimensions: Sequence[str] | None = None,
    user_statements: Mapping[str, str] | None = None,
    resume_claims: Sequence[str | Mapping[str, Any]] | None = None,
    allow_excerpts: bool = False,
    index_db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Build Phase 2 deep ProjectCard v1 combining full autopilot report with thoroughness checks."""
    root = Path(repo_root).resolve()
    rep = dict(autopilot_report or {})
    if not rep:
        return build_fast_card(
            repo_root,
            card_id=card_id,
            author_email=author_email,
            author_name=author_name,
            dimensions=dimensions,
            user_statements=user_statements,
            resume_claims=resume_claims,
            allow_excerpts=allow_excerpts,
            index_db_path=index_db_path,
        )

    commit_sha, branch = _detect_git_head(root)
    safe_entries, _ = list_repo_safe_files(root, max_depth=16)
    included_paths = [rel for rel, _path, _sz in safe_entries]
    modules_by_dir: dict[str, list[str]] = {}
    for rel in included_paths:
        parts = rel.split("/")
        mod_name = parts[0] if len(parts) > 1 else "root"
        modules_by_dir.setdefault(mod_name, []).append(rel)
    fallback_modules = [
        {"key": f"m_{name}", "name": name, "purpose": f"Files under {name}", "paths": paths[:50], "dependencies": []}
        for name, paths in sorted(modules_by_dir.items())[:20]
    ]
    langs = sorted({lang for p in included_paths if (lang := _language_from_path(p))})
    resolved_id = card_id or ("card_" + hashlib.sha256(f"{root.name}:{commit_sha}".encode()).hexdigest()[:16])
    authorship = analyze_git_authorship(root, author_email=author_email, author_name=author_name)
    fast = {
        "card_id": resolved_id,
        "schema_version": SCHEMA_VERSION,
        "phase": "deep",
        "generated_at": _utc_now(),
        "repo": {
            "name": root.name,
            "commit_sha": commit_sha,
            "branch": branch,
            "languages": langs,
            "file_count": len(included_paths),
            "symbol_count": 0,
        },
        "summary": f"Deep local scan of {root.name} at {commit_sha[:12]} ({len(included_paths)} files).",
        "modules": fallback_modules,
        "authorship": authorship,
        "redaction_report": {
            "secrets_redacted_count": 0,
            "patterns_matched": [],
            "excerpts_included": False,
            "max_excerpt_lines": 0,
            "byte_size": 1,
        },
        "provenance": "repository_observation",
    }

    raw_modules = rep.get("modules") if isinstance(rep.get("modules"), list) else ()
    sanitized_modules: list[dict[str, Any]] = []
    for idx, m in enumerate(raw_modules[:40]):
        if not isinstance(m, Mapping):
            continue
        m_name = str(m.get("name") or f"module_{idx + 1}").strip()[:200] or f"module_{idx + 1}"
        m_key = str(m.get("key") or m.get("module_key") or f"m_{idx + 1}").strip()[:64] or f"m_{idx + 1}"
        m_purpose = str(m.get("purpose") or "").strip()[:2000] or f"Core responsibilities of {m_name}"
        m_paths = [
            norm
            for p in (m.get("paths") if isinstance(m.get("paths"), list) else [])[:100]
            if (norm := str(p or "").replace("\\", "/").strip().lstrip("/")) and is_safe_source_path(norm)
        ]
        m_deps = [
            str(d).strip()[:64]
            for d in (m.get("dependencies") if isinstance(m.get("dependencies"), list) else [])[:100]
            if str(d or "").strip()
        ]
        sanitized_modules.append(
            {
                "key": m_key,
                "name": m_name,
                "purpose": m_purpose,
                "paths": m_paths,
                "dependencies": m_deps,
            }
        )
    modules = sanitized_modules or fast["modules"]

    claims = list(rep.get("claims") or ())
    decisions: list[dict[str, Any]] = []
    for c in claims:
        if c.get("kind") == "UNASSESSED":
            continue
        ev = _normalize_evidence(root, c.get("citations") or (), allow_excerpts=allow_excerpts)
        decisions.append(
            {
                "title": str(c.get("title") or "Architecture decision"),
                "rationale": str(c.get("text") or ""),
                "tradeoff": (c.get("technology") or {}).get("limitations") if isinstance(c.get("technology"), Mapping) else None,
                "citations": ev,
                "provenance": "repository_observation",
            }
        )
    if not decisions:
        for d in rep.get("decisions") or ():
            if not isinstance(d, Mapping):
                continue
            ev = _normalize_evidence(root, d.get("citations") or d.get("evidence") or (), allow_excerpts=allow_excerpts)
            decisions.append(
                {
                    "title": str(d.get("title") or "Architecture decision"),
                    "rationale": str(d.get("rationale") or d.get("text") or ""),
                    "tradeoff": str(d.get("tradeoff")) if d.get("tradeoff") else None,
                    "citations": ev,
                    "provenance": "repository_observation",
                }
            )

    weak_points: list[dict[str, Any]] = []
    for issue in rep.get("issues") or ():
        if not isinstance(issue, Mapping):
            continue
        ev = _normalize_evidence(root, issue.get("citations") or issue.get("evidence") or (), allow_excerpts=allow_excerpts)
        followups = [
            str(q)
            for q in (issue.get("interview_questions") or issue.get("followups") or ())
            if str(q).strip()
        ] or [
            f"针对问题「{issue.get('title', '')}」，你会如何验证与改进？"
        ]
        weak_points.append(
            {
                "claim": f"{issue.get('title', '')}: {issue.get('detail', '')}".strip(": "),
                "kind": "CODE_OBSERVED" if issue.get("status", "observed") == "observed" else "INFERRED",
                "followups": followups[:8],
                "evidence": ev,
                "provenance": "repository_observation",
            }
        )
    # A symbol index supplies navigation only. It cannot establish an observed issue.
    authorship = fast["authorship"]
    cov = assess_coverage(
        modules=modules,
        claims=claims,
        weak_points=weak_points,
        user_statements=user_statements,
        dimensions=dimensions,
        indexed_paths=included_paths,
    )
    questions = generate_adversarial_questions(
        repo_name=fast["repo"]["name"],
        modules=modules,
        claims=claims,
        decisions=decisions,
        coverage=cov,
    )
    ans = evaluate_answerability(questions, claims=claims, weak_points=weak_points, user_statements=user_statements)
    risks = detect_contradictions(
        resume_claims_or_statements=resume_claims,
        claims=claims,
        index_stats={"indexed_paths": included_paths},
        authorship=authorship,
    )
    max_ex_lines = 0
    if allow_excerpts:
        for group in (weak_points, decisions):
            key = "evidence" if group is weak_points else "citations"
            for entry in group:
                for ev in entry.get(key, []):
                    if ev.get("excerpt"):
                        max_ex_lines = max(max_ex_lines, len(ev["excerpt"].splitlines()))

    summary = str(rep.get("summary") or fast["summary"]).strip() or fast["summary"]
    narratives = rep.get("narratives")
    if not isinstance(narratives, Mapping):
        narratives = {
            "one_min": summary[:600],
            "three_min": None,
            "ten_min": None,
        }

    card = redact_value(
        {
            **fast,
            "phase": "deep",
            "generated_at": _utc_now(),
            "summary": summary,
            "modules": modules,
            "decisions": decisions[:80],
            "weak_points": weak_points[:100],
            "coverage": cov,
            "answerability": ans,
            "risks": risks[:60],
            "narratives": dict(narratives),
            "redaction_report": {
                **fast["redaction_report"],
                "excerpts_included": bool(allow_excerpts and max_ex_lines > 0),
                "max_excerpt_lines": min(MAX_EXCERPT_LINES, max_ex_lines),
                "byte_size": 1,
            },
        }
    )
    return validate_project_card_v1(_fit_card_size(card))


__all__ = [
    "MAX_CARD_BYTES",
    "MAX_CARD_TOTAL_EXCERPT_LINES",
    "MAX_EXCERPT_LINES",
    "SCHEMA_VERSION",
    "_detect_git_head",
    "_fit_card_size",
    "build_deep_card",
    "build_fast_card",
    "validate_project_card_v1",
]
