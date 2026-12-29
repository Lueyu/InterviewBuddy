"""Local Edge orchestrator for Curriculum Authoring (`builtin` engine + Push-A2A CLI adapters).

Reads local disk repositories under `privacy_guard`, executes either the shared `codekit`
5-stage Antigravity-grade Author Engine (using local/forwarded BYOK) or a locally whitelisted
CLI runner, then enforces local disk verbatim validation + cloud-policy privacy sanitization.
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from codekit.curriculum_author_engine import AuthorLlmReply, author_curriculum_lesson
from codekit.curriculum_html_author import author_html_explorable_lesson, build_html_task_pack_markdown
from codekit.curriculum_html_shell import validate_explorable_lesson
from codekit.curriculum_tools import (
    auto_reanchor_code_walkthroughs,
    build_task_pack_markdown,
    sanitize_lesson_for_cloud_policy,
)
from codekit.curriculum_validator import validate_curriculum_lesson

from interviewbuddy_cli.byok_sync import ModelExecutionPlan, NoModelKeyError, resolve_model_execution_plan
from interviewbuddy_cli.curriculum_runners import invoke_local_cli_runner
from interviewbuddy_cli.keychain import KeychainStore
from interviewbuddy_cli.local_agent_llm import LocalLlmCaller, build_byok_llm_caller
from interviewbuddy_cli.local_policy import (
    evaluate_edge_path_access,
    list_managed_repos,
)
from interviewbuddy_cli.local_policy import source_disclosure_allowed as local_source_disclosure_allowed
from interviewbuddy_cli.privacy_guard import check_privacy_blocklist, scrub_outbound_payload
from interviewbuddy_cli.state_db import ensure_ib_layout, load_config, load_device_policy

ProgressEmitter = Callable[[str, str, int, dict[str, Any]], Awaitable[None]]

_DEFAULT_LOCAL_AUTHOR_WALL_SECONDS = 900.0
_DEFAULT_LOCAL_AUTHOR_TOKEN_FUSE = 900_000
_DEFAULT_LOCAL_STREAM_IDLE_SECONDS = 90.0


class _LocalAuthorTurnFuse:
    """Outer physical wall-clock & token fuse for local Edge curriculum authoring."""

    def __init__(
        self,
        *,
        max_wall_seconds: float = _DEFAULT_LOCAL_AUTHOR_WALL_SECONDS,
        max_total_tokens: int = _DEFAULT_LOCAL_AUTHOR_TOKEN_FUSE,
        stream_idle_seconds: float = _DEFAULT_LOCAL_STREAM_IDLE_SECONDS,
    ) -> None:
        self.max_wall_seconds = max(60.0, min(1800.0, float(max_wall_seconds)))
        self.max_total_tokens = max(0, int(max_total_tokens))
        self.stream_idle_seconds = max(15.0, float(stream_idle_seconds))
        self._started = time.monotonic()

    def remaining_wall_seconds(self) -> float:
        return max(0.0, self.max_wall_seconds - (time.monotonic() - self._started))

    async def check(self) -> tuple[str | None, float]:
        rem = self.remaining_wall_seconds()
        if rem <= 0.0:
            return "wall_timeout", 0.0
        return None, rem


def _resolve_target_repo(
    ib_home: Path,
    *,
    source_repo: str | None = None,
    repo_path: str | None = None,
    home_dir: Path | None = None,
    allow_unlisted_repo_path: bool = False,
) -> Path | None:
    policy = load_device_policy(ib_home)
    if repo_path and allow_unlisted_repo_path:
        candidate = Path(repo_path).expanduser().resolve()
        chk = check_privacy_blocklist(candidate, home_dir=home_dir)
        if chk.allowed and candidate.is_dir():
            return candidate
    if source_repo:
        dec = evaluate_edge_path_access(policy, repo=source_repo, home_dir=home_dir, ib_home=ib_home)
        if dec.allowed and dec.resolved_path is not None and dec.resolved_path.is_dir():
            return dec.resolved_path
        for m in list_managed_repos(ib_home, home_dir=home_dir):
            alias = str(m.get("alias") or "")
            p = Path(str(m.get("path") or ""))
            if (alias == source_repo or source_repo in alias or p.name == source_repo) and p.is_dir():
                if check_privacy_blocklist(p, home_dir=home_dir).allowed:
                    return p
    # Fallback to first authorized root or managed repo
    dec_any = evaluate_edge_path_access(policy, repo=None, home_dir=home_dir, ib_home=ib_home)
    if dec_any.allowed and dec_any.resolved_path is not None and dec_any.resolved_path.is_dir():
        return dec_any.resolved_path
    for m in list_managed_repos(ib_home, home_dir=home_dir):
        p = Path(str(m.get("path") or ""))
        if p.is_dir() and check_privacy_blocklist(p, home_dir=home_dir).allowed:
            return p
    return None


def _scrub_author_result_preserving_lesson(payload: dict[str, Any]) -> dict[str, Any]:
    """Scrub non-lesson metadata without running line-truncating `redact_source` over JSON-fenced `lesson`."""
    out = dict(payload)
    lesson = out.pop("lesson", None)
    scrubbed = scrub_outbound_payload(out)
    if lesson is not None:
        scrubbed["lesson"] = lesson
    return scrubbed


def _build_local_author_llm_callable(
    ib_home: Path,
    *,
    byok_override: Mapping[str, Any] | None = None,
    llm_caller_override: LocalLlmCaller | None = None,
    fuse: _LocalAuthorTurnFuse | None = None,
    progress_cb: ProgressEmitter | None = None,
) -> Any | None:
    if llm_caller_override is not None:
        async def _wrapped_override(messages: list[dict[str, Any]], max_tokens: int | None = None) -> AuthorLlmReply:
            del max_tokens
            rep = await llm_caller_override(messages, [])
            return AuthorLlmReply(
                ok=rep.ok, content=rep.content, tokens_used=rep.tokens_used, model=rep.model, error=rep.error
            )
        return _wrapped_override

    plan: ModelExecutionPlan | None = None
    if isinstance(byok_override, Mapping) and byok_override.get("api_key") and byok_override.get("base_url") and byok_override.get("model"):
        plan = ModelExecutionPlan(
            plan="A",
            source="edge_forwarded_byok",
            direct_vendor_call=True,
            provider=str(byok_override.get("provider") or "custom"),
            base_url=str(byok_override["base_url"]),
            model=str(byok_override["model"]),
            api_key=str(byok_override["api_key"]),
        )
    else:
        kc = KeychainStore(fallback_path=ib_home / ".credentials")
        try:
            plan = resolve_model_execution_plan(ib_home, kc)
        except NoModelKeyError:
            return None

    if plan is None or not plan.direct_vendor_call:
        return None

    active_fuse = fuse or _LocalAuthorTurnFuse()
    direct_state = {"latched": False}

    async def _call(messages: list[dict[str, Any]], max_tokens: int | None = None) -> AuthorLlmReply:
        remaining = active_fuse.remaining_wall_seconds()
        if remaining <= 5.0:
            return AuthorLlmReply(ok=False, model=plan.model or "", error="本地精讲外层墙钟已耗尽，已中止生成。")

        loop = asyncio.get_running_loop()

        def _heartbeat(content_chars: int, reasoning_chars: int) -> None:
            if progress_cb is None:
                return
            hint = (
                f"本机流式生成中（已输出 {content_chars} 字）"
                if content_chars > 0
                else f"本机模型深度思考中（已思考 {reasoning_chars} 字）"
            )
            coro = progress_cb(
                "generating", hint, 55, {"content_chars": content_chars, "reasoning_chars": reasoning_chars}
            )
            try:
                asyncio.run_coroutine_threadsafe(coro, loop)
            except RuntimeError:
                coro.close()

        idle_cap = min(active_fuse.stream_idle_seconds, max(15.0, remaining))
        caller = build_byok_llm_caller(
            plan,
            timeout=remaining,
            max_tokens=max_tokens,
            disable_thinking=direct_state["latched"],
            stream=True,
            stream_idle_timeout=idle_cap,
            on_heartbeat=_heartbeat if progress_cb is not None else None,
        )
        rep = await caller(messages, [])
        tokens_total = rep.tokens_used

        # Auto-retry once with thinking disabled if reasoning exhausted output budget without content.
        reasoning_exhausted = (
            not rep.ok
            and not rep.content.strip()
            and (rep.finish_reason == "length" or rep.reasoning_chars > 0)
        )
        rem_retry = active_fuse.remaining_wall_seconds()
        if reasoning_exhausted and not direct_state["latched"] and rem_retry > 15.0:
            direct_state["latched"] = True
            if progress_cb is not None:
                await progress_cb(
                    "generating",
                    "深度思考耗尽了单次输出上限，自动切换直出模式重试一次",
                    52,
                    {"retry_mode": "disable_thinking"},
                )
            retry_caller = build_byok_llm_caller(
                plan,
                timeout=rem_retry,
                max_tokens=max_tokens,
                disable_thinking=True,
                stream=True,
                stream_idle_timeout=min(active_fuse.stream_idle_seconds, max(15.0, rem_retry)),
                on_heartbeat=_heartbeat if progress_cb is not None else None,
            )
            rep = await retry_caller(messages, [])
            tokens_total += rep.tokens_used
        if rep.ok and (rep.finish_reason or "").lower() == "length":
            direct_state["latched"] = True

        return AuthorLlmReply(
            ok=rep.ok,
            content=rep.content,
            tokens_used=tokens_total,
            model=rep.model,
            error=rep.error,
            finish_reason=rep.finish_reason,
            reasoning_chars=rep.reasoning_chars,
        )

    return _call


async def run_local_curriculum_author(
    ib_home: Path | str,
    params: Mapping[str, Any],
    *,
    progress_cb: ProgressEmitter | None = None,
    llm_caller_override: LocalLlmCaller | None = None,
    home_dir: Path | None = None,
    server_url: str | None = None,
    allow_unlisted_repo_path: bool = False,
    local_only: bool = False,
    resolved_repo_root: Path | None = None,
) -> dict[str, Any]:
    """Execute one curriculum authoring job locally on the Edge host."""
    resolved_home = ensure_ib_layout(ib_home)
    task_id = params.get("task_id")
    mode = str(params.get("mode") or "create")
    content_format = str(params.get("content_format") or "markdown").strip() or "markdown"
    runner_type = str(params.get("runner_type") or "builtin")
    runner_id = str(params.get("runner_id") or "builtin")
    external_key = str(params.get("external_key") or "lesson")
    topic = str(params.get("topic") or external_key)
    source_repo = str(params.get("source_repo") or "") or None

    repo_root = resolved_repo_root or _resolve_target_repo(
        resolved_home,
        source_repo=source_repo,
        repo_path=str(params.get("repo_path") or "") or None,
        home_dir=home_dir,
        allow_unlisted_repo_path=allow_unlisted_repo_path,
    )
    if mode in {"create", "update"} and repo_root is None:
        return {
            "ok": False,
            "task_id": task_id,
            "runner_id": runner_id,
            "error_code": "LOCAL_REPO_NOT_FOUND",
            "error": f"本机未找到匹配的授权仓库（source_repo={source_repo or '<default>'}）。请先运行 `interviewbuddy policy add <repo_dir>`。",
        }

    # ADR 0013 fail-closed dual-side opt-in: both cloud flag AND local CLI disclosure grant required.
    if local_only:
        effective_disclosure = True
    else:
        cloud_allowed = bool(params.get("source_disclosure_allowed", False))
        policy = load_device_policy(resolved_home)
        cfg = load_config(resolved_home)
        eff_server = (server_url or str(cfg.get("server_url") or "")).strip() or None
        local_allowed = (
            True
            if repo_root is None
            else bool(
                local_source_disclosure_allowed(
                    policy,
                    repo_root,
                    server_url=eff_server,
                    ib_home=resolved_home,
                    home_dir=home_dir,
                )
            )
        )
        effective_disclosure = cloud_allowed and local_allowed

    # Mode B: Locally whitelisted headless CLI adapter (Push-A2A)
    if runner_type == "cli_adapter" and runner_id != "builtin":
        if progress_cb:
            await progress_cb("cli_runner", f"调用本机白名单 CLI Agent ({runner_id}) 生成精讲", 30, {})
        prompt_md = (
            build_html_task_pack_markdown(dict(params))
            if content_format == "html_explorable"
            else build_task_pack_markdown(dict(params))
        )
        cli_res = await asyncio.to_thread(
            invoke_local_cli_runner,
            resolved_home,
            runner_id,
            prompt_md,
            cwd=repo_root or resolved_home,
        )
        if not cli_res.get("ok"):
            return {
                "ok": False,
                "task_id": task_id,
                "runner_id": runner_id,
                "error_code": cli_res.get("error_code") or "CLI_RUNNER_FAILED",
                "error": cli_res.get("error") or "Local CLI runner failed.",
            }
        raw_payload = cli_res["payload"]
        lesson = raw_payload.get("lesson") if isinstance(raw_payload.get("lesson"), dict) else raw_payload
        stale_props = raw_payload.get("stale_memory_proposals") if isinstance(raw_payload.get("stale_memory_proposals"), list) else []
        if content_format == "html_explorable" or lesson.get("content_format") == "html_explorable":
            if progress_cb:
                await progress_cb("verify", "对外部 CLI 产物执行隐私脱敏与 HTML 安全静态门禁校验", 85, {})
            sanitized = sanitize_lesson_for_cloud_policy(
                {**lesson, "content_format": "html_explorable"},
                source_disclosure_allowed=effective_disclosure,
            )
            val = await asyncio.to_thread(validate_explorable_lesson, sanitized)
            return _scrub_author_result_preserving_lesson({
                "ok": bool(val["ok"]),
                "task_id": task_id,
                "runner_id": runner_id,
                "generation_mode": "real_llm",
                "lesson": sanitized,
                "validation": val,
                "stale_memory_proposals": stale_props,
                "telemetry": {
                    "runner_id": runner_id,
                    "content_format": "html_explorable",
                    "source_redacted": not effective_disclosure,
                },
                "error": None if val["ok"] else f"CLI runner HTML failed validation ({len(val['errors'])} errors)",
            })
        if progress_cb:
            await progress_cb("verify", "对外部 CLI 产物执行本机磁盘源码核验", 85, {})
        lesson, adjs = auto_reanchor_code_walkthroughs(lesson, repo_root)
        val = validate_curriculum_lesson(lesson, repo_root, mode="repo_lesson" if repo_root else "concept_lesson", check_disk=repo_root is not None)
        sanitized = sanitize_lesson_for_cloud_policy(lesson, source_disclosure_allowed=effective_disclosure)
        if not effective_disclosure:
            val = validate_curriculum_lesson(sanitized, repo_root, mode="repo_lesson" if repo_root else "concept_lesson", check_disk=repo_root is not None, allow_redacted_code=True)
        return _scrub_author_result_preserving_lesson({
            "ok": bool(val["ok"]),
            "task_id": task_id,
            "runner_id": runner_id,
            "generation_mode": "real_llm",
            "lesson": sanitized,
            "validation": val,
            "stale_memory_proposals": stale_props,
            "telemetry": {"runner_id": runner_id, "reanchored_blocks": len(adjs), "source_redacted": not effective_disclosure},
            "error": None if val["ok"] else f"CLI runner output failed validation ({len(val['errors'])} errors)",
        })

    # Mode A: Built-in Author Engine (HTML explorable or 5-stage Markdown)
    outer_fuse = _LocalAuthorTurnFuse(
        max_wall_seconds=float(params.get("wall_fuse_seconds") or _DEFAULT_LOCAL_AUTHOR_WALL_SECONDS),
    )
    llm_callable = _build_local_author_llm_callable(
        resolved_home,
        byok_override=params.get("byok") if isinstance(params.get("byok"), Mapping) else None,
        llm_caller_override=llm_caller_override,
        fuse=outer_fuse,
        progress_cb=progress_cb,
    )
    eff_mode = "update" if mode == "update" else ("concept_cloud" if repo_root is None else "create")
    if content_format == "html_explorable":
        engine_res = await author_html_explorable_lesson(
            llm_caller=llm_callable,
            mode=eff_mode,
            topic=topic,
            external_key=external_key,
            domain_id=params.get("domain_id"),
            topic_id=str(params.get("topic_id") or external_key)[:80],
            order_no=params.get("order_no"),
            source_repo=source_repo or (repo_root.name if repo_root else None),
            repo_root=repo_root,
            personalization_packet=params.get("personalization_packet") if isinstance(params.get("personalization_packet"), dict) else {},
            existing_lesson=params.get("existing_lesson") if isinstance(params.get("existing_lesson"), dict) else None,
            focus_paths=list(params.get("focus_paths") or []),
            user_instructions=str(params.get("user_instructions") or ""),
            source_disclosure_allowed=effective_disclosure,
            progress_cb=progress_cb,
            fuse=outer_fuse,
        )
    else:
        engine_res = await author_curriculum_lesson(
            llm_caller=llm_callable,
            mode=eff_mode,
            topic=topic,
            external_key=external_key,
            domain_id=params.get("domain_id"),
            topic_id=str(params.get("topic_id") or external_key)[:80],
            order_no=params.get("order_no"),
            source_repo=source_repo or (repo_root.name if repo_root else None),
            repo_root=repo_root,
            personalization_packet=params.get("personalization_packet") if isinstance(params.get("personalization_packet"), dict) else {},
            existing_lesson=params.get("existing_lesson") if isinstance(params.get("existing_lesson"), dict) else None,
            focus_paths=list(params.get("focus_paths") or []),
            user_instructions=str(params.get("user_instructions") or ""),
            source_disclosure_allowed=effective_disclosure,
            progress_cb=progress_cb,
            fuse=outer_fuse,
        )
    return _scrub_author_result_preserving_lesson({
        **engine_res,
        "task_id": task_id,
        "runner_id": runner_id,
    })


__all__ = ["run_local_curriculum_author"]
