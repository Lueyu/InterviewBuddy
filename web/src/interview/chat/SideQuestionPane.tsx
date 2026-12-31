import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ArrowUp, ArrowUpRight, ChevronDown, GitBranch, Lock, Square, Trash2, X } from "lucide-react";
import { Link } from "react-router-dom";
import { api, normalizeError, type StructuredError } from "../../api/client";
import { createRequestId } from "../../lib/requestId";
import { ErrorNotice } from "../kit/ErrorNotice";
import { SideQuestionMessage } from "./SideQuestionMessage";
import { sessionPath, useConversation } from "./useConversation";
import {
  sideQuestionApi,
  type PendingSideDraft,
  type SideQuestionContextMeta,
  type SideThreadSummary,
} from "./sideQuestionApi";
import "./sideQuestionPane.css";

interface SideThreadHandoff {
  threadId: number;
  error: StructuredError | string | null;
  draftText: string;
}

interface SideQuestionPaneProps {
  parentSessionId: number;
  sideSessionId: number | null;
  pendingDraft: PendingSideDraft | null;
  initialHandoff?: SideThreadHandoff | null;
  threads: SideThreadSummary[];
  threadsLoading: boolean;
  demoReadonly?: boolean;
  isMobileViewport?: boolean;
  english?: boolean;
  onSelectThread: (sideId: number) => void;
  onThreadCreated: (created: SideThreadSummary, handoff?: Omit<SideThreadHandoff, "threadId">) => void;
  onConsumeHandoff?: () => void;
  onDeleteThread: (sideId: number) => Promise<void>;
  onRefreshThreads: () => Promise<unknown>;
  onJumpToAnchor: (messageId?: number | null) => void;
  onClose: () => void;
}

const STARTER_PROMPTS_ZH = ["通俗解释这段", "举个实战例子", "面试会怎么深挖"] as const;
const STARTER_PROMPTS_EN = ["Explain simply", "Give a real example", "How do interviewers probe this?"] as const;

function formatRelativeShort(iso: string | undefined, english: boolean): string {
  if (!iso) return "";
  const ms = Date.now() - Date.parse(iso);
  if (!Number.isFinite(ms) || ms < 0) return english ? "just now" : "刚刚";
  const mins = Math.floor(ms / 60000);
  if (mins < 1) return english ? "just now" : "刚刚";
  if (mins < 60) return english ? `${mins}m ago` : `${mins} 分钟前`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return english ? `${hrs}h ago` : `${hrs} 小时前`;
  const days = Math.floor(hrs / 24);
  return english ? `${days}d ago` : `${days} 天前`;
}

export function SideQuestionPane({
  parentSessionId,
  sideSessionId,
  pendingDraft,
  initialHandoff = null,
  threads,
  threadsLoading,
  demoReadonly = false,
  isMobileViewport = false,
  english = false,
  onSelectThread,
  onThreadCreated,
  onConsumeHandoff,
  onDeleteThread,
  onRefreshThreads,
  onJumpToAnchor,
  onClose,
}: SideQuestionPaneProps) {
  const copy = (zh: string, en: string) => (english ? en : zh);
  const conversation = useConversation(sideSessionId ?? undefined, { emitGlobalEffects: false });
  const { session, messages, generating, liveStreamStore, refresh, applyInterruption, error, errorDetail } =
    conversation;

  const matchedHandoff =
    initialHandoff && sideSessionId && initialHandoff.threadId === sideSessionId
      ? initialHandoff
      : null;
  const [input, setInput] = useState(() => matchedHandoff?.draftText ?? "");
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState<StructuredError | string | null>(
    () => matchedHandoff?.error ?? null,
  );
  const [menuOpen, setMenuOpen] = useState(false);
  const [quoteExpanded, setQuoteExpanded] = useState(false);
  const [copiedId, setCopiedId] = useState<number | null>(null);
  const [deletingId, setDeletingId] = useState<number | null>(null);

  const menuWrapRef = useRef<HTMLDivElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const prevGeneratingRef = useRef<boolean>(false);
  const sendingRef = useRef(false);

  const sqMeta = (session?.context as { side_question?: SideQuestionContextMeta } | undefined)
    ?.side_question;
  const activeSummary = useMemo(
    () => (sideSessionId ? threads.find((t) => t.id === sideSessionId) ?? null : null),
    [sideSessionId, threads],
  );

  const quotedText =
    pendingDraft?.quotedText ?? sqMeta?.quoted_text ?? activeSummary?.quoted_text ?? "";
  const anchorMessageId =
    pendingDraft?.anchorMessageId ??
    sqMeta?.anchor_message_id ??
    activeSummary?.anchor_message_id ??
    null;
  const isDraftMode = Boolean(pendingDraft && !sideSessionId);
  const visibleMessages = isDraftMode ? [] : messages;
  const visibleError = isDraftMode ? "" : error;
  const isLoadingExisting = Boolean(sideSessionId && !session && !visibleError);
  const isBusy = sending || Boolean(generating);

  useEffect(() => {
    if (matchedHandoff && onConsumeHandoff) onConsumeHandoff();
  }, [matchedHandoff, onConsumeHandoff]);

  useEffect(() => {
    if (!isDraftMode) return;
    setQuoteExpanded(false);
    setSendError(null);
  }, [isDraftMode, pendingDraft?.quotedText]);

  useEffect(() => {
    if (isDraftMode && !demoReadonly) {
      window.requestAnimationFrame(() => textareaRef.current?.focus?.());
    }
  }, [isDraftMode, demoReadonly, pendingDraft?.quotedText]);

  // Refresh parent thread list once a side reply completes so counts & timestamps update
  useEffect(() => {
    const nowGen = Boolean(generating);
    if (prevGeneratingRef.current && !nowGen && sideSessionId) {
      void onRefreshThreads();
    }
    prevGeneratingRef.current = nowGen;
  }, [generating, onRefreshThreads, sideSessionId]);

  useEffect(() => {
    const box = scrollRef.current;
    if (!box) return;
    box.scrollTop = box.scrollHeight;
  }, [messages.length, generating?.id]);

  useEffect(() => {
    if (!menuOpen) return;
    const onDown = (ev: Event) => {
      if (menuWrapRef.current && !menuWrapRef.current.contains(ev.target as Node)) {
        setMenuOpen(false);
      }
    };
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") setMenuOpen(false);
    };
    document.addEventListener("pointerdown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [menuOpen]);

  const handleCopy = useCallback(async (id: number, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedId(id);
      window.setTimeout(() => setCopiedId((cur) => (cur === id ? null : cur)), 1600);
    } catch {
      /* ignore clipboard failures */
    }
  }, []);

  const handleSend = useCallback(
    async (explicitText?: string) => {
      if (demoReadonly || isBusy || sendingRef.current) return;
      const content = (explicitText ?? input).trim();
      if (!content) return;
      sendingRef.current = true;
      setSending(true);
      setSendError(null);
      let newlyCreated: SideThreadSummary | null = null;
      try {
        let targetSideId = sideSessionId;
        if (!targetSideId) {
          const quote = (pendingDraft?.quotedText || content).trim();
          newlyCreated = await sideQuestionApi.create(parentSessionId, {
            anchor_message_id: pendingDraft?.anchorMessageId ?? null,
            quoted_text: quote,
          });
          targetSideId = newlyCreated.id;
        }
        await api.post(`${sessionPath(targetSideId)}/messages`, {
          request_id: createRequestId(),
          content,
          action: "explain",
        });
        if (explicitText === undefined) setInput("");
        if (newlyCreated) {
          onThreadCreated(newlyCreated);
        } else {
          await refresh();
        }
        void onRefreshThreads();
      } catch (err) {
        const normalized = normalizeError(err);
        if (newlyCreated) {
          onThreadCreated(newlyCreated, {
            error: normalized,
            draftText: explicitText === undefined ? content : "",
          });
        } else {
          setSendError(normalized);
        }
      } finally {
        sendingRef.current = false;
        setSending(false);
      }
    },
    [
      demoReadonly,
      input,
      isBusy,
      onRefreshThreads,
      onThreadCreated,
      parentSessionId,
      pendingDraft,
      refresh,
      sideSessionId,
    ],
  );

  const handleStop = useCallback(async () => {
    if (!sideSessionId || !generating) return;
    try {
      applyInterruption(generating.id, generating.attempt);
      await api.post(`${sessionPath(sideSessionId)}/messages/${generating.id}/interrupt`, {});
      await refresh();
    } catch {
      /* ignore stop race */
    }
  }, [applyInterruption, generating, refresh, sideSessionId]);

  const handleRetry = useCallback(
    async (messageId: number) => {
      if (!sideSessionId || isBusy || demoReadonly) return;
      setSendError(null);
      try {
        await api.post(`${sessionPath(sideSessionId)}/messages/${messageId}/retry`, {});
        await refresh();
      } catch (err) {
        setSendError(normalizeError(err));
      }
    },
    [demoReadonly, isBusy, refresh, sideSessionId],
  );

  const activeIdx = sideSessionId ? threads.findIndex((t) => t.id === sideSessionId) : -1;
  const switcherTitle = isDraftMode
    ? copy(
        threads.length > 0 ? `新建侧边追问 · 共 ${threads.length} 条` : "新建侧边追问",
        threads.length > 0 ? `New side question · ${threads.length}` : "New side question",
      )
    : activeSummary?.title || session?.title || copy("侧边追问", "Side Question");
  const counterBadge =
    !isDraftMode && threads.length > 0 && activeIdx >= 0
      ? `${threads.length - activeIdx}/${threads.length}`
      : null;

  const isLongQuote = quotedText.length > 130 || quotedText.split(/\r?\n/).length > 3;
  const starters = english ? STARTER_PROMPTS_EN : STARTER_PROMPTS_ZH;

  return (
    <aside
      className="cp-study-pane cp-sq-pane"
      data-testid="side-question-pane"
      aria-label={copy("侧边追问分屏", "Side Question Split Pane")}
    >
      <header className="cp-sq-header" ref={menuWrapRef}>
        <div className="cp-sq-switcher-wrap">
          <button
            type="button"
            className="cp-sq-switcher-btn"
            data-testid="side-thread-switcher-btn"
            aria-haspopup="menu"
            aria-expanded={menuOpen}
            disabled={threads.length === 0 && !threadsLoading}
            onClick={() => setMenuOpen((v) => !v)}
          >
            <GitBranch size={13} className="cp-sq-branch-icon" aria-hidden="true" />
            <span className="cp-sq-switcher-title" title={switcherTitle}>
              {switcherTitle}
            </span>
            {counterBadge ? <span className="cp-sq-counter">{counterBadge}</span> : null}
            {threads.length > 0 ? <ChevronDown size={13} aria-hidden="true" /> : null}
          </button>

          {menuOpen && threads.length > 0 ? (
            <div
              className="cp-sq-switcher-menu"
              role="menu"
              data-testid="side-thread-switcher-menu"
              aria-label={copy("本会话历史追问", "Saved side questions")}
            >
              <div className="cp-sq-switcher-menu-head">
                <span>
                  {copy(`本会话历史追问（${threads.length}）`, `Side questions (${threads.length})`)}
                </span>
              </div>
              <div className="cp-sq-switcher-list">
                {threads.map((item) => {
                  const isCurrent = item.id === sideSessionId;
                  return (
                    <div
                      key={item.id}
                      role="menuitem"
                      tabIndex={0}
                      className={`cp-sq-switcher-row${isCurrent ? " is-active" : ""}`}
                      data-testid={`side-thread-row-${item.id}`}
                      onClick={() => {
                        setMenuOpen(false);
                        onSelectThread(item.id);
                      }}
                      onKeyDown={(ev) => {
                        if (ev.key === "Enter" || ev.key === " ") {
                          ev.preventDefault();
                          setMenuOpen(false);
                          onSelectThread(item.id);
                        }
                      }}
                    >
                      <div className="cp-sq-switcher-row-copy">
                        <span className="cp-sq-switcher-row-title">{item.title}</span>
                        <span className="cp-sq-switcher-row-meta">
                          {copy(`${item.turn_count} 轮`, `${item.turn_count} turns`)} ·{" "}
                          {formatRelativeShort(item.updated_at, english)}
                        </span>
                      </div>
                      {!demoReadonly ? (
                        <button
                          type="button"
                          className="cp-sq-switcher-del"
                          data-testid={`side-thread-delete-${item.id}`}
                          disabled={deletingId === item.id}
                          aria-label={copy("删除这条追问", "Delete side question")}
                          onClick={(ev) => {
                            ev.stopPropagation();
                            setDeletingId(item.id);
                            void onDeleteThread(item.id)
                              .catch((err) => setSendError(normalizeError(err)))
                              .finally(() => setDeletingId(null));
                          }}
                        >
                          <Trash2 size={13} />
                        </button>
                      ) : null}
                    </div>
                  );
                })}
              </div>
            </div>
          ) : null}
        </div>

        <div className="cp-sq-header-actions">
          {isMobileViewport && anchorMessageId ? (
            <button
              type="button"
              className="cp-sq-jump-link"
              data-testid="side-quote-jump-mobile"
              onClick={() => onJumpToAnchor(anchorMessageId)}
            >
              <span>{copy("定位原文", "Locate")}</span>
              <ArrowUpRight size={12} aria-hidden="true" />
            </button>
          ) : null}
          {!isMobileViewport ? (
            <button
              type="button"
              className="cp-sq-close-btn"
              data-testid="side-pane-close-btn"
              aria-label={copy("关闭侧边追问", "Close side question pane")}
              onClick={onClose}
            >
              <X size={15} />
            </button>
          ) : null}
        </div>
      </header>

      <div className="cp-sq-body" ref={scrollRef}>
        {isLoadingExisting ? (
          <div
            className="cp-sq-skeleton"
            data-testid="side-pane-skeleton"
            aria-busy="true"
            aria-label={copy("加载侧边追问中", "Loading side question")}
          >
            <div className="cp-sq-skel-quote" />
            <div className="cp-sq-skel-user" />
            <div className="cp-sq-skel-line" />
            <div className="cp-sq-skel-line is-mid" />
            <div className="cp-sq-skel-line is-short" />
          </div>
        ) : (
          <>
            {quotedText ? (
              <section className="cp-sq-quote-card" data-testid="side-quote-anchor-card">
                {!isMobileViewport ? (
                  <div className="cp-sq-quote-head">
                    <span className="cp-sq-quote-tag">
                      {isDraftMode
                        ? copy("待发送摘录", "Selected excerpt")
                        : copy("引用主对话", "Quoted from main chat")}
                    </span>
                    {anchorMessageId ? (
                      <button
                        type="button"
                        className="cp-sq-jump-link"
                        data-testid="side-quote-jump-btn"
                        onClick={() => onJumpToAnchor(anchorMessageId)}
                      >
                        <span>{copy("定位原文", "Locate")}</span>
                        <ArrowUpRight size={12} aria-hidden="true" />
                      </button>
                    ) : null}
                  </div>
                ) : null}
                <p
                  className={`cp-sq-quote-text${isLongQuote && !quoteExpanded ? " is-clamped" : ""}`}
                >
                  “{quotedText}”
                </p>
                {isLongQuote ? (
                  <button
                    type="button"
                    className="cp-sq-quote-toggle"
                    onClick={() => setQuoteExpanded((v) => !v)}
                  >
                    {quoteExpanded ? copy("收起摘录", "Collapse") : copy("展开全文", "Expand")}
                  </button>
                ) : null}
              </section>
            ) : null}

            {visibleError ? (
              <ErrorNotice
                error={errorDetail ?? visibleError}
                onRetry={() => void refresh().catch(() => {})}
              />
            ) : null}

            {sendError ? <ErrorNotice error={sendError} /> : null}

            {visibleMessages.length === 0 && !visibleError ? (
              <div className="cp-sq-empty-draft" data-testid="side-empty-draft">
                <p className="cp-sq-empty-note">
                  {copy(
                    "围绕这段单独追问，不影响左侧主线上下文。",
                    "Ask freely about this excerpt without affecting your main chat context.",
                  )}
                </p>
                {!demoReadonly ? (
                  <div className="cp-sq-starters">
                    {starters.map((promptText) => (
                      <button
                        key={promptText}
                        type="button"
                        className="cp-sq-starter-chip"
                        data-testid="side-starter-chip"
                        disabled={isBusy}
                        onClick={() => void handleSend(promptText)}
                      >
                        {promptText}
                      </button>
                    ))}
                  </div>
                ) : null}
              </div>
            ) : null}

            {visibleMessages.map((msg) =>
              msg.role === "user" ? (
                <div
                  key={msg.id}
                  className="cp-sq-msg is-user"
                  data-testid={`side-msg-${msg.id}`}
                >
                  <div className="cp-sq-user-bubble">{msg.content}</div>
                </div>
              ) : (
                <SideQuestionMessage
                  key={msg.id}
                  message={msg}
                  liveStreamStore={liveStreamStore}
                  english={english}
                  copiedId={copiedId}
                  onCopy={handleCopy}
                  onRetry={handleRetry}
                />
              ),
            )}
          </>
        )}
      </div>

      {demoReadonly ? (
        <footer className="cp-sq-demo-footer" data-testid="side-demo-readonly-bar">
          <span className="cp-sq-demo-copy">
            <Lock size={13} aria-hidden="true" />
            <span>{copy("演示空间仅支持浏览", "Demo workspace is read-only")}</span>
          </span>
          <Link to="/settings?tab=account" className="cp-sq-btn-primary">
            {copy("登录解锁追问", "Sign in to ask")}
          </Link>
        </footer>
      ) : (
        <footer className="cp-sq-composer-bar">
          <div className="cp-sq-composer-box">
            <textarea
              ref={textareaRef}
              className="cp-sq-input"
              data-testid="side-question-input"
              rows={1}
              value={input}
              disabled={isBusy}
              placeholder={
                isBusy
                  ? copy("正在回复中，可随时停止…", "Generating reply…")
                  : copy("针对这段输入你的问题…（Enter 发送）", "Ask about this excerpt… (Enter to send)")
              }
              onChange={(ev) => setInput(ev.target.value)}
              onKeyDown={(ev) => {
                if (ev.key === "Enter" && !ev.shiftKey && !ev.nativeEvent.isComposing) {
                  ev.preventDefault();
                  void handleSend();
                }
              }}
            />
            {generating ? (
              <button
                type="button"
                className="cp-sq-action-btn is-stop"
                data-testid="side-question-stop-btn"
                aria-label={copy("停止生成", "Stop generating")}
                onClick={() => void handleStop()}
              >
                <Square size={13} fill="currentColor" />
              </button>
            ) : (
              <button
                type="button"
                className="cp-sq-action-btn is-send"
                data-testid="side-question-send-btn"
                disabled={sending || !input.trim()}
                aria-label={copy("发送追问", "Send side question")}
                onClick={() => void handleSend()}
              >
                <ArrowUp size={15} />
              </button>
            )}
          </div>
        </footer>
      )}
    </aside>
  );
}
