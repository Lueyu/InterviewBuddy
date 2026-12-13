"""Online podcast speech synthesis via OpenAI-compatible remote HTTP TTS."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
import os
import re
from typing import Any

from app.platform.tts import TtsError, resolve_tts_config, synthesize_speech

_DEFAULT_MP3_BIT_RATE = 128
_SYNTHESIS_TIMEOUT = 120.0
_MAX_SYNTHESIS_TIMEOUT = 600.0
_PER_SEGMENT_TIMEOUT = 60.0
_LANGUAGE_NAMES = {"zh": "普通话", "en": "英语"}
_LANGUAGES = (*_LANGUAGE_NAMES, "bilingual")
# Keep periods inside names and decimal numbers, and keep closing quotes with their sentence.
_SENTENCE_BREAK = re.compile(
    r'(?<=[。！？!?])(?![!?！？"”’」』）])|(?<=[.!?。！？]["”’」』])\s*'
    r'|(?<=\.)(?<![A-Za-z]\.[A-Za-z]\.)\s+'
)
_CLAUSE_BREAK = re.compile(r"(?<=[，、；：])|(?<=[,;:])(?=\s)")
_WORD_BREAK = re.compile(r"\s+|(?<=[\u3400-\u9fff])(?=[\u3400-\u9fff])")
_HAN = re.compile(r"[\u3400-\u9fff]")
_MAX_PHRASE_CHARS = 180
_MAX_TTS_SEGMENT_CHARS = 800
_MAX_REQUEST_BYTES = 48_000
_MAX_MP3_BYTES = 64 * 1024 * 1024
_OUTPUT_TOO_LARGE = "语音合成的音频超过大小限制。"

# MPEG Layer III bitrate tables (kbps) keyed by bitrate index (1..14)
_MPEG1_L3_BITRATES = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0)
_MPEG2_L3_BITRATES = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0)

# Dual-host dialogue line prefix matcher: e.g. "主播 A：", "嘉宾 B：", "面试官老陈：", "Host A:", "[主持人]"
_SPEAKER_PREFIX_RE = re.compile(
    r"^\s*(?:[\[\(【（]\s*)?"
    r"(主播\s*[A-Za-z12]?|嘉宾\s*[A-Za-z12]?|主持人|面试官[^\s：:]{0,6}|架构教练[^\s：:]{0,6}|教练[^\s：:]{0,6}|"
    r"Host\s*[A-Za-z12]?|Guest\s*[A-Za-z12]?|Interviewer|Coach|考场示范回答|面试示范回答)"
    r"(?:\s*[\]\)】）])?\s*[:：]\s*(.+)$",
    re.IGNORECASE,
)

# Valid MPEG1 Layer3 128kbps 44.1kHz silent frame (417 bytes ≈ 26.1ms); 12 frames ≈ 313ms pause
_SILENT_MP3_FRAME_128K = b"\xff\xfb\x90\x00" + (b"\x00" * 413)
_TURN_PAUSE_MP3 = _SILENT_MP3_FRAME_128K * 12


class PodcastAudioError(ValueError):
    """A safe message the episode job can expose to the user."""


def _speech_phrases(text: str, language: str) -> Iterable[tuple[str, int, str]]:
    """Yield text and pause milliseconds, keeping short sentences intact."""
    for paragraph in text.splitlines():
        sentences = [part.strip() for part in _SENTENCE_BREAK.split(paragraph) if part.strip()]
        for index, sentence in enumerate(sentences):
            if not any(character.isalnum() for character in sentence):
                continue
            spoken_language = language
            if language == "bilingual":
                han_count = len(_HAN.findall(sentence))
                latin_words = re.findall(r"[A-Za-z]+", sentence)
                spoken_language = "zh" if han_count and han_count >= len(latin_words) else "en"
            while len(sentence) > _MAX_PHRASE_CHARS:
                window = sentence[:_MAX_PHRASE_CHARS + 1]
                clauses = [match.start() for match in _CLAUSE_BREAK.finditer(window)]
                words = [match.start() for match in _WORD_BREAK.finditer(window)]
                cut = max((pos for pos in clauses if 60 <= pos <= _MAX_PHRASE_CHARS), default=0)
                if not cut:
                    cut = max(words, default=0)
                if not cut:
                    raise PodcastAudioError("讲稿包含无法分段的超长词语，请缩短后重试。")
                yield sentence[:cut].strip(), 90, spoken_language
                sentence = sentence[cut:].strip()
            if sentence:
                yield sentence, 280 if index == len(sentences) - 1 else 140, spoken_language


def _validate_request(text: str, language: str) -> bytes:
    if language not in _LANGUAGES:
        raise PodcastAudioError("语音语言必须为 zh、en 或 bilingual。")
    try:
        request = text.encode("utf-8")
    except UnicodeError:
        raise PodcastAudioError("讲稿包含无法编码的字符。") from None
    if len(request) > _MAX_REQUEST_BYTES:
        raise PodcastAudioError("讲稿超过语音合成的输入大小限制。")
    if not any(character.isalnum() for character in text):
        raise PodcastAudioError("讲稿没有可朗读的文字。")
    return request


def _group_tts_segments(
    text: str,
    language: str,
    *,
    max_chars: int = _MAX_TTS_SEGMENT_CHARS,
) -> list[tuple[str, str]]:
    """Merge consecutive same-language phrases into bounded remote TTS segments."""
    segments: list[tuple[str, str]] = []
    buf: list[str] = []
    buf_lang: str | None = None
    buf_len = 0

    for phrase, _pause_ms, spoken_lang in _speech_phrases(text, language):
        sep = " " if spoken_lang == "en" else ""
        added_len = len(phrase) + (len(sep) if buf else 0)
        if buf and (spoken_lang != buf_lang or buf_len + added_len > max_chars):
            joiner = " " if buf_lang == "en" else ""
            segments.append((joiner.join(buf), buf_lang or language))
            buf = [phrase]
            buf_lang = spoken_lang
            buf_len = len(phrase)
        else:
            buf.append(phrase)
            buf_lang = spoken_lang
            buf_len += added_len

    if buf and buf_lang is not None:
        joiner = " " if buf_lang == "en" else ""
        segments.append((joiner.join(buf), buf_lang))
    return segments


def _id3v2_header_size(audio: bytes | bytearray) -> int:
    if len(audio) >= 10 and audio[:3] == b"ID3":
        size = (
            ((audio[6] & 0x7F) << 21)
            | ((audio[7] & 0x7F) << 14)
            | ((audio[8] & 0x7F) << 7)
            | (audio[9] & 0x7F)
        )
        total = 10 + size
        if total < len(audio):
            return total
    return 0


def _first_mp3_frame_offset(audio: bytes | bytearray) -> int:
    offset = _id3v2_header_size(audio)
    limit = min(len(audio) - 3, offset + 4096)
    for pos in range(offset, max(offset, limit)):
        if (
            audio[pos] == 0xFF
            and audio[pos + 1] & 0xE6 == 0xE2  # sync and Layer III
            and audio[pos + 1] & 0x18 != 0x08  # reserved MPEG version
            and audio[pos + 2] & 0xF0 not in (0, 0xF0)  # valid bitrate
            and audio[pos + 2] & 0x0C != 0x0C  # valid sample rate
        ):
            return pos
    return -1


def _has_mp3_frame(audio: bytes | bytearray) -> bool:
    return len(audio) >= 192 and _first_mp3_frame_offset(audio) >= 0


def _mp3_bitrate_kbps(audio: bytes | bytearray) -> int:
    offset = _first_mp3_frame_offset(audio)
    if offset < 0:
        return _DEFAULT_MP3_BIT_RATE
    version_bits = (audio[offset + 1] >> 3) & 0x03
    bitrate_idx = (audio[offset + 2] >> 4) & 0x0F
    table = _MPEG1_L3_BITRATES if version_bits == 0x03 else _MPEG2_L3_BITRATES
    kbps = table[bitrate_idx]
    return kbps if kbps > 0 else _DEFAULT_MP3_BIT_RATE


def _mp3_duration(audio: bytes | bytearray) -> float:
    payload_bytes = max(0, len(audio) - _id3v2_header_size(audio))
    kbps = _mp3_bitrate_kbps(audio)
    return payload_bytes * 8 / (kbps * 1000)


def _parse_dialogue_turns(text: str) -> list[tuple[int, str]] | None:
    """Detect dual-host scripts (2+ alternating speakers) and strip speaker labels before speaking.

    Returns a list of `(speaker_slot, clean_turn_text)` where `speaker_slot` is 0 (primary host)
    or 1 (secondary co-host), or None when the script is single-narrator prose.
    """
    raw_turns: list[tuple[str, str]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _SPEAKER_PREFIX_RE.match(line)
        if match:
            speaker = re.sub(r"\s+", "", match.group(1)).lower()
            body = match.group(2).strip()
            if body:
                raw_turns.append((speaker, body))
        elif raw_turns:
            prev_speaker, prev_body = raw_turns[-1]
            raw_turns[-1] = (prev_speaker, f"{prev_body} {line}".strip())
        else:
            return None

    unique_speakers: list[str] = []
    for spk, _ in raw_turns:
        if spk not in unique_speakers:
            unique_speakers.append(spk)
    if len(unique_speakers) < 2:
        return None

    slot_by_speaker: dict[str, int] = {}
    for idx, spk in enumerate(unique_speakers):
        if any(tag in spk for tag in ("嘉宾", "教练", "guest", "coach", "hostb", "主播b", "示范回答")):
            slot_by_speaker[spk] = 1
        elif any(tag in spk for tag in ("面试官", "主持", "主播a", "hosta", "interviewer")):
            slot_by_speaker[spk] = 0
        else:
            slot_by_speaker[spk] = idx % 2

    if len(set(slot_by_speaker.values())) < 2:
        # Guarantee two distinct voice slots if both speakers matched the same heuristic
        slot_by_speaker[unique_speakers[1]] = 1 - slot_by_speaker[unique_speakers[0]]

    return [(slot_by_speaker[spk], body) for spk, body in raw_turns]


def _group_tts_segments_with_speakers(
    text: str,
    language: str,
    *,
    max_chars: int = _MAX_TTS_SEGMENT_CHARS,
) -> tuple[list[tuple[str, str, int]], bool]:
    """Return `(segments_of_(text, spoken_lang, speaker_slot), is_dual_host)`."""
    turns = _parse_dialogue_turns(text)
    if turns is None:
        base = _group_tts_segments(text, language, max_chars=max_chars)
        return [(seg_text, spoken_lang, 0) for seg_text, spoken_lang in base], False

    segments: list[tuple[str, str, int]] = []
    for speaker_slot, turn_text in turns:
        for seg_text, spoken_lang in _group_tts_segments(turn_text, language, max_chars=max_chars):
            segments.append((seg_text, spoken_lang, speaker_slot))
    return segments, True


def _voice_for_segment(spoken_language: str, resolved_cfg: dict[str, str], speaker_slot: int = 0) -> str:
    if speaker_slot == 1:
        secondary = (resolved_cfg.get("voice_secondary") or "").strip()
        if secondary and secondary != resolved_cfg.get("voice"):
            return secondary
    return _voice_for_language(spoken_language, resolved_cfg)


def _voice_for_language(spoken_language: str, resolved_cfg: dict[str, str]) -> str:
    env_key = "TTS_VOICE_EN" if spoken_language == "en" else "TTS_VOICE_ZH"
    override = os.environ.get(env_key, "").strip()
    return override or resolved_cfg["voice"]


def strip_secondary_id3v2(segment_index: int, chunk: bytes) -> bytes:
    """Strip ID3v2 header on segments after index 0 so concatenated MP3 frames stay seamless."""
    if segment_index > 0:
        strip_len = _id3v2_header_size(chunk)
        if strip_len:
            return chunk[strip_len:]
    return chunk


def estimate_tts_metadata(
    text: str,
    language: str = "zh",
    *,
    cfg: dict[str, Any] | None = None,
    speed: float = 1.0,
) -> dict[str, Any]:
    resolved_cfg = resolve_tts_config(cfg)
    spoken = "en" if language == "en" else "zh"
    eff_voice = _voice_for_language(spoken, resolved_cfg)
    eff_speed = max(0.5, min(2.0, float(speed)))
    char_count = len((text or "").strip())
    return {
        "tts_model": resolved_cfg["model"],
        "tts_voice": eff_voice,
        "tts_speed": eff_speed,
        "tts_params_json": {
            "provider": resolved_cfg["provider"],
            "language": language,
            "response_format": "mp3",
            "speed": eff_speed,
        },
        "cost_cny": round(char_count * 0.000015, 6),
    }


async def synthesize_segments_streaming(
    text: str,
    language: str = "zh",
    *,
    cfg: dict[str, Any] | None = None,
    max_concurrency: int = 3,
    speed: float = 1.0,
    synthesize_fn: Callable[..., Awaitable[bytes]] | None = None,
) -> AsyncIterator[bytes]:
    """Synthesize script segments with bounded concurrency, supporting dual-host voices & turn pauses."""
    _validate_request(text, language)
    segments, is_dual_host = _group_tts_segments_with_speakers(text, language)
    if not segments:
        raise PodcastAudioError("讲稿没有可朗读的文字。")

    resolved_cfg = resolve_tts_config(cfg)
    deadline = min(_MAX_SYNTHESIS_TIMEOUT, _SYNTHESIS_TIMEOUT + max(0, len(segments) - 1) * 45.0)
    sem = asyncio.Semaphore(max(1, min(int(max_concurrency), 4)))
    synth = synthesize_fn or synthesize_speech

    async def _run_seg(seg_text: str, spoken_lang: str, speaker_slot: int) -> bytes:
        seg_voice = _voice_for_segment(spoken_lang, resolved_cfg, speaker_slot)
        async with sem:
            return await synth(
                seg_text,
                cfg=resolved_cfg,
                voice=seg_voice,
                speed=max(0.5, min(2.0, float(speed))),
                timeout=min(_PER_SEGMENT_TIMEOUT, deadline),
            )

    tasks: list[asyncio.Task[bytes]] = []
    total_bytes = 0
    prev_speaker: int | None = None
    try:
        async with asyncio.timeout(deadline):
            for seg_text, spoken_lang, speaker_slot in segments:
                tasks.append(asyncio.create_task(_run_seg(seg_text, spoken_lang, speaker_slot)))
            for idx, task in enumerate(tasks):
                raw_chunk = await task
                chunk = strip_secondary_id3v2(idx, raw_chunk)
                if idx == 0 and not _has_mp3_frame(chunk):
                    raise PodcastAudioError("云端语音服务未返回可播放的 MP3 音频，请重试。")
                cur_speaker = segments[idx][2]
                if is_dual_host and prev_speaker is not None and cur_speaker != prev_speaker:
                    chunk = _TURN_PAUSE_MP3 + chunk
                prev_speaker = cur_speaker
                total_bytes += len(chunk)
                if total_bytes > _MAX_MP3_BYTES:
                    raise PodcastAudioError(_OUTPUT_TOO_LARGE)
                yield chunk
    except PodcastAudioError:
        raise
    except TtsError as exc:
        raise PodcastAudioError(exc.message) from None
    except TimeoutError:
        raise PodcastAudioError("在线语音合成超时，请缩短讲稿后重试。") from None
    finally:
        pending = [t for t in tasks if not t.done()]
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


async def render_mp3_in_worker(
    text: str,
    language: str = "zh",
    *,
    cfg: dict[str, Any] | None = None,
) -> tuple[bytes, float]:
    """Synthesize podcast MP3 audio via remote HTTP TTS (`app.platform.tts`), with dual-host voice switching."""
    _validate_request(text, language)
    segments, is_dual_host = _group_tts_segments_with_speakers(text, language)
    if not segments:
        raise PodcastAudioError("讲稿没有可朗读的文字。")

    resolved_cfg = resolve_tts_config(cfg)
    deadline = min(_MAX_SYNTHESIS_TIMEOUT, _SYNTHESIS_TIMEOUT + max(0, len(segments) - 1) * 45.0)
    audio = bytearray()
    prev_speaker: int | None = None

    try:
        async with asyncio.timeout(deadline):
            for idx, (seg_text, spoken_lang, speaker_slot) in enumerate(segments):
                seg_voice = _voice_for_segment(spoken_lang, resolved_cfg, speaker_slot)
                chunk = await synthesize_speech(
                    seg_text,
                    cfg=resolved_cfg,
                    voice=seg_voice,
                    timeout=min(_PER_SEGMENT_TIMEOUT, deadline),
                )
                if idx > 0:
                    strip_len = _id3v2_header_size(chunk)
                    if strip_len:
                        chunk = chunk[strip_len:]
                if is_dual_host and prev_speaker is not None and speaker_slot != prev_speaker:
                    if len(audio) + len(_TURN_PAUSE_MP3) <= _MAX_MP3_BYTES:
                        audio.extend(_TURN_PAUSE_MP3)
                prev_speaker = speaker_slot
                if len(audio) + len(chunk) > _MAX_MP3_BYTES:
                    raise PodcastAudioError(_OUTPUT_TOO_LARGE)
                audio.extend(chunk)
    except PodcastAudioError:
        raise
    except TtsError as exc:
        raise PodcastAudioError(exc.message) from None
    except TimeoutError:
        raise PodcastAudioError("在线语音合成超时，请缩短讲稿后重试。") from None

    if not _has_mp3_frame(audio):
        raise PodcastAudioError("云端语音服务未返回可播放的 MP3 音频，请重试。")
    return bytes(audio), _mp3_duration(audio)


def render_mp3(
    text: str,
    language: str = "zh",
    *,
    cfg: dict[str, Any] | None = None,
) -> tuple[bytes, float]:
    """Synchronous convenience wrapper around `render_mp3_in_worker`."""
    return asyncio.run(render_mp3_in_worker(text, language=language, cfg=cfg))
