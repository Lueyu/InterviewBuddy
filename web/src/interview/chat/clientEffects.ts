import { workspaceStorageKey } from "../../api/client";
import type { Locale } from "../../i18n";
import { podcastPlayRequested } from "../../podcasts/podcastStore";
import type { ClientEffect, InterviewerPressure, Message } from "./model";

export interface ClientEffectHandlers {
  setTheme?: (pref: "light" | "dark" | "system") => void;
  setLocale?: (locale: Locale) => void;
  setTactileSound?: (enabled: boolean) => void;
  setSessionModel?: (modelId: string) => void;
  setInterviewerPressure?: (mode: InterviewerPressure, interruptEnabled?: boolean) => void;
  switchWorkspace?: (slug: string) => void | Promise<void>;
  refreshSession?: () => void | Promise<void>;
  navigate?: (target: string, highlight?: string | null) => void;
  highlight?: (target: string) => void;
  playPodcast?: (episodeId: number) => void;
}

export function isSafeInternalRoute(route: string | null | undefined): route is string {
  if (typeof route !== "string" || !route.startsWith("/") || route.startsWith("//") || route.includes("\\")) return false;
  for (let i = 0; i < route.length; i++) {
    const code = route.charCodeAt(i);
    if (code < 32 || code === 127) return false;
  }
  return true;
}

function parsePositiveEpisodeId(raw: unknown): number | null {
  if (typeof raw === "boolean" || raw === null || raw === undefined) return null;
  if (typeof raw === "number") return Number.isSafeInteger(raw) && raw > 0 ? raw : null;
  if (typeof raw === "string") {
    const trimmed = raw.trim();
    if (!/^\d+$/.test(trimmed)) return null;
    const n = Number(trimmed);
    return Number.isSafeInteger(n) && n > 0 ? n : null;
  }
  return null;
}

/**
 * Return true only for non-destructive effects safe to apply mid-stream without leaving the
 * active chat session (e.g., opening/scrolling the in-place right-side study split pane or
 * highlighting a section). Cross-route navigations (/exam, /settings, another session) wait
 * until turn completion so active SSE streams are never aborted.
 */
export function isInPlaceLiveClientEffect(
  eff: ClientEffect | null | undefined,
  sessionId?: number,
): boolean {
  if (!eff || typeof eff !== "object") return false;
  if (eff.type === "highlight") return true;
  if (eff.type === "play_podcast") {
    return parsePositiveEpisodeId(eff.episode_id ?? eff.value) !== null;
  }
  if (eff.type !== "navigate") return false;
  const rawTarget = eff.target ?? eff.route ?? eff.path ?? eff.to ?? (typeof eff.value === "string" ? eff.value : "");
  const target = String(rawTarget || "").trim();
  if (!isSafeInternalRoute(target)) return false;
  const qIdx = target.indexOf("?");
  if (qIdx < 0) return false;
  const pathname = target.slice(0, qIdx).replace(/\/+$/, "") || "/";
  const sp = new URLSearchParams(target.slice(qIdx + 1));
  if (!sp.has("study_note") && !sp.has("question")) return false;
  if (pathname === "/chat") return true;
  const match = /^\/chat\/(\d+)$/.exec(pathname);
  if (!match) return false;
  if (typeof sessionId === "number" && sessionId > 0) {
    return Number(match[1]) === sessionId;
  }
  return true;
}

export function clientEffectDedupKey(
  messageId: number,
  attempt: number,
  eff: ClientEffect,
): string {
  const rawTarget = eff.target ?? eff.route ?? eff.path ?? eff.to ?? (typeof eff.value === "string" ? eff.value : "");
  const hl = eff.highlight ?? eff.section ?? eff.scroll_to ?? "";
  const ep = eff.episode_id ?? "";
  return `msg:${messageId}:${attempt}:eff:${eff.type}:${String(rawTarget || "").trim()}:${String(hl || "").trim()}:${String(ep)}`;
}

// The first send moves /chat to /chat/:id and remounts Conversation. Keep the
// receipt with its parent, never in history or persistent browser storage.
export type LiveTurn = { sessionId: number; requestId: string; afterAttempt?: number };

export function completedLiveReply(
  turn: LiveTurn | undefined,
  sessionId: number | undefined,
  messages: readonly Message[],
): Message | undefined {
  if (!turn || turn.sessionId !== sessionId) return;
  const reply = messages[messages.length - 1];
  if (reply?.role !== "assistant" || reply.status !== "completed" || reply.request_id !== turn.requestId) return;
  if (turn.afterAttempt !== undefined && reply.attempt <= turn.afterAttempt) return;
  return reply;
}

function triggerHighlightElement(section: string): void {
  if (typeof document === "undefined" || typeof document.querySelector !== "function") return;
  if (!/^[\w.-]{1,120}$/.test(section)) return;
  const el = document.querySelector(`[data-section="${section}"]`);
  if (!el || typeof el.setAttribute !== "function") return;
  el.setAttribute("data-highlight", "true");
  if (typeof (el as { scrollIntoView?: unknown }).scrollIntoView === "function") {
    (el as { scrollIntoView: (opts?: ScrollIntoViewOptions) => void }).scrollIntoView({ behavior: "smooth", block: "center" });
  }
  const timerFn = typeof window !== "undefined" && typeof window.setTimeout === "function" ? window.setTimeout : setTimeout;
  timerFn(() => {
    try {
      if (typeof (el as { removeAttribute?: unknown }).removeAttribute === "function") {
        (el as { removeAttribute: (k: string) => void }).removeAttribute("data-highlight");
      } else {
        el.setAttribute("data-highlight", "false");
      }
    } catch {
      // ignore detached element
    }
  }, 4000);
}

const APPLIED_STORAGE_PREFIX = "cp-nl-effects-applied:";

function hasAppliedKey(dedupKey: string): boolean {
  try {
    if (typeof sessionStorage === "undefined") return false;
    return sessionStorage.getItem(APPLIED_STORAGE_PREFIX + dedupKey) === "1";
  } catch {
    return false;
  }
}

function markAppliedKey(dedupKey: string): void {
  try {
    if (typeof sessionStorage === "undefined") return;
    sessionStorage.setItem(APPLIED_STORAGE_PREFIX + dedupKey, "1");
  } catch {
    /* ignore storage quota errors */
  }
}

export function applyClientEffects(
  effects: ClientEffect[] | null | undefined,
  handlers: ClientEffectHandlers,
  dedupKey?: string,
): number {
  if (!Array.isArray(effects) || effects.length === 0) return 0;
  if (dedupKey && hasAppliedKey(dedupKey)) return 0;

  let applied = 0;
  for (const eff of effects) {
    if (!eff || typeof eff !== "object") continue;
    switch (eff.type) {
      case "refresh_context":
        if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
          window.dispatchEvent(new Event("interview-context-changed"));
        }
        applied += 1;
        break;
      case "refresh_curriculum":
        if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
          window.dispatchEvent(new CustomEvent("cp-curriculum-updated", { detail: eff }));
          window.dispatchEvent(new Event("interview-context-changed"));
        }
        applied += 1;
        break;
      case "refresh_session":
        void handlers.refreshSession?.();
        applied += 1;
        break;
      case "set_theme":
        if (eff.value === "light" || eff.value === "dark" || eff.value === "system") {
          handlers.setTheme?.(eff.value);
          applied += 1;
        }
        break;
      case "set_locale": {
        const nextLoc: Locale | null =
          eff.value === "zh-CN" ? "zh-CN" : eff.value === "en" || eff.value === "en-US" ? "en" : null;
        if (nextLoc) {
          handlers.setLocale?.(nextLoc);
          applied += 1;
        }
        break;
      }
      case "set_tactile_sound": {
        const soundVal =
          typeof eff.enabled === "boolean"
            ? eff.enabled
            : typeof eff.value === "boolean"
              ? eff.value
              : null;
        if (soundVal !== null) {
          handlers.setTactileSound?.(soundVal);
          applied += 1;
        }
        break;
      }
      case "set_session_model": {
        const nextModel =
          typeof eff.model_id === "string"
            ? eff.model_id
            : typeof eff.value === "string"
              ? eff.value
              : null;
        if (nextModel !== null) {
          handlers.setSessionModel?.(nextModel);
          if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
            window.dispatchEvent(
              new CustomEvent("cp-chat-model-updated", { detail: { modelId: nextModel } }),
            );
          }
          applied += 1;
        }
        break;
      }
      case "set_interviewer_pressure": {
        const rawMode =
          eff.mode ??
          (typeof eff.value === "string"
            ? eff.value
            : eff.value && typeof eff.value === "object"
              ? (eff.value as { mode?: string }).mode
              : undefined);
        const rawInterrupt =
          typeof eff.interrupt_enabled === "boolean"
            ? eff.interrupt_enabled
            : eff.value && typeof eff.value === "object" && typeof (eff.value as { allow_interrupt?: unknown }).allow_interrupt === "boolean"
              ? Boolean((eff.value as { allow_interrupt?: boolean }).allow_interrupt)
              : undefined;
        const normMode: InterviewerPressure | null =
          rawMode === "gentle" || rawMode === "stress"
            ? rawMode
            : rawMode === "realistic" || rawMode === "normal"
              ? "realistic"
              : null;
        if (normMode) {
          handlers.setInterviewerPressure?.(normMode, rawInterrupt);
          applied += 1;
        }
        break;
      }
      case "switch_workspace":
        if (typeof eff.slug === "string" && eff.slug.trim()) {
          void handlers.switchWorkspace?.(eff.slug.trim());
          applied += 1;
        }
        break;
      case "toggle_question_favorite":
        if (typeof eff.short_code === "string" && eff.short_code.trim()) {
          try {
            const key = workspaceStorageKey("interview-library-favorites");
            const raw = typeof localStorage !== "undefined" ? localStorage.getItem(key) : null;
            const current: string[] = raw ? JSON.parse(raw) : [];
            const set = new Set(Array.isArray(current) ? current : []);
            if (eff.favorited === false) set.delete(eff.short_code);
            else set.add(eff.short_code);
            if (typeof localStorage !== "undefined") {
              localStorage.setItem(key, JSON.stringify([...set]));
            }
          } catch {
            /* ignore storage errors */
          }
          applied += 1;
        }
        break;
      case "navigate": {
        const rawTarget = eff.target ?? eff.route ?? eff.path ?? eff.to ?? (typeof eff.value === "string" ? eff.value : "");
        const target = String(rawTarget || "").trim();
        if (isSafeInternalRoute(target)) {
          const hl = eff.highlight ?? eff.section ?? eff.scroll_to ?? null;
          handlers.navigate?.(target, hl);
          applied += 1;
        }
        break;
      }
      case "highlight": {
        const rawSection = eff.target ?? eff.section ?? eff.highlight ?? eff.scroll_to ?? (typeof eff.value === "string" ? eff.value : "");
        const section = String(rawSection || "").trim();
        if (section) {
          triggerHighlightElement(section);
          handlers.highlight?.(section);
          applied += 1;
        }
        break;
      }
      case "play_podcast": {
        const eid = parsePositiveEpisodeId(eff.episode_id ?? eff.value);
        if (eid !== null) {
          if (handlers.playPodcast) {
            handlers.playPodcast(eid);
          } else if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
            window.dispatchEvent(new CustomEvent(podcastPlayRequested, { detail: { episodeId: eid } }));
          }
          applied += 1;
        }
        break;
      }
      default:
        break;
    }
  }
  if (dedupKey && applied > 0) {
    markAppliedKey(dedupKey);
  }
  return applied;
}

export function detectDirectUploadIntent(
  instruction: string,
): "knowledge_document" | "ephemeral_project_upload" | "interview_notes" {
  const text = (instruction || "").trim();
  if (!text) return "interview_notes";
  if (
    /(?:存到|上传到?|导入到?|加入|放到?).{0,6}(?:知识库|资料库|文档库|rag)|\b(?:knowledge\s*base|rag\s*doc)\b/i.test(
      text,
    )
  ) {
    return "knowledge_document";
  }
  if (
    /(?:导入|解析|扫描).{0,6}(?:项目|简历项目|作品集|源码包)|\b(?:import\s+project|project\s+resume)\b/i.test(
      text,
    )
  ) {
    return "ephemeral_project_upload";
  }
  return "interview_notes";
}
