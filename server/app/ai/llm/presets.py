"""Canonical provider presets and built-in reference pricing for private LLM setup."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PresetModel:
    id: str
    label: str
    input_cny_per_million: str
    output_cny_per_million: str
    recommended: bool = False
    vision: bool = False
    native_pdf: bool = False
    reasoning: bool = False


@dataclass(frozen=True)
class ProviderPreset:
    id: str
    name: str
    name_en: str
    provider: str
    base_url: str
    default_model: str
    key_placeholder: str
    docs_url: str
    models: tuple[PresetModel, ...] = ()
    alt_base_urls: tuple[str, ...] = ()
    custom: bool = False
    region: str = "cn"  # "cn" | "global" | "local"


PROVIDER_PRESETS: tuple[ProviderPreset, ...] = (
    ProviderPreset(
        id="deepseek",
        name="DeepSeek",
        name_en="DeepSeek",
        provider="deepseek",
        base_url="https://api.deepseek.com",
        alt_base_urls=("https://api.deepseek.com/v1",),
        default_model="deepseek-chat",
        key_placeholder="sk-...",
        docs_url="https://platform.deepseek.com/api_keys",
        models=(
            PresetModel("deepseek-chat", "DeepSeek Chat (V3)", "2", "8", recommended=True),
            PresetModel("deepseek-reasoner", "DeepSeek Reasoner (R1)", "4", "16", reasoning=True),
        ),
    ),
    ProviderPreset(
        id="openai",
        name="OpenAI",
        name_en="OpenAI",
        provider="openai",
        base_url="https://api.openai.com/v1",
        default_model="gpt-4.1-mini",
        key_placeholder="sk-proj-...",
        docs_url="https://platform.openai.com/api-keys",
        models=(
            PresetModel("gpt-4.1-mini", "GPT-4.1 mini", "3", "12", recommended=True, vision=True, native_pdf=True),
            PresetModel("gpt-4.1", "GPT-4.1", "15", "60", vision=True, native_pdf=True),
            PresetModel("gpt-4o-mini", "GPT-4o mini", "1.1", "4.4", vision=True),
            PresetModel("gpt-4o", "GPT-4o", "18", "72", vision=True, native_pdf=True),
            PresetModel("gpt-5-mini", "GPT-5 mini", "2", "15", vision=True, native_pdf=True, reasoning=True),
            PresetModel("gpt-5", "GPT-5", "9", "72", vision=True, native_pdf=True, reasoning=True),
        ),
        region="global",
    ),
    ProviderPreset(
        id="anthropic",
        name="Anthropic",
        name_en="Anthropic (Claude)",
        provider="anthropic",
        base_url="https://api.anthropic.com/v1",
        default_model="claude-sonnet-4-6",
        key_placeholder="sk-ant-...",
        docs_url="https://console.anthropic.com/settings/keys",
        models=(
            PresetModel("claude-sonnet-4-6", "Claude Sonnet 4.6", "22", "110", recommended=True, vision=True, native_pdf=True, reasoning=True),
            PresetModel("claude-sonnet-4", "Claude Sonnet 4", "22", "110", vision=True, native_pdf=True, reasoning=True),
            PresetModel("claude-sonnet-4-5", "Claude Sonnet 4.5", "22", "110", vision=True, native_pdf=True, reasoning=True),
            PresetModel("claude-3-7-sonnet", "Claude 3.7 Sonnet", "22", "110", vision=True, native_pdf=True, reasoning=True),
            PresetModel("claude-haiku-4-5", "Claude Haiku 4.5", "7.5", "37.5", vision=True, native_pdf=True),
            PresetModel("claude-opus-4-6", "Claude Opus 4.6", "110", "550", vision=True, native_pdf=True, reasoning=True),
        ),
        region="global",
    ),
    ProviderPreset(
        id="siliconflow",
        name="硅基流动",
        name_en="SiliconFlow",
        provider="siliconflow",
        base_url="https://api.siliconflow.cn/v1",
        default_model="deepseek-ai/DeepSeek-V3",
        key_placeholder="sk-...",
        docs_url="https://cloud.siliconflow.cn/account/ak",
        models=(
            PresetModel("deepseek-ai/DeepSeek-V3", "DeepSeek-V3 (硅基流动)", "0", "0", recommended=True),
            PresetModel("deepseek-ai/DeepSeek-R1", "DeepSeek-R1 (硅基流动)", "0", "0", reasoning=True),
            PresetModel("Qwen/Qwen2.5-72B-Instruct", "Qwen 2.5 72B", "0", "0"),
        ),
        region="cn",
    ),
    ProviderPreset(
        id="kimi",
        name="Kimi (Moonshot)",
        name_en="Kimi (Moonshot)",
        provider="kimi",
        base_url="https://api.moonshot.cn/v1",
        default_model="kimi-k2-0905-preview",
        key_placeholder="sk-...",
        docs_url="https://platform.moonshot.cn/console/api-keys",
        models=(
            PresetModel("kimi-k2-0905-preview", "Kimi K2", "0", "0", recommended=True),
            PresetModel("kimi-k2.5", "Kimi K2.5 (视觉+思考)", "0", "0", vision=True, reasoning=True),
            PresetModel("moonshot-v1-auto", "Moonshot v1 Auto", "0", "0"),
        ),
        region="cn",
    ),
    ProviderPreset(
        id="qwen",
        name="通义千问",
        name_en="Qwen (DashScope)",
        provider="qwen",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        default_model="qwen-plus",
        key_placeholder="sk-...",
        docs_url="https://bailian.console.aliyun.com/",
        models=(
            PresetModel("qwen-plus", "Qwen Plus", "0.8", "2", recommended=True),
            PresetModel("qwen-turbo", "Qwen Turbo", "0.3", "0.6"),
            PresetModel("qwen-max", "Qwen Max", "2.4", "9.6"),
            PresetModel("qwq-plus", "QwQ Plus", "1.6", "4", reasoning=True),
        ),
    ),
    ProviderPreset(
        id="zhipu",
        name="智谱 GLM",
        name_en="Zhipu GLM",
        provider="zhipu",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        default_model="glm-4.5-air",
        key_placeholder="id.secret",
        docs_url="https://open.bigmodel.cn/usercenter/apikeys",
        models=(
            PresetModel("glm-4.5-air", "GLM-4.5 Air", "0.8", "2", recommended=True),
            PresetModel("glm-4.5", "GLM-4.5", "3", "12"),
            PresetModel("glm-4-plus", "GLM-4 Plus", "5", "5"),
            PresetModel("glm-4-flash", "GLM-4 Flash", "0.1", "0.1"),
        ),
    ),
    ProviderPreset(
        id="gemini",
        name="Google Gemini",
        name_en="Google Gemini",
        provider="gemini",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        default_model="gemini-2.5-flash",
        key_placeholder="AIza...",
        docs_url="https://aistudio.google.com/apikey",
        models=(
            PresetModel("gemini-2.5-flash", "Gemini 2.5 Flash", "1.1", "4.4", recommended=True, vision=True, native_pdf=True),
            PresetModel("gemini-2.5-pro", "Gemini 2.5 Pro", "9.5", "72", vision=True, native_pdf=True, reasoning=True),
            PresetModel("gemini-2.5-flash-lite", "Gemini 2.5 Flash-Lite", "0.75", "3", vision=True, native_pdf=True),
        ),
        region="global",
    ),
    ProviderPreset(
        id="openrouter",
        name="OpenRouter",
        name_en="OpenRouter",
        provider="openrouter",
        base_url="https://openrouter.ai/api/v1",
        default_model="anthropic/claude-sonnet-4",
        key_placeholder="sk-or-...",
        docs_url="https://openrouter.ai/keys",
        models=(
            PresetModel("anthropic/claude-sonnet-4", "Claude Sonnet 4", "0", "0", recommended=True, vision=True, reasoning=True),
            PresetModel("openai/gpt-4.1-mini", "GPT-4.1 mini", "0", "0", vision=True),
            PresetModel("deepseek/deepseek-chat-v3-0324", "DeepSeek V3", "0", "0"),
        ),
        region="global",
    ),
    ProviderPreset(
        id="ollama",
        name="Ollama 本机模型",
        name_en="Ollama (Local)",
        provider="ollama",
        base_url="http://127.0.0.1:11434/v1",
        default_model="qwen2.5:14b",
        key_placeholder="ollama",
        docs_url="https://ollama.com/",
        models=(
            PresetModel("qwen2.5:14b", "Qwen 2.5 14B", "0", "0", recommended=True),
            PresetModel("deepseek-r1:14b", "DeepSeek R1 14B", "0", "0", reasoning=True),
        ),
        region="local",
    ),
    ProviderPreset(
        id="custom",
        name="自定义兼容",
        name_en="Custom OpenAI-Compatible",
        provider="custom",
        base_url="",
        default_model="",
        key_placeholder="sk-...",
        docs_url="",
        custom=True,
        region="cn",
    ),
)

_PROVIDER_ALIASES: dict[str, set[str]] = {
    "deepseek": {"deepseek"},
    "openai": {"openai"},
    "anthropic": {"anthropic", "claude"},
    "qwen": {"qwen", "dashscope", "aliyun", "tongyi"},
    "zhipu": {"zhipu", "glm", "bigmodel"},
    "siliconflow": {"siliconflow", "sf"},
    "kimi": {"kimi", "moonshot"},
    "gemini": {"gemini", "google"},
    "openrouter": {"openrouter"},
    "ollama": {"ollama"},
    "custom": {"custom", "openai_compatible", "openai-compatible", "litellm"},
}


def normalize_base_url(value: str | None) -> str:
    return str(value or "").strip().rstrip("/")


def _preset_urls(preset: ProviderPreset) -> set[str]:
    urls = {normalize_base_url(preset.base_url)}
    urls.update(normalize_base_url(u) for u in preset.alt_base_urls)
    return {u for u in urls if u}


def find_preset_price(
    provider: str | None,
    base_url: str | None,
    model: str | None,
) -> dict[str, str] | None:
    """Return built-in reference price only for an exact official preset (provider, base_url, model)."""
    p = str(provider or "").strip().lower()
    url = normalize_base_url(base_url)
    m = str(model or "").strip()
    if not p or not url or not m:
        return None
    for preset in PROVIDER_PRESETS:
        if preset.custom:
            continue
        aliases = _PROVIDER_ALIASES.get(preset.id, {preset.provider})
        if p not in aliases or url not in _preset_urls(preset):
            continue
        for item in preset.models:
            if item.id == m:
                return {
                    "input_cny_per_million": item.input_cny_per_million,
                    "output_cny_per_million": item.output_cny_per_million,
                    "preset_id": preset.id,
                }
    return None


def detect_preset_id(provider: str | None, base_url: str | None) -> str:
    p = str(provider or "").strip().lower()
    url = normalize_base_url(base_url)
    if not p and not url:
        return "deepseek"
    for preset in PROVIDER_PRESETS:
        if preset.custom:
            continue
        aliases = _PROVIDER_ALIASES.get(preset.id, {preset.provider})
        if url and url in _preset_urls(preset) and (not p or p in aliases):
            return preset.id
    return "custom"


_VISION_HEURISTICS = (
    "gpt-4o",
    "gpt-4.1",
    "gpt-4.5",
    "gpt-5",
    "o1",
    "o3",
    "o4",
    "gemini-",
    "claude-3",
    "claude-4",
    "claude-sonnet-4",
    "claude-opus-4",
    "claude-haiku-4",
    "qwen-vl",
    "qwen2-vl",
    "qwen2.5-vl",
    "qwen3-vl",
    "qwen3.5",
    "qwen3.6",
    "qwen4",
    "qwen-omni",
    "qwen2.5-omni",
    "qwen3-omni",
    "glm-4v",
    "glm-4.5v",
    "kimi-k2.5",
    "kimi-k3",
    "kimi-vl",
    "deepseek-vl",
    "doubao-vision",
    "step-1v",
    "pixtral",
    "llava",
    "internvl",
)

_NATIVE_PDF_HEURISTICS = (
    "gemini-",
    "claude-3-5",
    "claude-3-7",
    "claude-4",
    "claude-sonnet-4",
    "claude-opus-4",
    "claude-haiku-4",
    "gpt-4.1",
    "gpt-4o",
    "gpt-5",
)

_REASONING_HEURISTICS = (
    "reasoner",
    "deepseek-r1",
    "-r1",
    "qwq",
    "thinking",
    "gemini-2.5-pro",
    "claude-3-7",
    "claude-sonnet-4",
    "claude-opus-4",
    "gpt-5",
)


def _bare_model_id(model_id: str | None) -> str:
    raw = str(model_id or "").strip()
    if "::" in raw:
        raw = raw.split("::", 1)[1].strip()
    return raw


def model_capabilities_for(model_id: str | None) -> dict[str, bool]:
    """Return canonical `{vision, native_pdf, reasoning}` flags for a preset or custom model ID."""
    bare = _bare_model_id(model_id).lower()
    if not bare:
        return {"vision": False, "native_pdf": False, "reasoning": False}
    candidates = [bare]
    if "/" in bare:
        candidates.append(bare.rsplit("/", 1)[1].strip())

    for cand in candidates:
        for preset in PROVIDER_PRESETS:
            for item in preset.models:
                if item.id.lower() == cand:
                    return {
                        "vision": bool(item.vision),
                        "native_pdf": bool(item.native_pdf),
                        "reasoning": bool(item.reasoning),
                    }

    target = candidates[-1]
    vision = any(tok in target for tok in _VISION_HEURISTICS)
    native_pdf = any(tok in target for tok in _NATIVE_PDF_HEURISTICS) and "gpt-4o-mini" not in target
    reasoning = (
        any(tok in target for tok in _REASONING_HEURISTICS)
        or target in {"o1", "o3", "o4"}
        or target.startswith(("o1-", "o3-", "o4-"))
    )
    return {
        "vision": vision,
        "native_pdf": native_pdf,
        "reasoning": reasoning,
    }


def serialize_presets() -> list[dict[str, Any]]:
    return [
        {
            "id": p.id,
            "name": p.name,
            "name_en": p.name_en,
            "provider": p.provider,
            "base_url": p.base_url,
            "default_model": p.default_model,
            "key_placeholder": p.key_placeholder,
            "docs_url": p.docs_url,
            "custom": p.custom,
            "region": p.region,
            "models": [
                {
                    "id": m.id,
                    "label": m.label,
                    "recommended": m.recommended,
                    "vision": m.vision,
                    "native_pdf": m.native_pdf,
                    "reasoning": m.reasoning,
                    "capabilities": {
                        "vision": m.vision,
                        "native_pdf": m.native_pdf,
                        "reasoning": m.reasoning,
                    },
                }
                for m in p.models
            ],
        }
        for p in PROVIDER_PRESETS
    ]


# Eval-only reference CNY pricing (per 1M input / output tokens) for gateway / target / judge models.
# Keeps eval workspaces metered under EVAL_DAILY_BUDGET_CNY without touching normal/owner quotas.
EVAL_REFERENCE_PRICES_CNY: dict[str, tuple[str, str]] = {
    "deepseek-v4-flash": ("1", "2"),
    "glm-5.3-flash": ("0.5", "1.5"),
    "kimi-k3.1-pro": ("4", "16"),
    "qwen4-max": ("2.4", "9.6"),
    "qwen3.8-flash": ("0.5", "1.5"),
    "glm-5.4": ("3", "12"),
}
EVAL_FALLBACK_PRICE_CNY: tuple[str, str] = ("2", "8")


def find_eval_reference_price(model: str | None, *, fallback: bool = True) -> dict[str, str] | None:
    """Return reference CNY pricing for Eval Workspace models (by model name, regardless of gateway URL)."""
    bare = _bare_model_id(model).lower()
    if "/" in bare:
        bare = bare.rsplit("/", 1)[1].strip()
    if bare in EVAL_REFERENCE_PRICES_CNY:
        in_p, out_p = EVAL_REFERENCE_PRICES_CNY[bare]
        return {"input_cny_per_million": in_p, "output_cny_per_million": out_p, "source": "eval_catalog"}
    for key, (in_p, out_p) in EVAL_REFERENCE_PRICES_CNY.items():
        if key in bare:
            return {"input_cny_per_million": in_p, "output_cny_per_million": out_p, "source": "eval_catalog"}
    for preset in PROVIDER_PRESETS:
        for item in preset.models:
            if item.id.lower() == bare:
                return {
                    "input_cny_per_million": item.input_cny_per_million,
                    "output_cny_per_million": item.output_cny_per_million,
                    "source": f"preset:{preset.id}",
                }
    if fallback:
        return {
            "input_cny_per_million": EVAL_FALLBACK_PRICE_CNY[0],
            "output_cny_per_million": EVAL_FALLBACK_PRICE_CNY[1],
            "source": "eval_fallback",
        }
    return None
