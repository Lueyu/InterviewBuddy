"""Pure-Python Markdown fence/section parser and Study-Pane teaching-block validators.

Mirrors `web/src/interview/study-pane/sections.ts` and
`server/app/domains/study/curriculum/sections.py` 1:1 with zero ORM/framework deps.
"""
from __future__ import annotations

from itertools import product
import json
import math
import re
from typing import Any

MAX_BODY_CHARS = 118_000  # Backend CurriculumLessonIn hard cap is 120,000

VALID_CARD_KINDS = frozenset({"concept", "tradeoff", "code_mechanism", "failure_mode", "metric"})
VALID_REQUIRED_DIMS = frozenset({
    "mechanism", "tradeoffs_or_cost", "verified_metrics_or_bounds",
    "mece_structure", "quantitative_sizing", "synthesis_recommendation",
})
VALID_TEACHING_TYPES = frozenset({
    "analogy_card", "diagram", "table", "step_stepper", "demo", "interactive_lab",
    "code_block", "chart", "micro_check", "interview_playbook", "formula_breakdown",
    "mindmap", "coach_retake_card", "jd_battleground_card",
})
VALID_DIAGRAM_KINDS = frozenset({
    "layered_architecture", "architecture", "flow", "state", "sequence", "decision_tree",
})
VALID_ANNOT_TONES = frozenset({"accent", "pass", "warn", "risk"})
VALID_LAB_CONTROL_KINDS = frozenset({"segmented", "toggle", "slider", "knob"})
VALID_LAB_PRESETS = frozenset({"chunk", "retry", "checkpoint", "queue"})
VALID_MICRO_CHECK_KINDS = frozenset({"single_choice", "fill_blank"})
VALID_JD_DURATIONS = frozenset({15, 30, 45})
SKIP_MIRROR_PREFIXES = ("generic/", "huawei/", "squabble/")

HEADING_RE = re.compile(r"^(#{2,3})\s+(.+?)\s*$")
EXPLICIT_ID_RE = re.compile(r"\s*\{#([A-Za-z0-9][A-Za-z0-9_.-]{0,79})\}\s*$")
FENCE_OPEN_RE = re.compile(r"^\s*(`{3,}|~{3,})\s*([^\s`~]*)(.*)$")
ASCII_SLUG_RE = re.compile(r"[^a-z0-9]+")
LINE_RANGE_RE = re.compile(r"^L?(\d+)(?:\s*[-–~]\s*L?(\d+))?$", re.IGNORECASE)

BANNED_FLUFF = (
    "全场最靓", "王炸", "丝滑得像德芙", "德芙巧克力",
    "深呼吸", "吃颗定心丸", "专属老师定心丸", "赋能闭环",
)
INTERNAL_CODE_RE = re.compile(
    r"(?:(?<![A-Za-z0-9_-])(?:A[1-9]|B[1-9]\d?|C1[01]|D1A|W[1-6]-[A-Z]|Wave\s*[1-5])(?![A-Za-z0-9_-]))"
)
BENCHMARK_PATH_RE = re.compile(r"docs/benchmarks/[A-Za-z0-9_./-]+")
UNDERSCORE_BLANK_RE = re.compile(r"_{3,}")
BRACE_BLANK_RE = re.compile(r"\{\{\s*blank_(\d+)\s*\}\}")
MERMAID_BR_RE = re.compile(r"<\s*br\s*/?\s*>", re.IGNORECASE)
MERMAID_UNQUOTED_PAREN_RE = re.compile(r"\[(?![\"(\[/\\])([^\]\"]*[()][^\]\"]*)(?<![\")\]/\\])\]")
MERMAID_NODE_ID_RE = re.compile(
    r"(?<![A-Za-z0-9_\"'\[\(])(?:A[1-9]|B[1-9]\d?|C1[01]|D1A)(?=\s*(?:\[|\(|\{|\-\-|\-\>|\=\=|\.\-|:::|$|&))",
    re.MULTILINE,
)
MERMAID_QUOTED_SPLIT_RE = re.compile(r'("[^"]*")')


def is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def non_empty_str(v: Any) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _make_section_id(raw_title: str, ordinal: int, seen: set[str]) -> tuple[str, str]:
    explicit = EXPLICIT_ID_RE.search(raw_title)
    if explicit:
        sec_id = explicit.group(1).strip()
        clean_title = EXPLICIT_ID_RE.sub("", raw_title).strip()
    else:
        clean_title = raw_title.strip()
        ascii_slug = ASCII_SLUG_RE.sub("_", clean_title.lower()).strip("_")[:40]
        sec_id = f"sec_{ordinal}_{ascii_slug}" if ascii_slug else f"sec_{ordinal}"
    candidate = sec_id
    suffix = 2
    while candidate in seen:
        candidate = f"{sec_id}_{suffix}"
        suffix += 1
    seen.add(candidate)
    return candidate, clean_title or f"Section {ordinal}"


def parse_markdown_blocks(markdown: str) -> dict[str, Any]:
    """Parse headings, H2/H3 section spans, fenced Study-Pane blocks, and prose lines."""
    lines = (markdown or "").replace("\r\n", "\n").split("\n")
    sections: list[dict[str, Any]] = []
    blocks: list[dict[str, Any]] = []
    prose_lines: list[tuple[int, str, str | None]] = []
    parse_errors: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    current_h2: str | None = None
    ordinal = 0

    idx = 0
    while idx < len(lines):
        line = lines[idx]
        fm = FENCE_OPEN_RE.match(line)
        if fm:
            marker = fm.group(1)
            fchar, flen = marker[0], len(marker)
            lang = (fm.group(2) or "").strip().lower()
            inner: list[str] = []
            cidx = idx + 1
            closed = False
            while cidx < len(lines):
                cand = lines[cidx]
                cm = re.match(r"^\s*(`{3,}|~{3,})\s*$", cand)
                if cm and cm.group(1)[0] == fchar and len(cm.group(1)) >= flen:
                    closed = True
                    break
                inner.append(cand)
                cidx += 1
            if not closed:
                parse_errors.append({
                    "section_id": current_h2,
                    "line": idx + 1,
                    "kind": "unclosed_fence",
                    "message": f"Unclosed fence `{lang}` starting at line {idx + 1}",
                })
            raw = "\n".join(inner)
            if lang in {"teaching-block", "code-walkthrough", "self-check"}:
                try:
                    obj = json.loads(raw)
                    if not isinstance(obj, dict):
                        parse_errors.append({
                            "section_id": current_h2,
                            "line": idx + 1,
                            "kind": "invalid_json",
                            "message": f"{lang} at line {idx + 1} is not a JSON object",
                        })
                    else:
                        blocks.append({
                            "kind": lang,
                            "line": idx + 1,
                            "end_line": cidx + 1,
                            "fence_start_idx": idx,
                            "fence_end_idx": cidx,
                            "fence_marker": marker,
                            "section_id": current_h2,
                            "obj": obj,
                        })
                except json.JSONDecodeError as exc:
                    parse_errors.append({
                        "section_id": current_h2,
                        "line": idx + 1,
                        "kind": "invalid_json",
                        "message": f"{lang} at line {idx + 1} invalid JSON: {exc}",
                    })
            elif lang == "mermaid":
                if not raw.strip():
                    parse_errors.append({
                        "section_id": current_h2,
                        "line": idx + 1,
                        "kind": "empty_mermaid",
                        "message": f"Empty mermaid block at line {idx + 1}",
                    })
                else:
                    blocks.append({
                        "kind": "mermaid",
                        "line": idx + 1,
                        "end_line": cidx + 1,
                        "fence_start_idx": idx,
                        "fence_end_idx": cidx,
                        "fence_marker": marker,
                        "section_id": current_h2,
                        "code": raw,
                    })
            else:
                for offset, inner_line in enumerate(inner, start=1):
                    prose_lines.append((idx + 1 + offset, inner_line, current_h2))
            idx = cidx + 1
            continue

        hm = HEADING_RE.match(line)
        if hm:
            lvl = len(hm.group(1))
            ordinal += 1
            sec_id, clean_title = _make_section_id(hm.group(2), ordinal, seen_ids)
            if lvl == 2:
                current_h2 = sec_id
            sections.append({
                "level": lvl,
                "section_id": sec_id,
                "title": clean_title,
                "line": idx + 1,
                "start_idx": idx,
                "parent_h2": current_h2,
            })
        prose_lines.append((idx + 1, line, current_h2))
        idx += 1

    total_lines = len(lines)
    for pos, sec in enumerate(sections):
        end_idx = total_lines
        for nxt in sections[pos + 1 :]:
            if nxt["level"] <= sec["level"]:
                end_idx = nxt["start_idx"]
                break
        sec["end_idx"] = end_idx
        sec["end_line"] = end_idx

    return {
        "lines": lines,
        "sections": sections,
        "blocks": blocks,
        "prose_lines": prose_lines,
        "parse_errors": parse_errors,
    }


def find_internal_code_leaks(text: str) -> list[str]:
    cleaned = BENCHMARK_PATH_RE.sub("", text or "")
    return sorted(set(INTERNAL_CODE_RE.findall(cleaned)))


def _sanitize_mermaid_for_leak_scan(code: str) -> str:
    parts = MERMAID_QUOTED_SPLIT_RE.split(code)
    rebuilt: list[str] = []
    for idx, part in enumerate(parts):
        rebuilt.append(part if idx % 2 == 1 else MERMAID_NODE_ID_RE.sub("", part))
    return "".join(rebuilt)


def validate_mermaid_block(code: str, ek: str, ln: int) -> list[str]:
    errors: list[str] = []
    if MERMAID_BR_RE.search(code):
        errors.append(f"{ek}: L{ln} mermaid block contains forbidden `<br/>` tag")
    unquoted = "".join(
        part if idx % 2 == 0 else '""'
        for idx, part in enumerate(MERMAID_QUOTED_SPLIT_RE.split(code))
    )
    for offset, line in enumerate(unquoted.splitlines()):
        m = MERMAID_UNQUOTED_PAREN_RE.search(line)
        if m:
            errors.append(
                f"{ek}: L{ln + offset + 1} mermaid unquoted node label with `()` -> {m.group(0)[:60]}"
            )
            break
    leaks = find_internal_code_leaks(_sanitize_mermaid_for_leak_scan(code))
    if leaks:
        errors.append(f"{ek}: L{ln} mermaid leaks internal code {leaks}")
    return errors


def _enumerate_control_values(ctrl: dict[str, Any]) -> list[Any] | None:
    kind = ctrl.get("kind")
    if kind == "segmented":
        opts = ctrl.get("options") or []
        return list(opts) if opts else None
    if kind == "toggle":
        return [False, True]
    if kind in {"slider", "knob"}:
        lo, hi = ctrl.get("min"), ctrl.get("max")
        step = ctrl.get("step", 1)
        if not (is_num(lo) and is_num(hi) and is_num(step) and float(step) > 0 and float(lo) < float(hi)):
            return None
        count = int(round((float(hi) - float(lo)) / float(step))) + 1
        if count < 2 or count > 12:
            return None
        return [
            round(float(lo) + i * float(step), 6)
            for i in range(count)
            if round(float(lo) + i * float(step), 6) <= float(hi) + 1e-6
        ]
    return None


def _scenario_matches_combo(when: dict[str, Any], combo: dict[str, Any]) -> bool:
    for k, expected in when.items():
        if k not in combo:
            return False
        actual = combo[k]
        if is_num(expected) and is_num(actual):
            if abs(float(actual) - float(expected)) >= 1e-6:
                return False
        elif actual != expected:
            return False
    return True


def validate_interactive_lab(obj: dict[str, Any], ek: str, ln: int) -> list[str]:
    errors: list[str] = []
    preset = obj.get("preset")
    if preset is not None:
        if preset not in VALID_LAB_PRESETS:
            errors.append(f"{ek}: L{ln} interactive_lab invalid preset {preset!r}")
        return errors

    controls = obj.get("controls")
    scenarios = obj.get("scenarios")
    if not isinstance(controls, list) or len(controls) < 1:
        errors.append(f"{ek}: L{ln} interactive_lab missing non-empty `controls`")
        return errors

    ctrl_ids: set[str] = set()
    valid_controls: list[dict[str, Any]] = []
    for ci, ctrl in enumerate(controls):
        if not isinstance(ctrl, dict):
            errors.append(f"{ek}: L{ln} interactive_lab control[{ci}] is not an object")
            continue
        cid = ctrl.get("id")
        if not non_empty_str(cid):
            errors.append(f"{ek}: L{ln} interactive_lab control[{ci}] missing `id`")
            continue
        if cid in ctrl_ids:
            errors.append(f"{ek}: L{ln} interactive_lab duplicate control id {cid!r}")
        ctrl_ids.add(cid)
        if not non_empty_str(ctrl.get("label")):
            errors.append(f"{ek}: L{ln} interactive_lab control `{cid}` missing `label`")
        ckind = ctrl.get("kind")
        if ckind not in VALID_LAB_CONTROL_KINDS:
            errors.append(f"{ek}: L{ln} interactive_lab control `{cid}` invalid kind {ckind!r}")
            continue
        if "default" not in ctrl or ctrl.get("default") is None:
            errors.append(f"{ek}: L{ln} interactive_lab control `{cid}` missing `default`")
            continue
        default_val = ctrl.get("default")
        if ckind == "segmented":
            opts = ctrl.get("options")
            if not isinstance(opts, list) or len(opts) < 2 or any(not non_empty_str(o) for o in opts):
                errors.append(f"{ek}: L{ln} interactive_lab segmented control `{cid}` needs >=2 non-empty options")
            elif default_val not in opts:
                errors.append(f"{ek}: L{ln} interactive_lab segmented control `{cid}` default {default_val!r} not in options")
        elif ckind == "toggle":
            if not isinstance(default_val, bool):
                errors.append(f"{ek}: L{ln} interactive_lab toggle control `{cid}` default must be bool")
        else:
            if not is_num(default_val):
                errors.append(f"{ek}: L{ln} interactive_lab {ckind} control `{cid}` default must be numeric")
            lo, hi = ctrl.get("min"), ctrl.get("max")
            if lo is not None and hi is not None:
                if not (is_num(lo) and is_num(hi) and float(lo) < float(hi)):
                    errors.append(f"{ek}: L{ln} interactive_lab {ckind} control `{cid}` invalid min/max")
                elif is_num(default_val) and not (float(lo) <= float(default_val) <= float(hi)):
                    errors.append(f"{ek}: L{ln} interactive_lab {ckind} control `{cid}` default out of [min, max]")
        valid_controls.append(ctrl)

    if not isinstance(scenarios, list) or len(scenarios) < 2:
        errors.append(f"{ek}: L{ln} interactive_lab needs >=2 scenarios")
        return errors

    valid_scenarios: list[dict[str, Any]] = []
    for si, sc in enumerate(scenarios):
        if not isinstance(sc, dict):
            errors.append(f"{ek}: L{ln} interactive_lab scenario[{si}] is not an object")
            continue
        when = sc.get("when")
        if not isinstance(when, dict):
            errors.append(f"{ek}: L{ln} interactive_lab scenario[{si}] missing dict `when`")
        else:
            unknown = [k for k in when if k not in ctrl_ids]
            if unknown:
                errors.append(f"{ek}: L{ln} interactive_lab scenario[{si}] references unknown control ids {unknown}")
        if not non_empty_str(sc.get("outcome")):
            errors.append(f"{ek}: L{ln} interactive_lab scenario[{si}] missing non-empty `outcome`")
        metrics = sc.get("metrics")
        if not isinstance(metrics, list) or len(metrics) < 1:
            errors.append(f"{ek}: L{ln} interactive_lab scenario[{si}] missing non-empty `metrics` list")
        else:
            for mi, m in enumerate(metrics):
                if not isinstance(m, dict) or not non_empty_str(m.get("label")) or not non_empty_str(str(m.get("value") or "")):
                    errors.append(f"{ek}: L{ln} interactive_lab scenario[{si}].metrics[{mi}] missing label/value")
        if isinstance(when, dict):
            valid_scenarios.append(sc)

    has_fallback = (
        non_empty_str(obj.get("default_outcome"))
        and isinstance(obj.get("default_metrics"), list)
        and len(obj["default_metrics"]) > 0
    )
    if valid_controls and valid_scenarios and not has_fallback:
        domains: list[tuple[str, list[Any]]] = []
        total_combos = 1
        for ctrl in valid_controls:
            vals = _enumerate_control_values(ctrl)
            if vals is None:
                total_combos = 999
                break
            domains.append((ctrl["id"], vals))
            total_combos *= len(vals)
        if 1 < total_combos <= 36:
            uncovered: list[dict[str, Any]] = []
            keys = [d[0] for d in domains]
            for tup in product(*(d[1] for d in domains)):
                combo = dict(zip(keys, tup))
                if not any(_scenario_matches_combo(sc["when"], combo) for sc in valid_scenarios):
                    uncovered.append(combo)
            if uncovered:
                errors.append(
                    f"{ek}: L{ln} interactive_lab has {len(uncovered)} uncovered control combination(s), e.g. {uncovered[:3]}"
                )
    return errors


def validate_coach_retake_card(obj: dict[str, Any], ek: str, ln: int) -> list[str]:
    errors: list[str] = []
    pts = obj.get("content_points")
    if not isinstance(pts, list) or len([p for p in pts if non_empty_str(p)]) < 2:
        errors.append(f"{ek}: L{ln} coach_retake_card needs >=2 non-empty `content_points`")
    if not non_empty_str(obj.get("script_90s")):
        errors.append(f"{ek}: L{ln} coach_retake_card missing non-empty `script_90s`")
    anchors = obj.get("evidence_anchors")
    clean_anchors = [a.strip() for a in anchors if non_empty_str(a)] if isinstance(anchors, list) else []
    if len(clean_anchors) < 1:
        errors.append(
            f"{ek}: L{ln} coach_retake_card needs >=1 non-empty `evidence_anchors` "
            "(frontend CoachRetakeCard hides script_90s when evidence_anchors is empty)"
        )
    return errors


def validate_jd_battleground_card(obj: dict[str, Any], ek: str, ln: int) -> list[str]:
    errors: list[str] = []
    dur = obj.get("duration_minutes")
    if dur is not None and (not is_int(dur) or dur not in VALID_JD_DURATIONS):
        errors.append(f"{ek}: L{ln} jd_battleground_card invalid duration_minutes {dur!r} (expected 15|30|45)")
    for zone in ("green_home", "yellow_defense", "red_danger"):
        items = obj.get(zone)
        if not isinstance(items, list) or len(items) < 1:
            errors.append(f"{ek}: L{ln} jd_battleground_card missing non-empty `{zone}` list")
            continue
        for idx, it in enumerate(items):
            if not isinstance(it, dict) or not non_empty_str(it.get("requirement")):
                errors.append(f"{ek}: L{ln} jd_battleground_card `{zone}[{idx}]` missing non-empty `requirement`")
    return errors


def validate_micro_check(obj: dict[str, Any], ek: str, ln: int) -> tuple[str | None, list[str]]:
    errors: list[str] = []
    kind = obj.get("kind")
    if kind not in VALID_MICRO_CHECK_KINDS:
        errors.append(f"{ek}: L{ln} micro_check invalid kind {kind!r} (expected single_choice|fill_blank)")
        return None, errors
    prompt = obj.get("prompt")
    if not non_empty_str(prompt):
        errors.append(f"{ek}: L{ln} micro_check missing non-empty `prompt`")
    if not non_empty_str(obj.get("explanation")):
        errors.append(f"{ek}: L{ln} micro_check missing explanation")
    if kind == "single_choice":
        opts = obj.get("options") or []
        ai = obj.get("answer_index")
        if (
            not isinstance(opts, list)
            or len(opts) < 3
            or any(not non_empty_str(o) for o in opts)
            or not is_int(ai)
            or not (0 <= ai < len(opts))
        ):
            errors.append(f"{ek}: L{ln} micro_check invalid options/answer_index")
    elif kind == "fill_blank":
        blanks = obj.get("blanks")
        if not isinstance(blanks, list) or len(blanks) < 1:
            errors.append(f"{ek}: L{ln} micro_check(fill_blank) missing non-empty `blanks` list")
        else:
            for bi, b in enumerate(blanks):
                if not isinstance(b, dict):
                    errors.append(f"{ek}: L{ln} micro_check(fill_blank) blanks[{bi}] not an object")
                    continue
                kws = b.get("accepted_keywords")
                if not isinstance(kws, list) or len([k for k in kws if non_empty_str(k)]) < 1:
                    errors.append(f"{ek}: L{ln} micro_check(fill_blank) blanks[{bi}] missing non-empty `accepted_keywords`")
            if isinstance(prompt, str):
                brace_indices = [int(m.group(1)) for m in BRACE_BLANK_RE.finditer(prompt)]
                underscore_count = len(UNDERSCORE_BLANK_RE.findall(prompt))
                if brace_indices:
                    if sorted(brace_indices) != list(range(len(blanks))):
                        errors.append(
                            f"{ek}: L{ln} micro_check(fill_blank) `{{{{blank_N}}}}` indices {brace_indices} != 0..{len(blanks) - 1}"
                        )
                elif underscore_count != len(blanks):
                    errors.append(
                        f"{ek}: L{ln} micro_check(fill_blank) prompt has {underscore_count} `___` placeholders != {len(blanks)} blanks"
                    )
    return kind, errors


__all__ = [
    "BANNED_FLUFF",
    "BENCHMARK_PATH_RE",
    "EXPLICIT_ID_RE",
    "FENCE_OPEN_RE",
    "HEADING_RE",
    "INTERNAL_CODE_RE",
    "LINE_RANGE_RE",
    "MAX_BODY_CHARS",
    "SKIP_MIRROR_PREFIXES",
    "VALID_ANNOT_TONES",
    "VALID_CARD_KINDS",
    "VALID_DIAGRAM_KINDS",
    "VALID_JD_DURATIONS",
    "VALID_LAB_CONTROL_KINDS",
    "VALID_LAB_PRESETS",
    "VALID_MICRO_CHECK_KINDS",
    "VALID_REQUIRED_DIMS",
    "VALID_TEACHING_TYPES",
    "find_internal_code_leaks",
    "is_int",
    "is_num",
    "non_empty_str",
    "parse_markdown_blocks",
    "validate_coach_retake_card",
    "validate_interactive_lab",
    "validate_jd_battleground_card",
    "validate_mermaid_block",
    "validate_micro_check",
]
