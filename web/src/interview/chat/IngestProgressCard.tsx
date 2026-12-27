import { useState } from "react";
import { Link } from "react-router-dom";
import { requireProjectReceipt } from "../kit/safeMaterialUpload";
import { safeCopyText } from "../kit/clipboard";
import { api, normalizeError } from "../../api/client";
import { useLocale } from "../../i18n";
import type { ClientEffect } from "./model";
import { isSafeInternalRoute } from "./clientEffects";

type IngestProgressStage =
  | "analyzing_url"
  | "queued_offline"
  | "awaiting_user_auth"
  | "shallow_ready"
  | "cloning"
  | "building_card"
  | "done"
  | "failed"
  | "login_wall"
  | string;

interface IngestRepoChoice {
  full_name: string;
  url?: string;
  html_url?: string;
  language?: string;
  description?: string;
  stars?: number;
}

export interface CapturePreviewData {
  target_kind: "profile_experience" | "jd";
  title: string;
  organization: string;
  role: string;
  period: string;
  highlights: string[];
  summary: string;
  raw_text_preview?: string;
  provider?: string;
  url?: string;
  extraction_method?: string;
}

export interface IngestProgressCardPayload {
  card_kind?: "ingest_progress" | string;
  stage?: IngestProgressStage;
  title?: string;
  summary?: string;
  message?: string;
  url?: string;
  link_type?: string;
  provider?: string;
  platform_label?: string;
  execution_location?: string;
  target_resource_kind?: string;
  task_id?: string | number | null;
  project_id?: number | null;
  resource_kind?: string | null;
  resource_id?: number | string | null;
  queued_offline?: boolean;
  device_required?: boolean;
  ui_navigate?: string | null;
  verification_uri?: string | null;
  user_code?: string | null;
  repo_choices?: IngestRepoChoice[];
  focus_path?: string | null;
  focus_ref?: string | null;
  guidance_zh?: string | null;
  fallback_actions?: string[];
  extension_id?: string | null;
  capture_id?: string | null;
  preview?: CapturePreviewData | null;
  error?: string | null;
}

export interface IngestProgressCardProps {
  card: IngestProgressCardPayload;
  disabled?: boolean;
  extensionId?: string;
  onSelectRepos?: (urls: string[]) => void | Promise<void>;
  onPollTask?: (taskId: string) => unknown | Promise<unknown>;
  onUploadScreenshots?: (files: FileList) => void | Promise<void>;
  onClientEffects?: (effects: ClientEffect[]) => void;
  onMutated?: () => void;
}

interface CaptureResponsePayload {
  ok?: boolean;
  status?: string;
  capture_id?: string;
  image_count?: number;
  secrets_redacted?: boolean;
  preview?: CapturePreviewData;
  error?: string;
  error_code?: string;
}

interface CaptureCommitResponse {
  ok?: boolean;
  status?: string;
  resource_kind?: string;
  resource_id?: number;
  secrets_redacted?: boolean;
  client_effects?: ClientEffect[];
}

function safeExternalHttpUrl(raw: string | null | undefined): string | null {
  if (typeof raw !== "string") return null;
  const trimmed = raw.trim();
  return /^https?:\/\//i.test(trimmed) ? trimmed : null;
}

function resolveExtensionId(explicit?: string | null): string {
  if (typeof explicit === "string" && explicit.trim()) return explicit.trim();
  const g = globalThis as { __IB_EXTENSION_ID__?: unknown };
  if (typeof g.__IB_EXTENSION_ID__ === "string" && g.__IB_EXTENSION_ID__.trim()) {
    return g.__IB_EXTENSION_ID__.trim();
  }
  const viteExt = (import.meta as { env?: Record<string, string | undefined> }).env?.VITE_EXTENSION_ID;
  if (typeof viteExt === "string" && viteExt.trim()) return viteExt.trim();
  try {
    const stored = globalThis.localStorage?.getItem?.("ib-extension-id");
    if (stored && stored.trim()) return stored.trim();
  } catch {
    /* ignore storage failures */
  }
  return "";
}

function sendExtensionCaptureMessage(
  extId: string,
  payload: { type: string; url: string; capture_id: string; target_kind?: string },
): Promise<CaptureResponsePayload> {
  const runtime = (
    globalThis as {
      chrome?: {
        runtime?: {
          lastError?: { message?: string };
          sendMessage?: (
            id: string,
            msg: unknown,
            cb?: (res: CaptureResponsePayload) => void,
          ) => Promise<CaptureResponsePayload> | void;
        };
      };
    }
  ).chrome?.runtime;

  if (!runtime?.sendMessage) {
    return Promise.reject(new Error("EXTENSION_UNAVAILABLE"));
  }

  return new Promise((resolve, reject) => {
    let settled = false;
    const finishOk = (res: CaptureResponsePayload | undefined) => {
      if (settled) return;
      settled = true;
      const lastErr = runtime.lastError?.message;
      if (lastErr) {
        reject(new Error(lastErr));
        return;
      }
      resolve(res || { ok: false, error: "插件未返回数据" });
    };

    try {
      const maybePromise = runtime.sendMessage!(extId, payload, finishOk);
      if (maybePromise && typeof (maybePromise as Promise<CaptureResponsePayload>).then === "function") {
        (maybePromise as Promise<CaptureResponsePayload>).then(finishOk, (err) => {
          if (!settled) {
            settled = true;
            reject(err instanceof Error ? err : new Error(String(err)));
          }
        });
      }
    } catch (err) {
      if (!settled) {
        settled = true;
        reject(err instanceof Error ? err : new Error(String(err)));
      }
    }
  });
}

function normalizePreview(raw: Partial<CapturePreviewData> | null | undefined, fallbackUrl?: string, fallbackProvider?: string): CapturePreviewData {
  return {
    target_kind: raw?.target_kind === "jd" ? "jd" : "profile_experience",
    title: String(raw?.title || ""),
    organization: String(raw?.organization || ""),
    role: String(raw?.role || ""),
    period: String(raw?.period || ""),
    highlights: Array.isArray(raw?.highlights) ? raw!.highlights.map((item) => String(item)) : [],
    summary: String(raw?.summary || ""),
    raw_text_preview: typeof raw?.raw_text_preview === "string" ? raw.raw_text_preview : "",
    provider: String(raw?.provider || fallbackProvider || "capture"),
    url: String(raw?.url || fallbackUrl || ""),
    extraction_method: typeof raw?.extraction_method === "string" ? raw.extraction_method : "rules",
  };
}

interface DeviceTaskPollResponse {
  id?: string;
  status?: string;
  error_message?: string | null;
  message?: string | null;
  progress?: Record<string, unknown> | null;
  result?: Record<string, unknown> | null;
}

function polledStatusLabel(status: string, english: boolean): string {
  const map: Record<string, [string, string]> = {
    queued: ["排队中（等待本机电脑助手接入）", "Queued (waiting for desktop helper)"],
    leased: ["本机正在执行…", "Running on your computer…"],
    awaiting_local_approval: ["等待本机确认授权", "Waiting for local approval"],
    awaiting_user_auth: ["等待完成第三方授权", "Waiting for user authorization"],
    done: ["本机任务已完成", "Task completed"],
    failed: ["本机任务执行失败", "Task failed"],
    rejected: ["任务已取消或被本机策略拒绝", "Task cancelled or rejected"],
    expired: ["任务已超时失效，请重新发起", "Task expired — please retry"],
  };
  const pair = map[status];
  if (pair) return english ? pair[1] : pair[0];
  return english ? `Status: ${status}` : `当前状态：${status}`;
}

function stageBadge(stage: string, english: boolean): string {
  const map: Record<string, [string, string]> = {
    analyzing_url: ["识别链接", "ANALYZING"],
    queued_offline: ["离线排队", "QUEUED"],
    awaiting_user_auth: ["等待授权", "DEVICE AUTH"],
    shallow_ready: ["浅卡就绪", "SHALLOW"],
    cloning: ["拉取源码", "CLONING"],
    building_card: ["构建深度卡", "BUILDING"],
    done: ["导入完成", "DONE"],
    failed: ["导入失败", "FAILED"],
    login_wall: ["需客户端抓取", "CAPTURE"],
  };
  const pair = map[stage] || ["链接导入", "INGEST"];
  return english ? pair[1] : pair[0];
}

export function IngestProgressCard({
  card,
  disabled = false,
  extensionId,
  onSelectRepos,
  onPollTask,
  onUploadScreenshots,
  onClientEffects,
  onMutated,
}: IngestProgressCardProps) {
  const english = useLocale() === "en";
  const copy = (zh: string, en: string) => (english ? en : zh);
  const stage = String(card.stage || "analyzing_url");
  const title = card.title || copy("链接一键导入", "One-Paste Link Ingest");
  const summary = card.summary || card.message || "";
  const userCode = (card.user_code || "").trim();
  const safeAuthUri = safeExternalHttpUrl(card.verification_uri);
  const repoChoices = Array.isArray(card.repo_choices) ? card.repo_choices.slice(0, 3) : [];
  const navRoute = card.queued_offline || card.device_required || card.ui_navigate === "/plugins"
    ? "/settings?tab=devices"
    : isSafeInternalRoute(card.ui_navigate) ? card.ui_navigate : null;

  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(card.error || null);
  const [polledStatus, setPolledStatus] = useState<string | null>(null);
  const [polledMessage, setPolledMessage] = useState<string | null>(null);
  const [polledError, setPolledError] = useState<string | null>(null);

  const effectiveStage: string =
    polledStatus === "done"
      ? "done"
      : polledStatus === "failed" || polledStatus === "rejected" || polledStatus === "expired"
        ? "failed"
        : stage;

  // Extension capture & pairing guide state
  const [savedExtId, setSavedExtId] = useState<string>(() => resolveExtensionId(extensionId || card.extension_id));
  const [extIdInput, setExtIdInput] = useState<string>(() => resolveExtensionId(extensionId || card.extension_id));
  const [showExtGuide, setShowExtGuide] = useState(false);
  const [pairCode, setPairCode] = useState<string | null>(null);

  // Editable capture / screenshot preview state
  const [captureId, setCaptureId] = useState<string>(card.capture_id || "");
  const [preview, setPreview] = useState<CapturePreviewData | null>(() =>
    card.preview ? normalizePreview(card.preview, card.url, card.provider) : null,
  );
  const [committed, setCommitted] = useState(false);

  async function handleCopyCode() {
    if (!userCode) return;
    const ok = await safeCopyText(userCode);
    if (ok) {
      setCopied(true);
      setErrorMsg(null);
      setStatusMsg(copy("已复制授权码。", "Code copied."));
    } else {
      setCopied(false);
      setStatusMsg(null);
      setErrorMsg(copy("复制失败，请手动选中授权码复制。", "Copy failed. Please copy the code manually."));
    }
  }

  async function handlePickRepos(urls: string[]) {
    const clean = urls.map((u) => u.trim()).filter(Boolean);
    if (clean.length === 0 || busy || disabled) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      if (onSelectRepos) {
        await onSelectRepos(clean);
      } else {
        for (const url of clean) {
          requireProjectReceipt(await api.post("/projects/scan-url", { url }));
        }
        onClientEffects?.([{ type: "refresh_context" }]);
        onMutated?.();
      }
      setStatusMsg(copy(`已提交 ${clean.length} 个仓库导入。`, `Queued ${clean.length} repo(s).`));
    } catch (err) {
      setErrorMsg(normalizeError(err).message || copy("仓库导入失败。", "Import failed."));
    } finally {
      setBusy(false);
    }
  }

  async function handlePoll() {
    if (!card.task_id || busy || disabled) return;
    setBusy(true);
    setErrorMsg(null);
    setPolledError(null);
    try {
      let polled: DeviceTaskPollResponse | null = null;
      if (onPollTask) {
        const maybeTask = await onPollTask(String(card.task_id));
        if (maybeTask && typeof maybeTask === "object") {
          polled = maybeTask as DeviceTaskPollResponse;
        }
      } else {
        polled = await api.get<DeviceTaskPollResponse>(
          `/devices/tasks/${encodeURIComponent(String(card.task_id))}`,
        );
      }
      if (polled) {
        const nextStatus = typeof polled.status === "string" ? polled.status.trim() : "";
        const nextErr =
          (typeof polled.error_message === "string" && polled.error_message.trim()) ||
          (typeof polled.result?.error === "string" && polled.result.error.trim()) ||
          null;
        const nextMsg =
          (typeof polled.result?.summary === "string" && polled.result.summary.trim()) ||
          (typeof polled.result?.message === "string" && polled.result.message.trim()) ||
          (typeof polled.progress?.message === "string" && polled.progress.message.trim()) ||
          (typeof polled.message === "string" && polled.message.trim()) ||
          null;
        setPolledStatus(nextStatus || null);
        setPolledMessage(nextMsg);
        setPolledError(nextErr);
        if (nextErr) {
          setErrorMsg(nextErr);
          setStatusMsg(null);
        } else if (nextStatus || nextMsg) {
          const statusSummary = nextStatus ? polledStatusLabel(nextStatus, english) : "";
          setStatusMsg(
            nextMsg && statusSummary
              ? `${statusSummary}：${nextMsg}`
              : nextMsg || statusSummary,
          );
        }
      }
      onMutated?.();
    } catch (err) {
      const msg = normalizeError(err).message || copy("刷新任务状态失败。", "Failed to poll task.");
      setPolledError(msg);
      setErrorMsg(msg);
    } finally {
      setBusy(false);
    }
  }

  async function handleExtensionCapture() {
    if (busy || disabled) return;
    const activeExtId = resolveExtensionId(savedExtId || extensionId || card.extension_id);
    const chromeRuntime = (globalThis as { chrome?: { runtime?: { sendMessage?: unknown } } }).chrome?.runtime;

    if (!activeExtId || typeof chromeRuntime?.sendMessage !== "function") {
      setShowExtGuide(true);
      setErrorMsg(null);
      setStatusMsg(
        copy(
          "未检测到已安装的 InterviewBuddy 浏览器插件或插件 ID，请按下方引导安装并配对。",
          "Extension runtime or Extension ID unavailable. Follow the install/pairing steps below.",
        ),
      );
      return;
    }

    const reqCaptureId = `cap_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
    setBusy(true);
    setErrorMsg(null);
    setCommitted(false);
    try {
      const res = await sendExtensionCaptureMessage(activeExtId, {
        type: "IB_CAPTURE_URL",
        url: card.url || "",
        capture_id: reqCaptureId,
        target_kind:
          card.target_resource_kind === "jd" || card.target_resource_kind === "profile_experience"
            ? card.target_resource_kind
            : "auto",
      });
      if (!res.ok) {
        if (res.error_code === "NOT_PAIRED") {
          setShowExtGuide(true);
        }
        setErrorMsg(res.error || copy("浏览器插件抓取未能完成。", "Extension capture failed."));
        return;
      }

      const resolvedCapId = res.capture_id || reqCaptureId;
      setCaptureId(resolvedCapId);
      if (res.preview) {
        setPreview(normalizePreview(res.preview, card.url, card.provider));
      } else {
        const staged = await api.get<CaptureResponsePayload>(`/captures/${encodeURIComponent(resolvedCapId)}`);
        if (staged.preview) {
          setPreview(normalizePreview(staged.preview, card.url, card.provider));
        }
      }
      setShowExtGuide(false);
      setStatusMsg(copy("浏览器插件已抓取页面，请确认或删改要点后保存。", "Page captured. Review and edit before saving."));
    } catch (err) {
      setShowExtGuide(true);
      setErrorMsg(normalizeError(err).message || copy("无法连接浏览器插件，请检查插件 ID 与配对状态。", "Extension unavailable."));
    } finally {
      setBusy(false);
    }
  }

  async function handleGeneratePairCode() {
    if (busy || disabled) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const res = await api.post<{ pairing_code?: string }>("/devices/pair/start", {
        byok_sync_consented: false,
      });
      if (res?.pairing_code) {
        setPairCode(res.pairing_code);
        setStatusMsg(copy("已生成 6 位配对码（10 分钟内有效，仅授予 capture:write 权限）。", "Generated 6-digit pairing code."));
      }
    } catch (err) {
      setErrorMsg(normalizeError(err).message || copy("生成配对码失败。", "Failed to start pairing."));
    } finally {
      setBusy(false);
    }
  }

  function handleSaveExtensionId() {
    const clean = extIdInput.trim();
    setSavedExtId(clean);
    try {
      if (clean) globalThis.localStorage?.setItem?.("ib-extension-id", clean);
      else globalThis.localStorage?.removeItem?.("ib-extension-id");
    } catch {
      /* ignore storage access errors */
    }
    setStatusMsg(clean ? copy("已保存插件 ID，可直接点击一键抓取。", "Saved Extension ID.") : copy("已清除插件 ID。", "Cleared Extension ID."));
  }

  async function handleScreenshotFiles(files: FileList | null) {
    if (!files || files.length === 0 || busy || disabled) return;
    setBusy(true);
    setErrorMsg(null);
    setCommitted(false);
    try {
      if (onUploadScreenshots) {
        await onUploadScreenshots(files);
        setStatusMsg(copy(`已提交 ${files.length} 张截图等待提取。`, `Submitted ${files.length} screenshot(s).`));
        return;
      }
      if (files.length > 10) {
        setErrorMsg(copy("单次最多上传 10 张截图。", "Up to 10 screenshots allowed."));
        return;
      }
      const form = new FormData();
      for (let i = 0; i < files.length; i += 1) {
        form.append("files", files[i]);
      }
      if (card.url) form.append("url", card.url);
      if (card.provider) form.append("provider_hint", card.provider);
      if (card.target_resource_kind === "jd" || card.target_resource_kind === "profile_experience") {
        form.append("target_kind", card.target_resource_kind);
      }
      const res = await api.upload<CaptureResponsePayload>("/captures/screenshots", form);
      if (res?.capture_id) setCaptureId(res.capture_id);
      if (res?.preview) {
        setPreview(normalizePreview(res.preview, card.url, card.provider));
      }
      setStatusMsg(
        copy(
          `已解析并去重合并 ${res?.image_count ?? files.length} 张截图（零落盘），请检查要点后保存。`,
          `Extracted and merged ${res?.image_count ?? files.length} screenshot(s). Review before saving.`,
        ),
      );
    } catch (err) {
      setErrorMsg(normalizeError(err).message || copy("截图上传失败。", "Screenshot upload failed."));
    } finally {
      setBusy(false);
    }
  }

  async function handleCommitPreview() {
    if (!preview || busy || disabled) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const cleanedHighlights = preview.highlights.map((h) => h.trim()).filter(Boolean);
      const res = await api.post<CaptureCommitResponse>("/captures/commit", {
        capture_id: captureId || undefined,
        target_kind: preview.target_kind,
        title: preview.title.trim(),
        organization: preview.organization.trim(),
        role: preview.role.trim(),
        period: preview.period.trim(),
        highlights: cleanedHighlights,
        summary: preview.summary.trim(),
        raw_text: preview.raw_text_preview || "",
        url: preview.url || card.url || "",
        provider: preview.provider || card.provider || "capture",
      });
      setCommitted(true);
      setPreview(null);
      if (Array.isArray(res?.client_effects) && res.client_effects.length > 0) {
        onClientEffects?.(res.client_effects);
      } else {
        onClientEffects?.([{ type: "refresh_context" }]);
      }
      if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
        window.dispatchEvent(new Event("interview-context-changed"));
      }
      onMutated?.();
      setStatusMsg(
        copy(
          `已保存为${preview.target_kind === "jd" ? "岗位 JD" : "个人经历档案"}，可随时在上下文与模拟面试中使用。`,
          `Saved to workspace as ${preview.target_kind === "jd" ? "Target JD" : "Experience Profile"}.`,
        ),
      );
    } catch (err) {
      setErrorMsg(normalizeError(err).message || copy("保存失败，请检查内容后重试。", "Failed to commit capture."));
    } finally {
      setBusy(false);
    }
  }

  function updateHighlight(index: number, value: string) {
    setPreview((prev) => {
      if (!prev) return prev;
      const next = [...prev.highlights];
      next[index] = value;
      return { ...prev, highlights: next };
    });
  }

  function removeHighlight(index: number) {
    setPreview((prev) => {
      if (!prev) return prev;
      return { ...prev, highlights: prev.highlights.filter((_, idx) => idx !== index) };
    });
  }

  function addHighlight() {
    setPreview((prev) => {
      if (!prev) return prev;
      return { ...prev, highlights: [...prev.highlights, ""] };
    });
  }

  const allRepoUrls = repoChoices
    .map((r) => r.html_url || r.url || (r.full_name ? `https://github.com/${r.full_name}` : ""))
    .filter(Boolean);

  return (
    <section
      className={`cp-cfg-card cp-ingest-card cp-ingest-card--${effectiveStage}`}
      data-policy-card-kind="ingest_progress"
      data-ingest-stage={effectiveStage}
      role={effectiveStage === "failed" ? "alert" : "region"}
      aria-label={title}
    >
      <header className="cp-cfg-card__head">
        <div className="cp-cfg-card__title-wrap">
          <span className="cp-cfg-card__badge cp-ingest-card__badge">{stageBadge(effectiveStage, english)}</span>
          {card.platform_label ? <span className="cp-cfg-card__tag">{card.platform_label}</span> : null}
          <h4 className="cp-cfg-card__title">{title}</h4>
        </div>
        {navRoute ? (
          <Link to={navRoute} className="cp-cfg-card__link">
            {copy("管理本地设备", "Manage Devices")}
          </Link>
        ) : null}
      </header>

      {card.url ? <p className="cp-ingest-card__url">{card.url}</p> : null}
      {summary ? <p className="cp-cfg-card__summary">{summary}</p> : null}

      {card.focus_path || card.focus_ref ? (
        <div className="cp-ingest-card__focus">
          {card.focus_path ? <span>{copy(`聚焦路径：${card.focus_path}`, `Focus path: ${card.focus_path}`)}</span> : null}
          {card.focus_ref ? <span>{copy(`聚焦改动：${card.focus_ref}`, `Focus ref: ${card.focus_ref}`)}</span> : null}
        </div>
      ) : null}

      {effectiveStage === "awaiting_user_auth" && userCode ? (
        <div className="cp-ingest-card__auth-box">
          <div className="cp-ingest-card__code-row">
            <code className="cp-ingest-card__code" aria-label={copy("设备授权码", "Device user code")}>
              {userCode}
            </code>
            <button
              type="button"
              className="cp-cfg-card__ghost"
              disabled={disabled || busy}
              onClick={() => void handleCopyCode()}
            >
              {copied ? copy("已复制", "Copied") : copy("复制授权码", "Copy Code")}
            </button>
          </div>
          <div className="cp-cfg-card__actions">
            {safeAuthUri ? (
              <a
                href={safeAuthUri}
                target="_blank"
                rel="noopener noreferrer"
                className="cp-ingest-card__auth-link"
              >
                {copy("打开授权页", "Open Authorization Page")}
              </a>
            ) : null}
            {card.task_id ? (
              <button
                type="button"
                className="cp-cfg-card__ghost"
                disabled={disabled || busy}
                onClick={() => void handlePoll()}
              >
                {copy("我已完成授权，刷新进度", "Refresh Status")}
              </button>
            ) : null}
          </div>
        </div>
      ) : null}

      {repoChoices.length > 0 ? (
        <div className="cp-ingest-card__repos">
          <ul className="cp-cfg-card__repo-list">
            {repoChoices.map((repo) => {
              const targetUrl = repo.html_url || repo.url || `https://github.com/${repo.full_name}`;
              const rowDisabled = disabled || busy;
              return (
                <li
                  key={repo.full_name}
                  className={`cp-cfg-card__repo-item${rowDisabled ? "" : " is-clickable"}`}
                  onClick={() => {
                    if (!rowDisabled) void handlePickRepos([targetUrl]);
                  }}
                >
                  <div className="cp-ingest-card__repo-meta">
                    <strong>{repo.full_name}</strong>
                    {repo.language ? <span className="cp-cfg-card__tag">{repo.language}</span> : null}
                    {typeof repo.stars === "number" ? <span className="cp-cfg-card__tag">★ {repo.stars}</span> : null}
                    {repo.description ? <p>{repo.description}</p> : null}
                  </div>
                  <button
                    type="button"
                    className="cp-cfg-card__ghost"
                    disabled={rowDisabled}
                    onClick={(event) => {
                      event?.stopPropagation?.();
                      void handlePickRepos([targetUrl]);
                    }}
                  >
                    {copy(`导入 ${repo.full_name}`, `Import ${repo.full_name}`)}
                  </button>
                </li>
              );
            })}
          </ul>
          {allRepoUrls.length > 1 ? (
            <div className="cp-cfg-card__actions">
              <button
                type="button"
                className="cp-hitl-btn cp-hitl-btn--approve"
                disabled={disabled || busy}
                onClick={() => void handlePickRepos(allRepoUrls)}
              >
                {copy(`一键导入全部 Top ${allRepoUrls.length}`, `Import All Top ${allRepoUrls.length}`)}
              </button>
            </div>
          ) : null}
        </div>
      ) : null}

      {effectiveStage === "queued_offline" ? (
        <div className="cp-ingest-card__offline-box">
          <p className="cp-ingest-card__hint">
            {copy(
              "电脑已离线。可在「设置 → 本地设备」一键唤醒本机，或在该电脑终端运行 interviewbuddy up 后刷新任务状态。",
              "Your computer is offline. Click Wake This Computer in Settings → Devices, or run interviewbuddy up there and refresh the task status.",
            )}
          </p>
          {card.task_id ? (
            <div className="cp-cfg-card__actions">
              <button
                type="button"
                className="cp-cfg-card__ghost"
                data-testid="ingest-refresh-status-btn"
                disabled={disabled || busy}
                onClick={() => void handlePoll()}
              >
                {busy ? copy("刷新中…", "Refreshing…") : copy("刷新状态", "Refresh status")}
              </button>
            </div>
          ) : null}
        </div>
      ) : null}

      {stage === "login_wall" ? (
        <div className="cp-ingest-card__login-wall">
          <p className="cp-ingest-card__hint">
            {card.guidance_zh ||
              copy(
                "该页面受登录态保护，不要求第三方密码。请使用浏览器插件在已登录页一键抓取，或上传手机截图提取。",
                "Login-protected page. Use the browser extension on your logged-in tab or upload screenshots.",
              )}
          </p>
          <div className="cp-ingest-card__wall-actions">
            <button
              type="button"
              className="cp-hitl-btn cp-hitl-btn--approve"
              disabled={disabled || busy}
              onClick={() => void handleExtensionCapture()}
            >
              {copy("用浏览器插件一键抓取", "Capture with Browser Extension")}
            </button>
            <button
              type="button"
              className="cp-cfg-card__ghost"
              disabled={true}
              onClick={() => setShowExtGuide((v) => !v)}
            >
              {copy("扩展新装已冻结", "New extension installation frozen")}
            </button>
            <label className="cp-ingest-card__upload-label">
              <span>{copy("手机截图多图提取", "Upload Screenshots")}</span>
              <input
                type="file"
                accept="image/*"
                multiple
                disabled={disabled || busy}
                onChange={(e) => void handleScreenshotFiles(e.target.files)}
              />
            </label>
          </div>

          {showExtGuide ? (
            <div className="cp-ingest-card__guide">
              <p className="cp-ingest-card__hint">
                {copy(
                  "扩展新装与新配对已冻结。已有资料仍可读取和导出，请使用主动粘贴或截图导入。",
                  "New extension installation and pairing are frozen. Existing materials remain readable and exportable; use pasted text or screenshots.",
                )}
              </p>
              <div className="cp-ingest-card__guide-row">
                <input
                  type="text"
                  className="cp-ingest-card__input"
                  aria-label={copy("浏览器插件 ID", "Browser Extension ID")}
                  placeholder={copy("输入 Chrome/Edge 插件 ID", "Enter Extension ID")}
                  value={extIdInput}
                  disabled={disabled || busy}
                  onChange={(e) => setExtIdInput(e.target.value)}
                />
                <button
                  type="button"
                  className="cp-cfg-card__ghost"
                  disabled={disabled || busy}
                  onClick={handleSaveExtensionId}
                >
                  {copy("保存插件 ID", "Save ID")}
                </button>
                <button
                  type="button"
                  className="cp-cfg-card__ghost"
                  disabled={disabled || busy}
                  onClick={() => void handleGeneratePairCode()}
                >
                  {copy("获取配对码", "Get Pairing Code")}
                </button>
              </div>
              {pairCode ? (
                <div className="cp-ingest-card__code-row">
                  <code className="cp-ingest-card__code" aria-label={copy("扩展配对码", "Extension pairing code")}>
                    {pairCode}
                  </code>
                </div>
              ) : null}
            </div>
          ) : null}

          {preview ? (
            <div className="cp-ingest-card__preview" aria-label={copy("可编辑抓取预览", "Editable Capture Preview")}>
              <div className="cp-ingest-card__preview-grid">
                <label className="cp-ingest-card__field">
                  <span>{copy("保存类型", "Target Kind")}</span>
                  <select
                    className="cp-ingest-card__input"
                    aria-label={copy("保存类型", "Target Kind")}
                    value={preview.target_kind}
                    disabled={disabled || busy}
                    onChange={(e) =>
                      setPreview((prev) =>
                        prev
                          ? { ...prev, target_kind: e.target.value === "jd" ? "jd" : "profile_experience" }
                          : prev,
                      )
                    }
                  >
                    <option value="profile_experience">{copy("个人经历档案", "Profile Experience")}</option>
                    <option value="jd">{copy("目标岗位 JD", "Target JD")}</option>
                  </select>
                </label>
                <label className="cp-ingest-card__field">
                  <span>{copy("标题", "Title")}</span>
                  <input
                    type="text"
                    className="cp-ingest-card__input"
                    aria-label={copy("预览标题", "Preview Title")}
                    value={preview.title}
                    disabled={disabled || busy}
                    onChange={(e) =>
                      setPreview((prev) => (prev ? { ...prev, title: e.target.value } : prev))
                    }
                  />
                </label>
                <label className="cp-ingest-card__field">
                  <span>{copy("公司 / 组织", "Organization")}</span>
                  <input
                    type="text"
                    className="cp-ingest-card__input"
                    aria-label={copy("公司或组织", "Organization")}
                    value={preview.organization}
                    disabled={disabled || busy}
                    onChange={(e) =>
                      setPreview((prev) => (prev ? { ...prev, organization: e.target.value } : prev))
                    }
                  />
                </label>
                <label className="cp-ingest-card__field">
                  <span>{copy("岗位 / 角色", "Role")}</span>
                  <input
                    type="text"
                    className="cp-ingest-card__input"
                    aria-label={copy("岗位或角色", "Role")}
                    value={preview.role}
                    disabled={disabled || busy}
                    onChange={(e) =>
                      setPreview((prev) => (prev ? { ...prev, role: e.target.value } : prev))
                    }
                  />
                </label>
                <label className="cp-ingest-card__field">
                  <span>{copy("时间段", "Period")}</span>
                  <input
                    type="text"
                    className="cp-ingest-card__input"
                    aria-label={copy("时间段", "Period")}
                    value={preview.period}
                    disabled={disabled || busy}
                    onChange={(e) =>
                      setPreview((prev) => (prev ? { ...prev, period: e.target.value } : prev))
                    }
                  />
                </label>
              </div>

              <label className="cp-ingest-card__field">
                <span>{copy("核心摘要", "Summary")}</span>
                <textarea
                  className="cp-ingest-card__textarea"
                  aria-label={copy("核心摘要", "Summary")}
                  rows={2}
                  value={preview.summary}
                  disabled={disabled || busy}
                  onChange={(e) =>
                    setPreview((prev) => (prev ? { ...prev, summary: e.target.value } : prev))
                  }
                />
              </label>

              <div className="cp-ingest-card__highlights">
                <div className="cp-ingest-card__highlights-head">
                  <span>{copy(`要点明细（${preview.highlights.length} 条，可删改）`, `Highlights (${preview.highlights.length})`)}</span>
                  <button
                    type="button"
                    className="cp-cfg-card__ghost"
                    disabled={disabled || busy}
                    onClick={addHighlight}
                  >
                    {copy("+ 添加要点", "+ Add Item")}
                  </button>
                </div>
                <ul className="cp-ingest-card__highlight-list">
                  {preview.highlights.map((item, idx) => (
                    <li key={idx} className="cp-ingest-card__highlight-item">
                      <input
                        type="text"
                        className="cp-ingest-card__input"
                        aria-label={copy(`要点 ${idx + 1}`, `Highlight ${idx + 1}`)}
                        value={item}
                        disabled={disabled || busy}
                        onChange={(e) => updateHighlight(idx, e.target.value)}
                      />
                      <button
                        type="button"
                        className="cp-cfg-card__ghost cp-ingest-card__delete-item"
                        aria-label={copy(`删除要点 ${idx + 1}`, `Delete item ${idx + 1}`)}
                        disabled={disabled || busy}
                        onClick={() => removeHighlight(idx)}
                      >
                        {copy("删除", "Delete")}
                      </button>
                    </li>
                  ))}
                </ul>
              </div>

              <div className="cp-cfg-card__actions">
                <button
                  type="button"
                  className="cp-hitl-btn cp-hitl-btn--approve"
                  disabled={disabled || busy}
                  onClick={() => void handleCommitPreview()}
                >
                  {copy("确认保存到个人资料库", "Save to Library")}
                </button>
                <button
                  type="button"
                  className="cp-cfg-card__ghost"
                  disabled={disabled || busy}
                  onClick={() => setPreview(null)}
                >
                  {copy("丢弃预览", "Discard")}
                </button>
              </div>
            </div>
          ) : null}

          {committed ? (
            <p className="cp-ingest-card__hint">
              {copy("已脱敏保存至个人资料库，可在上下文面板随时查看。", "Saved cleanly to your library.")}
            </p>
          ) : null}
        </div>
      ) : null}

      {polledStatus && !polledError && !statusMsg ? (
        <p className="cp-cfg-card__status" role="status" data-testid="ingest-polled-status">
          {polledStatusLabel(polledStatus, english)}
          {polledMessage ? `：${polledMessage}` : ""}
        </p>
      ) : null}
      {statusMsg ? (
        <p className="cp-cfg-card__status" role="status" data-testid="ingest-polled-status">
          {statusMsg}
        </p>
      ) : null}
      {errorMsg ? (
        <p className="cp-cfg-card__error" role="alert">
          {errorMsg}
        </p>
      ) : null}
    </section>
  );
}
