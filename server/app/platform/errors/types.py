"""统一错误目录数据结构与脱敏正则常量。"""
from __future__ import annotations

import re
from dataclasses import dataclass


_HTML_TAG_RE = re.compile(r"<[^>]{1,160}>")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_WHITESPACE_RE = re.compile(r"\s+")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{6,}")
_SK_KEY_RE = re.compile(r"\bsk-(?:proj-|ant-|or-v1-)?[A-Za-z0-9_-]{8,}\b")
_AIZA_KEY_RE = re.compile(r"\bAIza[A-Za-z0-9_-]{8,}\b")
_ZHIPU_KEY_RE = re.compile(r"\b[0-9a-fA-F]{24,}\.[A-Za-z0-9_-]{8,}\b")
_KV_SECRET_RE = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|token|secret|password|authorization)\s*[:=]\s*['\"]?[A-Za-z0-9._~+/=-]{6,}['\"]?"
)
_URL_USERINFO_RE = re.compile(r"://[^/\s@]+:[^/\s@]+@")

_PUBLIC_DETAIL_KEYS = frozenset({
    "phase",
    "provider",
    "model",
    "upstream_status",
    "upstream_code",
    "upstream_type",
    "upstream_request_id",
    "quota_category",
    "fields",
    "retry_after",
})
_LOCAL_DETAIL_KEYS = _PUBLIC_DETAIL_KEYS | frozenset({
    "base_url",
    "upstream_message",
    "billing_call_id",
    "env_var",
    "stream_error",
    "daily_budget_cny",
    "active_count",
    "max_concurrent",
    "completed_count",
    "target_count",
    "timeout_seconds",
})


@dataclass(frozen=True)
class LocalizedText:
    zh: str
    en: str

    def pick(self, english: bool) -> str:
        return self.en if english else self.zh


@dataclass(frozen=True)
class ErrorActionSpec:
    type: str
    label: LocalizedText

    def render(self, english: bool) -> dict[str, str]:
        return {"type": self.type, "label": self.label.pick(english)}


@dataclass(frozen=True)
class ErrorSpec:
    code: str
    category: str
    default_status: int
    retryable: bool
    title: LocalizedText
    message: LocalizedText
    hint: LocalizedText
    public_hint: LocalizedText | None = None
    action: ErrorActionSpec | None = None
    public_action: ErrorActionSpec | None = None


_ACTION_BILLING = ErrorActionSpec(
    type="open_billing_config",
    label=LocalizedText("配置单价 / 开启仅统计 Token", "Configure pricing or token-only mode"),
)
_ACTION_MODEL_SETTINGS = ErrorActionSpec(
    type="open_model_settings",
    label=LocalizedText("前往模型设置", "Open model settings"),
)
_ACTION_RETRY = ErrorActionSpec(
    type="retry",
    label=LocalizedText("重试", "Retry"),
)
_PUBLIC_CONTACT_HINT = LocalizedText(
    "请稍后重试；若持续出现，请附带下方请求 ID 联系管理员。",
    "Please try again later. If this persists, share the request ID below with support.",
)


def _L(zh: str, en: str) -> LocalizedText:
    return LocalizedText(zh=zh, en=en)

