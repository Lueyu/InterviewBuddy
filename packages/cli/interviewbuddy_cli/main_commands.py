"""Command handlers for the InterviewBuddy v3 host-native CLI."""
from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import socket
import sys
from pathlib import Path
from typing import Any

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
    dispatch_uri_action,
    install_daemon_autostart,
    install_uri_handler,
    read_daemon_state,
    restart_daemon,
    start_daemon_background,
    stop_daemon,
    uninstall_daemon_autostart,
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
    load_config,
    load_device_policy,
    save_config,
)

console = Console(legacy_windows=False)


def _main_attr(name: str, default: Any) -> Any:
    """Resolve a collaborator via `interviewbuddy_cli.main` to keep monkeypatches working."""
    mod = sys.modules.get("interviewbuddy_cli.main")
    if mod is not None:
        return getattr(mod, name, default)
    return default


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
    if not bool(getattr(args, "no_autostart", False)):
        try:
            install_daemon_autostart(ib_home)
        except Exception:
            pass
        try:
            install_uri_handler(ib_home)
        except Exception:
            pass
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
    if act == "uninstall-autostart":
        res = uninstall_daemon_autostart(ib_home)
        console.print_json(data=res)
        return 0
    if act == "install-uri-handler":
        res = install_uri_handler(ib_home)
        console.print_json(data=res)
        return 0
    if act == "uri-dispatch":
        res = dispatch_uri_action(str(getattr(args, "uri", "")), ib_home)
        console.print_json(data=res)
        return 0 if res.get("ok") else 1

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
        fn_up = _main_attr("run_selfhost_up", run_selfhost_up)
        res = fn_up(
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
        fn_down = _main_attr("run_selfhost_down", run_selfhost_down)
        res = fn_down(
            env_file=args.env_file,
            ib_home=ib_home,
            project_dir=args.project_dir,
            remove_volumes=args.volumes,
        )
        console.print(f"[yellow]Stopped self-hosted services (env={res['env_file']})[/yellow]")
        return 0
    fn_status = _main_attr("run_selfhost_status", run_selfhost_status)
    res = fn_status(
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
