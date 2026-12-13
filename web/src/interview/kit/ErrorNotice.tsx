import { useEffect, useId, useRef, useState } from "react";
import { Link, useInRouterContext } from "react-router-dom";
import {
  normalizeError,
  type ErrorAction,
  type StructuredError,
  type ValidationFieldError,
} from "../../api/client";
import { useLocale } from "../../i18n";
import { Icon } from "./Icon";
import { TactileButton } from "./TactileControls";

export type ErrorLike = StructuredError | Error | string | null | undefined;

type ErrorNoticeProps = {
  error: ErrorLike;
  onRetry?: () => void;
  onAction?: (action: ErrorAction, error: StructuredError) => void;
  compact?: boolean;
  className?: string;
};

type DetailRow = {
  key: string;
  label: string;
  value: string;
  mono?: boolean;
};

const FOCUSABLE_SELECTOR =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

function categoryLabel(category: string, english: boolean): string {
  const map: Record<string, [string, string]> = {
    billing: ["模型调用策略", "Model Policy"],
    llm: ["模型连接与调用", "Model Connection"],
    llm_upstream: ["模型上游服务", "LLM Upstream"],
    model_config: ["模型配置", "Model Config"],
    outbound: ["出站安全策略", "Outbound Policy"],
    security: ["密钥与安全", "Security & Credentials"],
    rate_limit: ["频率限制", "Rate Limit"],
    validation: ["参数校验", "Validation"],
    auth: ["身份认证", "Authentication"],
    network: ["网络连接", "Network"],
    client: ["请求错误", "Request Error"],
    system: ["系统服务", "System Service"],
  };
  const pair = map[category];
  return pair ? (english ? pair[1] : pair[0]) : category;
}

function buildDetailRows(err: StructuredError, english: boolean): DetailRow[] {
  const rows: DetailRow[] = [];
  const d = err.details || {};
  const push = (key: string, zh: string, en: string, value: unknown, mono = true) => {
    if (value === undefined || value === null || value === "") return;
    rows.push({
      key,
      label: english ? en : zh,
      value: String(value),
      mono,
    });
  };
  push("code", "错误码", "Error code", err.code);
  if (err.status > 0) {
    push("status", "HTTP 状态", "HTTP status", err.status);
  }
  push("category", "错误分类", "Category", categoryLabel(err.category, english), false);
  push("request_id", "请求 ID", "Request ID", err.request_id);
  push("provider", "服务商", "Provider", d.provider);
  push("model", "模型名称", "Model", d.model);
  push("base_url", "接口地址", "API base URL", d.base_url);
  push(
    "phase",
    "发生阶段",
    "Phase",
    d.phase === "admission"
      ? english
        ? "admission (before network)"
        : "准入阶段（联网前）"
      : d.phase === "settlement"
        ? english
          ? "settlement (after admission)"
          : "结算阶段（已准入）"
        : d.phase,
    false,
  );
  push("upstream_status", "上游状态码", "Upstream HTTP status", d.upstream_status);
  push("upstream_code", "上游错误码", "Upstream code", d.upstream_code);
  push("upstream_type", "上游错误类型", "Upstream type", d.upstream_type);
  push("upstream_message", "上游错误摘要", "Upstream summary", d.upstream_message, false);
  push("upstream_request_id", "上游请求 ID", "Upstream request ID", d.upstream_request_id);
  push("quota_category", "限流类别", "Quota category", d.quota_category);
  push("stream_error", "流式中断原因", "Stream failure", d.stream_error);
  push("active_count", "当前运行任务数", "Active tasks", d.active_count);
  push("max_concurrent", "并发上限", "Concurrency limit", d.max_concurrent);
  if (d.completed_count !== undefined && d.target_count !== undefined) {
    push(
      "completed_ratio",
      "已完成题数",
      "Completed questions",
      `${d.completed_count} / ${d.target_count}`,
    );
  }
  if (typeof d.timeout_seconds === "number" && d.timeout_seconds > 0) {
    push(
      "timeout_seconds",
      "动态超时上限",
      "Adaptive timeout",
      english ? `${d.timeout_seconds}s` : `${d.timeout_seconds} 秒`,
      false,
    );
  }
  push("env_var", "相关环境变量", "Environment variable", d.env_var);
  if (typeof err.retry_after === "number" && err.retry_after > 0) {
    push(
      "retry_after",
      "建议重试等待",
      "Retry after",
      english ? `${err.retry_after}s` : `${err.retry_after} 秒`,
      false,
    );
  }
  return rows;
}

function formatDiagnosticsPayload(err: StructuredError): string {
  return JSON.stringify(
    {
      code: err.code,
      category: err.category,
      status: err.status || undefined,
      title: err.title,
      message: err.message,
      hint: err.hint || undefined,
      retry_after: err.retry_after ?? undefined,
      request_id: err.request_id ?? undefined,
      details: Object.keys(err.details || {}).length > 0 ? err.details : undefined,
    },
    null,
    2,
  );
}

function getValidationFields(err: StructuredError): ValidationFieldError[] {
  const raw = err.details?.fields;
  if (!Array.isArray(raw)) return [];
  return raw.filter(
    (item): item is ValidationFieldError =>
      Boolean(item) &&
      typeof item === "object" &&
      typeof (item as ValidationFieldError).field === "string" &&
      typeof (item as ValidationFieldError).message === "string",
  );
}

async function copyText(text: string): Promise<boolean> {
  try {
    if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fallback below
  }
  try {
    if (typeof document !== "undefined") {
      const el = document.createElement("textarea");
      el.value = text;
      el.setAttribute("readonly", "true");
      el.style.position = "fixed";
      el.style.opacity = "0";
      document.body.appendChild(el);
      el.select();
      const ok = document.execCommand("copy");
      document.body.removeChild(el);
      return ok;
    }
  } catch {
    return false;
  }
  return false;
}

export function ErrorDetailModal({
  open,
  error,
  onClose,
  onRetry,
  onAction,
}: {
  open: boolean;
  error: StructuredError | null;
  onClose: () => void;
  onRetry?: () => void;
  onAction?: (action: ErrorAction, error: StructuredError) => void;
}) {
  const english = useLocale() === "en";
  const inRouter = useInRouterContext();
  const safeId = useId().replace(/[^a-zA-Z0-9_-]/g, "");
  const titleId = `cp-err-title-${safeId}`;
  const panelRef = useRef<HTMLDivElement | null>(null);
  const backdropPointerDownRef = useRef(false);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!open) {
      setCopied(false);
      return;
    }
    const prevFocused =
      typeof document !== "undefined"
        ? (document.activeElement as { focus?: () => void } | null)
        : null;
    const panel = panelRef.current;
    const focusables =
      panel && typeof panel.querySelectorAll === "function"
        ? Array.from(panel.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR))
        : [];
    if (focusables.length > 0) focusables[0].focus?.();
    else panel?.focus?.();

    const handleKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") {
        if (event.defaultPrevented || event.isComposing) return;
        event.preventDefault?.();
        onCloseRef.current();
      }
    };
    if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
      window.addEventListener("keydown", handleKeyDown);
      return () => {
        window.removeEventListener?.("keydown", handleKeyDown);
        prevFocused?.focus?.();
      };
    }
    return () => prevFocused?.focus?.();
  }, [open]);

  if (!open || !error) return null;

  const rows = buildDetailRows(error, english);
  const fields = getValidationFields(error);
  const action = error.action;

  async function handleCopy() {
    if (!error) return;
    const ok = await copyText(formatDiagnosticsPayload(error));
    if (ok) {
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    }
  }

  function renderModalAction() {
    if (!error) return null;
    if (action?.type === "retry") {
      if (!onRetry) return null;
      return (
        <TactileButton
          variant="primary"
          size="sm"
          onClick={() => {
            onClose();
            onRetry();
          }}
        >
          {action.label}
        </TactileButton>
      );
    }
    if (action?.type === "open_model_settings" && !onAction) {
      return inRouter ? (
        <Link
          to="/settings?focus=llm"
          className="cp-btn cp-btn--primary cp-btn--sm"
          onClick={onClose}
        >
          {action.label}
        </Link>
      ) : (
        <a href="/settings?focus=llm" className="cp-btn cp-btn--primary cp-btn--sm" onClick={onClose}>
          {action.label}
        </a>
      );
    }
    if (action && onAction) {
      return (
        <TactileButton
          variant="primary"
          size="sm"
          onClick={() => {
            onClose();
            onAction(action, error);
          }}
        >
          {action.label}
        </TactileButton>
      );
    }
    if (error.retryable && onRetry) {
      return (
        <TactileButton
          variant="primary"
          size="sm"
          onClick={() => {
            onClose();
            onRetry();
          }}
        >
          {english ? "Retry" : "重试"}
        </TactileButton>
      );
    }
    return null;
  }

  return (
    <div
      className="cp-dialog-backdrop"
      onMouseDown={(event) => {
        backdropPointerDownRef.current = event.target === event.currentTarget;
      }}
      onClick={(event) => {
        const shouldClose = backdropPointerDownRef.current && event.target === event.currentTarget;
        backdropPointerDownRef.current = false;
        if (shouldClose) onClose();
      }}
    >
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        className="cp-dialog-panel cp-error-modal"
        data-testid="error-detail-modal"
        onClick={(event) => event.stopPropagation?.()}
      >
        <div className="cp-dialog-header">
          <div className="cp-error-modal-title-wrap">
            <span className="cp-error-modal-icon" aria-hidden="true">
              <Icon name="alert" size={18} />
            </span>
            <div>
              <h2 id={titleId} className="cp-dialog-title">
                {error.title}
              </h2>
              <div className="cp-error-modal-badges">
                <code className="cp-error-code-badge" data-testid="error-detail-code">
                  {error.code}
                </code>
                {error.status > 0 && (
                  <span className="cp-error-status-chip cp-tabular">{`HTTP ${error.status}`}</span>
                )}
              </div>
            </div>
          </div>
          <button
            type="button"
            className="cp-dialog-close"
            aria-label={english ? "Close dialog" : "关闭对话框"}
            onClick={onClose}
          >
            <Icon name="close" size={16} />
          </button>
        </div>

        <p className="cp-error-modal-message">{error.message}</p>

        {error.hint && (
          <div className="cp-error-modal-hint">
            <span className="cp-error-modal-section-label">
              {english ? "Suggested fix" : "排查与修复建议"}
            </span>
            <p>{error.hint}</p>
          </div>
        )}

        {fields.length > 0 && (
          <div className="cp-error-modal-section">
            <span className="cp-error-modal-section-label">
              {english ? "Invalid fields" : "校验未通过字段"}
            </span>
            <ul className="cp-error-field-list">
              {fields.map((item, idx) => (
                <li key={`${item.field}-${idx}`}>
                  <code>{item.field}</code>
                  <span>{item.message}</span>
                </li>
              ))}
            </ul>
          </div>
        )}

        {rows.length > 0 && (
          <div className="cp-error-modal-section">
            <span className="cp-error-modal-section-label">
              {english ? "Diagnostic details" : "技术诊断信息"}
            </span>
            <dl className="cp-error-kv-list">
              {rows.map((row) => (
                <div key={row.key} className="cp-error-kv-row">
                  <dt>{row.label}</dt>
                  <dd className={row.mono ? "cp-error-mono" : undefined}>{row.value}</dd>
                </div>
              ))}
            </dl>
          </div>
        )}

        <div className="cp-dialog-actions cp-error-modal-actions">
          <button
            type="button"
            className="cp-btn cp-btn--secondary cp-btn--sm"
            data-testid="error-copy-btn"
            onClick={() => void handleCopy()}
          >
            <span className="cp-btn-icon" aria-hidden="true">
              <Icon name={copied ? "check" : "clipboard"} size={14} />
            </span>
            <span>
              {copied
                ? english
                  ? "Copied"
                  : "已复制诊断信息"
                : english
                  ? "Copy diagnostics"
                  : "复制诊断信息"}
            </span>
          </button>
          <div className="cp-error-modal-actions-right">
            {renderModalAction()}
            <TactileButton variant="ghost" size="sm" onClick={onClose}>
              {english ? "Close" : "关闭"}
            </TactileButton>
          </div>
        </div>
      </div>
    </div>
  );
}

/** Minimalist inline error banner with direct action + "View details" diagnostic modal (D5). */
export function ErrorNotice({
  error,
  onRetry,
  onAction,
  compact = false,
  className = "",
}: ErrorNoticeProps) {
  const english = useLocale() === "en";
  const inRouter = useInRouterContext();
  const [modalOpen, setModalOpen] = useState(false);

  if (!error) return null;
  const normalized = normalizeError(error);
  const action = normalized.action;

  const hasDetailPayload =
    Boolean(normalized.code && normalized.code !== "CLIENT_ERROR") ||
    Boolean(normalized.hint) ||
    Boolean(normalized.request_id) ||
    normalized.status > 0 ||
    Object.keys(normalized.details || {}).length > 0;

  function renderPrimaryAction() {
    if (action?.type === "retry") {
      if (!onRetry) return null;
      return (
        <button
          type="button"
          className="cp-error-notice-action is-primary"
          onClick={onRetry}
        >
          {action.label}
        </button>
      );
    }
    if (action?.type === "open_model_settings" && !onAction) {
      return inRouter ? (
        <Link to="/settings?focus=llm" className="cp-error-notice-action is-primary">
          {action.label}
        </Link>
      ) : (
        <a href="/settings?focus=llm" className="cp-error-notice-action is-primary">
          {action.label}
        </a>
      );
    }
    if (action && onAction) {
      return (
        <button
          type="button"
          className="cp-error-notice-action is-primary"
          data-testid={`error-action-${action.type}`}
          onClick={() => onAction(action, normalized)}
        >
          {action.label}
        </button>
      );
    }
    if (normalized.retryable && onRetry) {
      return (
        <button type="button" className="cp-error-notice-action is-primary" onClick={onRetry}>
          {english ? "Retry" : "重试"}
        </button>
      );
    }
    return null;
  }

  return (
    <>
      <div
        data-error-code={normalized.code}
        className={`cp-error-notice${compact ? " is-compact" : ""}${className ? ` ${className}` : ""}`}
      >
        <span className="cp-error-notice-icon" aria-hidden="true">
          <Icon name="alert" size={16} />
        </span>
        <span role="alert" className="cp-error-notice-message">
          {normalized.message}
        </span>
        <div className="cp-error-notice-controls">
          {renderPrimaryAction()}
          {hasDetailPayload && (
            <button
              type="button"
              className="cp-error-notice-action"
              data-testid="error-details-trigger"
              onClick={() => setModalOpen(true)}
            >
              {english ? "Details" : "查看详情"}
            </button>
          )}
        </div>
      </div>
      <ErrorDetailModal
        open={modalOpen}
        error={normalized}
        onClose={() => setModalOpen(false)}
        onRetry={onRetry}
        onAction={onAction}
      />
    </>
  );
}
