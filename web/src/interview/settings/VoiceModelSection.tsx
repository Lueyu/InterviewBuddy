import { useEffect, useRef, useState } from "react";
import { api } from "../../api/client";
import { useLocale } from "../../i18n";
import {
  currentLocalByokScope,
  readLocalByokVault,
  saveLocalAsr,
  saveLocalTts,
  type LocalAsrConfig,
  type LocalTtsConfig,
} from "./localByokVault";
import { ASR_PROVIDER_PRESETS, TTS_PROVIDER_PRESETS } from "./modelPresets";

interface VoiceModelSectionProps {
  isDemo: boolean;
  defaultFocus?: "tts" | "asr" | null;
}

export function VoiceModelSection({ isDemo, defaultFocus = null }: VoiceModelSectionProps) {
  const locale = useLocale();
  const isEn = locale === "en";
  const t = (zh: string, en: string) => (isEn ? en : zh);
  const ttsBlockRef = useRef<HTMLDivElement | null>(null);
  const asrBlockRef = useRef<HTMLDivElement | null>(null);
  const ttsKeyRef = useRef<HTMLInputElement | null>(null);
  const asrKeyRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (defaultFocus === "tts") {
      ttsBlockRef.current?.scrollIntoView?.({ behavior: "smooth", block: "nearest" });
      ttsKeyRef.current?.focus?.();
    } else if (defaultFocus === "asr") {
      asrBlockRef.current?.scrollIntoView?.({ behavior: "smooth", block: "nearest" });
      asrKeyRef.current?.focus?.();
    }
  }, [defaultFocus]);

  const initialVault = readLocalByokVault();

  const [ttsProvider, setTtsProvider] = useState(initialVault.tts?.provider || "minimax");
  const [ttsBaseUrl, setTtsBaseUrl] = useState(
    initialVault.tts?.base_url || TTS_PROVIDER_PRESETS[0].baseUrl,
  );
  const [ttsModel, setTtsModel] = useState(
    initialVault.tts?.model || TTS_PROVIDER_PRESETS[0].model,
  );
  const [ttsVoice, setTtsVoice] = useState(
    initialVault.tts?.voice || TTS_PROVIDER_PRESETS[0].voice,
  );
  const [ttsVoiceSecondary, setTtsVoiceSecondary] = useState(
    initialVault.tts?.voice_secondary || TTS_PROVIDER_PRESETS[0].voiceSecondary,
  );
  const [ttsKey, setTtsKey] = useState(initialVault.tts?.api_key || "");
  const [ttsTesting, setTtsTesting] = useState(false);
  const [ttsMsg, setTtsMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [ttsPreviewUrl, setTtsPreviewUrl] = useState<string | null>(null);

  const [asrProvider, setAsrProvider] = useState(initialVault.asr?.provider || "siliconflow");
  const [asrBaseUrl, setAsrBaseUrl] = useState(
    initialVault.asr?.base_url || ASR_PROVIDER_PRESETS[0].baseUrl,
  );
  const [asrModel, setAsrModel] = useState(
    initialVault.asr?.model || ASR_PROVIDER_PRESETS[0].model,
  );
  const [asrKey, setAsrKey] = useState(initialVault.asr?.api_key || "");
  const [asrTesting, setAsrTesting] = useState(false);
  const [asrMsg, setAsrMsg] = useState<{ ok: boolean; text: string } | null>(null);

  const selectTtsPreset = (id: string) => {
    const p = TTS_PROVIDER_PRESETS.find((item) => item.id === id) ?? TTS_PROVIDER_PRESETS[0];
    setTtsProvider(p.id);
    if (p.baseUrl) setTtsBaseUrl(p.baseUrl);
    if (p.model) setTtsModel(p.model);
    if (p.voice) setTtsVoice(p.voice);
    if (p.voiceSecondary) setTtsVoiceSecondary(p.voiceSecondary);
    const savedTts = readLocalByokVault().tts;
    setTtsKey(savedTts && savedTts.provider === p.id ? savedTts.api_key : "");
    setTtsMsg(null);
  };

  const selectAsrPreset = (id: string) => {
    const p = ASR_PROVIDER_PRESETS.find((item) => item.id === id) ?? ASR_PROVIDER_PRESETS[0];
    setAsrProvider(p.id);
    if (p.baseUrl) setAsrBaseUrl(p.baseUrl);
    if (p.model) setAsrModel(p.model);
    const savedAsr = readLocalByokVault().asr;
    setAsrKey(savedAsr && savedAsr.provider === p.id ? savedAsr.api_key : "");
    setAsrMsg(null);
  };

  const testAndSaveTts = async () => {
    if (isDemo) return;
    const cleanKey = ttsKey.trim();
    if (!cleanKey) {
      setTtsMsg({ ok: false, text: t("请先粘贴语音合成 API Key。", "Please enter a TTS API key.") });
      return;
    }
    setTtsTesting(true);
    setTtsMsg(null);
    setTtsPreviewUrl(null);
    const scope = currentLocalByokScope();
    try {
      const res = await api.post<{ ok?: boolean; audio_base64?: string; error?: string; latency_ms?: number }>(
        "/settings/local-byok/test",
        {
          kind: "tts",
          provider: ttsProvider,
          base_url: ttsBaseUrl.trim(),
          model: ttsModel.trim(),
          voice: ttsVoice.trim(),
          voice_secondary: ttsVoiceSecondary.trim(),
          api_key: cleanKey,
        },
      );
      if (scope !== currentLocalByokScope()) return;
      if (res.ok === false) {
        setTtsMsg({ ok: false, text: res.error || t("语音合成测试失败。", "TTS test failed.") });
        return;
      }
      const next: LocalTtsConfig = {
        provider: ttsProvider,
        base_url: ttsBaseUrl.trim(),
        model: ttsModel.trim(),
        voice: ttsVoice.trim(),
        voice_secondary: ttsVoiceSecondary.trim(),
        api_key: cleanKey,
      };
      saveLocalTts(next);
      if (res.audio_base64) {
        setTtsPreviewUrl(`data:audio/mpeg;base64,${res.audio_base64}`);
      }
      setTtsMsg({
        ok: true,
        text: t("语音合成测试通过，已保存到本机浏览器。", "TTS verified and saved locally."),
      });
    } catch (err) {
      setTtsMsg({
        ok: false,
        text: err instanceof Error ? err.message : t("语音合成测试失败。", "TTS test failed."),
      });
    } finally {
      setTtsTesting(false);
    }
  };

  const testAndSaveAsr = async () => {
    if (isDemo) return;
    const cleanKey = asrKey.trim();
    if (!cleanKey) {
      setAsrMsg({ ok: false, text: t("请先粘贴语音转写 API Key。", "Please enter an ASR API key.") });
      return;
    }
    setAsrTesting(true);
    setAsrMsg(null);
    const scope = currentLocalByokScope();
    try {
      const res = await api.post<{ ok?: boolean; error?: string }>(
        "/settings/local-byok/test",
        {
          kind: "asr",
          provider: asrProvider,
          base_url: asrBaseUrl.trim(),
          model: asrModel.trim(),
          api_key: cleanKey,
        },
      );
      if (scope !== currentLocalByokScope()) return;
      if (res.ok === false) {
        setAsrMsg({ ok: false, text: res.error || t("语音转写测试失败。", "ASR test failed.") });
        return;
      }
      const next: LocalAsrConfig = {
        provider: asrProvider,
        base_url: asrBaseUrl.trim(),
        model: asrModel.trim(),
        api_key: cleanKey,
      };
      saveLocalAsr(next);
      setAsrMsg({
        ok: true,
        text: t("语音转写测试通过，已保存到本机浏览器。", "ASR verified and saved locally."),
      });
    } catch (err) {
      setAsrMsg({
        ok: false,
        text: err instanceof Error ? err.message : t("语音转写测试失败。", "ASR test failed."),
      });
    } finally {
      setAsrTesting(false);
    }
  };

  return (
    <div className="lms-disclosure-body" data-testid="voice-local-byok-section">
      {/* TTS */}
      <div
        ref={ttsBlockRef}
        className="lms-voice-block"
        id="tts"
        data-testid="voice-tts-block"
        data-focused={defaultFocus === "tts" ? "true" : undefined}
      >
        <div className="lms-step-head">
          <span className="lms-step-title">
            {t("播客与面试官真人音色 (TTS)", "Podcast & Interviewer Voice (TTS)")}
          </span>
          <span className="lms-step-note">
            {t("密钥保存在此浏览器。面试可用浏览器朗读，播客合成需配置服务。", "Saved in this browser. Interviews can use browser speech. Podcast audio requires a provider.")}
          </span>
        </div>
        <div className="lms-chip-row">
          {TTS_PROVIDER_PRESETS.map((p) => (
            <button
              key={p.id}
              type="button"
              className={`lms-chip${ttsProvider === p.id ? " is-active" : " is-secondary"}`}
              disabled={isDemo}
              onClick={() => selectTtsPreset(p.id)}
            >
              {p.name}
            </button>
          ))}
        </div>
        <div className="lms-subgrid">
          <div className="lms-field">
            <label htmlFor="lms-tts-key">TTS API Key</label>
            <input
              ref={ttsKeyRef}
              id="lms-tts-key"
              type="password"
              className="lms-input"
              value={ttsKey}
              disabled={isDemo}
              onChange={(e) => setTtsKey(e.target.value)}
              placeholder="sk-..."
            />
          </div>
          <div className="lms-field">
            <label htmlFor="lms-tts-model">{t("模型与音色", "Model & Voice")}</label>
            <input
              id="lms-tts-model"
              type="text"
              className="lms-input"
              value={ttsModel}
              disabled={isDemo}
              onChange={(e) => setTtsModel(e.target.value)}
              placeholder="speech-2.6-hd"
            />
          </div>
        </div>
        <div className="lms-subgrid">
          <div className="lms-field">
            <label htmlFor="lms-tts-voice">{t("主音色", "Primary Voice")}</label>
            <input
              id="lms-tts-voice"
              type="text"
              className="lms-input"
              value={ttsVoice}
              disabled={isDemo}
              onChange={(e) => setTtsVoice(e.target.value)}
            />
          </div>
          <div className="lms-field">
            <label htmlFor="lms-tts-url">Base URL</label>
            <input
              id="lms-tts-url"
              type="url"
              className="lms-input"
              value={ttsBaseUrl}
              disabled={isDemo}
              onChange={(e) => setTtsBaseUrl(e.target.value)}
            />
          </div>
        </div>
        <div className="lms-btn-row">
          <button
            type="button"
            className="lms-secondary-btn"
            disabled={isDemo || ttsTesting}
            onClick={() => void testAndSaveTts()}
          >
            {ttsTesting ? t("试听测试中…", "Testing…") : t("试听并保存到本机", "Test & Save Locally")}
          </button>
          {ttsKey ? (
            <button
              type="button"
              className="lms-secondary-btn lms-danger-btn"
              disabled={isDemo}
              onClick={() => {
                try {
                  saveLocalTts(null);
                } catch {
                  setTtsMsg({ ok: false, text: t("清除失败，请检查登录状态和浏览器存储权限。", "Could not clear key. Check session and storage permissions.") });
                  return;
                }
                setTtsKey("");
                setTtsPreviewUrl(null);
                setTtsMsg({ ok: true, text: t("已清除本机 TTS 密钥。", "Local TTS key cleared.") });
              }}
            >
              {t("清除本机 TTS", "Clear Local TTS")}
            </button>
          ) : null}
        </div>
        {ttsMsg ? (
          <div className={`lms-feedback ${ttsMsg.ok ? "is-ok" : "is-err"}`}>{ttsMsg.text}</div>
        ) : null}
        {ttsPreviewUrl ? <audio controls src={ttsPreviewUrl} style={{ width: "100%" }} /> : null}
      </div>

      {/* ASR */}
      <div
        ref={asrBlockRef}
        className="lms-voice-block"
        id="asr"
        data-testid="voice-asr-block"
        data-focused={defaultFocus === "asr" ? "true" : undefined}
      >
        <div className="lms-step-head">
          <span className="lms-step-title">
            {t("云端语音转写 (ASR)", "Speech Recognition (ASR)")}
          </span>
          <span className="lms-step-note">
            {t("仅存本机浏览器 · 用于按住说话实时转写", "Stored locally · Used for hold-to-talk transcription")}
          </span>
        </div>
        <div className="lms-chip-row">
          {ASR_PROVIDER_PRESETS.map((p) => (
            <button
              key={p.id}
              type="button"
              className={`lms-chip${asrProvider === p.id ? " is-active" : " is-secondary"}`}
              disabled={isDemo}
              onClick={() => selectAsrPreset(p.id)}
            >
              {p.name}
            </button>
          ))}
        </div>
        <div className="lms-subgrid">
          <div className="lms-field">
            <label htmlFor="lms-asr-key">ASR API Key</label>
            <input
              ref={asrKeyRef}
              id="lms-asr-key"
              type="password"
              className="lms-input"
              value={asrKey}
              disabled={isDemo}
              onChange={(e) => setAsrKey(e.target.value)}
              placeholder="sk-..."
            />
          </div>
          <div className="lms-field">
            <label htmlFor="lms-asr-model">{t("转写模型", "ASR Model")}</label>
            <input
              id="lms-asr-model"
              type="text"
              className="lms-input"
              value={asrModel}
              disabled={isDemo}
              onChange={(e) => setAsrModel(e.target.value)}
            />
          </div>
        </div>
        <div className="lms-btn-row">
          <button
            type="button"
            className="lms-secondary-btn"
            disabled={isDemo || asrTesting}
            onClick={() => void testAndSaveAsr()}
          >
            {asrTesting ? t("测试中…", "Testing…") : t("测试并保存到本机", "Test & Save Locally")}
          </button>
          {asrKey ? (
            <button
              type="button"
              className="lms-secondary-btn lms-danger-btn"
              disabled={isDemo}
              onClick={() => {
                try {
                  saveLocalAsr(null);
                } catch {
                  setAsrMsg({ ok: false, text: t("清除失败，请检查登录状态和浏览器存储权限。", "Could not clear key. Check session and storage permissions.") });
                  return;
                }
                setAsrKey("");
                setAsrMsg({ ok: true, text: t("已清除本机 ASR 密钥。", "Local ASR key cleared.") });
              }}
            >
              {t("清除本机 ASR", "Clear Local ASR")}
            </button>
          ) : null}
        </div>
        {asrMsg ? (
          <div className={`lms-feedback ${asrMsg.ok ? "is-ok" : "is-err"}`}>{asrMsg.text}</div>
        ) : null}
      </div>
    </div>
  );
}
