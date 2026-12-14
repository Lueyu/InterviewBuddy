"""Shared HTTP/fixture helpers for modular L2 eval executors."""
from __future__ import annotations

import io
import math
from pathlib import Path
import struct
from typing import Any
import wave

from ... import FOREIGN_EVAL_WORKSPACE_SLUG
from ...core.config import EvalRuntimeConfig, REPO_ROOT

SAMPLE_REPO_DIR = REPO_ROOT / "server" / "app" / "domains" / "eval" / "fixtures" / "sample_repo"


def make_headers(
    cfg: EvalRuntimeConfig,
    *,
    workspace_slug: str | None = None,
    include_auth: bool = True,
    content_type: str | None = "application/json",
) -> dict[str, str]:
    headers: dict[str, str] = {"Accept": "application/json"}
    if content_type:
        headers["Content-Type"] = content_type
    ws = workspace_slug if workspace_slug is not None else cfg.workspace_slug
    if ws:
        headers["X-Workspace"] = ws
    if include_auth and cfg.owner_token:
        headers["X-Api-Token"] = cfg.owner_token
        headers["Authorization"] = f"Bearer {cfg.owner_token}"
    import os

    local_byok_raw = (os.environ.get("INTERVIEWBUDDY_LOCAL_BYOK_JSON") or "").strip()
    if local_byok_raw:
        headers["X-IB-Local-Model-Config"] = local_byok_raw
    return headers


def foreign_headers(cfg: EvalRuntimeConfig, *, content_type: str | None = "application/json") -> dict[str, str]:
    return make_headers(cfg, workspace_slug=FOREIGN_EVAL_WORKSPACE_SLUG, content_type=content_type)


def load_sample_repo_authorized_folder() -> dict[str, Any] | None:
    """Load `sample_repo` fixture files into NewMessage `authorized_folder` payload."""
    if not SAMPLE_REPO_DIR.is_dir():
        return None
    files: list[dict[str, str]] = []
    for fp in sorted(SAMPLE_REPO_DIR.rglob("*")):
        if not fp.is_file():
            continue
        rel = fp.relative_to(SAMPLE_REPO_DIR).as_posix()
        try:
            content = fp.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        files.append({"path": rel, "content": content[:240_000]})
    if not files:
        return None
    return {"folder_name": "sample_repo", "files": files}


def synthesized_wav_bytes(duration_s: float = 0.8, sample_rate: int = 16000) -> bytes:
    """Generate a valid PCM 16-bit mono WAV payload in memory for ASR contract tests."""
    buf = io.BytesIO()
    n_frames = int(duration_s * sample_rate)
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(n_frames):
            val = int(12000 * math.sin(2.0 * math.pi * 440.0 * i / sample_rate))
            frames.extend(struct.pack("<h", val))
        wf.writeframes(bytes(frames))
    return buf.getvalue()


def empty_exec_result() -> dict[str, Any]:
    return {
        "session_id": None,
        "transcript": [],
        "called_tools": [],
        "sources": [],
        "tool_invocations": [],
        "memory_events": [],
        "prompt_debug_summary": {},
        "otel_summary": {},
        "db_checks": {},
        "contract_checks": [],
        "harness_metrics": {},
        "http_errors": [],
        "sse_ok": True,
        "ttft_ms": None,
        "react_steps": 0,
        "l3_result": None,
        "screenshot_paths": {},
    }
