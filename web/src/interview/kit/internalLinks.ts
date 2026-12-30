import { isSafeInternalRoute } from "../chat/clientEffects";
import { ALLOWED_ROUTE_PREFIXES, GUARDED_ROUTES } from "../routes";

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
  studySrsFilter?: "lesson" | "due" | "weak";
}

function normalizedPathname(rawHref: string): string {
  const withoutHash = rawHref.split("#", 1)[0] ?? rawHref;
  const rawPath = withoutHash.split("?", 1)[0] ?? "/";
  const collapsed = rawPath.replace(/\/+$/, "") || "/";
  return collapsed.toLowerCase();
}

function hasSafeInternalPathSyntax(href: string): boolean {
  if (!isSafeInternalRoute(href)) return false;
  if (/\s/.test(href) || href.includes("..")) return false;
  const withoutHash = href.split("#", 1)[0] ?? href;
  const rawPath = withoutHash.split("?", 1)[0] ?? "";
  if (!rawPath.startsWith("/") || rawPath.includes("//") || rawPath.includes("%")) {
    return false;
  }
  const segments = rawPath.split("/");
  if (segments.some((seg) => seg === "." || seg === "..")) return false;
  // Defense-in-depth: iteratively decode rawPath to catch any double-encoded traversal or slashes.
  let decoded = rawPath;
  for (let i = 0; i < 3; i += 1) {
    try {
      const next = decodeURIComponent(decoded);
      if (next === decoded) break;
      decoded = next;
    } catch {
      return false;
    }
  }
  if (
    decoded.includes("..") ||
    decoded.includes("\\") ||
    decoded.includes("//") ||
    /\s/.test(decoded)
  ) {
    return false;
  }
  const low = href.toLowerCase();
  if (
    low.startsWith("/http:") ||
    low.startsWith("/https:") ||
    low.startsWith("/javascript:") ||
    low.startsWith("/data:")
  ) {
    return false;
  }
  return true;
}

function isGuardedPrivilegedRoute(href: string, pathname: string): boolean {
  if (pathname === "/ops" || pathname.startsWith("/ops/")) return true;
  const withoutHash = href.split("#", 1)[0] ?? href;
  const qIdx = withoutHash.indexOf("?");
  const sp = new URLSearchParams(qIdx >= 0 ? withoutHash.slice(qIdx + 1) : "");
  for (const guarded of GUARDED_ROUTES) {
    const gPath = normalizedPathname(guarded);
    const gQIdx = guarded.indexOf("?");
    if (gQIdx < 0) {
      if (pathname === gPath || pathname.startsWith(`${gPath}/`)) return true;
    } else if (pathname === gPath) {
      const gParams = new URLSearchParams(guarded.slice(gQIdx + 1));
      let matchesAll = true;
      for (const [k, v] of gParams.entries()) {
        if ((sp.get(k) ?? "").trim().toLowerCase() !== v.trim().toLowerCase()) {
          matchesAll = false;
          break;
        }
      }
      if (matchesAll) return true;
    }
  }
  return false;
}

export function isAllowedInternalEntityRoute(
  href: string | null | undefined,
): href is string {
  if (!href || !hasSafeInternalPathSyntax(href)) return false;
  const pathname = normalizedPathname(href);
  if (isGuardedPrivilegedRoute(href, pathname)) return false;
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
      const rawSrsFilter = sp.get("srs_filter");
      const studySrsFilter =
        rawSrsFilter === "due" || rawSrsFilter === "weak" || rawSrsFilter === "lesson"
          ? rawSrsFilter
          : undefined;
      return {
        kind: "lesson",
        href,
        pathname,
        noteId: noteNum,
        studyTab,
        studySection: sp.get("section") || null,
        studySrsFilter,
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
  if (!hasSafeInternalPathSyntax(trimmed)) return null;
  const pathname = normalizedPathname(trimmed);
  if (pathname === "/chat" || /^\/chat\/\d+$/.test(pathname)) {
    return trimmed;
  }
  return null;
}
