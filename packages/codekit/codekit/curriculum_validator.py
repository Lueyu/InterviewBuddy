"""Curriculum lesson validator & disk drift detector (<=500 lines, zero ORM/framework deps)."""
from __future__ import annotations

from difflib import SequenceMatcher
import json
from pathlib import Path
import re
from typing import Any, Literal

from codekit.curriculum_blocks import (
    BANNED_FLUFF,
    LINE_RANGE_RE,
    MAX_BODY_CHARS,
    SKIP_MIRROR_PREFIXES,
    VALID_ANNOT_TONES,
    VALID_CARD_KINDS,
    VALID_DIAGRAM_KINDS,
    VALID_REQUIRED_DIMS,
    VALID_TEACHING_TYPES,
    find_internal_code_leaks,
    is_int,
    non_empty_str,
    parse_markdown_blocks,
    validate_coach_retake_card,
    validate_interactive_lab,
    validate_jd_battleground_card,
    validate_mermaid_block,
    validate_micro_check,
)
from codekit.curriculum_tools import (
    REDACTED_WALKTHROUGH_MARKER,
    auto_reanchor_code_walkthroughs,
    build_task_pack_markdown,
    code_line_matches,
    find_best_code_window,
    list_git_changed_files,
    meaningful_code_lines,
    merge_updated_sections,
    norm_code_line,
    read_lines_cached,
    resolve_safe_repo_file,
    sanitize_lesson_for_cloud_policy,
)

URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
INLINE_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_./:-])(?P<prefix>(?:generic|squabble|huawei)/)?"
    r"(?P<path>(?:server|packages|packs|web|scripts|docs)/[A-Za-z0-9_./-]+\.(?:py|ts|tsx|go|rs|java|kt|sql))"
    r"(?::L?(?P<line>\d+)(?:[-–~]L?(?P<end_line>\d+))?)?"
)


def _check_code_ref(
    code_ref: dict[str, Any] | None,
    repo_root: Path | None,
    ctx: str,
    file_cache: dict[Path, list[str]],
) -> list[str]:
    if repo_root is None or not isinstance(code_ref, dict):
        return []
    path_str = str(code_ref.get("path") or "").strip()
    if not path_str or path_str.startswith(SKIP_MIRROR_PREFIXES):
        return []
    target = resolve_safe_repo_file(repo_root, path_str)
    if target is None:
        return [f"{ctx}: code_ref.path not found or blocked in repo -> {path_str}"]
    src_lines = read_lines_cached(target, file_cache)
    errs: list[str] = []
    for key in ("start_line", "end_line"):
        val = code_ref.get(key)
        if is_int(val) and (val < 1 or val > len(src_lines)):
            errs.append(f"{ctx}: code_ref.{key} {val} out of bounds (1..{len(src_lines)}) in {path_str}")
    return errs


def _check_walkthrough_against_disk(
    obj: dict[str, Any],
    repo_root: Path | None,
    ctx: str,
    file_cache: dict[Path, list[str]],
    *,
    allow_redacted_code: bool = False,
) -> list[str]:
    if repo_root is None:
        return []
    code_ref = obj.get("code_ref")
    if not isinstance(code_ref, dict):
        return []
    path_str = str(code_ref.get("path") or "").strip()
    if not path_str or path_str.startswith(SKIP_MIRROR_PREFIXES):
        return []
    target = resolve_safe_repo_file(repo_root, path_str)
    if target is None:
        return [f"{ctx}: code_ref.path not found or blocked in repo -> {path_str}"]

    src_lines = read_lines_cached(target, file_cache)
    total_lines = len(src_lines)
    obj_sl, ref_sl, ref_el = obj.get("start_line"), code_ref.get("start_line"), code_ref.get("end_line")
    errs: list[str] = []
    if is_int(ref_sl) and (ref_sl < 1 or ref_sl > total_lines):
        errs.append(f"{ctx}: code_ref.start_line {ref_sl} > file lines {total_lines} in {path_str}")
    if is_int(ref_el) and (ref_el < 1 or ref_el > total_lines):
        errs.append(f"{ctx}: code_ref.end_line {ref_el} > file lines {total_lines} in {path_str}")
    if is_int(obj_sl) and (obj_sl < 1 or obj_sl > total_lines):
        errs.append(f"{ctx}: start_line {obj_sl} > file lines {total_lines} in {path_str}")
        return errs
    if is_int(obj_sl) and is_int(ref_sl) and abs(obj_sl - ref_sl) > 3:
        errs.append(f"{ctx}: start_line {obj_sl} disagrees with code_ref.start_line {ref_sl} in {path_str}")

    code = obj.get("code")
    if allow_redacted_code and isinstance(code, str) and REDACTED_WALKTHROUGH_MARKER in code:
        return errs
    sl = obj_sl if is_int(obj_sl) else (ref_sl if is_int(ref_sl) else None)
    if sl is None or not isinstance(code, str) or not code.strip():
        return errs

    raw_lines = code.splitlines()
    meaningful = meaningful_code_lines(raw_lines)
    if not meaningful:
        return errs

    win_slice = src_lines[max(0, sl - 4) : min(total_lines, sl - 1 + len(raw_lines) + 15)]
    win_norm = [norm_code_line(x) for x in win_slice]
    win_code = [s for _, s in meaningful_code_lines(win_slice)]
    exact_slice = src_lines[max(0, sl - 1) : min(total_lines, sl - 1 + len(raw_lines))]
    exact_code = [s for _, s in meaningful_code_lines(exact_slice)]
    code_only = [s for _, s in meaningful]

    hit_ratio = sum(1 for c in code_only if any(code_line_matches(c, w) for w in win_norm)) / len(code_only)
    best_seq = max(
        SequenceMatcher(None, "\n".join(code_only), "\n".join(win_code)).ratio(),
        SequenceMatcher(None, "\n".join(code_only), "\n".join(exact_code)).ratio(),
    )
    hint_line, _ = find_best_code_window(raw_lines, src_lines)
    hint_suffix = f"; first code line appears near L{hint_line}" if hint_line else ""

    if hit_ratio < 0.75 and best_seq < 0.72:
        errs.append(
            f"{ctx}: code drift in {path_str}:L{sl} "
            f"(line_hit={hit_ratio:.2f} < 0.75, seq_ratio={best_seq:.2f} < 0.72{hint_suffix})"
        )
        return errs

    anchor_ok = any(
        any(
            code_line_matches(cand, norm_code_line(w))
            for w in src_lines[max(0, sl + offset - 4) : min(total_lines, sl + offset + 3)]
        )
        for offset, cand in meaningful[:2]
    )
    if not anchor_ok:
        errs.append(
            f"{ctx}: start_line drift in {path_str}:L{sl} "
            f"(leading code lines not found within ±3 lines of L{sl}{hint_suffix})"
        )
    return errs


def validate_curriculum_lesson(
    lesson: dict[str, Any],
    repo_root: Path | str | None = None,
    *,
    mode: Literal["repo_lesson", "concept_lesson", "capstone", "plan_doc"] = "repo_lesson",
    check_disk: bool = True,
    allow_redacted_code: bool = False,
) -> dict[str, Any]:
    """Deterministically validate a Study-Pane lesson dict against schema, blocks, and optional disk repo."""
    resolved_root = Path(repo_root).resolve() if (check_disk and repo_root is not None) else None
    file_cache: dict[Path, list[str]] = {}
    error_items: list[dict[str, Any]] = []
    ek = str(lesson.get("external_key") or "<missing>")

    def add_err(msg: str, *, section_id: str | None = None, line: int | None = None, kind: str = "validation", code_ref: dict[str, Any] | None = None) -> None:
        error_items.append({"message": msg, "section_id": section_id, "line": line, "kind": kind, "code_ref": code_ref})

    allowed_top = {"external_key", "title", "domain_id", "topic_id", "order_no", "source_repo", "body_markdown", "cards"}
    if extra_top := set(lesson.keys()) - allowed_top:
        add_err(f"{ek}: extra forbidden top-level keys {sorted(extra_top)}", kind="schema")
    for req in ("external_key", "title", "body_markdown"):
        if not non_empty_str(lesson.get(req)):
            add_err(f"{ek}: missing or empty `{req}`", kind="schema")

    title, body = str(lesson.get("title") or ""), str(lesson.get("body_markdown") or "")
    if len(title) > 160:
        add_err(f"{ek}: title exceeds 160 chars ({len(title)})", kind="schema")
    if title_leaks := find_internal_code_leaks(title):
        add_err(f"{ek}: title leaks internal code {title_leaks}", kind="leak")
    if len(ek) > 120:
        add_err(f"{ek}: external_key exceeds 120 chars", kind="schema")
    if len(body) > MAX_BODY_CHARS:
        add_err(f"{ek}: body_markdown exceeds {MAX_BODY_CHARS:,} chars ({len(body):,})", kind="length")
    if mode != "plan_doc" and len(body) < 8_000:
        add_err(f"{ek}: body_markdown too short ({len(body)} < 8000 chars)", kind="length")
    for bad in BANNED_FLUFF:
        if bad in body or bad in title:
            add_err(f"{ek}: banned fluff phrase {bad!r}", kind="fluff")

    parsed = parse_markdown_blocks(body)
    for pe in parsed["parse_errors"]:
        add_err(f"{ek}: {pe['message']}", section_id=pe["section_id"], line=pe["line"], kind=pe["kind"])

    if resolved_root is not None:
        seen_missing: set[str] = set()
        seen_oob: set[tuple[str, int]] = set()
        line_to_h2: dict[int, str] = {}
        for sec in parsed["sections"]:
            if sec.get("level") == 2 and sec.get("section_id"):
                s_line = int(sec["line"])
                e_line = max(s_line, int(sec.get("end_line") or s_line))
                for lno in range(s_line, e_line + 1):
                    line_to_h2[lno] = str(sec["section_id"])
        for ln_no, raw_line in enumerate(parsed["lines"], start=1):
            for m in INLINE_PATH_RE.finditer(URL_RE.sub(" ", raw_line)):
                if m.group("prefix"):
                    continue
                path_str = m.group("path")
                target = resolve_safe_repo_file(resolved_root, path_str)
                if target is None:
                    if path_str not in seen_missing:
                        seen_missing.add(path_str)
                        add_err(f"{ek}: L{ln_no} inline path not found or blocked in repo -> {path_str}", section_id=line_to_h2.get(ln_no), line=ln_no, kind="inline_path")
                    continue
                total_lines = len(read_lines_cached(target, file_cache))
                for grp in ("line", "end_line"):
                    if (val := m.group(grp)) is None:
                        continue
                    lnum = int(val)
                    if (lnum < 1 or lnum > total_lines) and (path_str, lnum) not in seen_oob:
                        seen_oob.add((path_str, lnum))
                        add_err(f"{ek}: L{ln_no} inline line out of bounds -> {path_str}:{lnum} (max {total_lines})", section_id=line_to_h2.get(ln_no), line=ln_no, kind="inline_line_oob")

    prose_leaks: dict[str, tuple[int, str | None]] = {}
    for pln, ptext, sec_id in parsed["prose_lines"]:
        for tok in find_internal_code_leaks(ptext):
            prose_leaks.setdefault(tok, (pln, sec_id))
    if prose_leaks:
        detail = ", ".join(f"{tok}@L{info[0]}" for tok, info in sorted(prose_leaks.items()))
        first_info = next(iter(prose_leaks.values()))
        add_err(f"{ek}: prose leaks internal code [{detail}]", section_id=first_info[1], line=first_info[0], kind="leak")

    h2_sections = [s for s in parsed["sections"] if s["level"] == 2]
    if mode == "capstone" and len(h2_sections) < 4:
        add_err(f"{ek}: capstone expected >=4 H2 sections, got {len(h2_sections)}", kind="structure")
    elif mode in {"repo_lesson", "concept_lesson"} and len(h2_sections) < 5:
        add_err(f"{ek}: expected >=5 H2 sections, got {len(h2_sections)}", kind="structure")

    tb_types: dict[str, int] = {}
    micro_check_fill_blank = cw_count = sc_count = mermaid_count = 0

    for blk in parsed["blocks"]:
        kind, ln, sec_id = blk["kind"], blk["line"], blk["section_id"]
        if kind == "mermaid":
            mermaid_count += 1
            for msg in validate_mermaid_block(blk["code"], ek, ln):
                add_err(msg, section_id=sec_id, line=ln, kind="mermaid")
            continue
        obj = blk["obj"]
        if kind == "teaching-block":
            t = obj.get("type")
            if t not in VALID_TEACHING_TYPES:
                add_err(f"{ek}: L{ln} invalid teaching-block type {t!r}", section_id=sec_id, line=ln, kind="teaching_block")
                continue
            tb_types[t] = tb_types.get(t, 0) + 1
            if not non_empty_str(obj.get("title")):
                add_err(f"{ek}: L{ln} teaching-block `{t}` missing title", section_id=sec_id, line=ln, kind="teaching_block")
            if not non_empty_str(obj.get("summary")):
                add_err(f"{ek}: L{ln} teaching-block `{t}` missing summary", section_id=sec_id, line=ln, kind="teaching_block")
            if tb_leaks := find_internal_code_leaks(json.dumps(obj, ensure_ascii=False)):
                add_err(f"{ek}: L{ln} teaching-block `{t}` leaks internal code {tb_leaks}", section_id=sec_id, line=ln, kind="leak")
            _validate_tb_fields(t, obj, ek, ln, sec_id, resolved_root, file_cache, add_err)
            if t == "micro_check":
                mk, merrs = validate_micro_check(obj, ek, ln)
                if mk == "fill_blank":
                    micro_check_fill_blank += 1
                for msg in merrs:
                    add_err(msg, section_id=sec_id, line=ln, kind="micro_check")
        elif kind == "code-walkthrough":
            cw_count += 1
            code = obj.get("code")
            if not isinstance(code, str) or len(code.strip().splitlines()) < 6:
                add_err(f"{ek}: L{ln} code-walkthrough code too short (<6 lines)", section_id=sec_id, line=ln, kind="code_walkthrough")
            if not is_int(obj.get("start_line")) or obj["start_line"] < 1:
                add_err(f"{ek}: L{ln} code-walkthrough missing valid int start_line", section_id=sec_id, line=ln, kind="code_walkthrough")
            for msg in _check_walkthrough_against_disk(obj, resolved_root, f"{ek}:L{ln}:code-walkthrough", file_cache, allow_redacted_code=allow_redacted_code):
                add_err(msg, section_id=sec_id, line=ln, kind="code_drift", code_ref=obj.get("code_ref"))
            cw_meta = {k: v for k, v in obj.items() if k != "code"}
            if cw_leaks := find_internal_code_leaks(json.dumps(cw_meta, ensure_ascii=False)):
                add_err(f"{ek}: L{ln} code-walkthrough metadata/annotations leak internal code {cw_leaks}", section_id=sec_id, line=ln, kind="leak")
            anns = obj.get("annotations") or []
            if len(anns) < 2:
                add_err(f"{ek}: L{ln} code-walkthrough needs >=2 annotations", section_id=sec_id, line=ln, kind="code_walkthrough")
            for ann in anns:
                if not isinstance(ann, dict):
                    add_err(f"{ek}: L{ln} annotation not an object", section_id=sec_id, line=ln, kind="code_walkthrough")
                    continue
                if not LINE_RANGE_RE.match(str(ann.get("lines") or "")):
                    add_err(f"{ek}: L{ln} invalid annotation lines {ann.get('lines')!r}", section_id=sec_id, line=ln, kind="code_walkthrough")
                if not ann.get("title") or not ann.get("body"):
                    add_err(f"{ek}: L{ln} annotation missing title/body", section_id=sec_id, line=ln, kind="code_walkthrough")
                if ann.get("tone") and ann["tone"] not in VALID_ANNOT_TONES:
                    add_err(f"{ek}: L{ln} invalid annotation tone {ann['tone']!r}", section_id=sec_id, line=ln, kind="code_walkthrough")
        elif kind == "self-check":
            sc_count += 1
            if not obj.get("prompt") or not obj.get("answer"):
                add_err(f"{ek}: L{ln} self-check missing prompt or answer", section_id=sec_id, line=ln, kind="self_check")
            if leaks := find_internal_code_leaks(json.dumps(obj, ensure_ascii=False)):
                add_err(f"{ek}: L{ln} self-check leaks internal code {leaks}", section_id=sec_id, line=ln, kind="leak")

    _check_required_counts(mode, ek, tb_types, micro_check_fill_blank, mermaid_count, cw_count, sc_count, add_err)
    cards = lesson.get("cards") or []
    _check_cards(mode, ek, cards, add_err)

    affected_sections = sorted({it["section_id"] for it in error_items if it.get("section_id")})
    return {
        "ok": len(error_items) == 0,
        "errors": [it["message"] for it in error_items],
        "error_items": error_items,
        "affected_section_ids": affected_sections,
        "stats": {
            "chars": len(body),
            "h2_sections": len(h2_sections),
            "total_sections": len(parsed["sections"]),
            "teaching_blocks": sum(tb_types.values()),
            "teaching_block_types": tb_types,
            "code_walkthroughs": cw_count,
            "self_checks": sc_count,
            "mermaid_blocks": mermaid_count,
            "cards": len(cards),
        },
    }


def _validate_tb_fields(t: str, obj: dict[str, Any], ek: str, ln: int, sec_id: str | None, resolved_root: Path | None, file_cache: dict[Path, list[str]], add_err: Any) -> None:
    if t == "diagram":
        dk = obj.get("kind")
        if dk not in VALID_DIAGRAM_KINDS:
            add_err(f"{ek}: L{ln} invalid diagram kind {dk!r}", section_id=sec_id, line=ln, kind="diagram")
        nodes, edges, layers = obj.get("nodes") or [], obj.get("edges") or [], obj.get("layers") or []
        if dk == "layered_architecture" and layers:
            for layer in layers:
                for nd in layer.get("nodes") or []:
                    for msg in _check_code_ref(nd.get("code_ref"), resolved_root, f"{ek}:L{ln}:layer_node", file_cache):
                        add_err(msg, section_id=sec_id, line=ln, kind="code_ref", code_ref=nd.get("code_ref"))
        else:
            if len(nodes) < 3:
                add_err(f"{ek}: L{ln} diagram needs >=3 nodes", section_id=sec_id, line=ln, kind="diagram")
            for e in edges:
                if not (isinstance(e, list) and len(e) >= 2 and is_int(e[0]) and is_int(e[1])):
                    add_err(f"{ek}: L{ln} invalid edge {e!r}", section_id=sec_id, line=ln, kind="diagram")
                elif not (0 <= e[0] < len(nodes) and 0 <= e[1] < len(nodes)):
                    add_err(f"{ek}: L{ln} edge index out of range {e!r} for {len(nodes)} nodes", section_id=sec_id, line=ln, kind="diagram")
            for nd in obj.get("node_details") or []:
                if isinstance(nd, dict):
                    for msg in _check_code_ref(nd.get("code_ref"), resolved_root, f"{ek}:L{ln}:diagram_node", file_cache):
                        add_err(msg, section_id=sec_id, line=ln, kind="code_ref", code_ref=nd.get("code_ref"))
    elif t == "analogy_card":
        for f in ("core_intuition", "analogy"):
            if not non_empty_str(obj.get(f)):
                add_err(f"{ek}: L{ln} analogy_card missing `{f}`", section_id=sec_id, line=ln, kind="analogy_card")
    elif t == "table":
        cols, rows = obj.get("columns") or [], obj.get("rows") or []
        if len(cols) < 2 or len(rows) < 2:
            add_err(f"{ek}: L{ln} table needs >=2 cols and >=2 rows", section_id=sec_id, line=ln, kind="table")
        for r_idx, r in enumerate(rows):
            if not isinstance(r, list) or len(r) != len(cols):
                add_err(f"{ek}: L{ln} table row {r_idx} len != {len(cols)}", section_id=sec_id, line=ln, kind="table")
        hr, hc = obj.get("highlight_row"), obj.get("highlight_col")
        if hr is not None and (not is_int(hr) or not (0 <= hr < len(rows))):
            add_err(f"{ek}: L{ln} table highlight_row {hr!r} out of bounds", section_id=sec_id, line=ln, kind="table")
        if hc is not None and (not is_int(hc) or not (0 <= hc < len(cols))):
            add_err(f"{ek}: L{ln} table highlight_col {hc!r} out of bounds", section_id=sec_id, line=ln, kind="table")
        raw_badges = obj.get("badges")
        if raw_badges is not None and not isinstance(raw_badges, list):
            add_err(f"{ek}: L{ln} table badges must be a list", section_id=sec_id, line=ln, kind="table")
        for bi, badge in enumerate(raw_badges if isinstance(raw_badges, list) else []):
            if not isinstance(badge, dict) or not is_int(badge.get("row")) or not is_int(badge.get("col")) or not (0 <= badge["row"] < len(rows) and 0 <= badge["col"] < len(cols)):
                add_err(f"{ek}: L{ln} table badges[{bi}] out of bounds", section_id=sec_id, line=ln, kind="table")
    elif t == "step_stepper":
        steps = obj.get("steps") or []
        if len(steps) < 3:
            add_err(f"{ek}: L{ln} step_stepper needs >=3 steps", section_id=sec_id, line=ln, kind="step_stepper")
        for st in steps:
            if not isinstance(st, dict) or not st.get("label") or not st.get("note"):
                add_err(f"{ek}: L{ln} step_stepper step missing label or note", section_id=sec_id, line=ln, kind="step_stepper")
    elif t == "formula_breakdown":
        if not obj.get("latex") or not (obj.get("terms") or []):
            add_err(f"{ek}: L{ln} formula_breakdown missing latex or terms", section_id=sec_id, line=ln, kind="formula_breakdown")
    elif t == "chart":
        if not obj.get("unit") or len(obj.get("points") or []) < 2:
            add_err(f"{ek}: L{ln} chart missing unit or >=2 points", section_id=sec_id, line=ln, kind="chart")
    elif t == "interview_playbook":
        if not obj.get("opening_pitch") or len(obj.get("answer_layers") or []) < 4:
            add_err(f"{ek}: L{ln} interview_playbook needs opening_pitch and >=4 answer_layers", section_id=sec_id, line=ln, kind="interview_playbook")
        if len(obj.get("red_flags") or []) < 2:
            add_err(f"{ek}: L{ln} interview_playbook needs >=2 red_flags", section_id=sec_id, line=ln, kind="interview_playbook")
    elif t == "mindmap":
        root, branches = obj.get("root"), obj.get("branches") or []
        if not isinstance(root, dict) or not non_empty_str(root.get("label")) or not isinstance(branches, list) or len(branches) < 2:
            add_err(f"{ek}: L{ln} mindmap missing root.label or >=2 branches", section_id=sec_id, line=ln, kind="mindmap")
        else:
            for bi, br in enumerate(branches):
                if not isinstance(br, dict) or not non_empty_str(br.get("label")):
                    add_err(f"{ek}: L{ln} mindmap branches[{bi}] missing label", section_id=sec_id, line=ln, kind="mindmap")
                elif "children" in br and br["children"] is not None and not isinstance(br["children"], list):
                    add_err(f"{ek}: L{ln} mindmap branches[{bi}].children must be a list", section_id=sec_id, line=ln, kind="mindmap")
    elif t == "interactive_lab":
        for msg in validate_interactive_lab(obj, ek, ln):
            add_err(msg, section_id=sec_id, line=ln, kind="interactive_lab")
    elif t == "coach_retake_card":
        for msg in validate_coach_retake_card(obj, ek, ln):
            add_err(msg, section_id=sec_id, line=ln, kind="coach_retake_card")
    elif t == "jd_battleground_card":
        for msg in validate_jd_battleground_card(obj, ek, ln):
            add_err(msg, section_id=sec_id, line=ln, kind="jd_battleground_card")


def _check_required_counts(mode: str, ek: str, tb_types: dict[str, int], fill_blank: int, mermaid_n: int, cw_n: int, sc_n: int, add_err: Any) -> None:
    if mode == "capstone":
        if (tb_types.get("interview_playbook", 0) + tb_types.get("jd_battleground_card", 0)) < 1:
            add_err(f"{ek}: capstone missing `interview_playbook` or `jd_battleground_card`", kind="missing_block")
        if tb_types.get("coach_retake_card", 0) < 1:
            add_err(f"{ek}: capstone missing `coach_retake_card` teaching-block", kind="missing_block")
        if sc_n < 2:
            add_err(f"{ek}: capstone expected >=2 `self-check` blocks, got {sc_n}", kind="missing_block")
    elif mode in {"repo_lesson", "concept_lesson"}:
        for req_tb in ("diagram", "analogy_card", "step_stepper", "table", "interview_playbook", "interactive_lab", "coach_retake_card", "formula_breakdown", "chart"):
            if tb_types.get(req_tb, 0) < 1:
                add_err(f"{ek}: missing `{req_tb}` teaching-block", kind="missing_block")
        if tb_types.get("micro_check", 0) < 2:
            add_err(f"{ek}: expected >=2 `micro_check` blocks, got {tb_types.get('micro_check', 0)}", kind="missing_block")
        if fill_blank < 1:
            add_err(f"{ek}: missing `micro_check` with `kind: \"fill_blank\"`", kind="missing_block")
        if mermaid_n < 1:
            add_err(f"{ek}: missing `mermaid` call-chain diagram", kind="missing_block")
        if mode == "repo_lesson" and cw_n < 3:
            add_err(f"{ek}: expected >=3 `code-walkthrough` blocks for repo_lesson, got {cw_n}", kind="missing_block")
        if sc_n < 2:
            add_err(f"{ek}: expected >=2 `self-check` blocks, got {sc_n}", kind="missing_block")


def _check_cards(mode: str, ek: str, cards: list[Any], add_err: Any) -> None:
    if mode == "capstone" and len(cards) < 8:
        add_err(f"{ek}: capstone expected >=8 SRS cards, got {len(cards)}", section_id="__cards__", kind="cards")
    elif mode in {"repo_lesson", "concept_lesson"} and len(cards) < 10:
        add_err(f"{ek}: expected >=10 SRS cards, got {len(cards)}", section_id="__cards__", kind="cards")
    if len(cards) > 40:
        add_err(f"{ek}: exceeds 40 cards limit ({len(cards)})", section_id="__cards__", kind="cards")
    seen_ckeys: set[str] = set()
    allowed_card = {"external_card_key", "question", "answer", "knowledge_point", "card_kind", "requires_dimensions"}
    for ci, card in enumerate(cards):
        if not isinstance(card, dict):
            add_err(f"{ek}: card[{ci}] is not an object", section_id="__cards__", kind="cards")
            continue
        if extra_c := set(card.keys()) - allowed_card:
            add_err(f"{ek}: card[{ci}] extra keys {sorted(extra_c)}", section_id="__cards__", kind="cards")
        ck = str(card.get("external_card_key") or "")
        if not ck or len(ck) > 120 or ck in seen_ckeys:
            add_err(f"{ek}: card[{ci}] invalid/duplicate external_card_key {ck!r}", section_id="__cards__", kind="cards")
        seen_ckeys.add(ck)
        if not card.get("question") or len(str(card["question"])) > 3000:
            add_err(f"{ek}: card[{ci}] invalid question length", section_id="__cards__", kind="cards")
        if not card.get("answer") or len(str(card["answer"])) > 8000:
            add_err(f"{ek}: card[{ci}] invalid answer length", section_id="__cards__", kind="cards")
        if not card.get("knowledge_point") or len(str(card["knowledge_point"])) > 180:
            add_err(f"{ek}: card[{ci}] invalid knowledge_point length", section_id="__cards__", kind="cards")
        if card.get("card_kind") not in VALID_CARD_KINDS:
            add_err(f"{ek}: card[{ci}] invalid card_kind {card.get('card_kind')!r}", section_id="__cards__", kind="cards")
        for d in card.get("requires_dimensions") or []:
            if d not in VALID_REQUIRED_DIMS:
                add_err(f"{ek}: card[{ci}] unknown requires_dimensions {d!r}", section_id="__cards__", kind="cards")
        if leaks := find_internal_code_leaks(" ".join(str(card.get(k, "")) for k in ("question", "answer", "knowledge_point"))):
            add_err(f"{ek}: card[{ci}] leaks internal code {leaks}", section_id="__cards__", kind="leak")


def detect_lesson_drift(
    lesson: dict[str, Any],
    repo_root: Path | str,
    *,
    base_sha: str | None = None,
) -> dict[str, Any]:
    """Identify drifted sections, changed files, and broken refs for surgical incremental update."""
    root = Path(repo_root).resolve()
    val = validate_curriculum_lesson(lesson, root, mode="repo_lesson", check_disk=True)
    parsed = parse_markdown_blocks(str(lesson.get("body_markdown") or ""))
    referenced_paths: dict[str, set[str]] = {}
    for blk in parsed["blocks"]:
        sec_id = blk.get("section_id") or ""
        obj = blk.get("obj")
        if not isinstance(obj, dict):
            continue
        refs: list[dict[str, Any]] = []
        if isinstance(obj.get("code_ref"), dict):
            refs.append(obj["code_ref"])
        for nd in obj.get("node_details") or []:
            if isinstance(nd, dict) and isinstance(nd.get("code_ref"), dict):
                refs.append(nd["code_ref"])
        for layer in obj.get("layers") or []:
            if isinstance(layer, dict):
                for nd in layer.get("nodes") or []:
                    if isinstance(nd, dict) and isinstance(nd.get("code_ref"), dict):
                        refs.append(nd["code_ref"])
        for ref in refs:
            p = str(ref.get("path") or "").strip()
            if p and not p.startswith(SKIP_MIRROR_PREFIXES):
                referenced_paths.setdefault(p, set()).add(sec_id)

    drifted_sections: set[str] = {it["section_id"] for it in val["error_items"] if it.get("section_id") and it["section_id"] != "__cards__"}
    git_impacted_files: list[str] = []
    for changed in list_git_changed_files(root, base_sha):
        if changed in referenced_paths:
            git_impacted_files.append(changed)
            drifted_sections.update(s for s in referenced_paths[changed] if s)

    return {
        "has_drift": bool(drifted_sections or not val["ok"]),
        "drifted_section_ids": sorted(drifted_sections),
        "referenced_files": sorted(referenced_paths.keys()),
        "git_impacted_files": sorted(set(git_impacted_files)),
        "validation": val,
    }


__all__ = [
    "REDACTED_WALKTHROUGH_MARKER",
    "auto_reanchor_code_walkthroughs",
    "build_task_pack_markdown",
    "detect_lesson_drift",
    "merge_updated_sections",
    "sanitize_lesson_for_cloud_policy",
    "validate_curriculum_lesson",
]
