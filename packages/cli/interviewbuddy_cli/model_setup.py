"""Ultra-simple guided local model setup wizard (`interviewbuddy model setup|list|test|remove`)."""
from __future__ import annotations

import getpass
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from rich.console import Console
from rich.table import Table

from interviewbuddy_cli.byok_sync import (
    LOCAL_BYOK_KEY,
    clear_local_key,
    set_local_key,
    _load_json_secret,
)
from interviewbuddy_cli.daemon_llm_proxy import list_local_model_descriptors
from interviewbuddy_cli.keychain import KeychainStore


@dataclass(frozen=True)
class CliProviderPreset:
    id: str
    name: str
    base_url: str
    default_model: str
    docs_url: str
    region: str
    needs_key: bool = True


CLI_PRESETS: tuple[CliProviderPreset, ...] = (
    CliProviderPreset("deepseek", "DeepSeek（国内直连推荐）", "https://api.deepseek.com/v1", "deepseek-chat", "https://platform.deepseek.com/api_keys", "cn"),
    CliProviderPreset("qwen", "通义千问 Qwen", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus", "https://bailian.console.aliyun.com/", "cn"),
    CliProviderPreset("zhipu", "智谱 GLM", "https://open.bigmodel.cn/api/paas/v4", "glm-4.5-air", "https://open.bigmodel.cn/usercenter/apikeys", "cn"),
    CliProviderPreset("siliconflow", "硅基流动 SiliconFlow", "https://api.siliconflow.cn/v1", "deepseek-ai/DeepSeek-V3", "https://cloud.siliconflow.cn/account/ak", "cn"),
    CliProviderPreset("kimi", "Kimi (Moonshot)", "https://api.moonshot.cn/v1", "kimi-k2-0905-preview", "https://platform.moonshot.cn/console/api-keys", "cn"),
    CliProviderPreset("openai", "OpenAI", "https://api.openai.com/v1", "gpt-4.1-mini", "https://platform.openai.com/api-keys", "global"),
    CliProviderPreset("anthropic", "Anthropic (Claude)", "https://api.anthropic.com/v1", "claude-sonnet-4-6", "https://console.anthropic.com/settings/keys", "global"),
    CliProviderPreset("gemini", "Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-2.5-flash", "https://aistudio.google.com/apikey", "global"),
    CliProviderPreset("openrouter", "OpenRouter", "https://openrouter.ai/api/v1", "anthropic/claude-sonnet-4", "https://openrouter.ai/keys", "global"),
    CliProviderPreset("ollama", "Ollama 本机模型（免 Key）", "http://127.0.0.1:11434/v1", "qwen2.5:14b", "https://ollama.com/", "local", needs_key=False),
    CliProviderPreset("custom", "自定义 OpenAI 兼容接口", "", "", "", "cn"),
)


def _find_preset(raw: str) -> CliProviderPreset | None:
    clean = raw.strip().lower()
    if clean.isdigit():
        idx = int(clean) - 1
        if 0 <= idx < len(CLI_PRESETS):
            return CLI_PRESETS[idx]
    return next((p for p in CLI_PRESETS if p.id == clean), None)


def test_local_model_connection(
    *,
    base_url: str,
    api_key: str,
    model: str,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    url = base_url.rstrip("/") + "/chat/completions"
    own = client is None
    http = client or httpx.Client(timeout=20.0)
    t0 = time.monotonic()
    try:
        resp = http.post(
            url,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "messages": [{"role": "user", "content": "Reply with OK"}],
                "max_tokens": 16,
                "temperature": 0.0,
            },
        )
        latency_ms = int((time.monotonic() - t0) * 1000)
        if resp.status_code >= 400:
            return {"ok": False, "latency_ms": latency_ms, "error": f"HTTP {resp.status_code}: {resp.text[:200]}"}
        return {"ok": True, "latency_ms": latency_ms, "model": model}
    except Exception as exc:
        return {"ok": False, "latency_ms": int((time.monotonic() - t0) * 1000), "error": f"{type(exc).__name__}: {exc}"}
    finally:
        if own:
            http.close()


def run_model_setup_wizard(
    ib_home: Path,
    keychain: KeychainStore,
    *,
    console: Console,
    provider: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
    skip_test: bool = False,
    http_client: httpx.Client | None = None,
) -> int:
    """Guided 3-step local model configuration stored strictly in OS Keychain."""
    preset: CliProviderPreset | None = _find_preset(provider) if provider else None
    if preset is None and not provider:
        console.print("\n[bold]InterviewBuddy 本机模型向导[/bold]（密钥仅存本机 OS Keychain，绝不上传云端）\n")
        for idx, p in enumerate(CLI_PRESETS, start=1):
            console.print(f"  [cyan]{idx:2d}[/cyan]. {p.name}")
        choice = input("\n选择服务商编号或名称 [1]: ").strip() or "1"
        preset = _find_preset(choice) or CLI_PRESETS[0]

    prov_id = preset.id if preset else (provider or "custom").strip().lower()
    eff_url = (base_url or (preset.base_url if preset else "")).strip()
    if not eff_url:
        eff_url = input("请输入接口地址 Base URL (如 https://api.deepseek.com/v1): ").strip()
    if not eff_url:
        console.print("[red]接口地址不能为空。[/red]")
        return 2

    if preset and preset.docs_url and not api_key:
        console.print(f"获取 Key 地址：[underline]{preset.docs_url}[/underline]")

    eff_key = (api_key or "").strip()
    if not eff_key:
        if preset and not preset.needs_key:
            eff_key = "ollama"
        else:
            eff_key = getpass.getpass(f"粘贴 {prov_id} API Key (输入不回显): ").strip()
    if not eff_key:
        console.print("[red]API Key 不能为空。[/red]")
        return 2

    default_m = preset.default_model if preset else ""
    eff_model = (model or "").strip()
    if not eff_model:
        prompt_str = f"模型名称 [{default_m}]: " if default_m else "模型名称: "
        eff_model = (input(prompt_str).strip() or default_m).strip()
    if not eff_model:
        console.print("[red]模型名称不能为空。[/red]")
        return 2

    if not skip_test:
        console.print(f"正在从本机直连测试 {prov_id} ({eff_model}) ...")
        res = test_local_model_connection(base_url=eff_url, api_key=eff_key, model=eff_model, client=http_client)
        if not res.get("ok"):
            console.print(f"[red]连接测试失败 ({res.get('latency_ms', 0)} ms): {res.get('error')}[/red]")
            return 1
        console.print(f"[green]连接成功 ({res['latency_ms']} ms)[/green]")

    set_local_key(keychain, provider=prov_id, api_key=eff_key, base_url=eff_url, model=eff_model)
    console.print(f"[green]已保存至本机安全密钥库：{prov_id} · {eff_model}[/green]")
    console.print("提示：若守护进程正在运行，执行 [bold]interviewbuddy daemon restart[/bold] 即可立即同步到网页端。")
    return 0


def run_model_list(keychain: KeychainStore, *, console: Console) -> int:
    models = list_local_model_descriptors(keychain)
    if not models:
        console.print("[yellow]本机尚未配置任何模型。运行 `interviewbuddy model setup` 30 秒完成配置。[/yellow]")
        return 0
    table = Table(title="本机 Keychain 已配置模型（零上传云端）")
    table.add_column("服务商")
    table.add_column("模型")
    table.add_column("接口主机")
    table.add_column("默认")
    for m in models:
        table.add_row(m["provider_name"], m["model"], m["base_url_host"], "是" if m["is_default"] else "")
    console.print(table)
    return 0


def run_model_test(keychain: KeychainStore, *, console: Console, provider: str | None = None, http_client: httpx.Client | None = None) -> int:
    local_map = _load_json_secret(keychain, LOCAL_BYOK_KEY)
    if not local_map:
        console.print("[yellow]本机未配置模型，请先运行 `interviewbuddy model setup`。[/yellow]")
        return 1
    key = provider.strip().lower() if provider and provider.strip().lower() in local_map else next(iter(local_map))
    entry = local_map[key]
    res = test_local_model_connection(
        base_url=str(entry.get("base_url") or ""),
        api_key=str(entry.get("api_key") or ""),
        model=str(entry.get("model") or ""),
        client=http_client,
    )
    if res.get("ok"):
        console.print(f"[green]✓ {key} · {entry.get('model')} 连接正常 ({res['latency_ms']} ms)[/green]")
        return 0
    console.print(f"[red]✗ {key} · {entry.get('model')} 测试失败: {res.get('error')}[/red]")
    return 1


def run_model_remove(keychain: KeychainStore, *, console: Console, provider: str | None = None) -> int:
    clear_local_key(keychain, provider=provider)
    console.print(f"[green]已从本机密钥库移除：{provider or '全部模型'}[/green]")
    return 0


__all__ = [
    "CLI_PRESETS",
    "run_model_list",
    "run_model_remove",
    "run_model_setup_wizard",
    "run_model_test",
    "test_local_model_connection",
]
