"""Daemon-triggered durable task worker with lease renewal and local policy enforcement."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import threading
from typing import Any

import httpx

from interviewbuddy_cli.keychain import KeychainStore
from interviewbuddy_cli.local_policy import LocalPolicyDecision, evaluate_task_policy, mailbox_disclosure_allowed
from interviewbuddy_cli.state_db import (
    DeviceStateDB,
    ensure_ib_layout,
    load_config,
    load_device_policy,
)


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
        from interviewbuddy_cli import device_agent as _device_agent

        policy = load_device_policy(self.ib_home)
        decision = evaluate_task_policy(task, policy=policy, state_db=self.state_db, ib_home=self.ib_home)
        if not decision.allowed or decision.action != "execute" or not mailbox_disclosure_allowed(task, policy, ib_home=self.ib_home, server_url=self.server_url, decision=decision):
            reason = "SOURCE_DISCLOSURE_NOT_AUTHORIZED: fresh local policy, purpose and destination grant required"
            self.client.post(f"/api/v1/devices/tasks/{task['id']}/reject", headers=self._headers(), json={"lease_token": task["lease_token"], "fencing_token": task["fencing_token"], "reason": reason})
            self.state_db.upsert_task_mirror({**task, "status": "rejected", "error_message": reason})
            return True
        handler = _device_agent.get_task_handler(task["kind"])
        lease_body = {"lease_token": task["lease_token"], "fencing_token": task["fencing_token"]}
        if handler is None:
            self.client.post(
                f"/api/v1/devices/tasks/{task['id']}/fail",
                headers=self._headers(),
                json={**lease_body, "error_message": f"No handler registered for {task['kind']}"},
            )
            return True

        ctx = _device_agent.DeviceTaskContext(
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


__all__ = ["DeviceAgentWorker"]
