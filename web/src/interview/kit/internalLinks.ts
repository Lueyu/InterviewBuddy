import { isSafeInternalRoute } from "../chat/clientEffects";
import { ALLOWED_ROUTE_PREFIXES } from "../routes";

export type InternalEntityLinkKind =
  | "question"
  | "lesson"
  | "doc"
  | "project"
  | "exam"
  | "internal";

export interface ParsedInternalEntityLink {
  kind: InternalEntityLinkKind;
  href: string;
  pathname: string;
  shortCode?: string;
  noteId?: number;
  studyTab?: "read" | "notes" | "srs";
  studySection?: string | null;
}

function normalizedPathname(rawHref: string): string {
  const withoutHash = rawHref.split("#", 1)[0] ?? rawHref;
  const rawPath = withoutHash.split("?", 1)[0] ?? "/";
  const collapsed = rawPath.replace(/\/+$/, "") || "/";
  return collapsed.toLowerCase();
}

export function isAllowedInternalEntityRoute(
  href: string | null | undefined,
): href is string {
  if (!isSafeInternalRoute(href)) return false;
  if (href.includes("..")) return false;
  const low = href.toLowerCase();
  if (
    low.startsWith("/http:") ||
    low.startsWith("/https:") ||
    low.startsWith("/javascript:") ||
    low.startsWith("/data:")
  ) {
    return false;
  }
  const pathname = normalizedPathname(href);
  if (pathname === "/") return true;
  return ALLOWED_ROUTE_PREFIXES.some(
    (pfx) => pathname === pfx || pathname.startsWith(`${pfx}/`),
  );
}

export function parseInternalEntityLink(href: string): ParsedInternalEntityLink {
  const withoutHash = href.split("#", 1)[0] ?? href;
  const qIdx = withoutHash.indexOf("?");
  const pathname = normalizedPathname(href);
  const sp = new URLSearchParams(qIdx >= 0 ? withoutHash.slice(qIdx + 1) : "");

  if (pathname === "/library/questions") {
    const code = (sp.get("code") || "").trim();
    if (code) {
      return { kind: "question", href, pathname, shortCode: code };
    }
  }
  if (pathname === "/chat" || /^\/chat\/\d+$/.test(pathname)) {
    const rawNote = (sp.get("study_note") || "").trim();
    const noteNum = /^\d+$/.test(rawNote) ? Number(rawNote) : undefined;
    if (noteNum && noteNum > 0) {
      const rawTab = sp.get("tab");
      const studyTab =
        rawTab === "notes" || rawTab === "srs" ? rawTab : "read";
      return {
        kind: "lesson",
        href,
        pathname,
        noteId: noteNum,
        studyTab,
        studySection: sp.get("section") || null,
      };
    }
  }
  if (pathname === "/library/materials") {
    return { kind: "doc", href, pathname };
  }
  if (pathname === "/library/projects") {
    return { kind: "project", href, pathname };
  }
  if (pathname === "/exam" || pathname.startsWith("/exam/")) {
    return { kind: "exam", href, pathname };
  }
  return { kind: "internal", href, pathname };
}

export function appendFromChatParam(href: string, sessionId?: number): string {
  if (!isAllowedInternalEntityRoute(href)) return href;
  const hashIdx = href.indexOf("#");
  const hash = hashIdx >= 0 ? href.slice(hashIdx) : "";
  const withoutHash = hashIdx >= 0 ? href.slice(0, hashIdx) : href;
  const qIdx = withoutHash.indexOf("?");
  const path = qIdx >= 0 ? withoutHash.slice(0, qIdx) : withoutHash;
  const sp = new URLSearchParams(qIdx >= 0 ? withoutHash.slice(qIdx + 1) : "");
  if (!sp.has("from")) {
    const chatOrigin =
      typeof sessionId === "number" && sessionId > 0
        ? `/chat/${sessionId}`
        : "/chat";
    sp.set("from", chatOrigin);
  }
  const qs = sp.toString();
  return `${path}${qs ? `?${qs}` : ""}${hash}`;
}

export function resolveReturnToChatTarget(
  rawFrom: string | null | undefined,
): string | null {
  if (!rawFrom) return null;
  const trimmed = rawFrom.trim();
  if (!isSafeInternalRoute(trimmed) || trimmed.includes("..")) return null;
  const pathname = normalizedPathname(trimmed);
  if (pathname === "/chat" || /^\/chat\/\d+$/.test(pathname)) {
    return trimmed;
  }
  return null;
}
