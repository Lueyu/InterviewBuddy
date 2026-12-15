"""Present a setting receipt without changing the stored tool arguments or audit values."""
from __future__ import annotations

from typing import Any

from app.platform.i18n.core import request_language

_CHOICES = {
    "llm_runtime.thinking_mode": {
        "auto": ("自动", "automatic"), "enabled": ("开启", "on"), "disabled": ("关闭", "off"),
    },
    "llm_runtime.output_budget_preset": {
        "concise": ("精简", "concise"), "standard": ("标准", "standard"), "detailed": ("详细", "detailed"),
    },
    "ui.theme": {"light": ("浅色", "light"), "dark": ("深色", "dark"), "system": ("跟随系统", "system default")},
    "ui.locale": {"zh-CN": ("中文", "Chinese"), "en": ("英文", "English")},
    "ui.sound": {"true": ("开启", "on"), "false": ("关闭", "off")},
}
_CAPTIONS = {
    "llm_runtime.thinking_mode": (
        "深度思考偏好已设为{}。实际效果取决于当前模型是否支持。",
        "Deep thinking preference set to {}. It applies when supported by your model.",
    ),
    "llm_runtime.output_budget_preset": ("回复篇幅已设为{}。", "Response length set to {}."),
    "ui.theme": ("界面主题已设为{}。", "Theme set to {}."),
    "ui.locale": ("界面语言已切换为{}。", "Language set to {}."),
    "ui.sound": ("按键音已{}。", "Key sounds turned {}."),
}


def setting_receipt(path: str, value: Any) -> str | None:
    en = request_language() == "en"
    if path == "llm_runtime.max_output_tokens":
        if value is None or value == "未设置":
            return "Custom output limit cleared." if en else "已清除自定义输出上限。"
        if str(value).isdecimal():
            return f"Output limit set to {value} tokens." if en else f"单次回复上限已设为 {value} 个词元。"
        return None
    choice = _CHOICES.get(path, {}).get(str(value).lower() if isinstance(value, bool) else str(value))
    return _CAPTIONS[path][en].format(choice[en]) if choice else None


def present_receipt(card: dict[str, Any]) -> dict[str, Any]:
    if card.get("card_kind") == "receipt" and "after_summary" in card:
        caption = setting_receipt(str(card.get("setting_path")), card["after_summary"])
        if caption:
            return {**card, "message": caption}
    return card
