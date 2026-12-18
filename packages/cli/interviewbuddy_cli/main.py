"""InterviewBuddy v3 host-native CLI (`pair`, `daemon`, `agent`, `policy`, `research`, `plugin`, `byok`, `mcp`, `selfhost`)."""
from __future__ import annotations

import argparse
import asyncio
import getpass
from importlib import metadata as importlib_metadata
import json
import os
import socket
import sys
from pathlib import Path
from typing import Any, Sequence

import httpx
from rich.console import Console

from interviewbuddy_cli.byok_sync import (
    NoModelKeyError,
    clear_local_key,
    resolve_model_execution_plan,
    set_local_key,
    sync_cloud_byok,
)
from interviewbuddy_cli.curriculum import load_curriculum_items_from_path, push_curriculum_items
from interviewbuddy_cli.daemon_ws import (
    EdgeDaemonWsClient,
    install_daemon_autostart,
    read_daemon_state,
    restart_daemon,
    start_daemon_background,
    stop_daemon,
)
from interviewbuddy_cli.grill import push_project_card, run_research
from interviewbuddy_cli.keychain import KeychainStore
from interviewbuddy_cli.local_agent import run_local_troubleshoot_agent
from interviewbuddy_cli.local_agent_tools import LocalAgentContext
from interviewbuddy_cli.local_policy import (
    PrivacyBlocklistError,
    add_policy_root,
    get_policy_status,
    remove_policy_root,
    set_policy_mode,
)
from interviewbuddy_cli.mcp_bridge import install_mcp_config, run_mcp_stdio_server
from interviewbuddy_cli.model_setup import (
    run_model_list,
    run_model_remove,
    run_model_setup_wizard,
    run_model_test,
)
from interviewbuddy_cli.plugin_host import LocalPluginError, LocalPluginHost
from interviewbuddy_cli.runtime_upgrade import perform_same_origin_self_upgrade
from interviewbuddy_cli.selfhost import run_selfhost_down, run_selfhost_status, run_selfhost_up
from interviewbuddy_cli.state_db import (
    ensure_ib_layout,
    load_config,
    load_device_policy,
    save_config,
)

console = Console(legacy_windows=False)

CLI_COMMAND_GROUPS: tuple[str, ...] = (
    "pair",
    "daemon",
    "model",
    "agent",
    "policy",
    "research",
    "plugin",
    "byok",
    "mcp",
    "selfhost",
    "curriculum",
)
EIGHT_COMMAND_GROUPS: tuple[str, ...] = CLI_COMMAND_GROUPS


def _load_auth(ib_home: Path) -> tuple[str, str, KeychainStore]:
    cfg = load_config(ib_home)
    server_url = str(cfg.get("server_url") or "http://127.0.0.1:8000").rstrip("/")
    kc = KeychainStore(fallback_path=ib_home / ".credentials")
    tok = kc.get_secret("device_token") or ""
    return server_url, tok, kc


def _cmd_pair(args: argparse.Namespace, ib_home: Path, *, http_client: httpx.Client | None = None) -> int:
    code = (args.code_opt or args.code_pos or "").strip()
    if not code:
        console.print("[red]Missing 6-digit pairing code (e.g. `interviewbuddy pair 123456`).[/red]")
        return 2
    server_url = (args.server or str(load_config(ib_home).get("server_url") or "http://127.0.0.1:8000")).rstrip("/")
    dev_name = args.name or socket.gethostname() or "Local-Device"
    policy = load_device_policy(ib_home)
    repos = [{"alias": alias} for alias in (policy.get("repos") or {})]
    own_client = http_client is None
    client = http_client or httpx.Client(base_url=server_url, timeout=15.0)
    try:
        resp = client.post(
            "/api/v1/devices/pair/complete",
            json={
                "code": code,
                "device_name": dev_name,
                "capabilities": ["codekit", "git", "wss", "local_plugins", "source_disclosure_v1"],
                "repos": repos,
            },
        )
        resp.raise_for_status()
        data = resp.json()
        kc = KeychainStore(fallback_path=ib_home / ".credentials")
        kc.set_secret("device_token", data["device_token"])
        save_config(
            ib_home,
            {
                **load_config(ib_home),
                "server_url": server_url,
                "device_id": data["device_id"],
                "device_name": data["name"],
                "workspace_id": data["workspace_id"],
                "byok_sync_enabled": bool(data.get("byok_sync_consented")),
            },
        )
        if data.get("byok_sync_consented"):
            sync_cloud_byok(client, device_token=data["device_token"], keychain=kc)
    finally:
        if own_client:
            client.close()
    console.print(f"[green]Paired device #{data['device_id']} ({data['name']}) with {server_url}[/green]")
    return 0


def _cmd_daemon(args: argparse.Namespace, ib_home: Path, *, http_client: httpx.Client | None = None) -> int:
    act = args.daemon_action
    if act == "status":
        state = read_daemon_state(ib_home)
        console.print_json(data=state)
        return 0
    if act == "stop":
        state = stop_daemon(ib_home)
        console.print_json(data=state)
        return 0
    if act == "restart":
        server_url, tok, _kc = _load_auth(ib_home)
        if not tok:
            console.print("[red]Device not paired yet. Run `interviewbuddy pair <code>` first.[/red]")
            return 2
        del server_url
        state = restart_daemon(ib_home)
        console.print_json(data=state)
        return 0
    if act == "upgrade":
        server_url, _tok, _kc = _load_auth(ib_home)
        res = perform_same_origin_self_upgrade(
            ib_home,
            server_url=server_url or None,
            force=bool(getattr(args, "force", False)),
            http_client=http_client,
        )
        if res.get("ok") and res.get("needs_restart") and not getattr(args, "no_restart", False):
            cur = read_daemon_state(ib_home)
            if cur.get("running"):
                res["daemon_state"] = restart_daemon(ib_home)
        console.print_json(data=res)
        return 0 if res.get("ok") else 1
    if act == "install-autostart":
        res = install_daemon_autostart(ib_home)
        console.print_json(data=res)
        return 0

    server_url, tok, _kc = _load_auth(ib_home)
    if not tok:
        console.print("[red]Device not paired yet. Run `interviewbuddy pair <code>` first.[/red]")
        return 2
    if args.once:
        client = EdgeDaemonWsClient(ib_home=ib_home, server_url=server_url, device_token=tok)
        ack = asyncio.run(client.run_once())
        console.print_json(data={"ok": True, "mode": "once", "ack": ack})
        return 0
    if args.foreground:
        client = EdgeDaemonWsClient(ib_home=ib_home, server_url=server_url, device_token=tok)
        try:
            asyncio.run(client.run_forever())
        except KeyboardInterrupt:
            pass
        return 0
    state = start_daemon_background(ib_home, force_restart=bool(getattr(args, "restart", False)))
    console.print_json(data=state)
    return 0


def _cmd_agent(args: argparse.Namespace, ib_home: Path, *, http_client: httpx.Client | None = None) -> int:
    raw_query = " ".join(args.query or ()).strip()
    is_doctor = raw_query.lower() == "doctor" or not raw_query
    if is_doctor:
        problem = "Inspect full local CLI, Edge WSS daemon, code fingerprint, network/server health, SQLite indexes, and repo state; report issues and fix them if repair is enabled."
        allow_repair = bool(args.fix) and not bool(args.readonly)
    else:
        problem = raw_query
        allow_repair = not bool(args.readonly)
    allow_shell = allow_repair and not bool(args.no_shell)
    auto_approve = bool(args.yes)
    server_url, tok, _kc = _load_auth(ib_home)

    async def _interactive_confirm(action_kind: str, summary: str, _scope: str) -> tuple[bool, str | None]:
        if auto_approve:
            return True, None
        if not sys.stdin.isatty():
            return False, "NON_INTERACTIVE_APPROVAL_REQUIRED"
        console.print(f"[yellow][Approval Required · {action_kind}][/yellow] {summary}")
        ans = input("Allow this local command? [y/N]: ").strip().lower()
        return (ans in ("y", "yes")), (None if ans in ("y", "yes") else "USER_DENIED_COMMAND")

    ctx = LocalAgentContext(
        ib_home=ib_home,
        server_url=server_url,
        device_token=tok,
        mode="local_cli",
        allow_repair=allow_repair,
        allow_shell=allow_shell,
        auto_approve_local_shell=auto_approve,
        approval_callback=_interactive_confirm,
        http_client=http_client,
    )
    res = asyncio.run(
        run_local_troubleshoot_agent(
            ib_home,
            problem,
            ctx=ctx,
            allow_repair=allow_repair,
            allow_shell=allow_shell,
            auto_approve_local_shell=auto_approve,
            max_steps=max(2, min(int(args.max_steps), 12)),
        )
    )
    console.print_json(data=res)
    return 0 if (res.get("ok") or res.get("generation_mode") == "degraded_no_llm") else 1


def _cmd_policy(args: argparse.Namespace, ib_home: Path) -> int:
    act = args.policy_action
    try:
        if act in {"grant-repository", "revoke-repository"}:
            from interviewbuddy_cli.local_policy import set_repository_import_grant
            if act == "grant-repository" and not args.yes:
                console.print("Confirm local repository access and transmission to this paired server with --yes. Default scope is an evidence card without source excerpts; source scope permits source transfer in self-hosted sessions.")
                return 1
            console.print_json(data=set_repository_import_grant(ib_home, args.url, scope=args.scope, revoke=act == "revoke-repository", local_path=args.path))
            return 0
        if act == "status":
            console.print_json(data=get_policy_status(ib_home))
            return 0
        if act == "mode":
            console.print_json(data=set_policy_mode(ib_home, args.mode))
            return 0
        if act == "add":
            console.print_json(data=add_policy_root(ib_home, args.path, alias=args.alias))
            return 0
        if act == "remove":
            console.print_json(data=remove_policy_root(ib_home, args.target))
            return 0
    except PrivacyBlocklistError as exc:
        console.print_json(data={"ok": False, "error_code": exc.error_code, "message": str(exc)})
        return 3
    except (KeyError, ValueError) as exc:
        console.print(f"[red]{exc}[/red]")
        return 1
    return 1


def _cmd_research(args: argparse.Namespace, ib_home: Path, *, http_client: httpx.Client | None = None) -> int:
    try:
        res = run_research(
            args.target,
            ib_home=ib_home,
            attach_files=args.attach or (),
            deep=bool(args.deep),
            allow_excerpts=bool(args.allow_excerpts),
            export_card_path=args.export_card,
        )
    except PrivacyBlocklistError as exc:
        console.print_json(data={"ok": False, "error_code": exc.error_code, "message": str(exc)})
        return 3
    except (PermissionError, ValueError) as exc:
        console.print(f"[red]{exc}[/red]")
        return 1

    if args.deep and res["generation_mode"] != "llm":
        mode = res["generation_mode"]
        reason = {
            "degraded_no_llm": "未配置本机模型。请先运行 interviewbuddy model setup。",
            "insufficient_evidence": "本次分析缺少已读取的源码行证据，请核对仓库路径和模型的工具调用能力。",
        }.get(mode, "本机模型未能完成分析，请检查模型连接和返回格式。")
        console.print_json(data={"ok": False, "generation_mode": mode, "pushed": False,
                                 "message": reason + " 未导出或上传项目卡。"})
        return 1

    output: dict[str, Any] = {
        "ok": True,
        "generation_mode": res["generation_mode"],
        "elapsed_ms": res["elapsed_ms"],
        "preview": res["preview"],
        "attachments": res["attachments"],
        "grounding": res["grounding"],
        "exported_path": res["exported_path"],
    }
    if args.push:
        server_url, tok, _kc = _load_auth(ib_home)
        if not tok:
            console.print("[red]Device not paired yet; cannot `--push` ProjectCard.[/red]")
            return 2
        push_out = push_project_card(
            res["card"],
            server_url=server_url,
            device_token=tok,
            confirm_fn=lambda _prev: True if args.confirm_push else input("Push redacted ProjectCard to cloud? [y/N]: ").strip().lower() in ("y", "yes"),
            client=http_client,
        )
        output["pushed"] = bool(push_out.get("pushed"))
        output["push_response"] = push_out.get("response")
    console.print_json(data=output)
    return 0


def _cmd_plugin(args: argparse.Namespace, ib_home: Path) -> int:
    host = LocalPluginHost(ib_home)
    act = args.plugin_action
    try:
        if act == "list":
            items = host.export_public_manifests()
            console.print_json(data={"items": items, "total_count": len(items)})
            return 0
        if act == "add":
            added = host.add_plugin(args.path)
            console.print_json(data={"ok": True, "plugin_id": added["plugin_id"], "tools": [t["name"] for t in added["tools"]]})
            return 0
        if act == "remove":
            host.remove_plugin(args.plugin_id)
            console.print_json(data={"ok": True, "removed": args.plugin_id})
            return 0
        if act == "enable":
            updated = host.set_enabled(args.plugin_id, True)
            console.print_json(data={"ok": True, "plugin_id": updated["plugin_id"], "enabled": True})
            return 0
        if act == "disable":
            updated = host.set_enabled(args.plugin_id, False)
            console.print_json(data={"ok": True, "plugin_id": updated["plugin_id"], "enabled": False})
            return 0
    except PrivacyBlocklistError as exc:
        console.print_json(data={"ok": False, "error_code": exc.error_code, "message": str(exc)})
        return 3
    except LocalPluginError as exc:
        console.print_json(data={"ok": False, "error_code": exc.error_code, "message": str(exc)})
        return 1
    return 1


def _cmd_byok(args: argparse.Namespace, ib_home: Path, *, http_client: httpx.Client | None = None) -> int:
    server_url, tok, kc = _load_auth(ib_home)
    act = args.byok_action
    prov = (args.provider_opt or args.provider_pos or "openai_compatible").strip()
    if act == "sync":
        if not tok:
            console.print("[red]Device not paired yet.[/red]")
            return 2
        own = http_client is None
        client = http_client or httpx.Client(base_url=server_url, timeout=15.0)
        try:
            console.print_json(data=sync_cloud_byok(client, device_token=tok, keychain=kc))
        finally:
            if own:
                client.close()
        return 0
    if act == "set":
        api_key = (args.api_key or os.environ.get("IB_BYOK_API_KEY") or "").strip()
        if not api_key:
            api_key = getpass.getpass(f"Enter API key for {prov}: ").strip()
        if not api_key:
            console.print("[red]API key must not be empty.[/red]")
            return 2
        set_local_key(kc, provider=prov, api_key=api_key, base_url=args.base_url or "", model=args.model or "")
        console.print_json(data={"ok": True, "plan": "A", "provider": prov, "base_url": args.base_url or None, "model": args.model or None})
        return 0
    if act == "clear":
        clear_prov = None if (args.provider_opt is None and args.provider_pos is None) else prov
        clear_local_key(kc, provider=clear_prov)
        console.print_json(data={"ok": True, "cleared": clear_prov or "all"})
        return 0

    try:
        plan = resolve_model_execution_plan(ib_home, kc)
        console.print_json(
            data={
                "configured": True,
                "plan": plan.plan,
                "source": plan.source,
                "provider": plan.provider,
                "base_url": plan.base_url,
                "model": plan.model,
                "direct": plan.direct_vendor_call,
            }
        )
    except NoModelKeyError:
        console.print_json(data={"configured": False, "generation_mode": "degraded_no_llm"})
    return 0


def _cmd_model(args: argparse.Namespace, ib_home: Path, *, http_client: httpx.Client | None = None) -> int:
    _srv, _tok, kc = _load_auth(ib_home)
    act = args.model_action
    if act == "setup":
        return run_model_setup_wizard(
            ib_home,
            kc,
            console=console,
            provider=args.provider,
            api_key=args.api_key,
            base_url=args.base_url,
            model=args.model,
            skip_test=bool(args.no_test),
            http_client=http_client,
        )
    if act == "list":
        return run_model_list(kc, console=console)
    if act == "test":
        return run_model_test(kc, console=console, provider=args.provider, http_client=http_client)
    if act == "remove":
        return run_model_remove(kc, console=console, provider=args.provider)
    return 1


def _cmd_mcp(args: argparse.Namespace, ib_home: Path) -> int:
    if args.mcp_action == "install":
        res = install_mcp_config(ib_home=ib_home, client=args.client, target_dir=args.target)
        console.print_json(data=res)
        return 0
    return run_mcp_stdio_server(ib_home=ib_home)


def _cmd_selfhost(args: argparse.Namespace, ib_home: Path) -> int:
    if args.selfhost_action == "up":
        res = run_selfhost_up(
            server_url=args.url,
            web_url=args.web_url,
            ib_home=ib_home,
            env_file=args.env_file,
            project_dir=args.project_dir,
            pairing_code=args.code,
            hardened=args.hardened,
            start_agent=args.start_agent,
            open_browser=args.open_browser,
            device_name=args.name,
            wait_seconds=args.wait_seconds,
        )
        console.print(
            f"[green]Self-hosted InterviewBuddy ready[/green] "
            f"API={res['server_url']} Web={res['onboarding_url']} "
            f"Device=#{res['device']['device_id']} ({res['device']['name']}) "
            f"AgentStarted={res['agent_started']}"
        )
        console.print(res["mcp_instructions"])
        return 0
    if args.selfhost_action == "down":
        res = run_selfhost_down(
            env_file=args.env_file,
            ib_home=ib_home,
            project_dir=args.project_dir,
            remove_volumes=args.volumes,
        )
        console.print(f"[yellow]Stopped self-hosted services (env={res['env_file']})[/yellow]")
        return 0
    res = run_selfhost_status(
        server_url=args.url,
        web_url=args.web_url,
        env_file=args.env_file,
        ib_home=ib_home,
        project_dir=args.project_dir,
    )
    console.print(
        f"Ready={res['ready']} Paired={res['paired']} Device={res['device_id']} "
        f"Profile={res['security_profile']} API={res['server_url']}"
    )
    console.print(res["mcp_instructions"])
    return 0 if res["ready"] else 1


def _cmd_curriculum(
    args: argparse.Namespace,
    ib_home: Path,
    *,
    http_client: httpx.Client | None = None,
) -> int:
    if args.curriculum_action != "import":
        return 1
    server_url, saved_tok, _kc = _load_auth(ib_home)
    target_server = (args.server or server_url or "http://127.0.0.1:8000").rstrip("/")
    token = args.token or saved_tok
    try:
        items = load_curriculum_items_from_path(Path(args.path))
        result = push_curriculum_items(
            items,
            server_url=target_server,
            auth_token=token or None,
            workspace_slug=args.workspace,
            http_client=http_client,
        )
    except Exception as exc:
        console.print(f"[red]Curriculum import failed:[/red] {exc}")
        return 1
    console.print_json(data=result)
    return 0


def _cli_version() -> str:
    try:
        return importlib_metadata.version("interviewbuddy-cli")
    except Exception:
        return "0.1.0"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="interviewbuddy", description="InterviewBuddy v3 Host-Native Edge CLI")
    p.add_argument("--version", action="version", version=f"%(prog)s {_cli_version()}")
    p.add_argument("--ib-home", default=None, help="Override IB_HOME data directory")
    sub = p.add_subparsers(dest="command", required=True)

    # 1. pair
    p_pair = sub.add_parser("pair", help="Pair this host with a 6-digit pairing code")
    p_pair.add_argument("code_pos", nargs="?", default=None)
    p_pair.add_argument("--code", dest="code_opt", default=None)
    p_pair.add_argument("--server", default=None)
    p_pair.add_argument("--name", default=None)

    # 2. daemon
    p_daemon = sub.add_parser("daemon", help="Manage outbound persistent Edge WebSocket daemon")
    daemon_sub = p_daemon.add_subparsers(dest="daemon_action", required=True)
    p_d_start = daemon_sub.add_parser("start", help="Start outbound Edge WebSocket daemon (auto-restarts stale process)")
    p_d_start.add_argument("--foreground", action="store_true")
    p_d_start.add_argument("--once", action="store_true")
    p_d_start.add_argument("--restart", action="store_true", help="Force restart if daemon is already running")
    daemon_sub.add_parser("stop", help="Stop background Edge WebSocket daemon")
    daemon_sub.add_parser("restart", help="Stop and restart background Edge WebSocket daemon cleanly")
    p_d_up = daemon_sub.add_parser("upgrade", help="Same-origin SHA-256 verified CLI+codekit self-upgrade")
    p_d_up.add_argument("--force", action="store_true", help="Force reinstall even if fingerprints match or cooldown active")
    p_d_up.add_argument("--no-restart", action="store_true", help="Skip automatic daemon restart after upgrade")
    daemon_sub.add_parser("status", help="Inspect Edge WebSocket daemon status")
    daemon_sub.add_parser("install-autostart", help="Generate user-level OS autostart script")

    # 2b. model (guided local-only model setup)
    p_model = sub.add_parser("model", help="Guided local-only AI model setup (OS Keychain, never uploaded to cloud)")
    model_sub = p_model.add_subparsers(dest="model_action", required=True)
    p_m_setup = model_sub.add_parser("setup", help="Interactive 3-step guided model setup")
    p_m_setup.add_argument("--provider", default=None)
    p_m_setup.add_argument("--api-key", dest="api_key", default=None)
    p_m_setup.add_argument("--base-url", dest="base_url", default=None)
    p_m_setup.add_argument("--model", default=None)
    p_m_setup.add_argument("--no-test", dest="no_test", action="store_true")
    model_sub.add_parser("list", help="List locally configured models")
    p_m_test = model_sub.add_parser("test", help="Test a locally configured model connection")
    p_m_test.add_argument("--provider", default=None)
    p_m_rm = model_sub.add_parser("remove", help="Remove a locally configured model (or all if omitted)")
    p_m_rm.add_argument("provider", nargs="?", default=None)

    # 3. agent
    p_agent = sub.add_parser("agent", help="Local ReAct self-diagnosis and self-repair Edge Agent (`doctor` or free-form goal)")
    p_agent.add_argument("query", nargs="*", help="Problem description or `doctor` for full runtime health check")
    p_agent.add_argument("--fix", action="store_true", help="Allow repairs during `doctor` inspection")
    p_agent.add_argument("--readonly", action="store_true", help="Force read-only diagnosis (no Tier 1/2 repairs)")
    p_agent.add_argument("--no-shell", action="store_true", help="Disable Tier 2 `run_local_command` escape hatch")
    p_agent.add_argument("--yes", action="store_true", help="Auto-approve local Tier 2 commands in trusted terminal")
    p_agent.add_argument("--max-steps", type=int, default=8, help="Maximum local ReAct reasoning steps (2-12)")

    # 3. policy
    p_pol = sub.add_parser("policy", help="Configure local-only host access policy (`ask | workspace | global`)")
    pol_sub = p_pol.add_subparsers(dest="policy_action", required=True)
    p_pol_mode = pol_sub.add_parser("mode", help="Set local policy mode (`ask | workspace | global`)")
    p_pol_mode.add_argument("mode", choices=["ask", "workspace", "global"])
    p_pol_add = pol_sub.add_parser("add", help="Authorize a local workspace root directory")
    p_pol_add.add_argument("path")
    p_pol_add.add_argument("--alias", default=None)
    p_pol_rm = pol_sub.add_parser("remove", help="Remove an authorized workspace root or alias")
    p_pol_rm.add_argument("target")
    pol_sub.add_parser("status", help="Display current local policy mode and authorized roots")
    for action in ("grant-repository", "revoke-repository"):
        grant = pol_sub.add_parser(action, help="Locally grant/revoke one repository URL and disclosure scope")
        grant.add_argument("url")
        grant.add_argument("--scope", choices=["evidence_card", "source"], default="evidence_card")
        grant.add_argument("--path", default=None, help="Pin source disclosure to this local directory (for local projects without Git origin)")
        grant.add_argument("--yes", action="store_true", help="Confirm local access and disclosure to the paired server")

    # 4. research
    p_res = sub.add_parser("research", help="Docker-free fast/deep repository & heterogeneous document research")
    p_res.add_argument("target", help="Local repository path or trusted Git URL")
    p_res.add_argument("--attach", action="append", default=[], help="Attach .pptx/.pdf/.xlsx/.ipynb/.parquet/.sqlite/.md")
    p_res.add_argument("--deep", action="store_true", help="Run BYOK OpenAI-compatible deep architectural synthesis")
    p_res.add_argument("--push", action="store_true", help="Push redacted ProjectCard v1 thick evidence pack to cloud")
    p_res.add_argument("--yes", dest="confirm_push", action="store_true", default=False)
    p_res.add_argument("--allow-excerpts", action="store_true", default=False)
    p_res.add_argument("--export-card", dest="export_card", nargs="?", const="project-card.v1.json", default=None)

    # 5. plugin
    p_plug = sub.add_parser("plugin", help="Manage Tier-C zero-cloud local plugins")
    plug_sub = p_plug.add_subparsers(dest="plugin_action", required=True)
    p_plug_add = plug_sub.add_parser("add", help="Register a local plugin directory containing plugin.json")
    p_plug_add.add_argument("path")
    p_plug_rm = plug_sub.add_parser("remove", help="Unregister a local plugin by ID")
    p_plug_rm.add_argument("plugin_id")
    plug_sub.add_parser("list", help="List registered Tier-C local plugins")
    p_plug_en = plug_sub.add_parser("enable", help="Enable a local plugin")
    p_plug_en.add_argument("plugin_id")
    p_plug_dis = plug_sub.add_parser("disable", help="Disable a local plugin")
    p_plug_dis.add_argument("plugin_id")

    # 6. byok
    p_byok = sub.add_parser("byok", help="Manage OpenAI-compatible BYOK keys (`set | status | sync | clear`)")
    p_byok.add_argument("byok_action", choices=["set", "status", "sync", "clear"])
    p_byok.add_argument("provider_pos", nargs="?", default=None)
    p_byok.add_argument("--provider", dest="provider_opt", default=None)
    p_byok.add_argument("--base-url", default="")
    p_byok.add_argument("--model", default="")
    p_byok.add_argument("--api-key", dest="api_key", default=None, help=argparse.SUPPRESS)

    # 7. mcp
    p_mcp = sub.add_parser("mcp", help="Install `.mcp.json` for Claude Code / Cursor or serve stdio MCP bridge")
    mcp_sub = p_mcp.add_subparsers(dest="mcp_action", required=True)
    p_mcp_inst = mcp_sub.add_parser("install", help="Write `.mcp.json` for Claude Code or Cursor")
    p_mcp_inst.add_argument("--client", choices=["claude", "cursor"], default="claude")
    p_mcp_inst.add_argument("--target", default=None)
    mcp_sub.add_parser("serve", help="Run stdio MCP server")

    # 8. selfhost
    p_sh = sub.add_parser("selfhost", help="Self-hosted T2 loopback lifecycle (`up | down | status`)")
    sh_sub = p_sh.add_subparsers(dest="selfhost_action", required=True)
    p_sh_up = sh_sub.add_parser("up", help="Start self-hosted stack, pair host daemon, and open onboarding")
    p_sh_up.add_argument("--url", default="http://127.0.0.1:8000")
    p_sh_up.add_argument("--web-url", default=None)
    p_sh_up.add_argument("--code", default=None)
    p_sh_up.add_argument("--name", default=None)
    p_sh_up.add_argument("--env-file", default=None)
    p_sh_up.add_argument("--project-dir", default=None)
    p_sh_up.add_argument("--hardened", action="store_true")
    p_sh_up.add_argument("--no-agent", dest="start_agent", action="store_false", default=True)
    p_sh_up.add_argument("--open-browser", dest="open_browser", action="store_true", default=True)
    p_sh_up.add_argument("--no-browser", dest="open_browser", action="store_false")
    p_sh_up.add_argument("--wait-seconds", type=float, default=60.0)
    p_sh_down = sh_sub.add_parser("down", help="Stop self-hosted Docker Compose stack")
    p_sh_down.add_argument("--env-file", default=None)
    p_sh_down.add_argument("--project-dir", default=None)
    p_sh_down.add_argument("--volumes", action="store_true")
    p_sh_status = sh_sub.add_parser("status", help="Inspect self-hosted readiness and pairing status")
    p_sh_status.add_argument("--url", default="http://127.0.0.1:8000")
    p_sh_status.add_argument("--web-url", default=None)
    p_sh_status.add_argument("--env-file", default=None)
    p_sh_status.add_argument("--project-dir", default=None)

    p_cur = sub.add_parser("curriculum", help="Import interactive curriculum lessons (JSON file or directory)")
    cur_sub = p_cur.add_subparsers(dest="curriculum_action", required=True)
    p_cur_imp = cur_sub.add_parser("import", help="Idempotently import lesson JSON file or folder into workspace")
    p_cur_imp.add_argument("path", help="Path to a curriculum .json file or directory of .json files")
    p_cur_imp.add_argument("--server", default=None, help="Override InterviewBuddy server URL")
    p_cur_imp.add_argument("--workspace", default=None, help="Optional X-Workspace slug")
    p_cur_imp.add_argument("--token", default=None, help="Optional auth/device bearer token")
    return p


def _normalize_legacy_argv(raw_argv: Sequence[str]) -> tuple[list[str], str | None]:
    """Rewrite internal legacy `grill` / `push` invocations while keeping `--help` strictly 8 commands."""
    tokens = list(raw_argv)
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "--ib-home":
            idx += 2
            continue
        if tok.startswith("--ib-home="):
            idx += 1
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        if tok == "grill":
            tokens[idx] = "research"
            return tokens, None
        if tok == "push":
            return tokens[:idx] + tokens[idx + 1 :], "legacy_push"
        break
    return tokens, None


def _run_legacy_push(rest_tokens: list[str], ib_home: Path) -> int:
    ap = argparse.ArgumentParser(prog="interviewbuddy push")
    ap.add_argument("--ib-home", default=None)
    ap.add_argument("card_path", nargs="?", default="project-card.v1.json")
    ap.add_argument("--yes", dest="confirm_push", action="store_true")
    p_args = ap.parse_args(rest_tokens)
    card = json.loads(Path(p_args.card_path).expanduser().resolve().read_text(encoding="utf-8"))
    server_url, tok, _kc = _load_auth(ib_home)
    if not tok:
        console.print("[red]Device not paired yet.[/red]")
        return 2
    res = push_project_card(
        card,
        server_url=server_url,
        device_token=tok,
        confirm_fn=lambda _prev: True if p_args.confirm_push else input("Push redacted ProjectCard? [y/N]: ").strip().lower() in ("y", "yes"),
    )
    console.print_json(data=res)
    return 0 if res.get("pushed") else 1


def main(argv: Sequence[str] | None = None, *, http_client: httpx.Client | None = None) -> int:
    raw_list = list(argv) if argv is not None else None
    if raw_list is not None:
        norm_argv, mode = _normalize_legacy_argv(raw_list)
        if mode == "legacy_push":
            # Resolve --ib-home if passed before `push`
            ib_override: str | None = None
            for i, tok in enumerate(raw_list):
                if tok == "--ib-home" and i + 1 < len(raw_list):
                    ib_override = raw_list[i + 1]
                elif tok.startswith("--ib-home="):
                    ib_override = tok.split("=", 1)[1]
            return _run_legacy_push(norm_argv, ensure_ib_layout(ib_override))
    else:
        norm_argv = None

    parser = build_parser()
    args = parser.parse_args(norm_argv)
    ib_home = ensure_ib_layout(args.ib_home)
    cmd = args.command
    if cmd == "pair":
        return _cmd_pair(args, ib_home, http_client=http_client)
    if cmd == "daemon":
        return _cmd_daemon(args, ib_home, http_client=http_client)
    if cmd == "model":
        return _cmd_model(args, ib_home, http_client=http_client)
    if cmd == "agent":
        return _cmd_agent(args, ib_home, http_client=http_client)
    if cmd == "policy":
        return _cmd_policy(args, ib_home)
    if cmd == "research":
        return _cmd_research(args, ib_home, http_client=http_client)
    if cmd == "plugin":
        return _cmd_plugin(args, ib_home)
    if cmd == "byok":
        return _cmd_byok(args, ib_home, http_client=http_client)
    if cmd == "mcp":
        return _cmd_mcp(args, ib_home)
    if cmd == "selfhost":
        return _cmd_selfhost(args, ib_home)
    if cmd == "curriculum":
        return _cmd_curriculum(args, ib_home, http_client=http_client)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
