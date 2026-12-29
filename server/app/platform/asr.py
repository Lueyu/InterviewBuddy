"""Cloud ASR (Speech-to-Text) encrypted settings and OpenAI-compatible transcription client.

Default preset: SiliconFlow (`Qwen/Qwen3-ASR-1.7B`) via
`POST https://api.siliconflow.cn/v1/audio/transcriptions` (multipart/form-data).
All outbound calls pass through `app.platform.security.outbound` (SSRF & DNS rebinding protection).
"""
from __future__ import annotations

from collections.abc import Sequence
from functools import lru_cache
import os
import re
import time
from typing import Any

import httpx
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AppSetting
from app.platform.auth.secret_storage import open_setting, seal_setting
from app.platform.security.outbound import OutboundPolicyError, model_client, validate_model_url

MAX_ASR_AUDIO_BYTES = 5 * 1024 * 1024  # 5 MB (~60s WebM/Opus or MP3)
ASR_REQUEST_TIMEOUT_SECONDS = 35.0

ASR_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "id": "siliconflow",
        "label_zh": "硅基流动 SiliconFlow（推荐）",
        "label_en": "SiliconFlow (Recommended)",
        "base_url": "https://api.siliconflow.cn/v1/audio/transcriptions",
        "model": "Qwen/Qwen3-ASR-1.7B",
        "models": ["Qwen/Qwen3-ASR-1.7B", "FunAudioLLM/SenseVoiceSmall", "TeleAI/TeleSpeechASR"],
        "key_placeholder": "sk-...",
    },
    {
        "id": "openai",
        "label_zh": "OpenAI Whisper",
        "label_en": "OpenAI Whisper",
        "base_url": "https://api.openai.com/v1/audio/transcriptions",
        "model": "whisper-1",
        "models": ["whisper-1", "gpt-4o-mini-transcribe"],
        "key_placeholder": "sk-...",
    },
    {
        "id": "custom",
        "label_zh": "自定义 OpenAI 兼容 ASR",
        "label_en": "Custom OpenAI-Compatible ASR",
        "base_url": "",
        "model": "Qwen/Qwen3-ASR-1.7B",
        "models": [],
        "key_placeholder": "API Key",
    },
)

DEFAULT_ASR_PROVIDER = "siliconflow"
DEFAULT_ASR_BASE_URL = "https://api.siliconflow.cn/v1/audio/transcriptions"
DEFAULT_ASR_MODEL = "Qwen/Qwen3-ASR-1.7B"

ALLOWED_AUDIO_CONTENT_TYPES = frozenset({
    "audio/webm",
    "audio/ogg",
    "audio/mp4",
    "audio/m4a",
    "audio/x-m4a",
    "audio/mpeg",
    "audio/mp3",
    "audio/wav",
    "audio/x-wav",
    "audio/wave",
    "audio/flac",
    "video/webm",
    "application/octet-stream",
})
ALLOWED_AUDIO_EXTENSIONS = frozenset({".webm", ".ogg", ".mp4", ".m4a", ".mp3", ".wav", ".flac", ".opus"})

# Curated CJK/mixed phonetic ASR confusion table -> canonical hotword targets (applied ONLY if target in hotwords).
_EXPLICIT_PHONETIC_SPECS: tuple[tuple[tuple[str, ...], tuple[str, ...], str], ...] = (
    (("pgvector",), ("pg 微克脱", "pg微克脱", "pg 维克托", "pg维克托", "皮极微克脱", "皮基微克脱", "皮鸡微克脱"), "cjk_homophone"),
    (("pgvector",), ("pg vector", "pg-vector", "pg_vector"), "ascii_variant"),
    (("vector", "pgvector"), ("微克脱", "维克托", "伟克托", "威克托"), "cjk_homophone"),
    (("幂等",), ("米等", "密等", "觅等", "幂灯", "谜等", "弥等"), "cjk_homophone"),
    (("EBITDA",), ("伊比达", "一比达", "依比达", "易比达", "亿比达", "e比达"), "cjk_homophone"),
    (("CAGR",), ("加格", "卡格", "凯格", "开格"), "cjk_homophone"),
    (("MECE",), ("密西", "米西", "迷西", "蜜西", "咪西"), "cjk_homophone"),
    (("坪效",), ("平效", "评效", "瓶效", "平校", "凭效"), "cjk_homophone"),
    (("KV-Cache",), ("kv开取", "kv凯取"), "cjk_homophone"),
    (("PreVote",), ("普瑞沃特",), "cjk_homophone"),
    (("FastAPI",), ("法斯特api", "法斯特 api"), "cjk_homophone"),
    (("ReAct",), ("里艾克特", "瑞艾克特"), "cjk_homophone"),
    (("BM25",), ("bm二十五",), "cjk_homophone"),
)
_EXPLICIT_PHONETIC_PATTERNS: tuple[tuple[re.Pattern[str], tuple[str, ...], str], ...] = tuple(
    (
        re.compile(rf"(?<![A-Za-z0-9_]){re.escape(alias)}(?![A-Za-z0-9_])", re.IGNORECASE)
        if alias.isascii()
        else re.compile(re.escape(alias), re.IGNORECASE),
        targets,
        reason,
    )
    for targets, aliases, reason in _EXPLICIT_PHONETIC_SPECS
    for alias in aliases
)

_SYLLABLE_GROUPS: tuple[tuple[str, str], ...] = (
    ("xin", "星新兴欣心辛"), ("chen", "辰晨陈成城程承"), ("lu", "路录陆露鲁鹿"), ("you", "由油游友右优"),
    ("cha", "茶查察岔"), ("yin", "饮引印银音因"), ("mi", "幂密米觅谜弥迷蜜咪"), ("deng", "等灯登"),
    ("ping", "坪平评瓶凭"), ("xiao", "效校笑消销小"), ("zhi", "智治制置志知支"), ("suan", "算蒜"),
    ("wang", "网往忘旺"), ("guan", "关观官冠管"), ("xian", "限线现献先显"), ("liu", "流留刘六"),
    ("rong", "熔融容荣"), ("duan", "断段端"), ("huan", "缓换环还"), ("cun", "存村寸"),
    ("bing", "并病冰"), ("fa", "发法罚"), ("jian", "检简减见建键"), ("suo", "索所锁"),
    ("xiang", "向相象像"), ("liang", "量亮凉"), ("ding", "订定顶"), ("dan", "单丹担"),
    ("ku", "库酷苦"), ("shu", "数树术述"), ("ju", "据聚巨句"), ("jie", "结节解接"),
    ("gou", "构购够"), ("mo", "模磨膜"), ("xing", "型行形"), ("fen", "分粉份"),
    ("xi", "析西息希悉"), ("hu", "户互护"), ("wei", "微维伟威唯"), ("ke", "克科客可"),
    ("tuo", "脱托拖"), ("yi", "伊一依易亿"), ("bi", "比笔必"), ("da", "达大答"),
    ("jia", "加佳家嘉"), ("ge", "格哥歌"),
)
_CJK_SYLLABLE_MAP: dict[str, str] = {
    ch: key for key, chars in _SYLLABLE_GROUPS for ch in chars
}
_CJK_RE = re.compile(r"^[\u4e00-\u9fff]+$")
_ASCII_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{4,}")
_ASCII_SPLIT_RE = re.compile(r"[A-Z]?[a-z0-9]+|[A-Z]+(?=[A-Z][a-z]|$)")


@lru_cache(maxsize=512)
def _ascii_variant_regex(hotword: str) -> re.Pattern[str] | None:
    if not re.search(r"[A-Za-z]", hotword) or re.search(r"[\u4e00-\u9fff]", hotword):
        return None
    parts = [p for part in re.split(r"[\s_-]+", hotword) for p in _ASCII_SPLIT_RE.findall(part) if p]
    if not parts:
        return None
    if len(parts) == 1 and len(parts[0]) >= 3 and parts[0].isupper():
        spaced = r"\s*".join(re.escape(ch) for ch in parts[0])
        pat = rf"(?<![A-Za-z0-9_])(?:{re.escape(parts[0])}|{spaced})(?![A-Za-z0-9_])"
        return re.compile(pat, re.IGNORECASE)
    joined = r"[\s_-]*".join(re.escape(p) for p in parts)
    return re.compile(rf"(?<![A-Za-z0-9_]){joined}(?![A-Za-z0-9_])", re.IGNORECASE)


def _levenshtein_le1(a: str, b: str) -> bool:
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(1 for x, y in zip(a, b) if x != y) <= 1
    if len(a) > len(b):
        a, b = b, a
    i = j = diffs = 0
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            i += 1
            j += 1
        else:
            diffs += 1
            if diffs > 1:
                return False
            j += 1
    return True


def normalize_hotwords(
    raw_transcript: str,
    hotwords: Sequence[str] = (),
) -> tuple[str, list[dict[str, str]]]:
    """Deterministically normalize phonetic/ASR variants strictly to entries present in `hotwords`."""
    if not raw_transcript or not hotwords:
        return raw_transcript, []

    ordered_hw: list[str] = []
    hw_by_lower: dict[str, str] = {}
    for raw_hw in hotwords:
        hw = str(raw_hw or "").strip()
        if len(hw) < 2:
            continue
        low = hw.lower()
        if low not in hw_by_lower:
            hw_by_lower[low] = hw
            ordered_hw.append(hw)
    if not ordered_hw:
        return raw_transcript, []

    candidates: list[tuple[int, int, str, str, str]] = []

    # 1. Explicit CJK/mixed phonetic dictionary constrained to active hotwords
    for pat, targets, reason in _EXPLICIT_PHONETIC_PATTERNS:
        canonical = next((hw_by_lower[t.lower()] for t in targets if t.lower() in hw_by_lower), None)
        if canonical is None:
            continue
        for m in pat.finditer(raw_transcript):
            raw_slice = m.group(0)
            if raw_slice != canonical:
                candidates.append((m.start(), m.end(), raw_slice, canonical, reason))

    # 2. ASCII case/spacing/hyphen variants constrained to active hotwords
    for hw in ordered_hw:
        vpat = _ascii_variant_regex(hw)
        if vpat is None:
            continue
        for m in vpat.finditer(raw_transcript):
            raw_slice = m.group(0)
            if raw_slice != hw:
                candidates.append((m.start(), m.end(), raw_slice, hw, "ascii_variant"))

    # 3. CJK syllable-equivalence sliding window for CJK hotwords (e.g. ProjectCard identifiers)
    for hw in ordered_hw:
        if not _CJK_RE.match(hw) or len(hw) < 2:
            continue
        target_syls = [_CJK_SYLLABLE_MAP.get(ch) for ch in hw]
        if any(s is None for s in target_syls):
            continue
        n = len(hw)
        for idx in range(0, len(raw_transcript) - n + 1):
            window = raw_transcript[idx : idx + n]
            if window == hw or not _CJK_RE.match(window):
                continue
            if [_CJK_SYLLABLE_MAP.get(ch) for ch in window] == target_syls:
                candidates.append((idx, idx + n, window, hw, "pinyin_homophone"))

    # 4. Bounded ASCII fuzzy phonetic match (edit distance <= 1 on tokens >= 6 chars)
    ascii_hws = [hw for hw in ordered_hw if hw.isascii() and len(hw) >= 6 and " " not in hw]
    if ascii_hws:
        for m in _ASCII_TOKEN_RE.finditer(raw_transcript):
            tok = m.group(0)
            low = tok.lower()
            if low in hw_by_lower:
                continue
            matches = [hw for hw in ascii_hws if _levenshtein_le1(low, hw.lower())]
            if len(matches) == 1:
                candidates.append((m.start(), m.end(), tok, matches[0], "ascii_fuzzy"))

    if not candidates:
        return raw_transcript, []

    # Longest match at earliest position wins; single-pass non-overlapping apply
    candidates.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    selected: list[tuple[int, int, str, str, str]] = []
    cursor = 0
    for start, end, raw_slice, canonical, reason in candidates:
        if start < cursor:
            continue
        selected.append((start, end, raw_slice, canonical, reason))
        cursor = end

    parts_out: list[str] = []
    corrections: list[dict[str, str]] = []
    pos = 0
    for start, end, raw_slice, canonical, reason in selected:
        parts_out.append(raw_transcript[pos:start])
        parts_out.append(canonical)
        pos = end
        corrections.append(
            {
                "raw": raw_slice,
                "replaced": canonical,
                "hotword": canonical,
                "reason": reason,
            }
        )
    parts_out.append(raw_transcript[pos:])
    return "".join(parts_out), corrections


class AsrError(RuntimeError):
    def __init__(self, code: str, message: str, status_code: int = 502):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _env_asr_config() -> dict[str, Any]:
    api_key = (os.environ.get("ASR_API_KEY") or os.environ.get("SILICONFLOW_API_KEY") or "").strip()
    base_url = (os.environ.get("ASR_BASE_URL") or DEFAULT_ASR_BASE_URL).strip()
    model = (os.environ.get("ASR_MODEL") or DEFAULT_ASR_MODEL).strip()
    provider = (os.environ.get("ASR_PROVIDER") or DEFAULT_ASR_PROVIDER).strip()
    return {
        "provider": provider or DEFAULT_ASR_PROVIDER,
        "base_url": base_url or DEFAULT_ASR_BASE_URL,
        "model": model or DEFAULT_ASR_MODEL,
        "api_key": api_key,
        "source": "env" if api_key else "none",
    }


def _mask_key(key: str) -> str:
    clean = key.strip()
    if not clean:
        return ""
    if len(clean) <= 8:
        return "*" * len(clean)
    return f"{clean[:4]}…{clean[-4:]}"


async def resolve_asr_config(session: AsyncSession, workspace_id: int) -> dict[str, Any]:
    """Load effective ASR config: browser-local BYOK first, then local self-hosted DB only."""
    from app.platform.runtime.local_byok import resolve_local_byok_asr
    from app.platform.runtime.profile import get_profile_defaults

    local_asr = resolve_local_byok_asr()
    if local_asr is not None:
        return {
            "provider": str(local_asr.get("provider") or DEFAULT_ASR_PROVIDER),
            "base_url": str(local_asr.get("base_url") or DEFAULT_ASR_BASE_URL).strip(),
            "model": str(local_asr.get("model") or DEFAULT_ASR_MODEL).strip(),
            "api_key": str(local_asr.get("api_key") or "").strip(),
            "source": "local_byok",
        }
    if get_profile_defaults().allows_cloud_byok_persistence:
        ws_key = f"asr:{workspace_id}"
        row = await session.get(AppSetting, ws_key)
        if row is not None:
            raw = open_setting(ws_key, row.value)
            if isinstance(raw, dict) and raw.get("api_key"):
                return {
                    "provider": str(raw.get("provider") or DEFAULT_ASR_PROVIDER),
                    "base_url": str(raw.get("base_url") or DEFAULT_ASR_BASE_URL).strip(),
                    "model": str(raw.get("model") or DEFAULT_ASR_MODEL).strip(),
                    "api_key": str(raw.get("api_key") or "").strip(),
                    "source": "workspace",
                }
    return {"provider": DEFAULT_ASR_PROVIDER, "base_url": DEFAULT_ASR_BASE_URL,
            "model": DEFAULT_ASR_MODEL, "api_key": "", "source": "none"}


def _validate_ascii_api_key(api_key: str) -> str:
    clean = (api_key or "").strip()
    if not clean:
        raise AsrError("ASR_API_KEY_REQUIRED", "请填写语音识别 API Key（如硅基流动 SiliconFlow Key）。", 422)
    if any(not 33 <= ord(ch) <= 126 for ch in clean):
        raise AsrError("ASR_INVALID_API_KEY", "语音识别 API Key 包含无效字符（如空格、换行、省略号或中文），请粘贴完整原始密钥。", 422)
    return clean


async def _has_cloud_asr_key(session: AsyncSession, workspace_id: int) -> bool:
    from app.platform.runtime.profile import get_profile_defaults

    if not get_profile_defaults().allows_cloud_byok_persistence:
        return False
    row = await session.get(AppSetting, f"asr:{workspace_id}")
    raw = open_setting(f"asr:{workspace_id}", row.value) if row is not None else None
    return isinstance(raw, dict) and bool(str(raw.get("api_key") or "").strip())


async def serialize_asr_settings(session: AsyncSession, workspace_id: int) -> dict[str, Any]:
    from app.platform.runtime.profile import get_profile_defaults

    cfg = await resolve_asr_config(session, workspace_id)
    configured = bool(cfg.get("api_key"))
    return {
        "configured": configured,
        "active": configured,
        "api_key_set": configured,
        "has_cloud_key": await _has_cloud_asr_key(session, workspace_id),
        "local_byok_only": not get_profile_defaults().allows_cloud_byok_persistence,
        "provider": cfg.get("provider") or DEFAULT_ASR_PROVIDER,
        "base_url": cfg.get("base_url") or DEFAULT_ASR_BASE_URL,
        "model": cfg.get("model") or DEFAULT_ASR_MODEL,
        "key_masked": _mask_key(str(cfg.get("api_key") or "")),
        "source": cfg.get("source") or "none",
        "presets": list(ASR_PRESETS),
    }


def resolve_reused_asr_key(existing: dict[str, Any], *, provider: str, base_url: str, supplied_key: str | None) -> str:
    if (clean_key := (supplied_key or "").strip()):
        return _validate_ascii_api_key(clean_key)
    prev_key = str(existing.get("api_key") or "").strip()
    if not prev_key:
        raise AsrError("ASR_API_KEY_REQUIRED", "请填写语音识别 API Key（如硅基流动 SiliconFlow Key）。", 422)
    prev_p = str(existing.get("provider") or "").strip().lower()
    if prev_p != (provider or "").strip().lower() or _normalize_transcribe_url(str(existing.get("base_url") or "")) != _normalize_transcribe_url(base_url):
        raise AsrError("ASR_ENDPOINT_KEY_REQUIRED", "更改语音服务商或接口地址时，请重新填写新端点对应的 API Key。", 422)
    return _validate_ascii_api_key(prev_key)


async def save_workspace_asr_settings(
    session: AsyncSession, workspace_id: int, *, provider: str, base_url: str, model: str, api_key: str | None
) -> dict[str, Any]:
    clean_url = base_url.strip()
    if not clean_url:
        raise AsrError("ASR_INVALID_URL", "请填写云端语音转写接口地址。", 422)
    await validate_model_url(clean_url)

    ws_key = f"asr:{workspace_id}"
    row = await session.get(AppSetting, ws_key)
    existing = open_setting(ws_key, row.value) if row is not None else {}
    clean_provider = (provider or DEFAULT_ASR_PROVIDER).strip()[:40]
    effective_key = resolve_reused_asr_key(existing, provider=clean_provider, base_url=clean_url, supplied_key=api_key)

    payload = {
        "provider": clean_provider,
        "base_url": clean_url[:300],
        "model": (model or DEFAULT_ASR_MODEL).strip()[:160],
        "api_key": effective_key[:512],
    }
    sealed = seal_setting(ws_key, payload)
    if row is None:
        session.add(AppSetting(key=ws_key, value=sealed))
    else:
        row.value = sealed
    await session.commit()
    return await serialize_asr_settings(session, workspace_id)


async def reset_workspace_asr_settings(session: AsyncSession, workspace_id: int) -> dict[str, Any]:
    await session.execute(delete(AppSetting).where(AppSetting.key == f"asr:{workspace_id}"))
    await session.commit()
    return await serialize_asr_settings(session, workspace_id)


def _normalize_transcribe_url(raw_url: str) -> str:
    url = raw_url.strip().rstrip("/")
    if url.endswith("/audio/transcriptions"):
        return url
    if url.endswith("/v1"):
        return url + "/audio/transcriptions"
    return url


async def transcribe_audio_bytes(
    cfg: dict[str, Any],
    *,
    filename: str,
    content_type: str,
    data: bytes,
    language: str | None = None,
    hotwords: Sequence[str] = (),
) -> dict[str, Any]:
    api_key = str(cfg.get("api_key") or "").strip()
    if not api_key:
        raise AsrError(
            "ASR_UNCONFIGURED",
            "尚未配置云端语音识别 API Key，请在设置页配置硅基流动 Qwen3-ASR。",
            503,
        )
    api_key = _validate_ascii_api_key(api_key)
    url = _normalize_transcribe_url(str(cfg.get("base_url") or DEFAULT_ASR_BASE_URL))
    model = str(cfg.get("model") or DEFAULT_ASR_MODEL).strip() or DEFAULT_ASR_MODEL
    provider = str(cfg.get("provider") or DEFAULT_ASR_PROVIDER).strip() or DEFAULT_ASR_PROVIDER

    try:
        await validate_model_url(url)
    except OutboundPolicyError as exc:
        raise AsrError("ASR_OUTBOUND_BLOCKED", str(exc.detail or "ASR 地址被出站安全策略拒绝。"), 422) from exc

    form_data: dict[str, str] = {"model": model}
    if language and language.strip():
        form_data["language"] = language.strip()[:16]

    started = time.perf_counter()
    try:
        async with model_client(url, timeout=ASR_REQUEST_TIMEOUT_SECONDS) as client:
            resp = await client.post(
                url,
                headers={"Authorization": f"Bearer {api_key}"},
                data=form_data,
                files={"file": (filename or "voice.webm", data, content_type or "audio/webm")},
            )
    except OutboundPolicyError as exc:
        raise AsrError("ASR_OUTBOUND_BLOCKED", str(exc.detail or "ASR 地址被出站安全策略拒绝。"), 422) from exc
    except httpx.TimeoutException as exc:
        raise AsrError("ASR_TIMEOUT", "云端语音转写超时，请缩短单次录音或稍后重试。", 504) from exc
    except httpx.HTTPError as exc:
        raise AsrError("ASR_NETWORK_ERROR", f"云端语音服务连接失败：{type(exc).__name__}", 502) from exc

    duration_ms = round((time.perf_counter() - started) * 1000, 1)
    if resp.status_code == 402:
        raise AsrError("ASR_INSUFFICIENT_BALANCE", "云端语音服务账户余额不足，请充值或在设置页切换免费模型 FunAudioLLM/SenseVoiceSmall。", 402)
    if resp.status_code in (401, 403):
        raise AsrError("ASR_AUTH_FAILED", "云端语音识别 API Key 无效或无权限，请检查设置页配置。", 502)
    if resp.status_code == 429:
        raise AsrError("ASR_RATE_LIMITED", "云端语音服务触发限流，请稍后再试。", 429)
    if resp.status_code >= 400:
        raise AsrError(
            "ASR_UPSTREAM_ERROR",
            f"云端语音转写失败（HTTP {resp.status_code}），请检查模型名称与音频格式。",
            502,
        )

    text_val = ""
    try:
        parsed = resp.json()
        if isinstance(parsed, dict):
            text_val = str(parsed.get("text") or "").strip()
        elif isinstance(parsed, str):
            text_val = parsed.strip()
    except ValueError:
        text_val = resp.text.strip()

    normalized_text, corrections = normalize_hotwords(text_val, hotwords)
    return {
        "text": normalized_text,
        "raw_transcript": text_val,
        "transcript": normalized_text,
        "corrections": corrections,
        "model": model,
        "provider": provider,
        "duration_ms": duration_ms,
    }


async def test_asr_connection(cfg: dict[str, Any]) -> dict[str, Any]:
    """Validate outbound policy & reachability of the configured ASR provider without leaking credentials."""
    api_key = str(cfg.get("api_key") or "").strip()
    if not api_key:
        raise AsrError("ASR_UNCONFIGURED", "尚未配置云端语音识别 API Key。", 422)
    api_key = _validate_ascii_api_key(api_key)
    url = _normalize_transcribe_url(str(cfg.get("base_url") or DEFAULT_ASR_BASE_URL))
    try:
        await validate_model_url(url)
    except OutboundPolicyError as exc:
        raise AsrError("ASR_OUTBOUND_BLOCKED", str(exc.detail or "ASR 地址被出站策略拦截。"), 422) from exc

    # Probe /v1/models when endpoint follows OpenAI /v1/audio/transcriptions convention
    probe_url = url.replace("/audio/transcriptions", "/models") if url.endswith("/audio/transcriptions") else url
    started = time.perf_counter()
    try:
        async with model_client(probe_url, timeout=12.0) as client:
            resp = await client.get(probe_url, headers={"Authorization": f"Bearer {api_key}"})
    except OutboundPolicyError as exc:
        raise AsrError("ASR_OUTBOUND_BLOCKED", str(exc.detail or "ASR 地址被出站策略拦截。"), 422) from exc
    except httpx.TimeoutException as exc:
        raise AsrError("ASR_TIMEOUT", "连接语音服务超时。", 504) from exc
    except httpx.HTTPError as exc:
        raise AsrError("ASR_NETWORK_ERROR", f"无法连接语音服务：{type(exc).__name__}", 502) from exc

    latency_ms = round((time.perf_counter() - started) * 1000, 1)
    if resp.status_code == 402:
        raise AsrError("ASR_INSUFFICIENT_BALANCE", "云端语音服务账户余额不足，请充值或在设置页切换免费模型 FunAudioLLM/SenseVoiceSmall。", 402)
    if resp.status_code in (401, 403):
        raise AsrError("ASR_AUTH_FAILED", "API Key 鉴权失败，请检查硅基流动/语音服务商密钥。", 422)
    if resp.status_code >= 500:
        raise AsrError("ASR_UPSTREAM_ERROR", f"语音服务上游异常（HTTP {resp.status_code}）。", 502)

    return {
        "ok": True,
        "provider": cfg.get("provider") or DEFAULT_ASR_PROVIDER,
        "model": cfg.get("model") or DEFAULT_ASR_MODEL,
        "latency_ms": latency_ms,
        "status_code": resp.status_code,
    }
