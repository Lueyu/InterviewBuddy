"""Zero-intrusion RSI release & experiment attribution context (ContextVar)."""
from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

_HEX_CHARS = frozenset("0123456789abcdef")


@dataclass(frozen=True)
class RsiAttribution:
    release_sha: str
    experiment_id: int | None = None
    variant: str | None = None


_RSI_ATTRIBUTION: ContextVar[RsiAttribution | None] = ContextVar("interviewbuddy_rsi_attribution", default=None)
_RSI_DEV_OR_OWNER: ContextVar[bool] = ContextVar("interviewbuddy_rsi_dev_or_owner", default=False)


def _read_release_meta_sha() -> str | None:
    """Inspect RELEASE_META.json beside server/ or install root if present."""
    here = Path(__file__).resolve()
    candidates = [
        here.parents[3] / "RELEASE_META.json",  # server/RELEASE_META.json
        here.parents[4] / "RELEASE_META.json",  # <repo_or_install>/RELEASE_META.json
    ]
    for path in candidates:
        try:
            if path.is_file():
                data = json.loads(path.read_text(encoding="utf-8"))
                sha = str(data.get("release_sha") or data.get("commit_sha") or "").strip()
                if sha:
                    return sha[:40]
        except Exception:
            continue
    return None


def _git_short_sha() -> str | None:
    try:
        repo_root = Path(__file__).resolve().parents[4]
        out = subprocess.check_output(
            ["git", "rev-parse", "--short=12", "HEAD"],
            cwd=str(repo_root),
            stderr=subprocess.DEVNULL,
            timeout=2.0,
        )
        sha = out.decode("utf-8", errors="ignore").strip()
        if sha:
            return sha[:40]
    except Exception:
        return None
    return None


@lru_cache(maxsize=1)
def get_release_sha() -> str:
    """Resolve current deployment release SHA (env -> RELEASE_META.json -> git HEAD -> dev-local)."""
    env_sha = (os.environ.get("INTERVIEWBUDDY_RELEASE_SHA") or os.environ.get("CAREERPILOT_RELEASE_SHA") or "").strip()
    if env_sha:
        return env_sha[:40]
    meta_sha = _read_release_meta_sha()
    if meta_sha:
        return meta_sha
    git_sha = _git_short_sha()
    if git_sha:
        return git_sha
    return "dev-local"


def release_sha_matches(current_sha: str | None, shas: Sequence[str]) -> bool:
    """Match release SHAs tolerating 7-char vs 8/12/40-char git short-prefix variance."""
    cur = str(current_sha or "").strip().lower()
    if not cur:
        return False
    cur_hex = 7 <= len(cur) <= 40 and all(ch in _HEX_CHARS for ch in cur)
    for raw in shas:
        s = str(raw or "").strip().lower()
        if not s:
            continue
        if s == cur:
            return True
        if cur_hex and 7 <= len(s) <= 40 and all(ch in _HEX_CHARS for ch in s) and (s.startswith(cur) or cur.startswith(s)):
            return True
    return False


def current_rsi_attribution() -> RsiAttribution:
    """Return active RSI attribution, defaulting to process release_sha with no experiment."""
    bound = _RSI_ATTRIBUTION.get()
    if bound is not None:
        return bound
    return RsiAttribution(release_sha=get_release_sha())


def is_rsi_attribution_bound() -> bool:
    """Return True when executing inside an explicit `bind_rsi_attribution` scope."""
    return _RSI_ATTRIBUTION.get() is not None


def is_turn_developer_or_owner() -> bool:
    """Return whether the current bound turn belongs to an owner/developer workspace."""
    return bool(_RSI_DEV_OR_OWNER.get())


def update_rsi_attribution(attr: RsiAttribution) -> RsiAttribution:
    """Update the currently bound turn attribution in place (no-op outside a bound scope)."""
    current = _RSI_ATTRIBUTION.get()
    if current is None:
        return attr
    merged = RsiAttribution(
        release_sha=(attr.release_sha or current.release_sha or get_release_sha())[:40],
        experiment_id=attr.experiment_id if attr.experiment_id is not None else current.experiment_id,
        variant=(attr.variant[:16] if attr.variant else current.variant),
    )
    _RSI_ATTRIBUTION.set(merged)
    return merged


@contextmanager
def bind_rsi_attribution(
    *,
    release_sha: str | None = None,
    experiment_id: int | None = None,
    variant: str | None = None,
    clear_experiment: bool = False,
    is_developer_or_owner: bool | None = None,
) -> Iterator[RsiAttribution]:
    """Bind RSI attribution to the current async execution context."""
    current = current_rsi_attribution()
    resolved = RsiAttribution(
        release_sha=(release_sha or current.release_sha or get_release_sha())[:40],
        experiment_id=None if clear_experiment else (experiment_id if experiment_id is not None else current.experiment_id),
        variant=None if clear_experiment else (variant[:16] if variant else current.variant),
    )
    token = _RSI_ATTRIBUTION.set(resolved)
    dev_token = _RSI_DEV_OR_OWNER.set(bool(is_developer_or_owner)) if is_developer_or_owner is not None else None
    try:
        yield resolved
    finally:
        _RSI_ATTRIBUTION.reset(token)
        if dev_token is not None:
            _RSI_DEV_OR_OWNER.reset(dev_token)
