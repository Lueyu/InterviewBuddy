"""Daemon worker for explicit durable tasks with lease renewal, local policy gate, and task handler registry."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any
from urllib.parse import urlsplit

from codekit import (
    CodeTestCase,
    DockerSandbox,
    LocalLibraryIndex,
    LocalRepoSourceProvider,
    SandboxConfig,
    SandboxExecRequest,
    build_deep_card,
    build_fast_card,
    fast_grep_repo,
    run_readonly_command,
)
from codekit.git_fetch import (
    GitFetchError,
    hardened_archive_fetch,
    hardened_git_clone,
)
import httpx

from interviewbuddy_cli.auth_ladder import resolve_git_auth
from interviewbuddy_cli.host_policy import evaluate_host_policy
from interviewbuddy_cli.keychain import KeychainStore
from interviewbuddy_cli.local_policy import LocalPolicyDecision, evaluate_task_policy, mailbox_disclosure_allowed
from interviewbuddy_cli.privacy_guard import check_privacy_blocklist
from interviewbuddy_cli.profile_sync import list_local_profile_docs
from interviewbuddy_cli.state_db import (
    DeviceStateDB,
    ensure_ib_layout,
    load_config,
    load_device_policy,
)


@dataclass
class DeviceTaskContext:
    ib_home: Path
    state_db: DeviceStateDB
    keychain: KeychainStore
    policy: dict[str, Any]
    server_url: str
    device_token: str
    client: httpx.Client
    task: dict[str, Any]

    def report_progress(
        self,
        *,
        status: str | None = None,
        progress: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not mailbox_disclosure_allowed(self.task, load_device_policy(self.ib_home), ib_home=self.ib_home, server_url=self.server_url):
            raise PermissionError("SOURCE_DISCLOSURE_NOT_AUTHORIZED: local grant was revoked")
        payload: dict[str, Any] = {
            "lease_token": self.task["lease_token"],
            "fencing_token": self.task["fencing_token"],
        }
        if status is not None:
            payload["status"] = status
        if progress is not None:
            payload["progress"] = progress
        resp = self.client.post(
            f"/api/v1/devices/tasks/{self.task['id']}/progress",
            headers={"Authorization": f"Bearer {self.device_token}"},
            json=payload,
        )
        resp.raise_for_status()
        return resp.json()


TaskHandler = Callable[[dict[str, Any], LocalPolicyDecision, DeviceTaskContext], dict[str, Any]]
_TASK_HANDLERS: dict[str, TaskHandler] = {}


def register_task_handler(kind: str, fn: TaskHandler) -> None:
    """Register or override a handler for a specific DeviceTask kind (used by W3-D/W3-F integrations)."""
    _TASK_HANDLERS[str(kind).strip()] = fn


def get_task_handler(kind: str) -> TaskHandler | None:
    return _TASK_HANDLERS.get(str(kind).strip())


def _handle_project_scan(task: dict[str, Any], decision: LocalPolicyDecision, ctx: DeviceTaskContext) -> dict[str, Any]:
    repo_path = decision.resolved_repo_path
    assert repo_path is not None
    card = build_fast_card(repo_path, allow_excerpts=decision.allow_excerpts)
    return {
        "card_id": card["card_id"],
        "commit_sha": card["repo"]["commit_sha"],
        "summary": card["summary"],
        "project_card": card,
    }


def _handle_project_refresh_card(task: dict[str, Any], decision: LocalPolicyDecision, ctx: DeviceTaskContext) -> dict[str, Any]:
    repo_path = decision.resolved_repo_path
    assert repo_path is not None
    phase = str((task.get("params") or {}).get("phase") or "deep")
    builder = build_deep_card if phase == "deep" else build_fast_card
    card = builder(repo_path, allow_excerpts=decision.allow_excerpts)
    payload: dict[str, Any] = {
        "card_id": card["card_id"],
        "commit_sha": card["repo"]["commit_sha"],
        "summary": card["summary"],
        "project_card": card,
    }
    if phase == "deep":
        payload["generation_mode"] = "degraded_no_llm"
        payload["degraded"] = True
    return payload


def _handle_project_deep_dive(task: dict[str, Any], decision: LocalPolicyDecision, ctx: DeviceTaskContext) -> dict[str, Any]:
    repo_path = decision.resolved_repo_path
    assert repo_path is not None
    params = task.get("params") or {}
    query = str(params.get("question") or params.get("entry_hint") or "").strip()
    provider = LocalRepoSourceProvider(repo_path, allow_excerpts=decision.allow_excerpts)
    search_res = provider.search_text(query=query.split()[0] if query else "def", limit=10)
    matches = search_res.get("matches") or []
    evidence = [
        {
            "path": m["path"],
            "line_start": m["line"],
            "line_end": m["line"],
            **({"excerpt": m.get("excerpt")} if decision.allow_excerpts and m.get("excerpt") else {}),
        }
        for m in matches[:8]
    ]
    return {
        "generation_mode": "degraded_no_llm",
        "degraded": True,
        "summary": f"Found {len(evidence)} source reference(s) for query in {repo_path.name}.",
        "call_chain": [f"{e['path']}:{e['line_start']}" for e in evidence],
        "evidence": evidence,
        "unknowns": [] if evidence else ["No direct symbol match found in indexed files."],
    }


def _handle_project_git_digest(task: dict[str, Any], decision: LocalPolicyDecision, _ctx: DeviceTaskContext) -> dict[str, Any]:
    repo_path = decision.resolved_repo_path
    assert repo_path is not None
    params = task.get("params") or {}
    if params.get("argv"):
        cmd_res = run_readonly_command(
            repo_path,
            list(params["argv"]),
            registered_repos=[repo_path],
        )
        return {
            "latest_sha": "",
            "ok": bool(cmd_res.get("ok")),
            "exit_code": cmd_res.get("exit_code"),
            "stdout": str(cmd_res.get("stdout") or ""),
            "stderr": str(cmd_res.get("stderr") or ""),
            "summary": str(cmd_res.get("stdout") or cmd_res.get("stderr") or "")[:2000],
            "changed_files": [],
            "behind": False,
        }
    if not (repo_path / ".git").exists():
        return {"latest_sha": "workspace-local", "summary": "Directory is not a git repository.", "changed_files": [], "behind": False}
    head = subprocess.run(["git", "-C", str(repo_path), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10, shell=False)
    latest_sha = head.stdout.strip() if head.returncode == 0 else ""
    since_sha = str(params.get("since_sha") or "").strip()
    args = ["git", "-C", str(repo_path), "log", "--oneline", "--name-only"]
    args.extend([f"{since_sha}..HEAD"] if since_sha else ["-n", "10"])
    log_proc = subprocess.run(args, capture_output=True, text=True, timeout=15, shell=False)
    changed = sorted({ln.strip() for ln in log_proc.stdout.splitlines() if "/" in ln or "." in ln})[:40]
    behind = bool(since_sha and latest_sha and since_sha != latest_sha)
    return {
        "latest_sha": latest_sha,
        "summary": (log_proc.stdout.strip() or f"HEAD at {latest_sha}")[:2000],
        "changed_files": changed,
        "behind": behind,
    }


def _handle_knowledge_search(task: dict[str, Any], decision: LocalPolicyDecision, ctx: DeviceTaskContext) -> dict[str, Any]:
    params = task.get("params") or {}
    op = str(params.get("op") or "library_search")
    if decision.resolved_repo_path is not None:
        provider = LocalRepoSourceProvider(decision.resolved_repo_path, allow_excerpts=decision.allow_excerpts)
        if op == "list_tree":
            res = provider.list_tree(path=str(params.get("path") or ""), max_depth=int(params.get("max_depth") or 3), limit=int(params.get("limit") or 200))
            return {**res, "excerpts_allowed": decision.allow_excerpts}
        if op == "read_skeletons":
            res = provider.read_skeletons(paths=list(params.get("paths") or ()))
            return {**res, "excerpts_allowed": decision.allow_excerpts}
        if op == "read_slices":
            res = provider.read_slices(slices=list(params.get("slices") or ()))
            if not decision.allow_excerpts:
                for sl in res.get("slices") or ():
                    sl.pop("content", None)
            return {**res, "excerpts_allowed": decision.allow_excerpts}
        if op == "search_text":
            res = provider.search_text(query=str(params.get("query") or ""), path_prefix=str(params.get("path_prefix") or ""), limit=int(params.get("limit") or 30))
            if not decision.allow_excerpts:
                for m in res.get("matches") or ():
                    m.pop("excerpt", None)
            return {**res, "excerpts_allowed": decision.allow_excerpts}
        # Default zero-index search
        res = fast_grep_repo(
            decision.resolved_repo_path,
            str(params.get("query") or ""),
            limit=int(params.get("top_k") or 8),
            allowed=lambda p: check_privacy_blocklist(p).allowed,
        )
        if not res.get("ok"):
            raise RuntimeError(f"{res.get('error_code') or 'SEARCH_FAILED'}: {res.get('message') or 'Search failed'}")
        hits = list(res.get("matches") or ())
        if not decision.allow_excerpts:
            hits = [{"path": h.get("path"), "line": h.get("line")} for h in hits]
        return {"hits": hits, "excerpts_allowed": decision.allow_excerpts}

    if decision.resolved_library_path is not None:
        coll = str(params.get("collection") or decision.resolved_library_path.name)
        lib_db = ctx.ib_home / "library-index" / f"{coll}.sqlite"
        with LocalLibraryIndex(lib_db) as lib_idx:
            lib_idx.sync_collection(decision.resolved_library_path)
            hits = lib_idx.search(str(params.get("query") or ""), limit=int(params.get("top_k") or 8))
        return {"hits": hits, "excerpts_allowed": True}

    return {"hits": [], "summary": "No search target resolved", "excerpts_allowed": False}


def _handle_profile_pull(task: dict[str, Any], _decision: LocalPolicyDecision, ctx: DeviceTaskContext) -> dict[str, Any]:
    docs = list_local_profile_docs(ctx.ib_home)
    requested = set(str(p) for p in ((task.get("params") or {}).get("paths") or ()))
    if requested:
        docs = [d for d in docs if d["path"] in requested]
    return {"docs": docs, "summary": f"Prepared {len(docs)} authored document(s)."}


def _create_local_sandbox() -> DockerSandbox:
    return DockerSandbox(SandboxConfig.from_settings())


def _run_local_sandbox(
    req: SandboxExecRequest,
    *,
    registered_repos: list[Path] | None = None,
) -> dict[str, Any]:
    sandbox = _create_local_sandbox()
    res = asyncio.run(sandbox.execute_cold(req, registered_repos=registered_repos))
    return {
        "ok": res.ok,
        "status": res.status,
        "exit_code": res.exit_code,
        "stdout": res.stdout,
        "stderr": res.stderr,
        "duration_ms": res.duration_ms,
        "passed_count": res.passed_count,
        "total_count": res.total_count,
        "test_results": list(res.test_results),
        "cleaned_up": res.cleaned_up,
    }


def _handle_sandbox_verify_code(task: dict[str, Any], _decision: LocalPolicyDecision, _ctx: DeviceTaskContext) -> dict[str, Any]:
    params = task.get("params") or {}
    cases = [CodeTestCase.model_validate(tc) for tc in (params.get("test_cases") or ())]
    raw_timeout = params.get("timeout_seconds")
    req = SandboxExecRequest(
        purpose=str(params.get("purpose") or "snippet_verify"),  # type: ignore[arg-type]
        language="python",
        code=str(params.get("code") or ""),
        test_cases=cases,
        read_only_files=params.get("read_only_files"),
        timeout_seconds=min(15.0, float(raw_timeout)) if raw_timeout is not None else None,
        stdin=params.get("stdin"),
    )
    return _run_local_sandbox(req)


def _handle_sandbox_run_repo_tests(task: dict[str, Any], decision: LocalPolicyDecision, _ctx: DeviceTaskContext) -> dict[str, Any]:
    repo_path = decision.resolved_repo_path
    cmd = decision.test_command
    if repo_path is None or not cmd:
        raise RuntimeError("Pre-registered repo path and test command are required for sandbox.run_repo_tests")
    params = task.get("params") or {}
    raw_timeout = params.get("timeout_seconds")
    req = SandboxExecRequest(
        purpose="readonly_unittest",
        language="python",
        repo_dir=str(repo_path),
        command=list(cmd),
        timeout_seconds=min(15.0, float(raw_timeout)) if raw_timeout is not None else None,
    )
    return _run_local_sandbox(req, registered_repos=[repo_path])


def _safe_clone_slug(url: str) -> str:
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:10]
    tail = (urlsplit(url).path or "repo").strip("/").split("/")[-1] or "repo"
    clean_tail = re.sub(r"[^A-Za-z0-9._-]+", "-", tail).removesuffix(".git")[:40] or "repo"
    return f"{clean_tail}-{digest}"


def _extract_host_for_url(url: str) -> str:
    clean = str(url or "").strip()
    if clean.lower().startswith("git@") and ":" in clean:
        return clean.split("@", 1)[1].split(":", 1)[0].strip().lower()
    return (urlsplit(clean).hostname or "").strip().lower()


def _handle_source_import_url(task: dict[str, Any], decision: LocalPolicyDecision, ctx: DeviceTaskContext) -> dict[str, Any]:
    if not mailbox_disclosure_allowed(task, load_device_policy(ctx.ib_home), ib_home=ctx.ib_home, server_url=ctx.server_url):
        raise PermissionError("SOURCE_DISCLOSURE_NOT_AUTHORIZED: old repository import needs a fresh local grant")
    params = task.get("params") or {}
    url = str(params.get("url") or "").strip()
    branch = str(params.get("branch") or "").strip() or None
    cfg_path = ctx.ib_home / "device.yaml"
    trusted_pub = list(ctx.policy.get("trusted_public_hosts") or ()) + list(ctx.policy.get("trusted_hosts") or ())
    host = _extract_host_for_url(url)
    if host and host not in trusted_pub and decision.scope_key == f"host:{host}":
        # If local_policy approved a confirm_required/trusted host, propagate trust to codekit.git_fetch
        if decision.allowed:
            trusted_pub.append(host)
    trusted_priv = list(ctx.policy.get("trusted_private_hosts") or ())
    host_dec = evaluate_host_policy(
        url,
        trusted_hosts=trusted_pub,
        trusted_private_hosts=trusted_priv,
        config_path=cfg_path,
    )
    if not host_dec.allowed:
        raise RuntimeError(f"Host blocked by local trust policy ({host_dec.reason_code}): {host_dec.message}")

    dest_dir = ctx.ib_home / "repos" / _safe_clone_slug(url)
    is_archive = urlsplit(url).path.lower().endswith((".zip", ".tar.gz", ".tgz"))
    cred_path = ctx.ib_home / "credentials"

    def _do_fetch(token: str | None) -> Any:
        if is_archive:
            return hardened_archive_fetch(
                url,
                dest_dir,
                auth_token=token,
                trusted_hosts=trusted_pub,
                trusted_private_hosts=trusted_priv,
                config_path=cfg_path,
            )
        return hardened_git_clone(
            url,
            dest_dir,
            branch=branch,
            auth_token=token,
            trusted_hosts=trusted_pub,
            trusted_private_hosts=trusted_priv,
            config_path=cfg_path,
        )

    try:
        fetch_res = _do_fetch(None)
    except GitFetchError:
        def _status_cb(payload: dict[str, Any]) -> None:
            try:
                safe_prog = {k: v for k, v in payload.items() if k != "token"}
                ctx.report_progress(
                    status="awaiting_user_auth" if payload.get("status") == "awaiting_user_auth" else "leased",
                    progress=safe_prog,
                )
            except Exception:
                pass

        auth = resolve_git_auth(host_dec.host, credentials_path=cred_path, status_callback=_status_cb)
        if not auth.ok or not auth.token:
            raise RuntimeError(f"Git authentication failed for {host_dec.host}: {auth.message or auth.status}")
        fetch_res = _do_fetch(auth.token)

    card = build_deep_card(
        fetch_res.local_path,
        allow_excerpts=decision.allow_excerpts,
    )
    if ctx.server_url and ctx.device_token:
        if not mailbox_disclosure_allowed(task, load_device_policy(ctx.ib_home), ib_home=ctx.ib_home, server_url=ctx.server_url):
            raise PermissionError("SOURCE_DISCLOSURE_NOT_AUTHORIZED: local grant was revoked")
        try:
            ctx.client.post(
                "/api/v1/project-cards/import",
                headers={"Authorization": f"Bearer {ctx.device_token}"},
                json=card,
            )
        except Exception:
            pass
    return {
        "card_id": card["card_id"],
        "commit_sha": card["repo"]["commit_sha"],
        "summary": card["summary"],
        "project_card": card,
        "generation_mode": "degraded_no_llm",
        "degraded": True,
    }


def _install_default_handlers() -> None:
    defaults: dict[str, TaskHandler] = {
        "project.scan": _handle_project_scan,
        "project.refresh_card": _handle_project_refresh_card,
        "project.deep_dive": _handle_project_deep_dive,
        "project.git_digest": _handle_project_git_digest,
        "knowledge.search": _handle_knowledge_search,
        "profile.pull": _handle_profile_pull,
        "sandbox.verify_code": _handle_sandbox_verify_code,
        "sandbox.run_repo_tests": _handle_sandbox_run_repo_tests,
        "source.import_url": _handle_source_import_url,
    }
    for kind, fn in defaults.items():
        _TASK_HANDLERS.setdefault(kind, fn)


_install_default_handlers()


class DeviceAgentWorker:
    """Daemon-triggered task consumer enforcing local policy & fencing leases."""

    def __init__(
        self,
        *,
        ib_home: Path | str | None = None,
        server_url: str | None = None,
        device_token: str | None = None,
        keychain: KeychainStore | None = None,
        client: httpx.Client | None = None,
        on_confirm: Callable[[dict[str, Any], LocalPolicyDecision], bool] | None = None,
        fail_fast_on_uninteractive_confirm: bool = False,
    ) -> None:
        self.ib_home = ensure_ib_layout(ib_home)
        cfg = load_config(self.ib_home)
        self.server_url = (server_url or str(cfg.get("server_url") or "")).rstrip("/")
        self.keychain = keychain or KeychainStore(fallback_path=self.ib_home / ".credentials")
        self.device_token = device_token or self.keychain.get_secret("device_token") or ""
        self.state_db = DeviceStateDB(self.ib_home / "device.sqlite")
        self._owns_client = client is None
        self.client = client or httpx.Client(base_url=self.server_url, timeout=35.0)
        self.on_confirm = on_confirm
        self.fail_fast_on_uninteractive_confirm = bool(fail_fast_on_uninteractive_confirm)

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.device_token}"}

    def poll_once(self, *, wait: int = 0) -> bool:
        if wait != 0:
            raise ValueError("Device tasks are drained on daemon wake-up; long polling is retired.")
        resp = self.client.get("/api/v1/devices/tasks/next", params={"wait": wait}, headers=self._headers())
        if resp.status_code in (401, 403):
            raise PermissionError(f"Device token rejected (HTTP {resp.status_code})")
        resp.raise_for_status()
        task = resp.json().get("task")
        if not task:
            return False

        self.state_db.upsert_task_mirror(task)
        policy = load_device_policy(self.ib_home)
        decision = evaluate_task_policy(task, policy=policy, state_db=self.state_db, ib_home=self.ib_home)
        lease_body = {"lease_token": task["lease_token"], "fencing_token": task["fencing_token"]}

        if decision.action == "reject" or not decision.allowed:
            self.state_db.append_job_log(task["id"], "warn", f"Rejected: {decision.reason_code}")
            self.client.post(
                f"/api/v1/devices/tasks/{task['id']}/reject",
                headers=self._headers(),
                json={**lease_body, "reason": decision.message},
            )
            self.state_db.upsert_task_mirror({**task, "status": "rejected", "error_message": decision.message})
            return True

        if decision.action == "prompt_confirm":
            approved = False
            if self.on_confirm is not None:
                approved = bool(self.on_confirm(task, decision))
                self.state_db.record_approval(
                    task["id"], task["kind"], decision.scope_key, decision="approved" if approved else "rejected"
                )
            if not approved:
                if self.on_confirm is None and self.fail_fast_on_uninteractive_confirm:
                    reason = (
                        f"LOCAL_APPROVAL_REQUIRED: {decision.message or 'Task requires interactive local approval.'} "
                        "Approve in a trusted local terminal or grant the workspace policy and retry."
                    )
                    self.state_db.append_job_log(task["id"], "warn", f"Rejected (headless confirm): {reason}")
                    self.client.post(
                        f"/api/v1/devices/tasks/{task['id']}/reject",
                        headers=self._headers(),
                        json={**lease_body, "reason": reason},
                    )
                    self.state_db.upsert_task_mirror({**task, "status": "rejected", "error_message": reason})
                elif self.on_confirm is None:
                    self.client.post(
                        f"/api/v1/devices/tasks/{task['id']}/progress",
                        headers=self._headers(),
                        json={**lease_body, "status": "awaiting_local_approval", "progress": {"scope_key": decision.scope_key, "message": decision.message}},
                    )
                    self.state_db.upsert_task_mirror({**task, "status": "awaiting_local_approval"})
                else:
                    self.client.post(
                        f"/api/v1/devices/tasks/{task['id']}/reject",
                        headers=self._headers(),
                        json={**lease_body, "reason": "Declined by local user"},
                    )
                    self.state_db.upsert_task_mirror({**task, "status": "rejected"})
                return True

        return self._execute_task(task, decision, policy)

    def _execute_task(self, task: dict[str, Any], decision: LocalPolicyDecision, policy: dict[str, Any]) -> bool:
        policy = load_device_policy(self.ib_home)
        decision = evaluate_task_policy(task, policy=policy, state_db=self.state_db, ib_home=self.ib_home)
        if not decision.allowed or decision.action != "execute" or not mailbox_disclosure_allowed(task, policy, ib_home=self.ib_home, server_url=self.server_url, decision=decision):
            reason = "SOURCE_DISCLOSURE_NOT_AUTHORIZED: fresh local policy, purpose and destination grant required"
            self.client.post(f"/api/v1/devices/tasks/{task['id']}/reject", headers=self._headers(), json={"lease_token": task["lease_token"], "fencing_token": task["fencing_token"], "reason": reason})
            self.state_db.upsert_task_mirror({**task, "status": "rejected", "error_message": reason})
            return True
        handler = get_task_handler(task["kind"])
        lease_body = {"lease_token": task["lease_token"], "fencing_token": task["fencing_token"]}
        if handler is None:
            self.client.post(
                f"/api/v1/devices/tasks/{task['id']}/fail",
                headers=self._headers(),
                json={**lease_body, "error_message": f"No handler registered for {task['kind']}"},
            )
            return True

        ctx = DeviceTaskContext(
            ib_home=self.ib_home,
            state_db=self.state_db,
            keychain=self.keychain,
            policy=policy,
            server_url=self.server_url,
            device_token=self.device_token,
            client=self.client,
            task=task,
        )
        stop_hb = threading.Event()

        def _hb_loop() -> None:
            while not stop_hb.wait(30.0):
                try:
                    ctx.report_progress(status="leased", progress={"heartbeat": True})
                except Exception:
                    break

        hb_thread = threading.Thread(target=_hb_loop, daemon=True)
        hb_thread.start()
        try:
            result = handler(task, decision, ctx)
            if not mailbox_disclosure_allowed(task, load_device_policy(self.ib_home), ib_home=self.ib_home, server_url=self.server_url):
                raise PermissionError("SOURCE_DISCLOSURE_NOT_AUTHORIZED: local grant revoked before result upload")
            response = self.client.post(
                f"/api/v1/devices/tasks/{task['id']}/complete",
                headers=self._headers(),
                json={**lease_body, "result": result},
            )
            response.raise_for_status()
            self.state_db.upsert_task_mirror({**task, "status": "done", "result": result})
            self.state_db.append_job_log(task["id"], "info", "Completed")
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}" if mailbox_disclosure_allowed(task, load_device_policy(self.ib_home), ib_home=self.ib_home, server_url=self.server_url) else "SOURCE_DISCLOSURE_NOT_AUTHORIZED: local grant revoked"
            self.client.post(
                f"/api/v1/devices/tasks/{task['id']}/fail",
                headers=self._headers(),
                json={**lease_body, "error_message": err[:1800]},
            )
            self.state_db.upsert_task_mirror({**task, "status": "failed", "error_message": err[:1800]})
            self.state_db.append_job_log(task["id"], "error", err)
        finally:
            stop_hb.set()
            hb_thread.join(timeout=1.0)
        return True


__all__ = [
    "DeviceAgentWorker",
    "DeviceTaskContext",
    "TaskHandler",
    "get_task_handler",
    "register_task_handler",
]
