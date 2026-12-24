import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../../api/client";
import { useLocale } from "../../i18n";
import {
  isValidAsciiApiKey,
  syncLocalAsrToCloudAccount,
  syncLocalTtsToCloudAccount,
} from "./cloudByokSync";
import {
  currentLocalByokScope,
  readLocalByokVault,
  saveLocalAsr,
  saveLocalTts,
  type LocalAsrConfig,
  type LocalTtsConfig,
} from "./localByokVault";
import { ASR_PROVIDER_PRESETS, TTS_PROVIDER_PRESETS } from "./modelPresets";

interface RemoteVoiceSettings {
  configured?: boolean;
  has_cloud_key?: boolean;
  inherited_from_asr?: boolean;
  local_byok_only?: boolean;
  provider?: string;
  base_url?: string;
  model?: string;
  voice?: string;
  voice_secondary?: string;
  key_masked?: string;
  source?: string;
}

interface VoiceModelSectionProps {
  isDemo: boolean;
  defaultFocus?: "tts" | "asr" | null;
  cloudByokEnabled?: boolean;
}

function dispatchVoiceContextChanged(): void {
  if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
    window.dispatchEvent(new Event("interview-context-changed"));
  }
}

export function VoiceModelSection({
  isDemo,
  defaultFocus = null,
  cloudByokEnabled,
}: VoiceModelSectionProps) {
  const locale = useLocale();
  const isEn = locale === "en";
  const t = (zh: string, en: string) => (isEn ? en : zh);
  const ttsBlockRef = useRef<HTMLDivElement | null>(null);
  const asrBlockRef = useRef<HTMLDivElement | null>(null);
  const ttsKeyRef = useRef<HTMLInputElement | null>(null);
  const asrKeyRef = useRef<HTMLInputElement | null>(null);
  const ttsDirtyRef = useRef(false);
  const asrDirtyRef = useRef(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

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

  const [remoteTts, setRemoteTts] = useState<RemoteVoiceSettings | null>(null);
  const [remoteAsr, setRemoteAsr] = useState<RemoteVoiceSettings | null>(null);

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

  const refreshRemoteVoice = useCallback(async () => {
    const scope = currentLocalByokScope();
    try {
      const [ttsRes, asrRes] = await Promise.all([
        api.get<RemoteVoiceSettings>("/settings/tts").catch(() => null),
        api.get<RemoteVoiceSettings>("/settings/asr").catch(() => null),
      ]);
      if (!mountedRef.current || scope !== currentLocalByokScope()) return;
      const curVault = readLocalByokVault();
      if (ttsRes && typeof ttsRes === "object") {
        setRemoteTts(ttsRes);
        if (!curVault.tts && !ttsDirtyRef.current && ttsRes.configured) {
          if (ttsRes.provider) setTtsProvider(ttsRes.provider);
          if (ttsRes.base_url) setTtsBaseUrl(ttsRes.base_url);
          if (ttsRes.model) setTtsModel(ttsRes.model);
          if (ttsRes.voice) setTtsVoice(ttsRes.voice);
          if (ttsRes.voice_secondary) setTtsVoiceSecondary(ttsRes.voice_secondary);
        }
      }
      if (asrRes && typeof asrRes === "object") {
        setRemoteAsr(asrRes);
        if (!curVault.asr && !asrDirtyRef.current && asrRes.configured) {
          if (asrRes.provider) setAsrProvider(asrRes.provider);
          if (asrRes.base_url) setAsrBaseUrl(asrRes.base_url);
          if (asrRes.model) setAsrModel(asrRes.model);
        }
      }
    } catch {
      /* Ignore read-only probe errors in offline/unit-test environments */
    }
  }, []);

  useEffect(() => {
    void refreshRemoteVoice();
    if (typeof window === "undefined") return;
    const onChanged = () => {
      void refreshRemoteVoice();
    };
    window.addEventListener("interview-context-changed", onChanged);
    return () => {
      window.removeEventListener("interview-context-changed", onChanged);
    };
  }, [refreshRemoteVoice]);

  const effectiveCloudEnabled =
    remoteTts?.local_byok_only !== undefined
      ? remoteTts.local_byok_only === false
      : remoteAsr?.local_byok_only !== undefined
        ? remoteAsr.local_byok_only === false
        : Boolean(cloudByokEnabled);

  const hasCloudTts = Boolean(remoteTts?.has_cloud_key);
  const hasCloudAsr = Boolean(remoteAsr?.has_cloud_key);
  const ttsInheritedFromAsr = Boolean(remoteTts?.inherited_from_asr);

  const selectTtsPreset = (id: string) => {
    ttsDirtyRef.current = true;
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
    asrDirtyRef.current = true;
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
    if (!cleanKey && !hasCloudTts) {
      setTtsMsg({ ok: false, text: t("请先粘贴语音合成 API Key。", "Please enter a TTS API key.") });
      return;
    }
    if (cleanKey && !isValidAsciiApiKey(cleanKey)) {
      setTtsMsg({
        ok: false,
        text: t(
          "API Key 包含无效字符（如空格、换行、省略号或中文），请粘贴完整原始密钥。",
          "API key contains invalid characters (spaces, ellipsis, or non-ASCII). Please paste the raw key.",
        ),
      });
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
          ...(cleanKey ? { api_key: cleanKey } : {}),
        },
      );
      if (scope !== currentLocalByokScope()) return;
      if (res.ok === false) {
        setTtsMsg({ ok: false, text: res.error || t("语音合成测试失败。", "TTS test failed.") });
        return;
      }
      if (res.audio_base64) {
        setTtsPreviewUrl(`data:audio/mpeg;base64,${res.audio_base64}`);
      }
      const next: LocalTtsConfig = {
        provider: ttsProvider,
        base_url: ttsBaseUrl.trim(),
        model: ttsModel.trim(),
        voice: ttsVoice.trim(),
        voice_secondary: ttsVoiceSecondary.trim(),
        api_key: cleanKey,
      };
      if (effectiveCloudEnabled) {
        const synced = await syncLocalTtsToCloudAccount(next);
        if (scope !== currentLocalByokScope()) return;
        if (synced) {
          try {
            saveLocalTts(null);
          } catch {
            /* ignore */
          }
          ttsDirtyRef.current = false;
          setTtsKey("");
          dispatchVoiceContextChanged();
          await refreshRemoteVoice();
          setTtsMsg({
            ok: true,
            text: t(
              "语音合成测试通过，已加密保存到云端账号（手机与电脑同步使用）。",
              "TTS verified and saved encrypted to your account (synced across devices).",
            ),
          });
          return;
        }
        if (!cleanKey) {
          setTtsMsg({
            ok: false,
            text: t("云端保存失败，请稍后重试。", "Could not save TTS settings to your account."),
          });
          return;
        }
        saveLocalTts(next);
        setTtsMsg({
          ok: true,
          text: t(
            "语音合成测试通过，云端同步暂不可用，已先保存到本机浏览器。",
            "TTS verified and saved locally (cloud sync temporarily unavailable).",
          ),
        });
        return;
      }
      saveLocalTts(next);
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
    if (!cleanKey && !hasCloudAsr) {
      setAsrMsg({ ok: false, text: t("请先粘贴语音转写 API Key。", "Please enter an ASR API key.") });
      return;
    }
    if (cleanKey && !isValidAsciiApiKey(cleanKey)) {
      setAsrMsg({
        ok: false,
        text: t(
          "API Key 包含无效字符（如空格、换行、省略号或中文），请粘贴完整原始密钥。",
          "API key contains invalid characters (spaces, ellipsis, or non-ASCII). Please paste the raw key.",
        ),
      });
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
          ...(cleanKey ? { api_key: cleanKey } : {}),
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
      if (effectiveCloudEnabled) {
        const synced = await syncLocalAsrToCloudAccount(next);
        if (scope !== currentLocalByokScope()) return;
        if (synced) {
          try {
            saveLocalAsr(null);
          } catch {
            /* ignore */
          }
          asrDirtyRef.current = false;
          setAsrKey("");
          dispatchVoiceContextChanged();
          await refreshRemoteVoice();
          setAsrMsg({
            ok: true,
            text: t(
              "语音转写测试通过，已加密保存到云端账号（手机与电脑同步使用）。",
              "ASR verified and saved encrypted to your account (synced across devices).",
            ),
          });
          return;
        }
        if (!cleanKey) {
          setAsrMsg({
            ok: false,
            text: t("云端保存失败，请稍后重试。", "Could not save ASR settings to your account."),
          });
          return;
        }
        saveLocalAsr(next);
        setAsrMsg({
          ok: true,
          text: t(
            "语音转写测试通过，云端同步暂不可用，已先保存到本机浏览器。",
            "ASR verified and saved locally (cloud sync temporarily unavailable).",
          ),
        });
        return;
      }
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

  const handleClearTts = async () => {
    try {
      if (readLocalByokVault().tts) {
        saveLocalTts(null);
      }
      if (hasCloudTts) {
        await api.del("/settings/tts");
        dispatchVoiceContextChanged();
        await refreshRemoteVoice();
      }
      ttsDirtyRef.current = false;
      setTtsKey("");
      setTtsPreviewUrl(null);
      setTtsMsg({
        ok: true,
        text: hasCloudTts
          ? t("已清除云端与本机 TTS 密钥。", "Cleared cloud and local TTS key.")
          : t("已清除本机 TTS 密钥。", "Local TTS key cleared."),
      });
    } catch {
      setTtsMsg({
        ok: false,
        text: t(
          "清除失败，请检查登录状态和网络连接。",
          "Could not clear key. Check your session and connection.",
        ),
      });
    }
  };

  const handleClearAsr = async () => {
    try {
      if (readLocalByokVault().asr) {
        saveLocalAsr(null);
      }
      if (hasCloudAsr) {
        await api.del("/settings/asr");
        dispatchVoiceContextChanged();
        await refreshRemoteVoice();
      }
      asrDirtyRef.current = false;
      setAsrKey("");
      setAsrMsg({
        ok: true,
        text: hasCloudAsr
          ? t("已清除云端与本机 ASR 密钥。", "Cleared cloud and local ASR key.")
          : t("已清除本机 ASR 密钥。", "Local ASR key cleared."),
      });
    } catch {
      setAsrMsg({
        ok: false,
        text: t(
          "清除失败，请检查登录状态和网络连接。",
          "Could not clear key. Check your session and connection.",
        ),
      });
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
            {effectiveCloudEnabled
              ? t(
                  "密钥加密保存于云端账号，手机与电脑自动同步；未配时可用浏览器朗读。",
                  "Encrypted in your cloud account and synced across devices; browser speech fallback when unset.",
                )
              : t(
                  "密钥保存在此浏览器。面试可用浏览器朗读，播客合成需配置服务。",
                  "Saved in this browser. Interviews can use browser speech. Podcast audio requires a provider.",
                )}
          </span>
        </div>
        {(hasCloudTts || ttsInheritedFromAsr) && (
          <div className="lms-guide-strip" data-testid="voice-tts-sync-status" role="status">
            <strong>
              {hasCloudTts
                ? isEn
                  ? `Synced in cloud account · ${remoteTts?.provider} · ${remoteTts?.model}${remoteTts?.key_masked ? ` (${remoteTts.key_masked})` : ""}`
                  : `已云端加密同步 · ${remoteTts?.provider} · ${remoteTts?.model}${remoteTts?.key_masked ? `（${remoteTts.key_masked}）` : ""}`
                : isEn
                  ? `Reusing synced SiliconFlow voice key · ${remoteTts?.model}${remoteTts?.key_masked ? ` (${remoteTts.key_masked})` : ""}`
                  : `已自动复用云端硅基流动语音密钥 · ${remoteTts?.model}${remoteTts?.key_masked ? `（${remoteTts.key_masked}）` : ""}`}
            </strong>
            <span>
              {hasCloudTts
                ? t(
                    "手机与电脑共用此配置；留空 API Key 直接点测试即可更新音色或模型。",
                    "Shared across phone and desktop; leave API key blank to test or update voice/model.",
                  )
                : t(
                    "手机与电脑已自动复用硅基流动语音密钥，无需重复配置；如需切换其他音色服务商，粘贴新密钥即可覆盖。",
                    "Phone and desktop automatically reuse your synced SiliconFlow key; paste a new key to switch providers.",
                  )}
            </span>
          </div>
        )}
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
              onChange={(e) => {
                ttsDirtyRef.current = true;
                setTtsKey(e.target.value);
              }}
              placeholder={
                hasCloudTts
                  ? t("已加密保存（留空保持不变，输入新密钥可覆盖）", "Saved encrypted (leave blank to keep)")
                  : "sk-..."
              }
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
              onChange={(e) => {
                ttsDirtyRef.current = true;
                setTtsModel(e.target.value);
              }}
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
              onChange={(e) => {
                ttsDirtyRef.current = true;
                setTtsVoice(e.target.value);
              }}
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
              onChange={(e) => {
                ttsDirtyRef.current = true;
                setTtsBaseUrl(e.target.value);
              }}
            />
          </div>
        </div>
        <div className="lms-btn-row">
          <button
            type="button"
            data-testid="voice-tts-save-btn"
            className="lms-secondary-btn"
            disabled={isDemo || ttsTesting}
            onClick={() => void testAndSaveTts()}
          >
            {ttsTesting
              ? t("试听测试中…", "Testing…")
              : effectiveCloudEnabled
                ? t("试听并保存到云端", "Test & Save to Account")
                : t("试听并保存到本机", "Test & Save Locally")}
          </button>
          {ttsKey || hasCloudTts ? (
            <button
              type="button"
              data-testid="voice-tts-clear-btn"
              className="lms-secondary-btn lms-danger-btn"
              disabled={isDemo || ttsTesting}
              onClick={() => void handleClearTts()}
            >
              {hasCloudTts ? t("清除云端 TTS", "Clear Cloud TTS") : t("清除本机 TTS", "Clear Local TTS")}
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
            {effectiveCloudEnabled
              ? t(
                  "加密保存于云端账号，手机与电脑自动同步 · 用于语音伴学与口述转写",
                  "Encrypted in your cloud account & synced across devices · Used for voice companion and dictation",
                )
              : t("仅存本机浏览器 · 用于按住说话实时转写", "Stored locally · Used for hold-to-talk transcription")}
          </span>
        </div>
        {hasCloudAsr && (
          <div className="lms-guide-strip" data-testid="voice-asr-sync-status" role="status">
            <strong>
              {isEn
                ? `Synced in cloud account · ${remoteAsr?.provider} · ${remoteAsr?.model}${remoteAsr?.key_masked ? ` (${remoteAsr.key_masked})` : ""}`
                : `已云端加密同步 · ${remoteAsr?.provider} · ${remoteAsr?.model}${remoteAsr?.key_masked ? `（${remoteAsr.key_masked}）` : ""}`}
            </strong>
            <span>
              {t(
                "手机与电脑共用此配置；留空 API Key 直接点测试即可校验或更新模型。",
                "Shared across phone and desktop; leave API key blank to test or update model.",
              )}
            </span>
          </div>
        )}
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
              onChange={(e) => {
                asrDirtyRef.current = true;
                setAsrKey(e.target.value);
              }}
              placeholder={
                hasCloudAsr
                  ? t("已加密保存（留空保持不变，输入新密钥可覆盖）", "Saved encrypted (leave blank to keep)")
                  : "sk-..."
              }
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
              onChange={(e) => {
                asrDirtyRef.current = true;
                setAsrModel(e.target.value);
              }}
            />
          </div>
        </div>
        <div className="lms-btn-row">
          <button
            type="button"
            data-testid="voice-asr-save-btn"
            className="lms-secondary-btn"
            disabled={isDemo || asrTesting}
            onClick={() => void testAndSaveAsr()}
          >
            {asrTesting
              ? t("测试中…", "Testing…")
              : effectiveCloudEnabled
                ? t("测试并保存到云端", "Test & Save to Account")
                : t("测试并保存到本机", "Test & Save Locally")}
          </button>
          {asrKey || hasCloudAsr ? (
            <button
              type="button"
              data-testid="voice-asr-clear-btn"
              className="lms-secondary-btn lms-danger-btn"
              disabled={isDemo || asrTesting}
              onClick={() => void handleClearAsr()}
            >
              {hasCloudAsr ? t("清除云端 ASR", "Clear Cloud ASR") : t("清除本机 ASR", "Clear Local ASR")}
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
