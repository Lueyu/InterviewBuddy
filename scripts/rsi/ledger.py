"""Immutable Git experiment ledger (`docs/rsi/ledger.jsonl`), cooldowns, spend, and queue persistence."""
from __future__ import annotations

import json
import math
import sys
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from scripts.rsi.client import DEFAULT_LEDGER_PATH, parse_iso_dt, redact_obj, safe_float, safe_int

_UTC8 = timezone(timedelta(hours=8))


def load_ledger(ledger_path: Path = DEFAULT_LEDGER_PATH) -> list[dict[str, Any]]:
    if not ledger_path.is_file():
        return []
    entries: list[dict[str, Any]] = []
    for line_no, raw_line in enumerate(ledger_path.read_text(encoding="utf-8-sig", errors="replace").splitlines(), start=1):
        text = raw_line.strip()
        if not text:
            continue
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                entries.append(obj)
            else:
                print(f"[rsi] warning: skipping non-object ledger line {line_no} in {ledger_path}", file=sys.stderr)
        except json.JSONDecodeError:
            print(f"[rsi] warning: skipping malformed ledger line {line_no} in {ledger_path}", file=sys.stderr)
    return entries


def append_ledger_entry(
    entry: Mapping[str, Any],
    *,
    ledger_path: Path = DEFAULT_LEDGER_PATH,
) -> dict[str, Any]:
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    record: dict[str, Any] = {
        "run_id": str(entry["run_id"]),
        "ts": str(entry.get("ts") or datetime.now(timezone.utc).isoformat()),
        "tier": str(entry["tier"]),
        "target_domain": str(entry["target_domain"]),
        "hypothesis": str(entry["hypothesis"]),
        "branch": str(entry.get("branch") or ""),
        "verdict": str(entry["verdict"]).upper(),
        "release_sha": entry.get("release_sha"),
        "experiment_id": entry.get("experiment_id"),
        "metrics": entry.get("metrics") or {},
        "notes": str(entry.get("notes") or ""),
    }
    if entry.get("error_fingerprint"):
        record["error_fingerprint"] = str(entry["error_fingerprint"]).strip()[:64]
    raw_fb_ids = entry.get("feedback_ids")
    if isinstance(raw_fb_ids, (list, tuple)):
        cleaned_fb_ids = [str(x).strip()[:64] for x in raw_fb_ids if str(x).strip()]
        if cleaned_fb_ids:
            record["feedback_ids"] = list(dict.fromkeys(cleaned_fb_ids))
    with ledger_path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(redact_obj(record), ensure_ascii=False) + "\n")
    return record


def _cooldown_reason_from_verdicts(verdicts: Sequence[str]) -> str | None:
    if not verdicts:
        return None
    if verdicts[-1] == "ROLLED_BACK":
        return "last_run_rolled_back"
    if len(verdicts) >= 2 and all(v in {"DISCARD", "DISCARDED"} for v in verdicts[-2:]):
        return "two_consecutive_discards"
    return None


def compute_cooldown_domains(
    entries: Sequence[Mapping[str, Any]],
    *,
    now: datetime | None = None,
) -> dict[str, str]:
    """Return `{domain: reason}` for any domain locked in COOLDOWN.

    Anti-oscillation rule:
    - Respects explicit `cooldown_until` on the latest domain entry when present.
    - Otherwise: last verdict `ROLLED_BACK` or last 2 consecutive `DISCARDED`/`DISCARD` -> COOLDOWN.
    """
    now_utc = now or datetime.now(timezone.utc)
    by_domain: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in entries:
        dom = str(row.get("target_domain") or row.get("domain") or "").strip().lower()
        verdict = str(row.get("verdict") or row.get("status") or "").strip().upper()
        if dom and verdict:
            by_domain[dom].append(row)

    cooled: dict[str, str] = {}
    for dom, rows in by_domain.items():
        if not rows:
            continue
        last = rows[-1]
        raw_until = last.get("cooldown_until")
        if raw_until is not None and str(raw_until).strip():
            until_dt = parse_iso_dt(raw_until)
            if until_dt is not None:
                if until_dt > now_utc:
                    cooled[dom] = f"cooldown_until:{until_dt.isoformat()}"
                continue
        verdicts = [str(r.get("verdict") or r.get("status") or "").strip().upper() for r in rows]
        reason = _cooldown_reason_from_verdicts(verdicts)
        if reason:
            cooled[dom] = reason
    return cooled


def compute_fingerprint_ledger_state(entries: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Track cooldown & prior KEEP history per error/tool fingerprint in `docs/rsi/ledger.jsonl`."""
    by_fp: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in entries:
        fp = str(
            row.get("error_fingerprint")
            or ((row.get("metrics") or {}).get("error_fingerprint") if isinstance(row.get("metrics"), Mapping) else "")
            or ""
        ).strip()
        if fp:
            by_fp[fp].append(row)

    states: dict[str, dict[str, Any]] = {}
    for fp, rows in by_fp.items():
        verdicts = [str(r.get("verdict") or "").strip().upper() for r in rows if r.get("verdict")]
        cooldown_reason = _cooldown_reason_from_verdicts(verdicts)
        keep_rows = [r for r in rows if str(r.get("verdict") or "").strip().upper() == "KEEP"]
        last_keep = keep_rows[-1] if keep_rows else None
        states[fp] = {
            "attempts": len(rows),
            "last_verdict": verdicts[-1] if verdicts else None,
            "in_cooldown": cooldown_reason is not None,
            "cooldown_reason": cooldown_reason,
            "last_keep_ts": last_keep.get("ts") if last_keep else None,
            "last_keep_run_id": last_keep.get("run_id") if last_keep else None,
            "last_keep_release_sha": last_keep.get("release_sha") if last_keep else None,
        }
    return states


def compute_feedback_ledger_state(entries: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Track prior KEEP resolutions and cooldown locks per feedback key in `docs/rsi/ledger.jsonl`."""
    by_key: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in entries:
        keys: list[str] = []
        raw_ids = row.get("feedback_ids")
        if isinstance(raw_ids, list):
            keys.extend(str(k).strip() for k in raw_ids if str(k).strip())
        single_id = str(row.get("feedback_id") or "").strip()
        if single_id:
            keys.append(single_id)
        metrics = row.get("metrics")
        if isinstance(metrics, Mapping):
            m_ids = metrics.get("feedback_ids")
            if isinstance(m_ids, list):
                keys.extend(str(k).strip() for k in m_ids if str(k).strip())
        for k in dict.fromkeys(keys):
            by_key[k].append(row)

    states: dict[str, dict[str, Any]] = {}
    for fb_key, rows in by_key.items():
        verdicts = [str(r.get("verdict") or "").strip().upper() for r in rows if r.get("verdict")]
        cooldown_reason = _cooldown_reason_from_verdicts(verdicts)
        keep_rows = [r for r in rows if str(r.get("verdict") or "").strip().upper() == "KEEP"]
        last_keep = keep_rows[-1] if keep_rows else None
        states[fb_key] = {
            "attempts": len(rows),
            "last_verdict": verdicts[-1] if verdicts else None,
            "in_cooldown": cooldown_reason is not None,
            "cooldown_reason": cooldown_reason,
            "resolved_in_ledger": last_keep is not None,
            "last_keep_run_id": last_keep.get("run_id") if last_keep else None,
            "last_keep_ts": last_keep.get("ts") if last_keep else None,
            "last_keep_branch": last_keep.get("branch") if last_keep else None,
            "last_keep_notes": str(last_keep.get("notes") or "")[:240] if last_keep else None,
        }
    return states


def retrieve_domain_history(
    entries: Sequence[Mapping[str, Any]],
    domain: str,
    signature: str,
    *,
    limit: int = 5,
) -> list[dict[str, Any]]:
    sig_low = signature.lower()
    scored: list[tuple[int, int, dict[str, Any]]] = []
    for idx, row in enumerate(entries):
        if str(row.get("target_domain") or "").strip().lower() != domain:
            continue
        hyp = str(row.get("hypothesis") or "")
        notes = str(row.get("notes") or "")
        sig_hit = 1 if (sig_low and (sig_low in hyp.lower() or sig_low in notes.lower())) else 0
        scored.append(
            (
                sig_hit,
                idx,
                {
                    "run_id": row.get("run_id"),
                    "verdict": row.get("verdict"),
                    "hypothesis": hyp[:200],
                    "metrics": row.get("metrics") or {},
                    "notes": notes[:200],
                },
            )
        )
    scored.sort(key=lambda x: (-x[0], -x[1]))
    return [item[2] for item in scored[:limit]]


def summarize_ledger(entries: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    by_verdict = Counter(str(e.get("verdict") or "") for e in entries)
    by_domain = Counter(str(e.get("target_domain") or "") for e in entries)
    cooldowns = compute_cooldown_domains(entries)
    return {
        "total_runs": len(entries),
        "by_verdict": dict(by_verdict),
        "by_domain": dict(by_domain),
        "cooldown_domains": cooldowns,
    }


def load_today_gate_spend_cny(spend_log_path: Path, *, now: datetime | None = None) -> float:
    if not spend_log_path.is_file():
        return 0.0
    today = (now or datetime.now(timezone.utc)).astimezone(_UTC8).strftime("%Y-%m-%d")
    total = 0.0
    for line in spend_log_path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        text = line.strip()
        if not text:
            continue
        try:
            row = json.loads(text)
            if not isinstance(row, dict):
                continue
            if str(row.get("day_utc8") or "") == today:
                cost = safe_float(row.get("cost_cny"), 0.0)
                if math.isfinite(cost) and cost > 0.0:
                    total += cost
        except Exception:
            continue
    return round(total, 6)


_load_today_gate_spend_cny = load_today_gate_spend_cny


def mark_queue_item_completed(
    queue_state: dict[str, Any],
    *,
    item_index: int,
    verdict: str,
    branch: str = "",
    report_path: str = "",
    cost_cny: float = 0.0,
    notes: str = "",
) -> dict[str, Any]:
    """Record completion verdict, branch, and report path for a queue item."""
    for item in queue_state.get("items") or []:
        if safe_int(item.get("index")) == safe_int(item_index):
            v = verdict.strip().upper()
            item["status"] = v
            item["verdict"] = v
            item["branch"] = branch
            item["report_path"] = report_path
            item["cost_cny"] = round(max(0.0, safe_float(cost_cny, 0.0)), 6)
            item["notes"] = notes
            item["completed_at"] = datetime.now(timezone.utc).isoformat()
            return item
    raise ValueError(f"Queue item index {item_index} not found")


def load_queue_file(queue_path: Path) -> dict[str, Any]:
    data = json.loads(queue_path.read_text(encoding="utf-8-sig", errors="replace"))
    if not isinstance(data, dict):
        raise ValueError(f"Queue file must contain a JSON object: {queue_path}")
    return data


def save_queue_file(queue_path: Path, queue_state: Mapping[str, Any]) -> None:
    queue_path.parent.mkdir(parents=True, exist_ok=True)
    queue_path.write_text(json.dumps(queue_state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
