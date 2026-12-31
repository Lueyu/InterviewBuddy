import { useMemo } from "react";
import { Check, Copy, Search } from "lucide-react";
import { Link } from "react-router-dom";
import { UnifiedProse } from "../kit/UnifiedProse";
import type { Message } from "./model";
import { useSmoothStreamText } from "./smoothStreamPacer";
import { useStreamLiveSnapshot } from "./streamLiveStore";
import { mergeStreamIntoMessage, type useConversation } from "./useConversation";

interface SideQuestionMessageProps {
  message: Message;
  liveStreamStore?: ReturnType<typeof useConversation>["liveStreamStore"];
  english: boolean;
  copiedId: number | null;
  onCopy: (id: number, text: string) => void;
  onRetry: (id: number) => void;
}

export function SideQuestionMessage({
  message,
  liveStreamStore,
  english,
  copiedId,
  onCopy,
  onRetry,
}: SideQuestionMessageProps) {
  const copy = (zh: string, en: string) => (english ? en : zh);
  const live = useStreamLiveSnapshot(message.status === "generating" ? liveStreamStore : undefined);
  const effective = mergeStreamIntoMessage(message, live);
  const isStreaming = effective.status === "generating";
  const rawText = (effective.content || "").trim();
  const { text: displayText, isAnimating, canAnimate } = useSmoothStreamText(
    effective.content || "",
    isStreaming,
    `side:${effective.id}:${effective.attempt}`,
  );

  const toolParts = useMemo(
    () => (effective.parts ?? effective.process_timeline ?? []).filter((p) => p.kind === "tool"),
    [effective.parts, effective.process_timeline],
  );
  const visibleSources = useMemo(
    () => (effective.sources ?? []).filter((s) => s.kind !== "scope_gap"),
    [effective.sources],
  );
  const isFailed = effective.status === "failed" || effective.status === "interrupted";
  const needsModelLink =
    isFailed &&
    (effective.trace?.error_kind === "unavailable" ||
      effective.error_detail?.action?.type === "open_model_settings" ||
      /未配置|模型|model|api\s*key|unavailable/i.test(
        `${effective.error_detail?.message || ""} ${effective.error || ""}`,
      ));

  return (
    <article className="cp-sq-msg is-assistant" data-testid={`side-msg-${effective.id}`}>
      {(isStreaming && toolParts.length > 0) || (!isStreaming && visibleSources.length > 0) ? (
        <details className="cp-sq-retrieval-pill" data-testid="side-retrieval-disclosure">
          <summary>
            <Search size={12} aria-hidden="true" />
            <span>
              {isStreaming
                ? copy("检索相关资料 · 生成中…", "Searching references · Generating…")
                : copy(
                    `已查阅资料 · ${visibleSources.length} 条相关记录 ▾`,
                    `References · ${visibleSources.length} ▾`,
                  )}
            </span>
          </summary>
          {visibleSources.length > 0 ? (
            <ul className="cp-sq-source-list">
              {visibleSources.slice(0, 6).map((s, idx) => (
                <li key={`${s.kind}:${s.id}:${idx}`}>{s.label || s.kind}</li>
              ))}
            </ul>
          ) : null}
        </details>
      ) : null}

      {isStreaming && !rawText ? (
        <p className="cp-sq-thinking-line" role="status">
          {copy("思考整理中…", "Thinking…")}
        </p>
      ) : null}

      {displayText ? (
        <div className="cp-sq-prose">
          <UnifiedProse
            text={displayText}
            streaming={isAnimating}
            fadeTokens={isAnimating && canAnimate}
            allowLinks="internal"
          />
        </div>
      ) : null}

      {isFailed ? (
        <div className="cp-sq-error-box" role="alert" data-testid="side-reply-error">
          <p className="cp-sq-error-title">
            {needsModelLink
              ? copy("尚未配置可用的对话模型", "No available chat model configured")
              : effective.status === "interrupted"
                ? copy("回复已停止", "Reply stopped")
                : copy("本次追问未能完成", "Side question could not finish")}
          </p>
          <p className="cp-sq-error-desc">
            {effective.error_detail?.message ||
              effective.error ||
              copy(
                "你的划词和问题已保留，可配置模型后直接重试。",
                "Your selection and question are preserved; configure a model or retry.",
              )}
          </p>
          <div className="cp-sq-error-actions">
            {needsModelLink ? (
              <Link to="/settings?tab=models" className="cp-sq-btn-primary">
                {copy("去配置模型", "Configure model")}
              </Link>
            ) : null}
            <button
              type="button"
              className="cp-sq-btn-secondary"
              data-testid="side-reply-retry-btn"
              onClick={() => onRetry(effective.id)}
            >
              {copy("重试这条追问", "Retry")}
            </button>
          </div>
        </div>
      ) : null}

      {!isStreaming && rawText ? (
        <div className="cp-sq-msg-footer">
          <button
            type="button"
            className="cp-sq-copy-btn"
            onClick={() => onCopy(effective.id, rawText)}
          >
            {copiedId === effective.id ? <Check size={12} /> : <Copy size={12} />}
            <span>
              {copiedId === effective.id ? copy("已复制", "Copied") : copy("复制", "Copy")}
            </span>
          </button>
        </div>
      ) : null}
    </article>
  );
}
