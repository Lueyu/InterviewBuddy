import type { IconName } from "./kit/Icon";

/**
 * Canonical in-app route manifest mirroring
 * `server/app/ai/harness/tools/generic/route_manifest.py` (IB-31 / IB-32 / B-01).
 */
export const ALLOWED_ROUTE_PREFIXES = [
  "/chat",
  "/voice",
  "/exam",
  "/twin",
  "/library",
  "/plugins",
  "/settings",
  "/dev/telemetry",
  "/onboarding",
  "/docs",
  "/welcome",
] as const;

export const LEGACY_REDIRECTS = {
  "/settings/twin": "/twin",
  "/settings/devices": "/settings?tab=devices",
  "/competency": "/twin",
} as const;

export const ALLOWED_SETTINGS_TABS = [
  "models",
  "agent",
  "devices",
  "appearance",
  "account",
  "diagnostics",
] as const;

export type SettingsTabId = (typeof ALLOWED_SETTINGS_TABS)[number];

export const ALLOWED_SETTINGS_FOCUS = ["llm", "asr", "tts", "voice", "rag", "web_search"] as const;

export type SettingsFocusId = (typeof ALLOWED_SETTINGS_FOCUS)[number];

export const ALLOWED_CHAT_SRS_FILTERS = ["lesson", "due", "weak"] as const;

export const GUARDED_ROUTES = [
  "/dev/telemetry",
  "/settings?tab=diagnostics",
  "/settings/admin",
] as const;

export interface SidebarNavDestination {
  readonly to: string;
  readonly icon: IconName;
  readonly zh: string;
  readonly en: string;
  readonly mobileZh: string;
  readonly mobileEn: string;
  readonly matchPrefixes: readonly string[];
}

/** 4-item desktop sidebar aligned to mobile bottom navigation (Settings & Devices consolidated into bottom-left account card). */
export const SIDEBAR_NAV_DESTINATIONS: readonly SidebarNavDestination[] = [
  {
    to: "/chat",
    icon: "chat",
    zh: "伴学对话",
    en: "Companion",
    mobileZh: "伴学",
    mobileEn: "Chat",
    matchPrefixes: ["/chat"],
  },
  {
    to: "/exam",
    icon: "target",
    zh: "严肃测评",
    en: "Exam",
    mobileZh: "测评",
    mobileEn: "Exam",
    matchPrefixes: ["/exam"],
  },
  {
    to: "/twin",
    icon: "user",
    zh: "备战档案",
    en: "Prep Dossier",
    mobileZh: "档案",
    mobileEn: "Dossier",
    matchPrefixes: ["/twin"],
  },
  {
    to: "/library",
    icon: "folder",
    zh: "题库与资料",
    en: "Library",
    mobileZh: "资料",
    mobileEn: "Library",
    matchPrefixes: ["/library"],
  },
] as const;

export interface MobileNavDestination {
  readonly to: string;
  readonly icon: IconName;
  readonly zh: string;
  readonly en: string;
  readonly mobileZh: string;
  readonly mobileEn: string;
  readonly hubIndices: readonly number[];
}

/** 4-item mobile bottom navigation bar (Settings lives permanently in mobile topbar). */
export const MOBILE_NAV_DESTINATIONS: readonly MobileNavDestination[] = [
  {
    to: "/chat",
    icon: "chat",
    zh: "伴学对话",
    en: "Companion",
    mobileZh: "伴学",
    mobileEn: "Chat",
    hubIndices: [0],
  },
  {
    to: "/exam",
    icon: "target",
    zh: "严肃测评",
    en: "Exam",
    mobileZh: "测评",
    mobileEn: "Exam",
    hubIndices: [1],
  },
  {
    to: "/twin",
    icon: "user",
    zh: "备战档案",
    en: "Prep Dossier",
    mobileZh: "档案",
    mobileEn: "Dossier",
    hubIndices: [2],
  },
  {
    to: "/library",
    icon: "folder",
    zh: "题库与资料",
    en: "Library",
    mobileZh: "资料",
    mobileEn: "Library",
    hubIndices: [3],
  },
] as const;

export function matchSidebarDestinationIndex(pathname: string): number {
  const idx = SIDEBAR_NAV_DESTINATIONS.findIndex((item) =>
    item.matchPrefixes.some((pfx) => pathname === pfx || pathname.startsWith(`${pfx}/`)),
  );
  return idx;
}

export function resolveRouteTitle(
  pathname: string,
  english: boolean,
  mobile = false,
  canRepoScan = true,
): string {
  if (pathname === "/settings" || pathname.startsWith("/settings/")) {
    if (!canRepoScan || mobile) return english ? "Settings" : "设置";
    return english ? "Settings & Devices" : "设置与设备";
  }
  if (pathname === "/plugins" || pathname.startsWith("/plugins/")) {
    if (mobile) return english ? "Plugins" : "本地插件";
    return english ? "Plugins & Local Devices" : "插件与本地设备";
  }
  if (pathname === "/dev/telemetry" || pathname.startsWith("/dev/telemetry/")) {
    if (mobile) return english ? "Developer" : "开发者";
    return english ? "Developer Console" : "开发者控制台";
  }
  if (pathname === "/onboarding" || pathname.startsWith("/onboarding/")) {
    return english ? "Setup Wizard" : "就绪向导";
  }
  if (pathname === "/voice" || pathname.startsWith("/voice/")) {
    return english ? "Voice Companion" : "语音伴学";
  }
  const idx = matchSidebarDestinationIndex(pathname);
  if (idx >= 0) {
    const dest = SIDEBAR_NAV_DESTINATIONS[idx];
    if (dest.to === "/library" && !canRepoScan) {
      if (english && mobile) return dest.mobileEn;
      return english ? "Case Library" : "案例库与资料";
    }
    if (english && mobile) return dest.mobileEn;
    return english ? dest.en : dest.zh;
  }
  return english ? "Companion" : "伴学对话";
}

export function formatDocumentTitle(pathname: string, english: boolean, canRepoScan = true): string {
  return `${resolveRouteTitle(pathname, english, false, canRepoScan)} · InterviewBuddy`;
}
