"""Deterministic curriculum drift detection, verbatim re-anchoring, section merging, and privacy sanitization."""
from __future__ import annotations

from copy import deepcopy
from difflib import SequenceMatcher
import json
from pathlib import Path
import re
import subprocess
from typing import Any

from codekit.curriculum_blocks import (
    LINE_RANGE_RE,
    SKIP_MIRROR_PREFIXES,
    is_int,
    parse_markdown_blocks,
)
from codekit.skeletons import extract_file_skeleton
from codekit.sources import is_safe_source_path, redact_source, redact_value

REDACTED_WALKTHROUGH_MARKER = "[LOCAL_SOURCE_REDACTED_BY_PRIVACY_POLICY]"
HYDRATE_FROM_DISK_MARKER = "__HYDRATE_FROM_DISK__"
_TOKEN_KEYWORDS_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}|[\u4e00-\u9fff]{2,}")


def read_lines_cached(target: Path, cache: dict[Path, list[str]]) -> list[str]:
    if target not in cache:
        cache[target] = target.read_text(encoding="utf-8", errors="replace").splitlines()
    return cache[target]


def norm_code_line(line: str) -> str:
    return " ".join(line.strip().split())


def meaningful_code_lines(lines: list[str]) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    for idx, ln in enumerate(lines):
        s = norm_code_line(ln)
        if not s or s == "..." or s.startswith(("#", "//", "--", "/*", "*/", "* ")):
            continue
        out.append((idx, s))
    return out


def code_line_matches(code_line: str, src_line: str) -> bool:
    if not src_line:
        return False
    if code_line == src_line:
        return True
    return (len(code_line) >= 12 and code_line in src_line) or (len(src_line) >= 12 and src_line in code_line)


def find_best_code_window(code_lines: list[str], src_lines: list[str]) -> tuple[int | None, float]:
    """Locate the best 1-based start line in `src_lines` for `code_lines`."""
    meaningful = meaningful_code_lines(code_lines)
    if not meaningful or not src_lines:
        return None, 0.0
    first_offset, first_norm = meaningful[0]
    code_only = [s for _, s in meaningful]
    n_raw = len(code_lines)
    candidates: list[int] = []
    for idx, raw in enumerate(src_lines):
        if code_line_matches(first_norm, norm_code_line(raw)):
            cand = max(1, idx + 1 - first_offset)
            if cand not in candidates:
                candidates.append(cand)
    if not candidates and len(meaningful) > 1:
        sec_offset, sec_norm = meaningful[1]
        for idx, raw in enumerate(src_lines):
            if code_line_matches(sec_norm, norm_code_line(raw)):
                cand = max(1, idx + 1 - sec_offset)
                if cand not in candidates:
                    candidates.append(cand)
    best_line: int | None = None
    best_score = 0.0
    for cand in candidates[:40]:
        win = src_lines[cand - 1 : min(len(src_lines), cand - 1 + n_raw + 2)]
        win_norm = [norm_code_line(x) for x in win]
        hit = sum(1 for c in code_only if any(code_line_matches(c, w) for w in win_norm)) / len(code_only)
        win_code = [s for _, s in meaningful_code_lines(win)]
        seq = SequenceMatcher(None, "\n".join(code_only), "\n".join(win_code)).ratio()
        score = 0.55 * hit + 0.45 * seq
        if score > best_score:
            best_score = score
            best_line = cand
    return best_line, best_score


def _shift_line_range(spec: str, delta: int) -> str:
    m = LINE_RANGE_RE.match((spec or "").strip())
    if not m:
        return spec
    a = max(1, int(m.group(1)) + delta)
    if m.group(2):
        b = max(a, int(m.group(2)) + delta)
        return f"{a}-{b}"
    return str(a)


def resolve_safe_repo_file(repo_root: Path, path_str: str) -> Path | None:
    """Resolve `path_str` strictly inside `repo_root`, rejecting traversal, symlinks outside root, and secret files."""
    raw = (path_str or "").strip().replace("\\", "/")
    if not raw or raw.startswith("/") or (len(raw) >= 2 and raw[1] == ":"):
        return None
    if ".." in Path(raw).parts:
        return None
    if not is_safe_source_path(raw):
        return None
    resolved_root = repo_root.resolve()
    target = (resolved_root / raw).resolve()
    try:
        target.relative_to(resolved_root)
    except ValueError:
        return None
    return target if target.is_file() else None


def auto_reanchor_code_walkthroughs(
    lesson: dict[str, Any],
    repo_root: Path | str | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Deterministically re-anchor shifted `code-walkthrough` line numbers & verbatim slices from disk."""
    out = deepcopy(lesson)
    if repo_root is None:
        return out, []
    root = Path(repo_root).resolve()
    parsed = parse_markdown_blocks(str(out.get("body_markdown") or ""))
    lines = list(parsed["lines"])
    file_cache: dict[Path, list[str]] = {}
    adjustments: list[dict[str, Any]] = []

    for blk in reversed(parsed["blocks"]):
        if blk["kind"] != "code-walkthrough":
            continue
        obj = deepcopy(blk["obj"])
        code_ref = obj.get("code_ref")
        if not isinstance(code_ref, dict):
            continue
        path_str = str(code_ref.get("path") or "").strip()
        if not path_str or path_str.startswith(SKIP_MIRROR_PREFIXES):
            continue
        target = resolve_safe_repo_file(root, path_str)
        if target is None:
            continue
        code = obj.get("code")
        src_lines = read_lines_cached(target, file_cache)
        total_lines = len(src_lines)
        if not isinstance(code, str) or not code.strip() or HYDRATE_FROM_DISK_MARKER in code:
            ref_sl = obj.get("start_line") if is_int(obj.get("start_line")) else code_ref.get("start_line")
            ref_el = code_ref.get("end_line")
            if not is_int(ref_sl) or ref_sl < 1 or ref_sl > total_lines:
                continue
            end_l = ref_el if (is_int(ref_el) and ref_el >= ref_sl) else min(total_lines, ref_sl + 39)
            end_l = min(total_lines, max(ref_sl + 5, min(end_l, ref_sl + 79)))
            verbatim = "\n".join(redact_source(ln) for ln in src_lines[ref_sl - 1 : end_l])
            obj["start_line"] = ref_sl
            obj["code"] = verbatim
            code_ref["start_line"] = ref_sl
            code_ref["end_line"] = end_l
            fstart, fend, marker = blk["fence_start_idx"], blk["fence_end_idx"], blk["fence_marker"]
            replacement = [f"{marker}code-walkthrough", *json.dumps(obj, ensure_ascii=False, indent=2).splitlines(), marker]
            lines[fstart : fend + 1] = replacement
            adjustments.append({"path": path_str, "old_start": ref_sl, "new_start": ref_sl, "end_line": end_l, "hydrated": True})
            continue
        raw_lines = code.splitlines()
        best_start, score = find_best_code_window(raw_lines, src_lines)
        if best_start is None or score < 0.80:
            continue
        old_start = obj.get("start_line") if is_int(obj.get("start_line")) else code_ref.get("start_line")
        delta = (best_start - old_start) if is_int(old_start) else 0
        end_line = min(total_lines, best_start + len(raw_lines) - 1)
        verbatim = "\n".join(redact_source(ln) for ln in src_lines[best_start - 1 : end_line])
        if (
            obj.get("start_line") == best_start
            and code_ref.get("start_line") == best_start
            and code_ref.get("end_line") == end_line
            and verbatim == code
        ):
            continue
        obj["start_line"] = best_start
        obj["code"] = verbatim
        code_ref["start_line"] = best_start
        code_ref["end_line"] = end_line
        if delta != 0 and isinstance(obj.get("annotations"), list):
            for ann in obj["annotations"]:
                if isinstance(ann, dict) and isinstance(ann.get("lines"), str):
                    ann["lines"] = _shift_line_range(ann["lines"], delta)
        fstart, fend, marker = blk["fence_start_idx"], blk["fence_end_idx"], blk["fence_marker"]
        replacement = [f"{marker}code-walkthrough", *json.dumps(obj, ensure_ascii=False, indent=2).splitlines(), marker]
        lines[fstart : fend + 1] = replacement
        adjustments.append({
            "path": path_str,
            "old_start": old_start,
            "new_start": best_start,
            "end_line": end_line,
            "match_score": round(score, 3),
        })

    out["body_markdown"] = "\n".join(lines)
    return out, list(reversed(adjustments))


def merge_updated_sections(original_markdown: str, updated_sections_by_id: dict[str, str]) -> str:
    """Surgically replace only target H2 sections in `original_markdown`, preserving untouched text."""
    if not updated_sections_by_id:
        return original_markdown
    parsed = parse_markdown_blocks(original_markdown)
    lines = list(parsed["lines"])
    h2_secs = [s for s in parsed["sections"] if s["level"] == 2]
    for sec in reversed(h2_secs):
        sid = sec["section_id"]
        if sid not in updated_sections_by_id:
            continue
        replacement = (updated_sections_by_id[sid] or "").strip().replace("\r\n", "\n").splitlines()
        if not replacement:
            continue
        lines[sec["start_idx"] : sec["end_idx"]] = replacement + [""]
    return "\n".join(lines).strip() + "\n"


_PRESERVED_FENCE_KINDS = frozenset({
    "teaching-block", "code-walkthrough", "self-check", "micro-check", "mermaid", "math", "latex", "text", "plaintext", "",
})
_FENCE_OPEN_RE = re.compile(r"^\s*(`{3,}|~{3,})\s*([A-Za-z0-9_+-]*)(?:\s.*)?$")


def _redact_ordinary_code_fences(lines: list[str]) -> list[str]:
    """Replace raw source bodies in ordinary language fences (```python, ```ts, etc.) when disclosure is off."""
    out: list[str] = []
    i = 0
    n = len(lines)
    while i < n:
        m = _FENCE_OPEN_RE.match(lines[i])
        if not m:
            out.append(lines[i])
            i += 1
            continue
        marker, lang = m.group(1), m.group(2).lower()
        ch, ml = marker[0], len(marker)
        j = i + 1
        while j < n:
            s = lines[j].strip()
            if s.startswith(ch * ml) and set(s) == {ch}:
                break
            j += 1
        if j >= n or lang in _PRESERVED_FENCE_KINDS:
            out.extend(lines[i : min(j + 1, n)])
            i = j + 1
            continue
        out.append(lines[i])
        out.append(f"# {REDACTED_WALKTHROUGH_MARKER} ({lang} code omitted by workspace privacy policy)")
        out.append(lines[j])
        i = j + 1
    return out


_SOURCE_ANCHOR_DETAILS_RE = re.compile(
    r"<details\b[^>]*\bclass\s*=\s*['\"][^'\"]*\bsource-anchor\b[^'\"]*['\"][^>]*>[\s\S]*?</details\s*>",
    re.IGNORECASE,
)
_HARD_HTML_SECRET_RES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----", re.DOTALL), "[REDACTED]"),
    (
        re.compile(
            r"(?i)\b(?:sk-(?:ant-|proj-|svcacct-|live-|test-)?[a-z0-9_-]{16,}|"
            r"gh[pousr]_[a-z0-9]{16,}|github_pat_[a-z0-9_]{16,}|"
            r"AKIA[A-Z0-9]{16}|AIza[0-9A-Za-z_-]{20,}|LTAI[0-9A-Za-z]{12,24}|"
            r"cp_dev_live_[A-Za-z0-9_-]{16,})\b"
        ),
        "[REDACTED]",
    ),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9._-]{10,}\.[A-Za-z0-9._-]{10,}\b"), "[REDACTED]"),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]{16,}"), "Bearer [REDACTED]"),
    (re.compile(r"""(?i)([a-z][a-z0-9+.-]*://)[^\s/'"]+:[^\s/@'"]+@"""), r"\1[REDACTED]@"),
)
_SCRIPT_STYLE_SPLIT_RE = re.compile(r"(<(?:script|style)\b[^>]*>[\s\S]*?</(?:script|style)\s*>)", re.IGNORECASE)


def _sanitize_explorable_html_body(raw_html: str, *, source_disclosure_allowed: bool) -> str:
    """Scrub credentials across HTML (preserving JS/CSS syntax) and strip source anchors when disclosure is off."""
    html = raw_html or ""
    if not source_disclosure_allowed:
        html = _SOURCE_ANCHOR_DETAILS_RE.sub("", html)
    for pat, repl in _HARD_HTML_SECRET_RES:
        html = pat.sub(repl, html)
    parts = _SCRIPT_STYLE_SPLIT_RE.split(html)
    for idx in range(0, len(parts), 2):
        # Scrub prose/tags outside <script>/<style> with redact_source (preserves valid JS/CSS assignments).
        parts[idx] = redact_source(parts[idx])
    return "".join(parts)


def sanitize_lesson_for_cloud_policy(
    lesson: dict[str, Any],
    *,
    source_disclosure_allowed: bool,
) -> dict[str, Any]:
    """Scrub secrets structurally (never corrupting JSON fences); redact raw code when disclosure is off."""
    out = deepcopy(lesson)
    is_html = (
        str(out.get("content_format") or "").strip() == "html_explorable"
        or (bool(out.get("body_html")) and not out.get("body_markdown"))
    )
    if is_html:
        out.pop("body_markdown", None)
        out["content_format"] = "html_explorable"
        out["body_html"] = _sanitize_explorable_html_body(
            str(out.get("body_html") or ""),
            source_disclosure_allowed=source_disclosure_allowed,
        )
        out["title"] = redact_source(str(out.get("title") or ""))
        out["cards"] = redact_value(out.get("cards") or [])
        return out

    raw_body = str(out.get("body_markdown") or "")
    parsed = parse_markdown_blocks(raw_body)
    lines = list(parsed["lines"])

    for blk in reversed(parsed["blocks"]):
        kind = blk["kind"]
        if kind not in {"teaching-block", "code-walkthrough", "self-check"}:
            continue
        fstart, fend, marker = blk["fence_start_idx"], blk["fence_end_idx"], blk["fence_marker"]
        obj = redact_value(deepcopy(blk["obj"]))
        if not source_disclosure_allowed:
            if kind == "code-walkthrough":
                ref = obj.get("code_ref") if isinstance(obj.get("code_ref"), dict) else {}
                path_str = str(ref.get("path") or "local_repo")
                sym = str(ref.get("symbol") or "symbol")
                sl = obj.get("start_line") or ref.get("start_line") or 1
                el = ref.get("end_line") or sl
                obj["code"] = "\n".join([
                    f"# {REDACTED_WALKTHROUGH_MARKER}",
                    f"# File: {path_str} ({sym}) · L{sl}-L{el}",
                    "# Privacy policy: cloud source upload is disabled for this workspace.",
                    "# All annotations, architecture diagrams, and teaching insights are preserved.",
                    "# Connect your paired Edge Daemon and click '读本机源码讲透' in StudyPane",
                    "# to inspect the live local source lines on demand without uploading code.",
                ])
            elif kind == "teaching-block" and obj.get("type") == "code_block" and isinstance(obj.get("code"), str):
                obj["code"] = f"# {REDACTED_WALKTHROUGH_MARKER}\n# Source snippet omitted by workspace privacy policy."
        replacement = [f"{marker}{kind}", *json.dumps(obj, ensure_ascii=False, indent=2).splitlines(), marker]
        lines[fstart : fend + 1] = replacement

    if not source_disclosure_allowed:
        lines = _redact_ordinary_code_fences(lines)

    parsed_after = parse_markdown_blocks("\n".join(lines))
    json_mask = [False] * len(parsed_after["lines"])
    for blk in parsed_after["blocks"]:
        if blk["kind"] in {"teaching-block", "code-walkthrough", "self-check"}:
            for idx in range(blk["fence_start_idx"], min(len(json_mask), blk["fence_end_idx"] + 1)):
                json_mask[idx] = True
    scrubbed_lines = [
        ln if json_mask[i] else redact_source(ln)
        for i, ln in enumerate(parsed_after["lines"])
    ]
    out["body_markdown"] = "\n".join(scrubbed_lines)
    out["title"] = redact_source(str(out.get("title") or ""))
    out["cards"] = redact_value(out.get("cards") or [])
    return out


def build_task_pack_markdown(task_envelope: dict[str, Any]) -> str:
    """Build a self-contained copy-paste Task Pack for external chat apps (e.g., Doubao)."""
    from codekit.curriculum_consulting_prompts import (
        build_consulting_task_pack_markdown,
        is_consulting_personalization,
    )

    if is_consulting_personalization(task_envelope.get("personalization_packet")):
        return build_consulting_task_pack_markdown(task_envelope)
    topic = str(task_envelope.get("topic") or task_envelope.get("title") or "Untitled Lesson")
    mode = str(task_envelope.get("mode") or "create")
    ek = str(task_envelope.get("external_key") or "")
    pers = task_envelope.get("personalization_packet") or {}
    focus = task_envelope.get("focus_paths") or []
    instructions = str(task_envelope.get("user_instructions") or "").strip()
    lines = [
        f"# InterviewBuddy 精讲讲义生成任务包（Task #{task_envelope.get('task_id', '?')}）",
        "",
        f"- **模式**：`{mode}`",
        f"- **external_key**：`{ek}`",
        f"- **主题**：{topic}",
        f"- **关注代码/资料路径**：{', '.join(focus) if focus else '（自动探测）'}",
        f"- **附加要求**：{instructions or '无'}",
        "",
        "## 一、学习者个性化画像（必须自然融入讲义与追问）",
        "```json",
        json.dumps(pers, ensure_ascii=False, indent=2),
        "```",
        "",
        "## 二、输出格式严格要求（回贴到 InterviewBuddy 即可导入验真）",
        "请只输出一个合法 JSON 对象（`CurriculumLessonIn`），包含以下字段：",
        "`external_key`, `title`, `domain_id`, `topic_id`, `order_no`, `source_repo`, `body_markdown`, `cards`。",
        "- `body_markdown` 必须包含 ≥5 个带 `{#section_id}` 的 H2 章节，总字数 20,000–90,000 字符（上限 118,000）。",
        "- 必须包含：`diagram`, `analogy_card`, `formula_breakdown`, `step_stepper`, `table`, `chart`, `interactive_lab`（全离散组合覆盖或含 `default_outcome`+`default_metrics`）, ≥2 个 `micro_check`（含至少 1 个 `fill_blank`）, `interview_playbook`, `coach_retake_card`（含 `evidence_anchors`）, `mermaid`（节点含括号必须双引号且禁用 `<br/>`）, ≥2 个 `self-check`；源码讲义还需 ≥3 个逐字对齐磁盘的 `code-walkthrough`。",
        "- `cards` 需包含 12–16 张 SRS 卡片（覆盖 `concept`/`tradeoff`/`code_mechanism`/`failure_mode`/`metric`），更新模式必须保留全部原有 `external_card_key`。",
        "- 严禁出现废话套话（王炸/丝滑/深呼吸/定心丸/赋能闭环）或内部任务编号（A1/B2/Wave 1 等）。",
    ]
    existing = task_envelope.get("existing_lesson")
    if isinstance(existing, dict) and mode == "update":
        ex_sections = parse_markdown_blocks(str(existing.get("body_markdown") or ""))["sections"]
        ex_card_keys = [
            str(c.get("external_card_key"))
            for c in (existing.get("cards") or [])
            if isinstance(c, dict) and c.get("external_card_key")
        ]
        lines.extend([
            "",
            "## 三、既有讲义结构（增量更新必须保留所有原卡片 external_card_key 与未漂移章节）",
            f"- **原标题**：{existing.get('title') or topic}",
            "- **原有章节锚点**：" + (", ".join(f"`#{s.get('section_id', '')}` ({s.get('title', '')})" for s in ex_sections if s.get("level") == 2 and s.get("section_id")) or "无"),
            "- **必须保留的卡片 key**：" + (", ".join(f"`{k}`" for k in ex_card_keys) or "无"),
        ])
    return "\n".join(lines) + "\n"


def read_numbered_slice(repo_root: Path, rel_path: str, *, start_line: int = 1, max_lines: int = 180) -> dict[str, Any] | None:
    norm = rel_path.strip().replace("\\", "/").lstrip("/")
    if not is_safe_source_path(norm):
        return None
    target = (repo_root / norm).resolve()
    try:
        target.relative_to(repo_root.resolve())
    except ValueError:
        return None
    if not target.is_file():
        return None
    raw_lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    total = len(raw_lines)
    s = max(1, min(start_line, max(1, total)))
    e = min(total, s + max(10, min(max_lines, 240)) - 1)
    numbered = "\n".join(f"{i}: {redact_source(raw_lines[i - 1])}" for i in range(s, e + 1))
    skeleton = extract_file_skeleton("\n".join(raw_lines), norm, max_symbols=24, redact_fn=redact_source)
    return {
        "path": norm,
        "total_lines": total,
        "start_line": s,
        "end_line": e,
        "symbols": [
            {"name": sym.get("name"), "kind": sym.get("kind"), "start_line": sym.get("start_line"), "end_line": sym.get("end_line")}
            for sym in skeleton[:20]
        ],
        "numbered_code": numbered,
    }


def collect_repo_benchmarks(repo_root: Path, candidate_paths: list[str], topic: str) -> list[dict[str, Any]]:
    resolved_root = repo_root.resolve()
    bench_dir = resolved_root / "docs" / "benchmarks"
    paths: list[Path] = []
    for rel in candidate_paths[:4]:
        p = resolve_safe_repo_file(resolved_root, str(rel))
        if p is not None and p.suffix == ".json":
            paths.append(p)
    if not paths and bench_dir.is_dir():
        kws = {w.lower() for w in _TOKEN_KEYWORDS_RE.findall(topic)}
        scored: list[tuple[int, Path]] = []
        for p in sorted(bench_dir.glob("*.json"), reverse=True)[:40]:
            name_l = p.name.lower()
            scored.append((sum(1 for k in kws if len(k) >= 3 and k in name_l), p))
        scored.sort(key=lambda x: (-x[0], x[1].name))
        paths = [p for sc, p in scored if sc > 0][:2]
    out: list[dict[str, Any]] = []
    for p in paths[:3]:
        try:
            raw = json.loads(p.read_text(encoding="utf-8", errors="replace"))
            rel = p.resolve().relative_to(resolved_root).as_posix()
            summary = {k: v for k, v in raw.items() if k not in {"cases", "results", "records", "per_case"}} if isinstance(raw, dict) else {}
            safe_summary = redact_value(summary)
            out.append({"path": rel, "summary": json.loads(json.dumps(safe_summary, ensure_ascii=False)[:4000])})
        except Exception:
            continue
    return out


def list_git_changed_files(repo_root: Path, base_sha: str | None) -> list[str]:
    if not base_sha or not (repo_root / ".git").exists():
        return []
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "diff", "--name-only", f"{base_sha}..HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if proc.returncode == 0:
            return [ln.strip().replace("\\", "/") for ln in proc.stdout.splitlines() if ln.strip()]
    except (OSError, subprocess.SubprocessError):
        return []
    return []


__all__ = [
    "HYDRATE_FROM_DISK_MARKER",
    "REDACTED_WALKTHROUGH_MARKER",
    "auto_reanchor_code_walkthroughs",
    "build_task_pack_markdown",
    "code_line_matches",
    "collect_repo_benchmarks",
    "find_best_code_window",
    "list_git_changed_files",
    "meaningful_code_lines",
    "merge_updated_sections",
    "norm_code_line",
    "read_lines_cached",
    "read_numbered_slice",
    "sanitize_lesson_for_cloud_policy",
]
