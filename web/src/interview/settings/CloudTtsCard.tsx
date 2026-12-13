import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { api, getWorkspace, normalizeError } from "../../api/client";
import { ErrorNotice, type ErrorLike } from "../kit/ErrorNotice";
import { Icon } from "../kit/Icon";
import { TactileButton } from "../kit/TactileControls";

type Label = (zh: string, en: string) => string;

interface TtsVoiceOption {
  id: string;
  label_zh: string;
  label_en: string;
}

interface TtsPresetItem {
  id: string;
  label_zh: string;
  label_en: string;
  base_url: string;
  model: string;
  voice: string;
  voice_secondary: string;
  voices?: TtsVoiceOption[];
}

interface TtsSettingsData {
  configured?: boolean;
  active?: boolean;
  api_key_set?: boolean;
  provider?: string;
  base_url?: string;
  model?: string;
  voice?: string;
  voice_secondary?: string;
  instructions?: string;
  key_masked?: string;
  source?: string;
  presets?: TtsPresetItem[];
}

interface TtsTestResult {
  ok: boolean;
  provider?: string;
  model?: string;
  voice?: string;
  latency_ms?: number;
  bytes?: number;
  content_type?: string;
  audio_base64?: string;
}

const FALLBACK_TTS_PRESETS: readonly TtsPresetItem[] = [
  {
    id: "minimax",
    label_zh: "MiniMax Speech-2.6（真人推荐）",
    label_en: "MiniMax Speech-2.6 (Recommended)",
    base_url: "https://api.minimaxi.com/v1/t2a_v2",
    model: "speech-2.6-hd",
    voice: "male-qn-jingying",
    voice_secondary: "female-shaonv",
    voices: [
      { id: "male-qn-jingying", label_zh: "精英男声 · 沉稳面试官", label_en: "Warm Male Host" },
      { id: "female-shaonv", label_zh: "温柔女声 · 自然伴学", label_en: "Warm Female Co-Host" },
      { id: "female-yujie", label_zh: "知性女声 · 深度架构", label_en: "Articulate Female" },
      { id: "male-qn-qingse", label_zh: "清朗男声 · 对谈搭档", label_en: "Clear Male" },
      { id: "presenter_male", label_zh: "播客男主播", label_en: "Male Presenter" },
      { id: "presenter_female", label_zh: "播客女主播", label_en: "Female Presenter" },
    ],
  },
  {
    id: "openai",
    label_zh: "OpenAI gpt-4o-mini-tts",
    label_en: "OpenAI gpt-4o-mini-tts",
    base_url: "https://api.openai.com/v1",
    model: "gpt-4o-mini-tts",
    voice: "coral",
    voice_secondary: "ash",
    voices: [
      { id: "coral", label_zh: "Coral · 温暖自然女声", label_en: "Coral (Warm Female)" },
      { id: "ash", label_zh: "Ash · 沉稳技术男声", label_en: "Ash (Calm Male)" },
      { id: "sage", label_zh: "Sage · 清澈播客声", label_en: "Sage (Clear Host)" },
      { id: "alloy", label_zh: "Alloy · 均衡中性", label_en: "Alloy (Balanced)" },
      { id: "nova", label_zh: "Nova · 轻快明朗", label_en: "Nova (Bright)" },
    ],
  },
  {
    id: "siliconflow",
    label_zh: "硅基流动 CosyVoice2",
    label_en: "SiliconFlow CosyVoice2",
    base_url: "https://api.siliconflow.cn/v1",
    model: "FunAudioLLM/CosyVoice2-0.5B",
    voice: "FunAudioLLM/CosyVoice2-0.5B:alex",
    voice_secondary: "FunAudioLLM/CosyVoice2-0.5B:anna",
    voices: [
      { id: "FunAudioLLM/CosyVoice2-0.5B:alex", label_zh: "Alex · 沉稳男声", label_en: "Alex (Male)" },
      { id: "FunAudioLLM/CosyVoice2-0.5B:anna", label_zh: "Anna · 清晰女声", label_en: "Anna (Female)" },
      { id: "FunAudioLLM/CosyVoice2-0.5B:benjamin", label_zh: "Benjamin · 低沉男声", label_en: "Benjamin (Deep)" },
      { id: "FunAudioLLM/CosyVoice2-0.5B:claire", label_zh: "Claire · 柔和女声", label_en: "Claire (Soft)" },
    ],
  },
  {
    id: "custom",
    label_zh: "自定义兼容接口",
    label_en: "Custom Compatible",
    base_url: "",
    model: "gpt-4o-mini-tts",
    voice: "coral",
    voice_secondary: "ash",
    voices: [],
  },
];

function decodeBase64ToBlobUrl(b64: string, contentType = "audio/mpeg"): string | null {
  try {
    const bin = atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i += 1) {
      bytes[i] = bin.charCodeAt(i);
    }
    return URL.createObjectURL(new Blob([bytes], { type: contentType }));
  } catch {
    return null;
  }
}

export function CloudTtsCard({
  label,
  defaultOpen = false,
}: {
  label: Label;
  defaultOpen?: boolean;
}) {
  const isDemo = getWorkspace() === "demo";
  const [config, setConfig] = useState<TtsSettingsData | null>(null);
  const [expanded, setExpanded] = useState<boolean>(defaultOpen);
  const [presetId, setPresetId] = useState<string>("minimax");
  const [provider, setProvider] = useState<string>("minimax");
  const [baseUrl, setBaseUrl] = useState<string>("https://api.minimaxi.com/v1/t2a_v2");
  const [model, setModel] = useState<string>("speech-2.6-hd");
  const [voice, setVoice] = useState<string>("male-qn-jingying");
  const [voiceSecondary, setVoiceSecondary] = useState<string>("female-shaonv");
  const [apiKey, setApiKey] = useState<string>("");
  const [loaded, setLoaded] = useState<boolean>(false);
  const [busy, setBusy] = useState<boolean>(false);
  const [testing, setTesting] = useState<boolean>(false);
  const [message, setMessage] = useState<string>("");
  const [testReceipt, setTestReceipt] = useState<{ latency_ms?: number; voice?: string } | null>(null);
  const [previewAudioUrl, setPreviewAudioUrl] = useState<string | null>(null);
  const [error, setError] = useState<ErrorLike>(null);
  const mountedRef = useRef(true);
  const cardRef = useRef<HTMLElement | null>(null);
  const previewUrlRef = useRef<string | null>(null);

  const presets: readonly TtsPresetItem[] =
    config?.presets && config.presets.length > 0 ? config.presets : FALLBACK_TTS_PRESETS;
  const activePreset = presets.find((p) => p.id === presetId);
  const voiceOptions = activePreset?.voices ?? [];

  const hydrate = useCallback((data: TtsSettingsData) => {
    setConfig(data);
    const list = data.presets && data.presets.length > 0 ? data.presets : FALLBACK_TTS_PRESETS;
    const configured = Boolean(data.active ?? data.configured);
    const p = configured ? (data.provider || "minimax").toLowerCase() : "minimax";
    const matched = list.find((item) => item.id === p);
    setPresetId(matched ? matched.id : "custom");
    if (configured) {
      setProvider(data.provider || "minimax");
      setBaseUrl(data.base_url || matched?.base_url || "https://api.minimaxi.com/v1/t2a_v2");
      setModel(data.model || matched?.model || "speech-2.6-hd");
      setVoice(data.voice || matched?.voice || "male-qn-jingying");
      setVoiceSecondary(data.voice_secondary || matched?.voice_secondary || "female-shaonv");
    } else if (matched) {
      setProvider(matched.id);
      setBaseUrl(matched.base_url);
      setModel(matched.model);
      setVoice(matched.voice);
      setVoiceSecondary(matched.voice_secondary);
    }
    setApiKey("");
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    const controller = typeof AbortController !== "undefined" ? new AbortController() : undefined;
    void api
      .get<TtsSettingsData>("/settings/tts", controller?.signal)
      .then((data) => {
        if (!mountedRef.current) return;
        hydrate(data);
        setLoaded(true);
      })
      .catch(() => {
        if (mountedRef.current && !controller?.signal.aborted) {
          setLoaded(true);
        }
      });
    return () => {
      mountedRef.current = false;
      controller?.abort();
      if (previewUrlRef.current) {
        URL.revokeObjectURL(previewUrlRef.current);
        previewUrlRef.current = null;
      }
    };
  }, [hydrate]);

  useEffect(() => {
    if (defaultOpen) {
      setExpanded(true);
      cardRef.current?.scrollIntoView?.({ behavior: "smooth", block: "nearest" });
    }
  }, [defaultOpen]);

  function selectPreset(id: string) {
    setPresetId(id);
    const found = presets.find((item) => item.id === id);
    if (!found) return;
    setProvider(found.id);
    if (found.id !== "custom") {
      setBaseUrl(found.base_url);
      setModel(found.model);
      setVoice(found.voice);
      setVoiceSecondary(found.voice_secondary);
    }
    setMessage("");
    setError(null);
    setTestReceipt(null);
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (isDemo) return;
    setBusy(true);
    setError(null);
    setMessage("");
    try {
      const payload: Record<string, string> = {
        provider: provider.trim() || "minimax",
        base_url: baseUrl.trim(),
        model: model.trim(),
        voice: voice.trim(),
        voice_secondary: voiceSecondary.trim(),
      };
      if (apiKey.trim()) payload.api_key = apiKey.trim();
      const updated = await api.put<TtsSettingsData>("/settings/tts", payload);
      if (!mountedRef.current) return;
      hydrate(updated);
      setMessage(label("真人语音与双人播客音色已加密保存", "Natural TTS & dual-host voices saved"));
    } catch (reason) {
      if (mountedRef.current) setError(normalizeError(reason));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  }

  async function runPreviewTest() {
    if (isDemo) return;
    setTesting(true);
    setError(null);
    setMessage("");
    setTestReceipt(null);
    try {
      const payload: Record<string, string> = {
        provider: provider.trim() || "minimax",
        base_url: baseUrl.trim(),
        model: model.trim(),
        voice: voice.trim(),
        voice_secondary: voiceSecondary.trim(),
        sample_text: label(
          "你好，欢迎收听 InterviewBuddy 真人通勤播客，今天我们来拆解核心架构取舍。",
          "Hi, welcome to InterviewBuddy commute podcast. Let's walk through the key architecture trade-offs.",
        ),
      };
      if (apiKey.trim()) payload.api_key = apiKey.trim();
      const res = await api.post<TtsTestResult>("/settings/tts/test", payload);
      if (!mountedRef.current) return;
      setTestReceipt({ latency_ms: res.latency_ms, voice: res.voice });
      if (res.audio_base64) {
        if (previewUrlRef.current) URL.revokeObjectURL(previewUrlRef.current);
        const url = decodeBase64ToBlobUrl(res.audio_base64, res.content_type || "audio/mpeg");
        previewUrlRef.current = url;
        setPreviewAudioUrl(url);
        if (url && typeof Audio !== "undefined") {
          const audioEl = new Audio(url);
          void audioEl.play().catch(() => undefined);
        }
      }
    } catch (reason) {
      if (mountedRef.current) setError(normalizeError(reason));
    } finally {
      if (mountedRef.current) setTesting(false);
    }
  }

  async function resetToDefault() {
    if (isDemo) return;
    setBusy(true);
    setError(null);
    setMessage("");
    setTestReceipt(null);
    try {
      const res = await api.del<TtsSettingsData>("/settings/tts");
      if (!mountedRef.current) return;
      hydrate(res);
      setMessage(label("已清除当前工作区语音合成配置", "Cleared workspace TTS configuration"));
    } catch (reason) {
      if (mountedRef.current) setError(normalizeError(reason));
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  }

  const isTtsActive = Boolean(config?.active ?? config?.configured);
  const maskedHint = config?.key_masked ? ` · ${config.key_masked}` : "";

  return (
    <section
      ref={cardRef}
      className="ia-settings-card"
      data-section="tts"
      data-testid="cloud-tts-card"
    >
      <header className="ia-settings-card-head">
        <span className="ia-settings-icon" aria-hidden="true">
          <Icon name="audio" size={18} />
        </span>
        <div className="ia-settings-card-title">
          <div className="ia-settings-card-title-row">
            <h2>{label("真人语音与播客音色 (Cloud TTS)", "Natural Voice & Podcast TTS")}</h2>
          </div>
          <p>
            {label(
              "为双人通勤播客与真人语音面试提供自然人声，支持 MiniMax Speech-2.6 与 OpenAI 兼容接口。",
              "Powers human-like dual-host commute podcasts and voice interviews via MiniMax Speech or OpenAI-compatible TTS.",
            )}
          </p>
        </div>
        <div className="ia-settings-card-actions">
          <TactileButton
            variant="secondary"
            size="sm"
            data-testid="cloud-tts-toggle-btn"
            onClick={() => setExpanded((cur) => !cur)}
          >
            {expanded ? label("收起配置", "Hide config") : label("配置真人音色", "Configure voice")}
          </TactileButton>
        </div>
      </header>

      <ErrorNotice error={error} />

      <div className="ia-settings-inline-meta">
        <span className="ia-diag-pill" data-status={isTtsActive ? "pass" : "partial"}>
          <span className="ia-diag-pill-label">{label("状态", "Status")}</span>
          <strong>
            {isTtsActive
              ? label(
                  `已就绪 (${config?.model || model}${maskedHint})`,
                  `Ready (${config?.model || model}${maskedHint})`,
                )
              : label(
                  "未配置 API Key（填入后自动开启真人播客合成与语音面试播报）",
                  "Not configured (add API key for human podcast & voice interview audio)",
                )}
          </strong>
        </span>
      </div>

      {loaded && expanded && (
        <form
          className="ia-settings-form"
          onSubmit={(e) => void save(e)}
          data-testid="tts-settings-form"
        >
          {isDemo && (
            <p className="ia-settings-inline-status">
              {label(
                "当前为只读演示空间，切回你的个人工作台后即可保存私有 API Key。",
                "Demo workspace is read-only. Switch to your personal workspace to save your API key.",
              )}
            </p>
          )}

          <div
            className="ia-settings-actions"
            role="group"
            aria-label={label("语音合成服务预设", "Cloud TTS provider preset")}
          >
            {presets.map((item) => (
              <TactileButton
                key={item.id}
                variant={presetId === item.id ? "primary" : "secondary"}
                size="sm"
                disabled={busy || testing || isDemo}
                data-testid={`tts-preset-${item.id}`}
                onClick={() => selectPreset(item.id)}
              >
                {label(item.label_zh, item.label_en)}
              </TactileButton>
            ))}
          </div>

          <label>
            {label(
              Boolean(config?.api_key_set ?? config?.configured)
                ? "API Key（已加密保存，留空保持不变）"
                : "API Key（仅加密保存在当前工作区）",
              Boolean(config?.api_key_set ?? config?.configured)
                ? "API Key (encrypted — leave blank to keep)"
                : "API Key (encrypted in your workspace)",
            )}
            <input
              type="password"
              autoComplete="off"
              data-testid="tts-api-key-input"
              value={apiKey}
              onChange={(event) => setApiKey(event.target.value)}
              placeholder={
                Boolean(config?.api_key_set ?? config?.configured)
                  ? `${config?.key_masked || "sk-****"}`
                  : presetId === "minimax"
                    ? "eyJ... / sk-..."
                    : "sk-..."
              }
              disabled={busy || testing || isDemo}
            />
          </label>

          <div className="cp-tts-voice-grid">
            <label>
              {label("主播 A 音色（面试官 / 主讲）", "Host A Voice (Primary)")}
              {voiceOptions.length > 0 ? (
                <select
                  data-testid="tts-voice-primary-select"
                  value={voice}
                  onChange={(event) => setVoice(event.target.value)}
                  disabled={busy || testing || isDemo}
                >
                  {voiceOptions.map((opt) => (
                    <option key={opt.id} value={opt.id}>
                      {label(opt.label_zh, opt.label_en)}
                    </option>
                  ))}
                  {!voiceOptions.some((o) => o.id === voice) && voice ? (
                    <option value={voice}>{voice}</option>
                  ) : null}
                </select>
              ) : (
                <input
                  data-testid="tts-voice-primary-input"
                  value={voice}
                  onChange={(event) => setVoice(event.target.value)}
                  placeholder="coral / male-qn-jingying"
                  disabled={busy || testing || isDemo}
                />
              )}
            </label>

            <label>
              {label("嘉宾 B 音色（双人播客搭档）", "Host B Voice (Dual-Host)")}
              {voiceOptions.length > 0 ? (
                <select
                  data-testid="tts-voice-secondary-select"
                  value={voiceSecondary}
                  onChange={(event) => setVoiceSecondary(event.target.value)}
                  disabled={busy || testing || isDemo}
                >
                  {voiceOptions.map((opt) => (
                    <option key={opt.id} value={opt.id}>
                      {label(opt.label_zh, opt.label_en)}
                    </option>
                  ))}
                  {!voiceOptions.some((o) => o.id === voiceSecondary) && voiceSecondary ? (
                    <option value={voiceSecondary}>{voiceSecondary}</option>
                  ) : null}
                </select>
              ) : (
                <input
                  data-testid="tts-voice-secondary-input"
                  value={voiceSecondary}
                  onChange={(event) => setVoiceSecondary(event.target.value)}
                  placeholder="ash / female-shaonv"
                  disabled={busy || testing || isDemo}
                />
              )}
            </label>
          </div>

          <div className="cp-tts-voice-grid">
            <label>
              {label("语音模型", "Speech Model")}
              <input
                data-testid="tts-model-input"
                value={model}
                onChange={(event) => setModel(event.target.value)}
                placeholder="speech-2.6-hd"
                required
                disabled={busy || testing || isDemo}
              />
            </label>

            <label>
              {label("接口地址", "Endpoint URL")}
              <input
                type="url"
                data-testid="tts-baseurl-input"
                value={baseUrl}
                onChange={(event) => setBaseUrl(event.target.value)}
                placeholder="https://api.minimaxi.com/v1/t2a_v2"
                required
                disabled={busy || testing || isDemo}
              />
            </label>
          </div>

          <div className="ia-settings-actions">
            <TactileButton
              type="submit"
              variant="primary"
              data-testid="tts-save-btn"
              disabled={busy || testing || isDemo}
            >
              {busy ? label("保存中…", "Saving…") : label("保存音色配置", "Save voice config")}
            </TactileButton>
            <TactileButton
              variant="secondary"
              data-testid="tts-test-btn"
              disabled={busy || testing || isDemo}
              onClick={() => void runPreviewTest()}
            >
              {testing ? label("合成试听中…", "Synthesizing…") : label("▶ 试听真人音色", "▶ Preview voice")}
            </TactileButton>
            {config?.source === "workspace" && (
              <TactileButton
                variant="ghost"
                data-testid="tts-reset-btn"
                disabled={busy || testing || isDemo}
                onClick={() => void resetToDefault()}
              >
                {label("清除配置", "Reset")}
              </TactileButton>
            )}
          </div>

          {message && (
            <p role="status" className="ia-settings-inline-status">
              {message}
            </p>
          )}
          {testReceipt && (
            <div className="cp-tts-preview-receipt" data-testid="tts-test-receipt">
              <p role="status" className="ia-settings-inline-status">
                {label(
                  `试听就绪 · ${testReceipt.voice || voice}${testReceipt.latency_ms != null ? ` · ${testReceipt.latency_ms}ms` : ""}`,
                  `Preview ready · ${testReceipt.voice || voice}${testReceipt.latency_ms != null ? ` · ${testReceipt.latency_ms}ms` : ""}`,
                )}
              </p>
              {previewAudioUrl && (
                <audio controls src={previewAudioUrl} className="cp-tts-preview-audio" />
              )}
            </div>
          )}
        </form>
      )}
    </section>
  );
}
