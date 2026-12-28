import { useEffect, useMemo, useRef, useState } from "react";
import {
  curriculumApi,
  resolveExplorableFrameUrl,
  type CurriculumNoteDetail,
  type StudyTocItem,
} from "../../api/curriculum";
import { Icon } from "../kit/Icon";
import type { StudyPaneAskRequest } from "./StudyCurriculumReader";

const SAFE_SECTION_ID_RE = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$/;
const MAX_QUOTED_LEN = 900;
const TICKET_REFRESH_MARGIN_SECONDS = 120;

function isExplorableTicketExpiring(rawUrl: string | null | undefined): boolean {
  if (!rawUrl || typeof atob !== "function") return false;
  try {
    const queryIdx = rawUrl.indexOf("?");
    if (queryIdx < 0) return false;
    const ticket = new URLSearchParams(rawUrl.slice(queryIdx + 1)).get("ticket");
    if (!ticket || !ticket.includes(".")) return false;
    const encoded = ticket.split(".", 1)[0].replace(/-/g, "+").replace(/_/g, "/");
    const padded = encoded + "=".repeat((4 - (encoded.length % 4)) % 4);
    const parts = atob(padded).split(":");
    if (parts.length !== 4) return false;
    const exp = Number(parts[3]);
    if (!Number.isFinite(exp)) return false;
    return exp - Date.now() / 1000 < TICKET_REFRESH_MARGIN_SECONDS;
  } catch {
    return false;
  }
}

interface ExplorableHtmlFrameProps {
  note: CurriculumNoteDetail;
  activeSectionId?: string | null;
  onAsk: (req: StudyPaneAskRequest) => void;
  english?: boolean;
}

interface FrameSelectionState {
  text: string;
  sectionId: string | null;
  x: number;
  y: number;
  isTouch: boolean;
}

function detectHostTheme(): "light" | "dark" {
  if (typeof document === "undefined") return "light";
  const interviewApp = document.querySelector(".interview-app");
  const appTheme = interviewApp?.getAttribute("data-interview-theme");
  if (appTheme === "dark") return "dark";
  if (appTheme === "light") return "light";
  return document.documentElement.dataset.theme === "dark" ? "dark" : "light";
}

function sanitizeSectionId(raw: unknown): string | null {
  if (typeof raw !== "string") return null;
  const trimmed = raw.trim();
  return SAFE_SECTION_ID_RE.test(trimmed) ? trimmed : null;
}

function finiteNumber(raw: unknown): number | null {
  return typeof raw === "number" && Number.isFinite(raw) ? raw : null;
}

export function ExplorableHtmlFrame({
  note,
  activeSectionId,
  onAsk,
  english = false,
}: ExplorableHtmlFrameProps) {
  const copy = (zh: string, en: string) => (english ? en : zh);
  const shellRef = useRef<HTMLDivElement>(null);
  const iframeRef = useRef<HTMLIFrameElement>(null);
  const [hostTheme, setHostTheme] = useState<"light" | "dark">(() => detectHostTheme());
  const versionKey = `${note.id}:${note.version_id}`;
  const [urlThemeState, setUrlThemeState] = useState<{ key: string; theme: "light" | "dark" }>(() => ({
    key: versionKey,
    theme: detectHostTheme(),
  }));
  const initialUrlTheme = urlThemeState.key === versionKey ? urlThemeState.theme : detectHostTheme();
  if (urlThemeState.key !== versionKey) {
    setUrlThemeState({ key: versionKey, theme: initialUrlTheme });
  }

  const [refreshedUrlState, setRefreshedUrlState] = useState<{ key: string; url: string } | null>(null);
  const [frameReady, setFrameReady] = useState(false);
  const [selection, setSelection] = useState<FrameSelectionState | null>(null);
  const [visibleSectionId, setVisibleSectionId] = useState<string | null>(
    activeSectionId ?? note.sections?.[0]?.section_id ?? null,
  );
  const visibleSectionRef = useRef<string | null>(visibleSectionId);
  visibleSectionRef.current = visibleSectionId;

  const tocOutline = useMemo<StudyTocItem[]>(
    () =>
      (note.sections ?? [])
        .slice(0, 24)
        .map((s) => ({ id: s.section_id, title: s.title })),
    [note.sections],
  );

  const effectiveExplorableUrl =
    refreshedUrlState && refreshedUrlState.key === versionKey
      ? refreshedUrlState.url
      : note.explorable_url;

  const frameSrc = useMemo(
    () => resolveExplorableFrameUrl(effectiveExplorableUrl, initialUrlTheme),
    [effectiveExplorableUrl, initialUrlTheme],
  );

  // Refresh short-lived HMAC frame ticket automatically if cached note prop outlived TTL (e.g. tab switch after 30 min)
  useEffect(() => {
    if (!isExplorableTicketExpiring(effectiveExplorableUrl)) return;
    let cancelled = false;
    void curriculumApi
      .getNoteDetail(note.id)
      .then((fresh) => {
        if (!cancelled && fresh.explorable_url) {
          setRefreshedUrlState({ key: versionKey, url: fresh.explorable_url });
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [effectiveExplorableUrl, note.id, versionKey]);

  // Observe host theme changes on `.interview-app` and `<html>`
  useEffect(() => {
    if (typeof document === "undefined" || typeof MutationObserver === "undefined") return;
    const sync = () => setHostTheme(detectHostTheme());
    sync();
    const obs = new MutationObserver(sync);
    const appEl = document.querySelector(".interview-app");
    if (appEl) {
      obs.observe(appEl, { attributes: true, attributeFilter: ["data-interview-theme"] });
    }
    obs.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => obs.disconnect();
  }, []);

  // Push unidirectional theme updates to sandboxed iframe (enum only, zero credentials)
  useEffect(() => {
    const win = iframeRef.current?.contentWindow;
    if (!win) return;
    win.postMessage({ type: "cp:theme", theme: hostTheme }, "*");
  }, [hostTheme, frameReady]);

  // Push requested section jump when URL or AI ui_navigate specifies activeSectionId
  useEffect(() => {
    const safeSec = sanitizeSectionId(activeSectionId);
    if (!safeSec) return;
    setVisibleSectionId(safeSec);
    const win = iframeRef.current?.contentWindow;
    if (win && frameReady) {
      win.postMessage({ type: "cp:scroll-section", sectionId: safeSec }, "*");
    }
  }, [activeSectionId, frameReady, note.id]);

  // Reset frame-ready state ONLY when iframe document identity (note/version/src) changes,
  // never on activeSectionId changes (which do not reload the iframe).
  useEffect(() => {
    setFrameReady(false);
    setSelection(null);
  }, [note.id, note.version_id, frameSrc]);

  useEffect(() => {
    setVisibleSectionId(activeSectionId ?? note.sections?.[0]?.section_id ?? null);
  }, [note.id, note.version_id, activeSectionId, note.sections]);

  // Strict allowlisted postMessage receiver from opaque sandbox iframe
  useEffect(() => {
    if (typeof window === "undefined") return;
    const onMessage = (ev: MessageEvent) => {
      const targetWin = iframeRef.current?.contentWindow;
      if (!targetWin || ev.source !== targetWin) return;
      // Sandboxed iframe without allow-same-origin MUST have opaque "null" origin.
      if (ev.origin !== "null") return;
      const data = ev.data as Record<string, unknown> | null;
      if (!data || typeof data !== "object" || Array.isArray(data)) return;

      const msgType = data.type;
      if (msgType === "cp:ready") {
        setFrameReady(true);
        return;
      }
      if (msgType === "cp:selection-clear") {
        setSelection(null);
        return;
      }
      if (msgType === "cp:section-visible") {
        const sec = sanitizeSectionId(data.sectionId);
        if (sec) setVisibleSectionId(sec);
        return;
      }
      if (msgType === "cp:ask") {
        if (typeof data.text !== "string") return;
        const cleanText = data.text.trim().slice(0, MAX_QUOTED_LEN);
        if (cleanText.length < 2) return;
        const sec = sanitizeSectionId(data.sectionId) ?? visibleSectionRef.current ?? tocOutline[0]?.id ?? null;
        setSelection(null);
        onAsk({
          noteId: note.id,
          noteTitle: note.title,
          sectionId: sec,
          tocOutline,
          quotedText: cleanText,
          codeRef: null,
          action: "ask_excerpt",
        });
        return;
      }
      if (msgType === "cp:selection") {
        if (typeof data.text !== "string") return;
        const cleanText = data.text.trim().slice(0, MAX_QUOTED_LEN);
        if (cleanText.length < 2) {
          setSelection(null);
          return;
        }
        const rawRect = data.rect as Record<string, unknown> | null;
        if (!rawRect || typeof rawRect !== "object") return;
        const top = finiteNumber(rawRect.top);
        const bottom = finiteNumber(rawRect.bottom);
        const left = finiteNumber(rawRect.left);
        const width = finiteNumber(rawRect.width);
        if (top === null || bottom === null || left === null || width === null) return;

        const shell = shellRef.current;
        const shellW = shell?.clientWidth || 420;
        const shellH = shell?.clientHeight || 520;
        const isTouch =
          typeof window.matchMedia === "function" &&
          window.matchMedia("(pointer: coarse)").matches;

        const halfMargin = Math.min(92, Math.max(60, shellW * 0.28));
        const clampedX = Math.max(halfMargin, Math.min(shellW - halfMargin, left + width / 2));
        const preferredY = top > 54 ? top - 44 : bottom + 10;
        const clampedY = Math.max(10, Math.min(shellH - 54, preferredY));
        setSelection({
          text: cleanText,
          sectionId: sanitizeSectionId(data.sectionId),
          x: clampedX,
          y: clampedY,
          isTouch,
        });
      }
    };

    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [note.id, note.title, onAsk, tocOutline]);

  const handleAskSelection = () => {
    if (!selection) return;
    const sec = selection.sectionId ?? visibleSectionRef.current ?? tocOutline[0]?.id ?? null;
    onAsk({
      noteId: note.id,
      noteTitle: note.title,
      sectionId: sec,
      tocOutline,
      quotedText: selection.text,
      codeRef: null,
      action: "ask_excerpt",
    });
    setSelection(null);
    iframeRef.current?.contentWindow?.postMessage({ type: "cp:clear-selection" }, "*");
  };

  if (!frameSrc) {
    return (
      <div className="cp-study-reader-scroll cp-study-explorable-empty" data-testid="explorable-html-unavailable">
        <Icon name="alert" size={16} />
        <span>
          {copy(
            "该可交互 HTML 讲义的预览地址不可用，请刷新页面或重新导入。",
            "Preview URL for this explorable HTML lesson is unavailable. Please refresh or re-import.",
          )}
        </span>
      </div>
    );
  }

  return (
    <div
      ref={shellRef}
      className="cp-study-reader-scroll cp-study-explorable-shell"
      data-testid="study-curriculum-reader"
      data-content-format="html_explorable"
    >
      <iframe
        ref={iframeRef}
        className="cp-study-explorable-iframe"
        data-testid="explorable-html-iframe"
        src={frameSrc}
        sandbox="allow-scripts"
        referrerPolicy="no-referrer"
        title={note.title}
        onLoad={() => {
          setFrameReady(true);
          const win = iframeRef.current?.contentWindow;
          if (!win) return;
          win.postMessage({ type: "cp:theme", theme: hostTheme }, "*");
          const safeSec = sanitizeSectionId(activeSectionId);
          if (safeSec) {
            win.postMessage({ type: "cp:scroll-section", sectionId: safeSec }, "*");
          }
        }}
      />

      {selection ? (
        <div
          className={`cp-sel-popover cp-explorable-sel-popover${selection.isTouch ? " is-touch-dock" : ""}`}
          data-testid="explorable-selection-ask-popover"
          role="toolbar"
          aria-label={copy("划词提问操作", "Ask about selection")}
          style={selection.isTouch ? undefined : { left: `${selection.x}px`, top: `${selection.y}px` }}
          onPointerDown={(ev) => ev.preventDefault()}
        >
          <button
            type="button"
            className="cp-sel-btn is-primary"
            data-testid="selection-ask-excerpt-btn"
            onClick={handleAskSelection}
          >
            {copy("问这段", "Ask this")}
          </button>
          <button
            type="button"
            className="cp-sel-btn"
            data-testid="explorable-selection-dismiss-btn"
            aria-label={copy("关闭划词提示", "Dismiss selection popover")}
            onClick={() => {
              setSelection(null);
              iframeRef.current?.contentWindow?.postMessage({ type: "cp:clear-selection" }, "*");
            }}
          >
            ×
          </button>
        </div>
      ) : null}
    </div>
  );
}
