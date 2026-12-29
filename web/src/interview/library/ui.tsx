import { useCallback, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { api, normalizeError, type StructuredError } from "../../api/client";
import { sanitizeReviewAnswer } from "../../lib/sanitizeReviewAnswer";
import {
  invalidateLibraryResource,
  useAppQuery,
  useOptionalQueryClient,
} from "../../query/client";
import { queryKeys } from "../../query/keys";
import { ErrorNotice, type ErrorLike } from "../kit/ErrorNotice";
import { SkeletonRows } from "../kit/MotionFeedback";
import { UnifiedProse } from "../kit/UnifiedProse";
import { Icon as AppIcon } from "../kit/Icon";
import arrow from "./assets/arrow.svg";
import bookmark from "./assets/bookmark.svg";
import chart from "./assets/chart.svg";
import chevron from "./assets/chevron.svg";
import filter from "./assets/filter.svg";
import history from "./assets/history.svg";
import materials from "./assets/materials.svg";
import memory from "./assets/memory.svg";
import notes from "./assets/notes.svg";
import paperclip from "./assets/paperclip.svg";
import podcasts from "./assets/podcasts.svg";
import projects from "./assets/projects.svg";
import questions from "./assets/questions.svg";
import sparkles from "./assets/sparkles.svg";
import "./library.css";

const icons = {
  arrow,
  bookmark,
  chart,
  chevron,
  filter,
  history,
  materials,
  memory,
  notes,
  paperclip,
  podcasts,
  projects,
  questions,
  sparkles,
};
export type IconName = keyof typeof icons;
export type Items<T> = { items: T[] };

export function Icon({ name, tile = false }: { name: IconName; tile?: boolean }) {
  const icon = <img src={icons[name]} alt="" width={16} height={16} className="ial-icon" />;
  return tile ? <span className={`ial-icon-tile ial-icon-${name}`}>{icon}</span> : icon;
}

export function ButtonLink({
  to,
  children,
  primary = false,
}: {
  to: string;
  children: ReactNode;
  primary?: boolean;
}) {
  return (
    <Link className={primary ? "ial-button ial-primary" : "ial-button"} to={to}>
      {children}
    </Link>
  );
}

export function PageTitle({
  title,
  intro,
  children,
}: {
  title: string;
  intro?: string;
  children?: ReactNode;
}) {
  return (
    <header className="ial-head">
      <div>
        <h1>{title}</h1>
        {intro && <p>{intro}</p>}
      </div>
      {children}
    </header>
  );
}

export function Row({
  icon,
  title,
  subtitle,
  status,
  href,
  hrefActionLabel,
  onActivate,
  children,
}: {
  icon: IconName;
  title: ReactNode;
  subtitle?: ReactNode;
  status?: ReactNode;
  href?: string;
  hrefActionLabel?: string;
  onActivate?: (target?: HTMLElement | null) => void;
  children?: ReactNode;
}) {
  if (href && !children) {
    return (
      <li className="ial-row ial-row-clickable">
        <Link className="ial-row-link" to={href}>
          <Icon name={icon} tile />
          <div className="ial-row-text">
            <strong>{title}</strong>
            {subtitle && <small>{subtitle}</small>}
          </div>
          {status && <small className="ial-row-status">{status}</small>}
          {hrefActionLabel && (
            <span className="ial-button" aria-hidden="true">
              {hrefActionLabel}
            </span>
          )}
        </Link>
      </li>
    );
  }
  const body = (
    <>
      <Icon name={icon} tile />
      <div className="ial-row-text">
        <strong>{title}</strong>
        {subtitle && <small>{subtitle}</small>}
      </div>
      {status && <small className="ial-row-status">{status}</small>}
    </>
  );
  return (
    <li className={`ial-row${onActivate ? " ial-row-clickable" : ""}`}>
      {onActivate ? (
        <div
          className="ial-row-trigger"
          role="button"
          tabIndex={0}
          onClick={(event) => onActivate(event.currentTarget)}
          onKeyDown={(event) => {
            if (event.key === "Enter" || event.key === " ") {
              event.preventDefault();
              onActivate(event.currentTarget);
            }
          }}
        >
          {body}
        </div>
      ) : (
        body
      )}
      {children && (
        <div
          className="ial-actions"
          onClick={onActivate ? (event) => event?.stopPropagation?.() : undefined}
        >
          {children}
        </div>
      )}
    </li>
  );
}

export function Search({
  value,
  onChange,
  placeholder = "搜索",
  label = placeholder,
}: {
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  label?: string;
}) {
  return (
    <label className="ial-search">
      <AppIcon name="search" size={16} className="ial-icon" />
      <input
        type="search"
        aria-label={label}
        title={label}
        placeholder={placeholder}
        value={value}
        onChange={(event) => onChange(event.target.value)}
      />
    </label>
  );
}

export function QueryState({
  loading,
  error,
  errorDetail,
  retry,
  empty,
  inlineDetails,
  loadingLabel = "正在读取…",
}: {
  loading?: boolean;
  error?: ErrorLike;
  errorDetail?: StructuredError | null;
  retry?: () => void;
  empty?: string;
  inlineDetails?: boolean;
  loadingLabel?: string;
}) {
  if (errorDetail || error)
    return (
      <div className="ial-state">
        <ErrorNotice
          error={errorDetail ?? error}
          compact
          inlineDetails={inlineDetails}
          onRetry={retry}
        />
      </div>
    );
  if (loading)
    return (
      <div className="ial-state">
        <SkeletonRows rows={4} label={loadingLabel} />
      </div>
    );
  return empty ? <p className="ial-state">{empty}</p> : null;
}

const HTML_BLOCK_OR_FORMAT_RE =
  /<(?:p|div|h[1-6]|ul|ol|li|pre|table|thead|tbody|tr|td|th|blockquote|section|article|br|hr|strong|em|dl|dt|dd)\b[^>]*>/i;

function looksLikeHtml(value: string): boolean {
  return HTML_BLOCK_OR_FORMAT_RE.test(value);
}

export function Reference({
  html,
  markdown,
  allowLinks = false,
}: {
  html?: string;
  markdown?: string;
  allowLinks?: boolean;
}) {
  if (markdown && markdown.trim()) {
    return <UnifiedProse text={markdown} allowLinks={allowLinks} />;
  }
  const raw = html ?? "";
  if (!raw.trim()) return null;
  if (!looksLikeHtml(raw)) {
    return <UnifiedProse text={raw} allowLinks={allowLinks} />;
  }
  const safeMarkup =
    typeof document === "undefined" || typeof document.createElement !== "function"
      ? raw.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      : sanitizeReviewAnswer(raw).replace(/\s+href="[^"]*"/gi, "");
  return <div className="cp-prose ial-prose" dangerouslySetInnerHTML={{ __html: safeMarkup }} />;
}

function canonicalResourceKey(path: string | null) {
  if (!path) return queryKeys.resource("__disabled__");
  if (path === "/memory") return queryKeys.memoryList();
  if (path === "/bank/interview-sets") return queryKeys.interviewSets();
  return queryKeys.resource(path);
}

export function useRead<T>(path: string | null, interval: number | ((data?: T) => number | false) = 0) {
  const queryClient = useOptionalQueryClient();
  const query = useAppQuery<T>({
    queryKey: canonicalResourceKey(path),
    queryFn: ({ signal }) => api.get<T>(path!, signal),
    enabled: Boolean(path),
    refetchInterval: typeof interval === "function"
      ? (query) => interval(query.state.data)
      : interval > 0 ? interval : false,
  });

  const { refetch } = query;
  const reload = useCallback(() => {
    if (path) {
      invalidateLibraryResource(queryClient, path);
      void refetch({ cancelRefetch: false });
    }
  }, [path, queryClient, refetch]);

  if (!path) {
    return {
      data: undefined as T | undefined,
      error: undefined as string | undefined,
      errorDetail: undefined as StructuredError | null | undefined,
      loading: false,
      reload,
    };
  }

  const errMsg = query.error ? errorText(query.error) : undefined;
  const errDetail = query.error ? normalizeError(query.error, errMsg) : undefined;

  return {
    data: query.data,
    error: errMsg,
    errorDetail: errDetail,
    loading: query.isPending,
    reload,
  };
}

export function useAction() {
  const lock = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [errorDetail, setErrorDetail] = useState<StructuredError | null>(null);
  async function run(action: () => Promise<void>) {
    if (lock.current) return;
    lock.current = true;
    setBusy(true);
    setError("");
    setErrorDetail(null);
    try {
      await action();
    } catch (error) {
      setError(errorText(error));
      setErrorDetail(normalizeError(error, errorText(error)));
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  return { busy, error, errorDetail, run };
}

export function errorText(error: unknown) {
  return error instanceof Error ? error.message : "请求失败，请重试。";
}

export function dateText(value?: string | null) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleDateString("zh-CN");
}

export function matches(query: string, ...values: (string | undefined | null)[]) {
  const term = query.trim().toLocaleLowerCase();
  return values.some((value) => value?.toLocaleLowerCase().includes(term));
}

export function chatLink(_legacySkill: string, topic?: string) {
  const params = new URLSearchParams();
  if (topic) params.set("topic", topic);
  const query = params.toString();
  return query ? "/chat?" + query : "/chat";
}

export function chatPromptLink(
  prompt: string,
  opts?: { projectId?: number | null; importId?: number | null },
) {
  const trimmed = prompt.trim();
  const params = new URLSearchParams();
  if (trimmed) params.set("prompt", trimmed);
  if (opts?.projectId != null && opts.projectId > 0) params.set("project_id", String(opts.projectId));
  if (opts?.importId != null && opts.importId > 0) params.set("import_id", String(opts.importId));
  const qs = params.toString();
  return qs ? "/chat?" + qs : "/chat";
}

export function examLink(topic?: string) {
  return topic ? "/exam?" + new URLSearchParams({ topic }) : "/exam";
}

/** The detail panel follows the entire list. Return to the invoking row after it unmounts. */
export function usePanelOrigin() {
  const origin = useRef<HTMLElement | null>(null);
  function restore() {
    const button = origin.current;
    origin.current = null;
    if (!button?.isConnected) return;
    requestAnimationFrame(() => {
      if (!button.isConnected) return;
      button.focus({ preventScroll: true });
      button.scrollIntoView({ block: "center", behavior: "instant" });
    });
  }
  return { origin, restore };
}

export function reveal(element: HTMLElement | null) {
  if (!element) return;
  const bounds = element.getBoundingClientRect();
  if (bounds.top < 0 || bounds.top > window.innerHeight - 100) {
    element.scrollIntoView({ block: "start" });
  }
}
