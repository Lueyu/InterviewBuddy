import { useCallback, useEffect, useRef, useState } from "react";
import { api, normalizeError } from "../../api/client";
import { useLocale } from "../../i18n";
import { SkeletonRows } from "../kit/MotionFeedback";
import { useIsMobile } from "../mobile/useMobileViewport";

interface RagReindexStatus {
  running: boolean;
  total: number;
  done: number;
  failed: number;
  target_model?: string | null;
  error?: string | null;
}

interface RagSettingsResponse {
  editable: boolean;
  deployment_mode: "cloud_managed" | "local_self_hosted";
  active_mode: "remote" | "lexical_only";
  configured: boolean;
  provider?: string;
  base_url?: string;
  embedding_model?: string;
  embedding_dim?: number;
  rerank_model?: string;
  rerank_active?: boolean;
  api_key_masked?: string | null;
  has_saved_key?: boolean;
  source?: string;
  doc_count: number;
  stale_doc_count: number;
  reindex: RagReindexStatus;
  defaults?: {
    base_url: string;
    embedding_model: string;
    embedding_dim: number;
    rerank_model: string;
  };
}

interface RagTestResponse {
  ok: boolean;
  latency_ms: number;
  embed_dim: number;
  embedding_model: string;
  rerank_model?: string | null;
  rerank_ok: boolean;
}

const DEFAULT_BASE_URL = "https://api.siliconflow.cn/v1";
const DEFAULT_EMBED_MODEL = "Qwen/Qwen3-Embedding-4B";
const DEFAULT_RERANK_MODEL = "Qwen/Qwen3-Reranker-4B";

function RagSearchSpotDoodle() {
  return (
    <svg
      className="rag-doodle"
      width="38"
      height="38"
      viewBox="0 0 38 38"
      fill="none"
      aria-hidden="true"
    >
      <circle cx="15" cy="15" r="10.5" stroke="currentColor" strokeWidth="1.5" />
      <circle cx="15" cy="15" r="2.2" fill="var(--cp-status-gap-fg)" />
      <path
        d="M22.8 22.8L32.5 32.5"
        stroke="currentColor"
        strokeWidth="1.7"
        strokeLinecap="round"
      />
    </svg>
  );
}

function RagSealBadge() {
  return (
    <span className="rag-seal-badge" aria-hidden="true">
      <span className="rag-seal-inner" />
    </span>
  );
}

export function RagRetrievalSection({ focused = false }: { focused?: boolean } = {}) {
  const isMobile = useIsMobile();
  const locale = useLocale();
  const isEn = locale === "en";
  const text = (zh: string, en: string) => (isEn ? en : zh);

  const [data, setData] = useState<RagSettingsResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(!isMobile);
  const [loadFailed, setLoadFailed] = useState<boolean>(false);

  const [apiKeyInput, setApiKeyInput] = useState<string>("");
  const [editingKey, setEditingKey] = useState<boolean>(false);
  const [showKey, setShowKey] = useState<boolean>(false);

  const [advancedOpen, setAdvancedOpen] = useState<boolean>(false);
  const [baseUrlInput, setBaseUrlInput] = useState<string>(DEFAULT_BASE_URL);
  const [embedModelInput, setEmbedModelInput] = useState<string>(DEFAULT_EMBED_MODEL);
  const [rerankModelInput, setRerankModelInput] = useState<string>(DEFAULT_RERANK_MODEL);

  const [saving, setSaving] = useState<boolean>(false);
  const [testing, setTesting] = useState<boolean>(false);
  const [resetting, setResetting] = useState<boolean>(false);
  const [lastLatencyMs, setLastLatencyMs] = useState<number | null>(null);
  const [feedback, setFeedback] = useState<{ ok: boolean; message: string } | null>(null);

  const hydratedFieldsRef = useRef<boolean>(false);
  const mountedRef = useRef<boolean>(true);
  const sectionRef = useRef<HTMLElement | null>(null);
  const keyInputRef = useRef<HTMLInputElement | null>(null);
  const didAutoFocusRef = useRef<boolean>(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (!focused) {
      didAutoFocusRef.current = false;
      return;
    }
    if (didAutoFocusRef.current) return;
    if (isMobile) {
      didAutoFocusRef.current = true;
      sectionRef.current?.scrollIntoView?.({ behavior: "smooth", block: "nearest" });
      return;
    }
    if (!data) return;
    didAutoFocusRef.current = true;
    sectionRef.current?.scrollIntoView?.({ behavior: "smooth", block: "nearest" });
    if (data.editable) {
      keyInputRef.current?.focus?.();
    }
  }, [focused, data, isMobile]);

  const syncFromPayload = useCallback((res: RagSettingsResponse, forceFields = false) => {
    setData(res);
    if (res.editable && (!hydratedFieldsRef.current || forceFields)) {
      hydratedFieldsRef.current = true;
      setBaseUrlInput(res.base_url || res.defaults?.base_url || DEFAULT_BASE_URL);
      setEmbedModelInput(res.embedding_model || res.defaults?.embedding_model || DEFAULT_EMBED_MODEL);
      setRerankModelInput(res.rerank_model ?? res.defaults?.rerank_model ?? DEFAULT_RERANK_MODEL);
    }
  }, []);

  const fetchSettings = useCallback(
    async (forceFields = false) => {
      try {
        const res = await api.get<RagSettingsResponse>("/settings/rag");
        if (!mountedRef.current) return;
        setLoadFailed(false);
        syncFromPayload(res, forceFields);
      } catch {
        if (mountedRef.current) {
          setLoadFailed(true);
        }
      } finally {
        if (mountedRef.current) {
          setLoading(false);
        }
      }
    },
    [syncFromPayload],
  );

  useEffect(() => {
    if (isMobile) return;
    void fetchSettings(false);
  }, [isMobile, fetchSettings]);

  // Poll live background async reindex progress automatically while running
  const isReindexing = Boolean(data?.editable && data?.reindex?.running);
  useEffect(() => {
    if (isMobile || !isReindexing) return;
    const timer = window.setInterval(() => {
      void fetchSettings(false);
    }, 1800);
    return () => window.clearInterval(timer);
  }, [isMobile, isReindexing, fetchSettings]);

  // Mobile uses cloud service exclusively — show concise notice when deep-linked (?focus=rag)
  if (isMobile) {
    if (!focused) return null;
    return (
      <section
        ref={sectionRef}
        id="rag"
        className="rag-section"
        data-testid="rag-mobile-cloud-notice"
        data-focused="true"
      >
        <div className="lms-status-strip is-ready rag-cloud-strip">
          <div className="lms-status-left">
            <span className="lms-dot" aria-hidden="true" />
            <span className="lms-status-text">
              {text(
                "手机端已自动启用云端混合检索",
                "Cloud hybrid retrieval is enabled automatically on mobile",
              )}
            </span>
          </div>
          <span className="rag-strip-meta">
            {text(
              "自动查证你的私有资料 · 本地向量与索引重建请在电脑端操作",
              "Private materials are grounded automatically · Configure local ONNX or reindexing on desktop",
            )}
          </span>
        </div>
      </section>
    );
  }

  if (loading && !data) {
    return (
      <section
        ref={sectionRef}
        id="rag"
        className="rag-section"
        data-testid="rag-settings-loading"
      >
        <SkeletonRows
          rows={2}
          compact
          label={text("正在加载资料搜索配置…", "Loading document search settings…")}
        />
      </section>
    );
  }

  if (loadFailed && !data) {
    return null;
  }

  if (!data) {
    return null;
  }

  // Cloud multi-tenant read-only strip (zero key form, zero model inputs)
  if (!data.editable) {
    return (
      <section
        ref={sectionRef}
        id="rag"
        className="rag-section"
        data-testid="rag-settings-cloud-readonly"
        data-focused={focused ? "true" : undefined}
      >
        <div className="lms-status-strip is-ready rag-cloud-strip">
          <div className="lms-status-left">
            <span className="lms-dot" aria-hidden="true" />
            <span className="lms-status-text">
              {text(
                "资料搜索增强已由平台统一配置并托管",
                "Document search enhancement is centrally managed by the platform",
              )}
            </span>
          </div>
          <span className="rag-strip-meta">
            {text("无需个人密钥 · 开箱即用", "No personal key needed · Ready out of the box")}
          </span>
        </div>
      </section>
    );
  }

  const isRemoteActive = data.active_mode === "remote" && data.configured;
  const hasSavedKey = Boolean(data.has_saved_key && data.api_key_masked);
  const showKeyInput = !hasSavedKey || editingKey;
  const providerLabel =
    data.provider === "siliconflow"
      ? text("硅基流动", "SiliconFlow")
      : text("自定义服务", "Custom Endpoint");

  const reindexTotal = Math.max(0, data.reindex?.total ?? 0);
  const reindexDone = Math.min(reindexTotal, Math.max(0, data.reindex?.done ?? 0));
  const reindexPct = reindexTotal > 0 ? Math.round((reindexDone / reindexTotal) * 100) : 0;

  async function handleTest() {
    const cleanKey = apiKeyInput.trim();
    if (showKeyInput && !cleanKey && !hasSavedKey) {
      setFeedback({
        ok: false,
        message: text("请先粘贴你的硅基流动密钥。", "Please paste your SiliconFlow API key first."),
      });
      return;
    }
    setTesting(true);
    setFeedback(null);
    try {
      const res = await api.post<RagTestResponse>("/settings/rag/test", {
        ...(cleanKey ? { api_key: cleanKey } : {}),
        base_url: baseUrlInput.trim() || DEFAULT_BASE_URL,
        embedding_model: embedModelInput.trim() || DEFAULT_EMBED_MODEL,
        rerank_model: rerankModelInput.trim(),
      });
      if (!mountedRef.current) return;
      setLastLatencyMs(res.latency_ms);
      setFeedback({
        ok: true,
        message: text(
          `连接正常 · 实测响应 ${res.latency_ms}ms${res.rerank_ok ? "（语义理解与精准核验均在线）" : ""}`,
          `Connection verified · ${res.latency_ms}ms${res.rerank_ok ? " (semantic & rerank ready)" : ""}`,
        ),
      });
    } catch (err) {
      if (!mountedRef.current) return;
      const norm = normalizeError(err);
      setFeedback({
        ok: false,
        message: norm.message || text("连接测试失败，请检查密钥与网络。", "Connection test failed."),
      });
    } finally {
      if (mountedRef.current) setTesting(false);
    }
  }

  async function handleSave() {
    const cleanKey = apiKeyInput.trim();
    if (!cleanKey && !hasSavedKey) {
      setFeedback({
        ok: false,
        message: text("请先粘贴你的硅基流动密钥。", "Please paste your SiliconFlow API key first."),
      });
      return;
    }
    setSaving(true);
    setFeedback(null);
    try {
      const res = await api.put<RagSettingsResponse>("/settings/rag", {
        ...(cleanKey ? { api_key: cleanKey } : {}),
        base_url: baseUrlInput.trim() || DEFAULT_BASE_URL,
        embedding_model: embedModelInput.trim() || DEFAULT_EMBED_MODEL,
        rerank_model: rerankModelInput.trim(),
      });
      if (!mountedRef.current) return;
      syncFromPayload(res, true);
      setApiKeyInput("");
      setEditingKey(false);
      setShowKey(false);
      setFeedback({
        ok: true,
        message: res.reindex?.running
          ? text(
              `已保存并开启增强搜索，后台正在自动重新整理 ${res.reindex.total} 篇已有资料。`,
              `Saved and enabled. Automatically refreshing ${res.reindex.total} documents in the background.`,
            )
          : text("已保存并开启增强搜索，立即生效。", "Saved and enabled immediately."),
      });
    } catch (err) {
      if (!mountedRef.current) return;
      const norm = normalizeError(err);
      setFeedback({
        ok: false,
        message: norm.message || text("保存失败，请检查填写内容。", "Failed to save settings."),
      });
    } finally {
      if (mountedRef.current) setSaving(false);
    }
  }

  async function handleReset() {
    setResetting(true);
    setFeedback(null);
    try {
      const res = await api.del<RagSettingsResponse>("/settings/rag");
      if (!mountedRef.current) return;
      syncFromPayload(res, true);
      setApiKeyInput("");
      setEditingKey(false);
      setLastLatencyMs(null);
      setFeedback({
        ok: true,
        message: text("已切回本机基础搜索，立即生效。", "Switched back to local basic search."),
      });
    } catch (err) {
      if (!mountedRef.current) return;
      const norm = normalizeError(err);
      setFeedback({
        ok: false,
        message: norm.message || text("恢复基础搜索失败。", "Failed to reset search settings."),
      });
    } finally {
      if (mountedRef.current) setResetting(false);
    }
  }

  return (
    <section
      ref={sectionRef}
      id="rag"
      className="rag-section"
      data-testid="rag-settings-section"
      data-focused={focused ? "true" : undefined}
    >
      <div className="rag-head">
        <div className="rag-head-copy">
          <h3>{text("资料搜索增强", "Document Search Enhancement")}</h3>
          <p>
            {isRemoteActive
              ? text(
                  `已开启${providerLabel}语义增强，口语提问与精准证据核验均在线。`,
                  `Semantic enhancement is active via ${providerLabel} for sharper retrieval and grounded verification.`,
                )
              : text(
                  "不配也能直接搜；填一个硅基流动 Key，口语提问更准、没查到时不瞎编。",
                  "Works out of the box; add a SiliconFlow key for sharper natural-language retrieval and stricter grounding.",
                )}
          </p>
        </div>
        <RagSearchSpotDoodle />
      </div>

      {/* Primary Status Strip */}
      <div
        className={`lms-status-strip${isRemoteActive ? " is-ready" : ""}`}
        data-testid="rag-status-strip"
      >
        <div className="lms-status-left">
          <span
            className={`lms-dot${isRemoteActive ? "" : " rag-dot-neutral"}`}
            aria-hidden="true"
          />
          <span className="lms-status-text">
            {isRemoteActive
              ? text(
                  `已开启增强搜索 · ${providerLabel}${
                    lastLatencyMs != null ? ` · 实测响应 ${lastLatencyMs}ms` : ""
                  }`,
                  `Enhanced search active · ${providerLabel}${
                    lastLatencyMs != null ? ` · ${lastLatencyMs}ms` : ""
                  }`,
                )
              : text(
                  "当前使用：本机基础搜索（已就绪，无需下载模型）",
                  "Active: Local basic search (ready, no model download needed)",
                )}
          </span>
        </div>
        {isRemoteActive ? (
          <button
            type="button"
            className="rag-text-action is-danger"
            data-testid="rag-reset-btn"
            disabled={resetting || saving}
            onClick={() => void handleReset()}
          >
            {resetting ? text("切换中…", "Resetting…") : text("恢复基础搜索", "Restore Basic Search")}
          </button>
        ) : (
          <span className="rag-strip-meta">
            {text(`已收录 ${data.doc_count} 篇资料`, `${data.doc_count} documents indexed`)}
          </span>
        )}
      </div>

      {/* Single-line Automatic Async Background Reindex Strip */}
      {isReindexing && (
        <div className="rag-reindex-strip" data-testid="rag-reindex-progress" role="status">
          <div className="rag-reindex-row">
            <span className="rag-reindex-label">
              <span className="rag-reindex-dot" aria-hidden="true" />
              {text(
                `后台正在重新整理已有资料 ${reindexDone} / ${reindexTotal} 篇（期间仍可正常搜索）`,
                `Refreshing existing documents in background ${reindexDone} / ${reindexTotal} (search stays available)`,
              )}
            </span>
            <span className="rag-reindex-pct">{reindexPct}%</span>
          </div>
          <div className="rag-progress-track" aria-hidden="true">
            <div className="rag-progress-fill" style={{ width: `${Math.max(4, reindexPct)}%` }} />
          </div>
        </div>
      )}

      {!isReindexing && data.reindex?.error && (
        <div className="lms-feedback is-err" role="alert" data-testid="rag-reindex-error">
          {data.reindex.error}
        </div>
      )}

      {/* Guided SiliconFlow Card */}
      <div className="lms-focal-card rag-card">
        <div className="rag-card-head">
          <div className="rag-card-head-left">
            <RagSealBadge />
            <div>
              <div className="rag-card-title">
                {text("硅基流动快捷配置（推荐）", "SiliconFlow Quick Setup (Recommended)")}
              </div>
              <div className="rag-card-sub">
                {text(
                  "填一把 Key 同时开启语义理解与精准核验，个人日常月成本约 1 元",
                  "One key enables both semantic understanding and precise verification (~¥1/mo typical use)",
                )}
              </div>
            </div>
          </div>
          <a
            className="lms-docs-link rag-accent-link"
            href="https://cloud.siliconflow.cn/account/ak"
            target="_blank"
            rel="noopener noreferrer"
          >
            {text("免费获取 Key ↗", "Get Free Key ↗")}
          </a>
        </div>

        {/* Key Input or Masked Saved Key */}
        <div className="lms-field">
          <div className="rag-field-head">
            <label htmlFor="rag-api-key-input">
              {hasSavedKey && !editingKey
                ? text("硅基流动 Key（已加密保存于本机）", "SiliconFlow Key (Encrypted Locally)")
                : text("硅基流动 Key", "SiliconFlow Key")}
            </label>
            {hasSavedKey && (
              <button
                type="button"
                className="rag-text-action"
                data-testid="rag-toggle-edit-key"
                onClick={() => {
                  setEditingKey((prev) => !prev);
                  setApiKeyInput("");
                }}
              >
                {editingKey ? text("取消更换", "Cancel") : text("更换密钥", "Replace Key")}
              </button>
            )}
          </div>

          {showKeyInput ? (
            <div className="lms-input-wrap">
              <input
                ref={keyInputRef}
                id="rag-api-key-input"
                data-testid="rag-api-key-input"
                className="lms-input has-toggle"
                type={showKey ? "text" : "password"}
                autoComplete="off"
                spellCheck={false}
                placeholder={text("sk-粘贴你的硅基流动密钥", "sk-paste your SiliconFlow key")}
                value={apiKeyInput}
                onChange={(e) => setApiKeyInput(e.target.value)}
              />
              <button
                type="button"
                className="lms-eye-btn"
                onClick={() => setShowKey((prev) => !prev)}
              >
                {showKey ? text("隐藏", "Hide") : text("显示", "Show")}
              </button>
            </div>
          ) : (
            <div className="rag-masked-box" data-testid="rag-masked-key">
              <span className="rag-masked-code">{data.api_key_masked}</span>
              <span className="rag-masked-meta">
                {lastLatencyMs != null
                  ? text(`✓ 连接正常 · ${lastLatencyMs}ms`, `✓ Connected · ${lastLatencyMs}ms`)
                  : text("仅加密存于本机", "Encrypted on this machine")}
              </span>
            </div>
          )}
        </div>

        {/* Primary Action Row */}
        <div className="lms-action-bar">
          <div className="lms-btn-row">
            <button
              type="button"
              className="lms-primary-btn"
              data-testid="rag-save-btn"
              disabled={saving || testing || resetting}
              onClick={() => void handleSave()}
            >
              {saving
                ? text("保存中…", "Saving…")
                : isRemoteActive
                  ? text("保存修改", "Save Changes")
                  : text("保存并开启", "Save & Enable")}
            </button>
            <button
              type="button"
              className="lms-secondary-btn rag-test-btn"
              data-testid="rag-test-btn"
              disabled={testing || saving || resetting}
              onClick={() => void handleTest()}
            >
              {testing
                ? text("测试中…", "Testing…")
                : isRemoteActive
                  ? text("重新测速", "Retest Latency")
                  : text("测试连接", "Test Connection")}
            </button>
          </div>
          <span className="lms-action-hint">
            {advancedOpen
              ? text("自定义地址支持任意 OpenAI 兼容服务", "Supports any OpenAI-compatible endpoint")
              : text("随时可清空恢复基础搜索", "Clear anytime to return to basic search")}
          </span>
        </div>

        {/* Collapsed Advanced Disclosure */}
        <div className="rag-adv-wrap">
          <button
            type="button"
            className="rag-adv-trigger"
            data-testid="rag-toggle-advanced"
            aria-expanded={advancedOpen}
            onClick={() => setAdvancedOpen((prev) => !prev)}
          >
            <span>
              {advancedOpen
                ? text("▾ 更多设置（自定义接口地址与模型）", "▾ More Settings (Custom Endpoint & Models)")
                : text(
                    "▸ 更多设置（自定义接口地址与模型，选填）",
                    "▸ More Settings (Custom Endpoint & Models, Optional)",
                  )}
            </span>
            <span className="rag-adv-state">{advancedOpen ? text("收起", "Hide") : text("展开", "Expand")}</span>
          </button>

          {advancedOpen && (
            <div className="rag-adv-body" data-testid="rag-advanced-fields">
              <div className="lms-subgrid">
                <div className="lms-field">
                  <label htmlFor="rag-embed-model-input">
                    {text("语义理解模型（修改会后台重整资料）", "Semantic Model (triggers background refresh)")}
                  </label>
                  <input
                    id="rag-embed-model-input"
                    data-testid="rag-embed-model-input"
                    className="lms-input"
                    type="text"
                    value={embedModelInput}
                    onChange={(e) => setEmbedModelInput(e.target.value)}
                  />
                </div>
                <div className="lms-field">
                  <label htmlFor="rag-rerank-model-input">
                    {text("精准核验模型（修改立即生效）", "Precision Verification Model (instant)")}
                  </label>
                  <input
                    id="rag-rerank-model-input"
                    data-testid="rag-rerank-model-input"
                    className="lms-input"
                    type="text"
                    value={rerankModelInput}
                    onChange={(e) => setRerankModelInput(e.target.value)}
                  />
                </div>
              </div>
              <div className="lms-field">
                <label htmlFor="rag-base-url-input">
                  {text("兼容接口地址（Base URL）", "Compatible Endpoint (Base URL)")}
                </label>
                <input
                  id="rag-base-url-input"
                  data-testid="rag-base-url-input"
                  className="lms-input"
                  type="url"
                  value={baseUrlInput}
                  onChange={(e) => setBaseUrlInput(e.target.value)}
                />
              </div>
            </div>
          )}
        </div>

        {feedback && (
          <div
            role={feedback.ok ? "status" : "alert"}
            data-testid="rag-feedback"
            className={`lms-feedback ${feedback.ok ? "is-ok" : "is-err"}`}
          >
            {feedback.message}
          </div>
        )}
      </div>

      {/* Quiet Footnote below Card */}
      <p className="rag-footnote">
        {text(
          "密钥仅加密保存在你的本机电脑中。首次开启或更换语义理解模型后，已有资料会自动在后台重新整理，期间仍可正常搜索。",
          "Keys stay encrypted on your own machine. Existing documents refresh automatically in the background whenever the semantic model changes, without interrupting search.",
        )}
      </p>
    </section>
  );
}

