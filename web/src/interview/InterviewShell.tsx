import { useCallback, useContext, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { Link, NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import {
  authApi,
  FALLBACK_DOMAIN_PACKS,
  fetchDomainPacksCatalog,
  resolveActivePack,
  type DomainPackItem,
  type PacksCatalogResult,
} from "../api/auth";
import { api, getWorkspace, sendLocalFeedback, workspaceStorageKey, type SettingsOverview } from "../api/client";
import { openEdgePairingDrawer } from "../api/devices";
import { useAppState } from "../components/AppState";
import FeedbackDialog from "../components/FeedbackDialog";
import { canInspectPromptDiagnostics, useWorkspaceSession } from "../components/WorkspaceLogin";
import { WorkspaceApiContext } from "../api/workspaceContext";
import { setLocale, useLocale, useT } from "../i18n";
import CommandPalette from "./CommandPalette";
import { useInterviewAppearance } from "./appearance";
import { BrandEmblem } from "./kit/BrandEmblem";
import { Icon } from "./kit/Icon";
import { Keycap } from "./kit/TactileControls";
import GettingStartedChecklist from "./onboarding/GettingStartedChecklist";
import { EdgeStatusCapsule } from "./layout/EdgeStatusCapsule";
import { useOnboarding } from "./onboarding/OnboardingContext";
import { TaskCenterProvider, useTaskCenter } from "./tasks/TaskCenterContext";
import { TaskCenterDrawer } from "./tasks/TaskCenterDrawer";
import { MobileBottomSheet } from "./mobile/MobileBottomSheet";
import { useIsMobile, useMobileKeyboardOpen } from "./mobile/useMobileViewport";
import { MoonIcon, SunIcon } from "../public/EditorialArtwork";
import {
  SidebarBrushMark,
  SidebarPaperPlaneWatermark,
  YunlongStationeryBackdrop,
} from "./kit/ConsoleArtwork";

const destinations = [
  { to: "/chat", icon: "chat", zh: "费曼伴学台", mobileZh: "口述伴学", en: "Feynman Companion", mobileEn: "Companion" },
  { to: "/exam", icon: "target", zh: "严肃考核场", mobileZh: "随身速测", en: "Assessment Arena", mobileEn: "Quick Test" },
  { to: "/twin", icon: "user", zh: "数字分身 & JD", mobileZh: "分身", en: "Digital Twin & JD", mobileEn: "Twin" },
  { to: "/library", icon: "folder", zh: "题库 · 笔记 · 播客", mobileZh: "防线·播客", en: "Bank · Notes · Podcast", mobileEn: "Defense" },
  { to: "/plugins", icon: "terminal", zh: "插件与本地边缘", mobileZh: "插件", en: "Plugins & Edge", mobileEn: "Plugins" },
  { to: "/settings", icon: "settings", zh: "模型与设置", mobileZh: "设置", en: "Models & Settings", mobileEn: "Settings" },
] as const;

const mobileCompanionDestinations = [
  { to: "/chat", icon: "chat", zh: "口述伴学", mobileZh: "伴学", en: "Voice Companion", mobileEn: "Chat", hubIndices: [0] },
  { to: "/exam", icon: "target", zh: "随身速测", mobileZh: "速测", en: "Quick Test", mobileEn: "Test", hubIndices: [1] },
  { to: "/library", icon: "audio", zh: "通勤播客", mobileZh: "播客", en: "Podcasts", mobileEn: "Audio", hubIndices: [2, 3] },
] as const;

const FOCUSABLE_SELECTOR =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

type Recent = { id: number; title: string };
type Focusable = { focus: () => void; isConnected?: boolean };

function isFocusable(value: unknown): value is Focusable {
  return (
    typeof value === "object" && value !== null && typeof (value as Focusable).focus === "function"
  );
}

function readRailCollapsed(storageKey: string): boolean {
  try {
    return localStorage.getItem(storageKey) === "true";
  } catch {
    return false;
  }
}

function matchDestinationIndex(pathname: string): number {
  if (
    pathname === "/exam" ||
    pathname.startsWith("/exam/") ||
    pathname === "/chat/exam" ||
    pathname.startsWith("/chat/exam/") ||
    pathname === "/competency" ||
    pathname.startsWith("/competency/")
  ) {
    return 1;
  }
  if (
    pathname === "/twin" ||
    pathname.startsWith("/twin/") ||
    pathname === "/settings/twin" ||
    pathname.startsWith("/settings/twin/")
  ) {
    return 2;
  }
  if (pathname === "/library" || pathname.startsWith("/library/")) {
    return 3;
  }
  if (pathname === "/plugins" || pathname.startsWith("/plugins/")) {
    return 4;
  }
  if (pathname === "/settings" || pathname.startsWith("/settings/")) {
    return 5;
  }
  if (pathname === "/chat" || pathname.startsWith("/chat/")) {
    return 0;
  }
  return destinations.findIndex((item) => pathname === item.to || pathname.startsWith(`${item.to}/`));
}

interface SlidingSidebarNavProps {
  className: string;
  pathname: string;
  collapsed: boolean;
  tourId?: string;
  ariaLabel: string;
  label: (zh: string, en: string) => string;
  onNavigate?: () => void;
}

function SlidingSidebarNav({
  className,
  pathname,
  collapsed,
  tourId,
  ariaLabel,
  label,
  onNavigate,
}: SlidingSidebarNavProps) {
  const linkRefs = useRef<Array<HTMLAnchorElement | null>>([]);
  const activeIndex = matchDestinationIndex(pathname);
  const [activeBar, setActiveBar] = useState<{ top: number; height: number }>(() => ({
    top: Math.max(0, activeIndex) * 44 + 10,
    height: 20,
  }));
  const [hoverPill, setHoverPill] = useState<{
    left: number;
    top: number;
    width: number;
    height: number;
    visible: boolean;
  }>({ left: 0, top: 0, width: 0, height: 40, visible: false });

  useLayoutEffect(() => {
    if (activeIndex < 0) return;
    const el = linkRefs.current[activeIndex];
    if (el && typeof el.offsetHeight === "number" && el.offsetHeight > 0) {
      const barH = Math.max(16, Math.round(el.offsetHeight * 0.5));
      setActiveBar({
        top: el.offsetTop + Math.round((el.offsetHeight - barH) / 2),
        height: barH,
      });
    } else {
      setActiveBar({ top: activeIndex * 44 + 10, height: 20 });
    }
  }, [activeIndex, collapsed]);

  function handleItemHover(index: number, target: Pick<HTMLElement, "offsetLeft" | "offsetTop" | "offsetWidth" | "offsetHeight"> | null) {
    if (index === activeIndex) {
      setHoverPill((prev) => (prev.visible ? { ...prev, visible: false } : prev));
      return;
    }
    const left = target && typeof target.offsetLeft === "number" ? target.offsetLeft : 0;
    const top = target && typeof target.offsetTop === "number" && target.offsetHeight > 0 ? target.offsetTop : index * 44;
    const width = target && typeof target.offsetWidth === "number" && target.offsetWidth > 0 ? target.offsetWidth : collapsed ? 40 : 212;
    const height = target && typeof target.offsetHeight === "number" && target.offsetHeight > 0 ? target.offsetHeight : 40;
    setHoverPill({ left, top, width, height, visible: true });
  }

  return (
    <nav
      className={className}
      data-tour-id={tourId}
      aria-label={ariaLabel}
      onMouseLeave={() => setHoverPill((prev) => (prev.visible ? { ...prev, visible: false } : prev))}
    >
      <span
        className="ia-nav-hover-pill"
        aria-hidden="true"
        data-visible={hoverPill.visible ? "true" : "false"}
        style={{
          transform: `translate3d(${hoverPill.left}px, ${hoverPill.top}px, 0)`,
          width: hoverPill.width > 0 ? `${hoverPill.width}px` : undefined,
          height: `${hoverPill.height}px`,
        }}
      />
      <span
        className="ia-nav-active-bar"
        data-brush-bar="true"
        aria-hidden="true"
        data-visible={activeIndex >= 0 ? "true" : "false"}
        data-active-index={activeIndex}
        style={{
          transform: `translate3d(0, ${activeBar.top}px, 0)`,
          height: `${activeBar.height}px`,
        }}
      >
        <SidebarBrushMark />
      </span>
      {destinations.map((item, idx) => {
        const fullLabel = label(item.zh, item.en);
        const isMatched = idx === activeIndex;
        return (
          <NavLink
            key={item.to}
            ref={(node) => {
              linkRefs.current[idx] = node;
            }}
            to={item.to}
            className={({ isActive }) => (isActive || isMatched ? "active" : undefined)}
            data-testid={`hub-nav-${item.to.slice(1)}`}
            title={fullLabel}
            aria-label={fullLabel}
            onMouseEnter={(e) => handleItemHover(idx, e.currentTarget)}
            onFocus={(e) => handleItemHover(idx, e.currentTarget)}
            onBlur={() => setHoverPill((prev) => (prev.visible ? { ...prev, visible: false } : prev))}
            onClick={onNavigate}
          >
            <Icon name={item.icon} size={18} />
            {!collapsed && <span>{fullLabel}</span>}
          </NavLink>
        );
      })}
    </nav>
  );
}

function TaskCenterTopbarButton({
  onBeforeOpen,
}: {
  onBeforeOpen?: () => void;
}) {
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);
  const { activeCount, unreadErrorCount, openDrawer } = useTaskCenter();

  const ariaLabel =
    activeCount > 0
      ? label(`任务与消息中心（${activeCount} 项进行中）`, `Task & Message Center (${activeCount} active)`)
      : unreadErrorCount > 0
        ? label(`任务与消息中心（${unreadErrorCount} 条未读报错）`, `Task & Message Center (${unreadErrorCount} unread errors)`)
        : label("任务与消息中心", "Task & Message Center");

  return (
    <button
      type="button"
      className={`ia-task-center-trigger${activeCount > 0 ? " has-active" : ""}${unreadErrorCount > 0 ? " has-errors" : ""}`}
      data-testid="task-center-trigger"
      aria-label={ariaLabel}
      title={ariaLabel}
      onClick={() => {
        onBeforeOpen?.();
        openDrawer(unreadErrorCount > 0 && activeCount === 0 ? "errors" : activeCount > 0 ? "active" : "all");
      }}
    >
      {activeCount > 0 ? (
        <span className="cp-pulse-dot is-running" aria-hidden="true" />
      ) : (
        <Icon name="layers" size={14} />
      )}
      <span className="ia-tc-trigger-label">{label("消息中心", "Tasks")}</span>
      {activeCount > 0 && <span className="ia-tc-badge is-active cp-tabular">{activeCount}</span>}
      {unreadErrorCount > 0 && (
        <span className="ia-tc-badge is-error cp-tabular">{unreadErrorCount}</span>
      )}
    </button>
  );
}

export default function InterviewShell() {
  return (
    <TaskCenterProvider>
      <InterviewShellInner />
      <TaskCenterDrawer />
    </TaskCenterProvider>
  );
}

function InterviewShellInner() {
  const { dark, setPreference } = useInterviewAppearance();
  const { wsOpen, setWsOpen } = useAppState();
  const { canSignOut, signOut, account, isOwner, isDeveloper, accountTier, activeWorkspace, switchWorkspace } = useWorkspaceSession();
  const {
    state: onboardingState,
    refresh: refreshOnboarding,
    replayWizard,
    replayTour,
    markCompetencyVisited,
  } = useOnboarding();
  const t = useT();
  const workspaceApi = useContext(WorkspaceApiContext);
  const workspace = activeWorkspace || getWorkspace();
  const railStorageKey = workspaceStorageKey("cp-rail-collapsed");

  const [overview, setOverview] = useState<SettingsOverview>();
  const [packCatalog, setPackCatalog] = useState<PacksCatalogResult>({
    packs: [...FALLBACK_DOMAIN_PACKS],
    activePackId: null,
    fromApi: false,
  });
  const [packMenuOpen, setPackMenuOpen] = useState(false);
  const [switchingPack, setSwitchingPack] = useState(false);
  const packSwitcherRef = useRef<HTMLDivElement>(null);
  const [recent, setRecent] = useState<Recent[]>([]);
  const [railCollapsed, setRailCollapsed] = useState<boolean>(() =>
    readRailCollapsed(railStorageKey),
  );
  const [cmdOpen, setCmdOpen] = useState(false);
  const [mobileDrawerOpen, setMobileDrawerOpen] = useState(false);
  const [mobileMoreOpen, setMobileMoreOpen] = useState(false);
  const [mobileFeedbackSignal, setMobileFeedbackSignal] = useState(0);
  const [promptInspectorOpen, setPromptInspectorOpen] = useState(false);
  const isMobile = useIsMobile();
  useMobileKeyboardOpen(isMobile);

  const mobileMenuBtnRef = useRef<HTMLButtonElement>(null);
  const drawerRef = useRef<HTMLElement>(null);
  const drawerCloseBtnRef = useRef<HTMLButtonElement>(null);
  const drawerPrevFocusRef = useRef<Focusable | null>(null);
  const drawerWasOpenRef = useRef(false);
  const drawerBackdropDownRef = useRef(false);
  const drawerSkipFocusRestoreRef = useRef(false);
  const cmdOpenRef = useRef(cmdOpen);
  cmdOpenRef.current = cmdOpen;
  const wsOpenRef = useRef(wsOpen);
  wsOpenRef.current = wsOpen;

  const location = useLocation();
  const navigate = useNavigate();
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);

  const matchedHubIdx = matchDestinationIndex(location.pathname);
  const page = matchedHubIdx >= 0 ? destinations[matchedHubIdx] : undefined;
  const mobileMatchedPage = mobileCompanionDestinations.find((item) =>
    (item.hubIndices as readonly number[]).includes(matchedHubIdx),
  );
  const currentTitle =
    location.pathname === "/settings" || location.pathname === "/settings/account"
      ? label(isMobile ? "系统设置" : "插件与系统设置", isMobile ? "Settings" : "Plugins & Settings")
      : location.pathname === "/competency"
        ? label(isMobile ? "能力雷达" : "严肃考核场 · 能力雷达", isMobile ? "Radar" : "Assessment · Competency Radar")
        : isMobile && mobileMatchedPage
          ? label(mobileMatchedPage.zh, mobileMatchedPage.en)
          : page
            ? label(page.zh, page.en)
            : label(isMobile ? "口述伴学" : "费曼伴学台", isMobile ? "Companion" : "Feynman Companion");
  const isChat = matchedHubIdx === 0;
  const displayName =
    account?.display_name ||
    account?.username ||
    overview?.account?.display_name ||
    overview?.workspace?.name ||
    "InterviewBuddy";
  const avatar = Array.from(displayName)[0] ?? "C";

  useEffect(() => {
    if (location.pathname === "/competency") {
      void markCompetencyVisited();
    }
  }, [location.pathname, markCompetencyVisited]);

  useEffect(() => {
    setRailCollapsed(readRailCollapsed(railStorageKey));
  }, [railStorageKey]);

  useEffect(() => {
    setMobileDrawerOpen(false);
    setMobileMoreOpen(false);
    if (!location.pathname.startsWith("/chat") || location.pathname === "/chat/exam") {
      setPromptInspectorOpen(false);
    }
  }, [location.pathname, location.search]);

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.addEventListener !== "function") return;
    const onInspectorState = (event: Event) => {
      const detail = (event as CustomEvent<{ open?: boolean }>).detail;
      setPromptInspectorOpen(Boolean(detail?.open));
    };
    window.addEventListener("interview-prompt-inspector-state", onInspectorState);
    return () => window.removeEventListener("interview-prompt-inspector-state", onInspectorState);
  }, []);

  useEffect(() => {
    if (
      !mobileDrawerOpen ||
      typeof window === "undefined" ||
      typeof window.matchMedia !== "function"
    ) {
      return;
    }
    const mq = window.matchMedia("(min-width: 769px)");
    if (mq.matches) {
      setMobileDrawerOpen(false);
      return;
    }
    const onChange = (event?: MediaQueryListEvent) => {
      if (event ? event.matches : mq.matches) {
        setMobileDrawerOpen(false);
      }
    };
    mq.addEventListener?.("change", onChange);
    return () => mq.removeEventListener?.("change", onChange);
  }, [mobileDrawerOpen]);

  useLayoutEffect(() => {
    if (mobileDrawerOpen) {
      drawerWasOpenRef.current = true;
      drawerSkipFocusRestoreRef.current = false;
      const focused = typeof document !== "undefined" ? document.activeElement : null;
      drawerPrevFocusRef.current = isFocusable(focused) ? focused : null;
      if (drawerCloseBtnRef.current?.focus) {
        drawerCloseBtnRef.current.focus();
      } else {
        const panel = drawerRef.current;
        const focusables =
          panel && typeof panel.querySelectorAll === "function"
            ? Array.from(panel.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR))
            : [];
        if (focusables.length > 0) focusables[0].focus?.();
        else panel?.focus?.();
      }
    } else if (drawerWasOpenRef.current) {
      drawerWasOpenRef.current = false;
      drawerBackdropDownRef.current = false;
      const previous = drawerPrevFocusRef.current;
      drawerPrevFocusRef.current = null;
      const skipRestore =
        drawerSkipFocusRestoreRef.current || cmdOpenRef.current || wsOpenRef.current;
      drawerSkipFocusRestoreRef.current = false;
      if (!skipRestore) {
        if (previous && previous.isConnected !== false) {
          previous.focus();
        } else {
          mobileMenuBtnRef.current?.focus?.();
        }
      }
    }
  }, [mobileDrawerOpen]);

  useEffect(() => {
    let current = true;
    function refresh() {
      void api
        .get<SettingsOverview>("/settings/overview")
        .then((value) => {
          if (current) setOverview(value);
        })
        .catch(() => {});
    }
    function refreshPacks() {
      void fetchDomainPacksCatalog().then((res) => {
        if (current) setPackCatalog(res);
      });
    }
    refresh();
    refreshPacks();
    window.addEventListener("interview-context-changed", refresh);
    window.addEventListener("interview-context-changed", refreshPacks);
    window.addEventListener("interview-pack-changed", refreshPacks);
    return () => {
      current = false;
      window.removeEventListener("interview-context-changed", refresh);
      window.removeEventListener("interview-context-changed", refreshPacks);
      window.removeEventListener("interview-pack-changed", refreshPacks);
    };
  }, [workspace]);

  useEffect(() => {
    if (!packMenuOpen || typeof document === "undefined" || typeof document.addEventListener !== "function") {
      return;
    }
    const onPointerDown = (event: Event) => {
      const target = event.target as Node | null;
      if (packSwitcherRef.current && target && !packSwitcherRef.current.contains(target)) {
        setPackMenuOpen(false);
      }
    };
    const onEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setPackMenuOpen(false);
    };
    document.addEventListener("pointerdown", onPointerDown);
    window.addEventListener("keydown", onEscape);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      window.removeEventListener("keydown", onEscape);
    };
  }, [packMenuOpen]);

  const ovWs = overview?.workspace as Record<string, unknown> | undefined;
  const activePack = resolveActivePack(packCatalog.packs, {
    packId:
      onboardingState?.workspace?.pack_id ??
      (typeof ovWs?.pack_id === "string" ? ovWs.pack_id : null),
    activePackId: packCatalog.activePackId,
    industryKey:
      (typeof ovWs?.industry_key === "string" ? ovWs.industry_key : null) ??
      onboardingState?.workspace?.industry_key ??
      null,
    showRepoConnector: onboardingState?.workspace?.show_repo_connector ?? null,
  });
  const isDemoWorkspace = Boolean(overview?.workspace?.is_demo || onboardingState?.workspace?.is_demo);

  async function handleSelectPack(pack: DomainPackItem) {
    if (switchingPack || isDemoWorkspace) {
      setPackMenuOpen(false);
      return;
    }
    setPackMenuOpen(false);
    setPackCatalog((prev) => ({ ...prev, activePackId: pack.id }));
    setSwitchingPack(true);
    try {
      const firstTrack = pack.tracks[0];
      const defaultRole = english
        ? firstTrack?.en_name || firstTrack?.name || pack.en_name || pack.name
        : firstTrack?.zh_name || firstTrack?.name || pack.zh_name || pack.name;
      const defaultFocus = firstTrack?.focus_directions?.slice(0, 4);
      await authApi.patchOnboarding({
        action: "save_profile",
        industry_key: pack.industry_key,
        pack_id: pack.id,
        track_id: firstTrack?.id,
        target_role: defaultRole,
        target_level: overview?.workspace?.target_level || onboardingState?.workspace?.target_level || "senior_3_5",
        ...(defaultFocus && defaultFocus.length > 0 ? { focus_domains: defaultFocus } : {}),
      });
      await refreshOnboarding();
      window.dispatchEvent(new CustomEvent("interview-pack-changed", { detail: { packId: pack.id } }));
      window.dispatchEvent(new Event("interview-context-changed"));
    } catch {
      /* non-blocking: refresh packs to restore server truth */
      const fresh = await fetchDomainPacksCatalog();
      setPackCatalog(fresh);
    } finally {
      setSwitchingPack(false);
    }
  }

  useEffect(() => {
    let current = true;
    const refresh = () => {
      void api
        .get<{ items: Recent[] }>("/study/sessions?limit=6")
        .then((value) => {
          if (current) setRecent(value.items ?? []);
        })
        .catch(() => {});
    };
    refresh();
    window.addEventListener("study-history-changed", refresh);
    return () => {
      current = false;
      window.removeEventListener("study-history-changed", refresh);
    };
  }, [workspace, location.pathname]);

  useEffect(() => {
    function onWindowKeyDown(event: KeyboardEvent) {
      if (event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
      if (
        (event.metaKey || event.ctrlKey) &&
        !event.altKey &&
        !event.shiftKey &&
        event.key.toLowerCase() === "k"
      ) {
        const hasBlockingDialog =
          typeof document !== "undefined" &&
          typeof document.querySelector === "function" &&
          Boolean(
            document.querySelector("dialog[open], .cp-dialog-panel, .modal-mask, .cp-tc-drawer"),
          );
        if (wsOpen || hasBlockingDialog) return;
        event.preventDefault();
        if (!event.repeat) {
          if (mobileDrawerOpen) drawerSkipFocusRestoreRef.current = true;
          setMobileDrawerOpen(false);
          setCmdOpen((open) => !open);
        }
        return;
      }
      if (mobileDrawerOpen && !cmdOpen) {
        if (event.key === "Escape") {
          event.preventDefault();
          setMobileDrawerOpen(false);
          return;
        }
        if (event.key === "Tab") {
          const panel = drawerRef.current;
          if (!panel || typeof panel.querySelectorAll !== "function") return;
          const items = Array.from(panel.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR));
          if (items.length === 0) return;
          const first = items[0];
          const last = items[items.length - 1];
          const active = typeof document !== "undefined" ? document.activeElement : null;
          const insidePanel =
            active !== null &&
            (active === panel ||
              (typeof panel.contains === "function"
                ? panel.contains(active as Node)
                : items.includes(active as HTMLElement)));
          if (!insidePanel) {
            event.preventDefault();
            (event.shiftKey ? last : first).focus?.();
            return;
          }
          if (event.shiftKey) {
            if (active === first || active === panel) {
              event.preventDefault();
              last.focus?.();
            }
          } else if (active === last) {
            event.preventDefault();
            first.focus?.();
          }
        }
      }
    }
    window.addEventListener("keydown", onWindowKeyDown);
    return () => window.removeEventListener("keydown", onWindowKeyDown);
  }, [cmdOpen, mobileDrawerOpen, wsOpen]);

  const canInspectPrompt = canInspectPromptDiagnostics({
    isOwner,
    isDeveloper,
    accountTier,
    activeWorkspace: workspace,
    isDemo: Boolean(overview?.workspace?.is_demo),
  });

  const openMemory = useCallback(() => {
    if (!canInspectPrompt) {
      navigate("/library/memory");
      return;
    }
    if (isChat && location.pathname !== "/chat/exam") {
      window.dispatchEvent(new CustomEvent("interview-memory-open"));
    } else {
      navigate("/chat?memory=1");
    }
  }, [canInspectPrompt, isChat, location.pathname, navigate]);

  const toggleTheme = useCallback(() => {
    setPreference(dark ? "light" : "dark");
  }, [dark, setPreference]);

  const closeCmd = useCallback(() => {
    setCmdOpen(false);
  }, []);

  function toggleRail() {
    setRailCollapsed((previous) => {
      const next = !previous;
      try {
        localStorage.setItem(railStorageKey, String(next));
      } catch {
        /* Storage may be unavailable in private browsing. */
      }
      return next;
    });
  }

  function renderNav(
    className: string,
    options?: { mobile?: boolean; collapsed?: boolean; onNavigate?: () => void; tourId?: string },
  ): ReactNode {
    const mobile = options?.mobile ?? false;
    const collapsed = options?.collapsed ?? false;
    if (!mobile) {
      return (
        <SlidingSidebarNav
          className={className}
          pathname={location.pathname}
          collapsed={collapsed}
          tourId={options?.tourId}
          ariaLabel={label("工作区导航", "Workspace navigation")}
          label={label}
          onNavigate={options?.onNavigate}
        />
      );
    }
    return (
      <nav
        className={className}
        data-testid="mobile-tab-bar"
        data-tour-id={options?.tourId}
        data-mobile-companion-dock="true"
        aria-label={label("随身口述导航", "Mobile companion navigation")}
      >
        {mobileCompanionDestinations.map((item) => {
          const fullLabel = label(item.zh, item.en);
          const text = label(item.mobileZh, item.mobileEn);
          const isMatched = (item.hubIndices as readonly number[]).includes(matchedHubIdx);
          return (
            <NavLink
              key={item.to}
              to={item.to}
              className={({ isActive }) => (isActive || isMatched ? "active" : undefined)}
              data-testid={`mobile-hub-nav-${item.to.slice(1)}`}
              title={fullLabel}
              aria-label={fullLabel}
              onClick={options?.onNavigate}
            >
              <Icon name={item.icon} size={18} />
              <span className="ib-v33-mob-nav-label">
                {isMatched ? <i className="ib-v33-mob-nav-dot" aria-hidden="true" /> : null}
                <span>{text}</span>
              </span>
            </NavLink>
          );
        })}
      </nav>
    );
  }

  const railToggleLabel = railCollapsed
    ? label("展开侧边栏", "Expand sidebar")
    : label("收起侧边栏", "Collapse sidebar");

  return (
    <div className="ia-shell" data-rail-collapsed={railCollapsed ? "true" : "false"}>
      <aside className="ia-rail" aria-label={label("侧边导航栏", "Sidebar navigation")}>
        <div className="ia-rail-head">
          <Link className="ia-brand" to="/chat" title="InterviewBuddy" aria-label="InterviewBuddy">
            <span>
              <BrandEmblem size={26} />
            </span>
            {!railCollapsed && <span className="ia-brand-name">InterviewBuddy</span>}
          </Link>
          <button
            type="button"
            className="ia-rail-toggle"
            onClick={toggleRail}
            aria-expanded={!railCollapsed}
            aria-label={railToggleLabel}
            title={railToggleLabel}
          >
            <Icon name={railCollapsed ? "chevron-right" : "chevron-left"} size={15} />
          </button>
        </div>

        <Link
          className="ia-new"
          to="/chat?new=1"
          title={label("新对话", "New conversation")}
          aria-label={label("新对话", "New conversation")}
        >
          <Icon name="plus" size={17} />
          {!railCollapsed && <span>{label("新对话", "New conversation")}</span>}
        </Link>

        {renderNav("ia-nav", { collapsed: railCollapsed, tourId: "sidebar-nav" })}

        {!railCollapsed && (
          <section className="ia-recent" aria-label={label("最近对话", "Recent conversations")}>
            <h2>{label("最近对话", "Recent conversations")}</h2>
            {recent.length === 0 && (
              <p>{label("保存的对话会显示在这里", "Saved conversations appear here")}</p>
            )}
            {recent.map((item) => (
              <NavLink end key={item.id} to={"/chat/" + item.id} title={item.title}>
                <Icon name="chat" size={14} />
                <span>{item.title}</span>
              </NavLink>
            ))}
          </section>
        )}

        {!railCollapsed && <GettingStartedChecklist />}

        {!railCollapsed && (
          <div className="ib-v32-rail-craft-foot" data-testid="rail-active-pack-card">
            <SidebarPaperPlaneWatermark />
            <div className="cp-pack-switcher ib-v32-rail-pack-switcher" ref={packSwitcherRef}>
              <button
                type="button"
                className={`ib-v32-rail-pack-pill${packMenuOpen ? " is-open" : ""}`}
                data-testid="shell-pack-switcher"
                aria-expanded={packMenuOpen}
                aria-haspopup="menu"
                aria-label={label("切换行业能力包", "Switch domain pack")}
                title={
                  isDemoWorkspace
                    ? label("演示工作区为只读（不可切换能力包）", "Demo workspace is read-only")
                    : label("切换行业能力包", "Switch Domain Pack")
                }
                disabled={switchingPack}
                onClick={() => setPackMenuOpen((open) => !open)}
              >
                <span className="ib-v32-rail-pack-label">
                  {displayName.replace(/\s*[（(].*[)）]\s*$/, "").trim() || displayName} ·{" "}
                  {activePack.id === "ai-engineering"
                    ? label("AI 工程包", "AI Engineering")
                    : activePack.id === "management-consulting" ||
                        activePack.industry_key === "management_consulting"
                      ? label("管理咨询包", "Management Consulting")
                      : english
                        ? activePack.en_name || activePack.name
                        : activePack.zh_name || activePack.name}
                </span>
                <span className="ib-v32-rail-pack-caret" aria-hidden="true">
                  ▾
                </span>
              </button>
              {packMenuOpen && (
                <div
                  className="cp-pack-menu ib-v32-rail-pack-menu"
                  role="menu"
                  data-testid="shell-pack-menu"
                  aria-label={label("可用行业能力包", "Available domain packs")}
                >
                  {packCatalog.packs
                    .filter(
                      (pack) =>
                        pack.id === "ai-engineering" ||
                        pack.id === activePack.id,
                    )
                    .map((pack) => {
                      const selected = pack.id === activePack.id;
                      const capTag = pack.ui_capabilities.case_exhibit
                        ? label("案例推演 · 本地脱敏", "Case · Local Redaction")
                        : label("代码实证 · 本地插件", "Code Proof · Local Plugins");
                      return (
                        <button
                          key={pack.id}
                          type="button"
                          role="menuitemradio"
                          aria-checked={selected}
                          disabled={isDemoWorkspace || switchingPack || pack.id !== "ai-engineering"}
                          data-testid={`shell-pack-option-${pack.id}`}
                          className={`cp-pack-menu-item${selected ? " is-selected" : ""}`}
                          onClick={() => void handleSelectPack(pack)}
                        >
                          <div className="cp-pack-menu-title">
                            <strong>
                              {english ? pack.en_name || pack.name : pack.zh_name || pack.name}
                            </strong>
                            {selected && <Icon name="check" size={13} />}
                          </div>
                          <small>{capTag}</small>
                        </button>
                      );
                    })}
                  {isDemoWorkspace && (
                    <div className="cp-pack-menu-note">
                      {label("演示工作区为只读，登录后可自由切换。", "Demo workspace is read-only.")}
                    </div>
                  )}
                </div>
              )}
            </div>
            <div className="ib-v5-rail-links">
              <Link to="/docs" className="ib-v5-rail-link" data-testid="rail-docs-link">
                {label("架构文档", "Docs")}
              </Link>
              <Link to="/welcome" className="ib-v5-rail-link" data-testid="rail-welcome-link">
                {label("产品首页", "Product Home")}
              </Link>
              <FeedbackDialog
                key={workspace}
                triggerClassName="ib-v5-rail-link ib-v32-rail-feedback-btn"
                triggerLabelClassName="ia-theme-label"
                triggerTestId="shell-global-feedback-trigger"
                send={
                  workspaceApi
                    ? (submission, signal) =>
                        workspaceApi.send("/product-feedback", "POST", submission, {
                          signal,
                          mode: "same-origin",
                          redirect: "error",
                          expectedStatus: 200,
                        })
                    : sendLocalFeedback
                }
              />
            </div>
          </div>
        )}

        <div className="ia-account">
          {isOwner && (
            <Link
              to="/dev/telemetry"
              className="ia-dev-entry"
              data-testid="owner-dev-telemetry-link"
              title={label("开发者遥测控制台", "Developer Telemetry Console")}
              aria-label={label("开发者遥测控制台", "Developer Telemetry Console")}
            >
              <Icon name="layers" size={15} />
              {!railCollapsed && <span>{label("开发者控制台", "Dev Telemetry")}</span>}
            </Link>
          )}
          <button
            type="button"
            onClick={() => setWsOpen(true)}
            className="ia-account-switch"
            data-testid="cp-workspace-switcher-trigger"
            title={label("切换工作区", "Switch workspace")}
            aria-label={label("切换工作区", "Switch workspace")}
          >
            <span className="ia-avatar">{avatar}</span>
            {!railCollapsed && (
              <span className="ia-account-meta">
                <strong>{displayName}</strong>
                <small>
                  {overview?.workspace?.is_demo
                    ? label("演示工作区", "Demo workspace")
                    : overview?.workspace?.name || label("个人工作区", "Personal workspace")}
                </small>
              </span>
            )}
            {!railCollapsed && <Icon name="chevron" size={14} />}
          </button>
          {canSignOut && (
            <button
              type="button"
              className="ia-signout"
              onClick={signOut}
              title={t("shell.signOutWorkspace")}
              aria-label={t("shell.signOutWorkspace")}
            >
              <Icon name="arrow-right" size={15} />
              {!railCollapsed && <span>{t("shell.signOutWorkspace")}</span>}
            </button>
          )}
        </div>
      </aside>

      <div className="ia-main">
        <header className="ia-topbar">
          <div className="ia-location">
            <button
              ref={mobileMenuBtnRef}
              type="button"
              className="ia-mobile-menu-btn"
              data-tour-id="mobile-drawer-trigger"
              onClick={() => setMobileDrawerOpen((open) => !open)}
              aria-expanded={mobileDrawerOpen}
              aria-controls="ia-mobile-drawer"
              aria-label={label("打开导航菜单", "Open navigation menu")}
              title={label("打开导航菜单", "Open navigation menu")}
            >
              <Icon name="menu" size={18} />
            </button>
            <Icon name={page?.icon ?? "chat"} size={17} className="ia-location-icon" />
            <strong>{currentTitle}</strong>
            {overview?.workspace?.is_demo && (
              <span className="ia-demo">{label("演示数据", "Demo")}</span>
            )}
          </div>
          <div className="ia-top-tools">
            <EdgeStatusCapsule isDemo={isDemoWorkspace || workspace === "demo"} />
            <button
              type="button"
              className="ia-cmdk-trigger"
              data-tour-id="cmdk-trigger"
              onClick={() => {
                if (mobileDrawerOpen) drawerSkipFocusRestoreRef.current = true;
                setMobileDrawerOpen(false);
                setCmdOpen(true);
              }}
              aria-label={label("打开快捷命令面板 (⌘K)", "Open command palette (⌘K)")}
              aria-keyshortcuts="Meta+K Control+K"
            >
              <Icon name="search" size={14} />
              <span className="ia-cmdk-label">{label("搜索", "Search")}</span>
              <Keycap aria-hidden="true">⌘K</Keycap>
            </button>
            <div
              className="ib-v5-theme-pill"
              role="group"
              data-testid="workspace-theme-pill"
              aria-label={label("宣纸与松烟主题切换", "Xuan-Paper Day & Pine-Soot Night switch")}
            >
              <button
                type="button"
                className={`ib-v5-theme-seg${!dark ? " is-active" : ""}`}
                data-testid="workspace-theme-day"
                aria-pressed={!dark}
                onClick={() => setPreference("light")}
              >
                <SunIcon size={12} />
                <span>{label("宣纸", "Paper")}</span>
              </button>
              <button
                type="button"
                className={`ib-v5-theme-seg${dark ? " is-active" : ""}`}
                data-testid="workspace-theme-night"
                aria-pressed={dark}
                onClick={() => setPreference("dark")}
              >
                <MoonIcon size={12} />
                <span>{label("松烟", "Soot")}</span>
              </button>
            </div>
            {canInspectPrompt && isChat && location.pathname !== "/chat/exam" && (
              <button
                type="button"
                className={`ia-prompt-inspector-trigger ib-v32-icon-pill${promptInspectorOpen ? " is-active" : ""}`}
                data-testid="topbar-prompt-inspector-btn"
                aria-pressed={promptInspectorOpen}
                aria-label={label("打开 Prompt 透视与执行轨迹", "Toggle Prompt & Trace Inspector")}
                title={label(
                  "透视当轮 Prompt 拼装、记忆注入与执行轨迹",
                  "Inspect Prompt Assembly, Memory & Execution Trace",
                )}
                onClick={() => {
                  if (mobileDrawerOpen) drawerSkipFocusRestoreRef.current = true;
                  setMobileDrawerOpen(false);
                  window.dispatchEvent(new CustomEvent("interview-prompt-inspector-toggle"));
                }}
              >
                <Icon name="panel-right" size={15} />
              </button>
            )}
            <div data-tour-id="topbar-tasks-account" className="cp-topbar-tour-group">
              {isChat && (
                <Link
                  to="/chat?new=1"
                  className="cp-m-topbar-icon-btn cp-m-topbar-new-chat"
                  data-testid="mobile-topbar-new-chat"
                  aria-label={label("开启新对话", "New conversation")}
                  title={label("开启新对话", "New conversation")}
                >
                  <Icon name="edit" size={18} />
                </Link>
              )}
              {page?.to === "/library" && (
                <button
                  type="button"
                  className="cp-m-topbar-icon-btn cp-m-topbar-search"
                  data-testid="mobile-topbar-search"
                  aria-label={label("搜索资料库与命令", "Search library and commands")}
                  onClick={() => {
                    setMobileDrawerOpen(false);
                    setCmdOpen(true);
                  }}
                >
                  <Icon name="search" size={18} />
                </button>
              )}
              {railCollapsed && (
                <FeedbackDialog
                  key={`${workspace}-collapsed`}
                  triggerClassName="ib-v32-sr-feedback"
                  triggerLabelClassName="ia-theme-label"
                  triggerTestId="shell-global-feedback-trigger"
                  send={
                    workspaceApi
                      ? (submission, signal) =>
                          workspaceApi.send("/product-feedback", "POST", submission, {
                            signal,
                            mode: "same-origin",
                            redirect: "error",
                            expectedStatus: 200,
                          })
                      : sendLocalFeedback
                  }
                />
              )}
              <TaskCenterTopbarButton
                onBeforeOpen={() => {
                  if (mobileDrawerOpen) drawerSkipFocusRestoreRef.current = true;
                  setMobileDrawerOpen(false);
                  setMobileMoreOpen(false);
                }}
              />
              <button
                type="button"
                className={`cp-m-topbar-icon-btn cp-m-topbar-more-btn${promptInspectorOpen ? " has-indicator" : ""}`}
                data-testid="mobile-topbar-more-trigger"
                aria-expanded={mobileMoreOpen}
                aria-label={label("更多操作", "More actions")}
                title={label("更多操作", "More actions")}
                onClick={() => {
                  setMobileDrawerOpen(false);
                  setMobileMoreOpen((open) => !open);
                }}
              >
                <Icon name="more" size={20} />
              </button>
            </div>
          </div>
        </header>
        <main className="ia-stage ib-v32-paper-stage" data-page={page?.icon}>
          <YunlongStationeryBackdrop />
          <Outlet />
        </main>
        {renderNav("ia-mobile-nav", { mobile: true, tourId: "mobile-nav" })}
      </div>

      {mobileDrawerOpen && (
        <div
          className="ia-drawer-backdrop"
          onMouseDown={(event) => {
            drawerBackdropDownRef.current = event.target === event.currentTarget;
          }}
          onClick={(event) => {
            const shouldClose =
              !event || (drawerBackdropDownRef.current && event.target === event.currentTarget);
            drawerBackdropDownRef.current = false;
            if (shouldClose) setMobileDrawerOpen(false);
          }}
        >
          <aside
            ref={drawerRef}
            tabIndex={-1}
            id="ia-mobile-drawer"
            className="ia-drawer"
            role="dialog"
            aria-modal="true"
            aria-label={label("导航菜单", "Navigation menu")}
            onClick={(event) => event.stopPropagation()}
          >
            <header className="ia-drawer-head">
              <Link className="ia-brand" to="/chat" onClick={() => setMobileDrawerOpen(false)}>
                <span>
                  <BrandEmblem size={26} />
                </span>
                <span className="ia-brand-name">InterviewBuddy</span>
              </Link>
              <button
                ref={drawerCloseBtnRef}
                type="button"
                className="ia-drawer-close"
                onClick={() => setMobileDrawerOpen(false)}
                aria-label={label("关闭导航菜单", "Close navigation menu")}
              >
                <Icon name="close" size={18} />
              </button>
            </header>

            {overview?.workspace?.is_demo && (
              <div className="ia-drawer-demo">
                <span className="ia-demo">{label("演示数据", "Demo")}</span>
                <small>
                  {label(
                    "演示工作区 · 与个人数据隔离",
                    "Demo workspace · isolated from personal data",
                  )}
                </small>
              </div>
            )}

            <Link className="ia-new" to="/chat?new=1" onClick={() => setMobileDrawerOpen(false)}>
              <Icon name="plus" size={17} />
              <span>{label("新对话", "New conversation")}</span>
            </Link>

            {renderNav("ia-nav ia-drawer-nav", {
              onNavigate: () => setMobileDrawerOpen(false),
            })}

            <section
              className="ia-recent ia-drawer-recent"
              aria-label={label("最近对话", "Recent conversations")}
            >
              <h2>{label("最近对话", "Recent conversations")}</h2>
              {recent.length === 0 && (
                <p>{label("保存的对话会显示在这里", "Saved conversations appear here")}</p>
              )}
              {recent.map((item) => (
                <NavLink
                  end
                  key={item.id}
                  to={"/chat/" + item.id}
                  title={item.title}
                  onClick={() => setMobileDrawerOpen(false)}
                >
                  <Icon name="chat" size={14} />
                  <span>{item.title}</span>
                </NavLink>
              ))}
            </section>

            <footer className="ia-drawer-footer">
              <div className="cp-m-drawer-quick-row">
                <button
                  type="button"
                  className="cp-m-drawer-quick-btn"
                  data-testid="mobile-drawer-theme-btn"
                  onClick={toggleTheme}
                >
                  <Icon name={dark ? "sun" : "moon"} size={15} />
                  <span>{dark ? label("浅色模式", "Light mode") : label("深色模式", "Dark mode")}</span>
                </button>
                {isOwner && (
                  <Link
                    to="/dev/telemetry"
                    className="ia-dev-entry cp-m-drawer-quick-btn"
                    data-testid="owner-dev-telemetry-mobile-link"
                    onClick={() => setMobileDrawerOpen(false)}
                  >
                    <Icon name="layers" size={15} />
                    <span>{label("开发者控制台", "Dev Telemetry")}</span>
                  </Link>
                )}
              </div>
              <button
                type="button"
                className="ia-account-switch"
                onClick={() => {
                  drawerSkipFocusRestoreRef.current = true;
                  setMobileDrawerOpen(false);
                  setWsOpen(true);
                }}
              >
                <span className="ia-avatar">{avatar}</span>
                <span className="ia-account-meta">
                  <strong>{displayName}</strong>
                  <small>
                    {overview?.workspace?.is_demo
                      ? label("演示工作区", "Demo workspace")
                      : overview?.workspace?.name || label("个人工作区", "Personal workspace")}
                  </small>
                </span>
                <Icon name="chevron" size={14} />
              </button>
              {canSignOut && (
                <button
                  type="button"
                  className="ia-signout"
                  onClick={() => {
                    setMobileDrawerOpen(false);
                    signOut();
                  }}
                >
                  <Icon name="arrow-right" size={15} />
                  <span>{t("shell.signOutWorkspace")}</span>
                </button>
              )}
            </footer>
          </aside>
        </div>
      )}

      <MobileBottomSheet
        open={mobileMoreOpen}
        onClose={() => setMobileMoreOpen(false)}
        title={label("快捷工具", "Quick Tools")}
        testId="mobile-topbar-more-sheet"
        closeLabel={label("关闭快捷工具", "Close quick tools")}
      >
        <div className="cp-m-more-sheet-body">
          <section className="cp-m-more-ws-card" data-testid="mobile-more-workspace-card">
            <div className="cp-m-more-ws-top">
              <span className="cp-m-more-ws-label">{label("当前工作台", "Workspace")}</span>
              <span className={`cp-m-more-ws-pill${isDemoWorkspace || workspace === "demo" ? " is-demo" : " is-live"}`}>
                {isDemoWorkspace || workspace === "demo"
                  ? label("只读 Demo", "Read-Only Demo")
                  : label("个人空间 · 已同步", "Personal · Synced")}
              </span>
            </div>
            <div className="cp-m-more-ws-seg" role="group" aria-label={label("快速切换工作台", "Quick workspace switch")}>
              <button
                type="button"
                className={`cp-m-more-ws-btn${!(isDemoWorkspace || workspace === "demo") ? " is-active" : ""}`}
                data-testid="mobile-quick-switch-personal"
                onClick={() => {
                  setMobileMoreOpen(false);
                  let targetSlug = "personal";
                  try {
                    const saved = globalThis.sessionStorage?.getItem?.("cp-last-personal-ws");
                    if (saved && saved !== "demo") targetSlug = saved;
                  } catch {
                    /* ignore */
                  }
                  if (workspace === "demo" || isDemoWorkspace) {
                    switchWorkspace(targetSlug);
                  }
                }}
              >
                {label("我的求职工作台", "My Workspace")}
              </button>
              <button
                type="button"
                className={`cp-m-more-ws-btn${isDemoWorkspace || workspace === "demo" ? " is-active" : ""}`}
                data-testid="mobile-quick-switch-demo"
                onClick={() => {
                  setMobileMoreOpen(false);
                  if (workspace !== "demo") {
                    switchWorkspace("demo");
                  }
                }}
              >
                {label("只读 Demo 体验", "Read-Only Demo")}
              </button>
            </div>
          </section>

          <div className="cp-m-more-list cp-m-more-hairline-list">
            <button
              type="button"
              className="cp-m-more-row"
              data-testid="mobile-more-search"
              onClick={() => {
                setMobileMoreOpen(false);
                setCmdOpen(true);
              }}
            >
              <span className="cp-m-more-row-left">
                <Icon name="search" size={17} />
                <span>{label("全局搜索与跳转", "Search & jump")}</span>
              </span>
              <Icon name="chevron-right" size={15} />
            </button>

            <button
              type="button"
              className="cp-m-more-row"
              data-testid="mobile-more-tts"
              onClick={() => {
                setMobileMoreOpen(false);
                navigate("/settings?tab=models&focus=tts");
              }}
            >
              <span className="cp-m-more-row-left">
                <Icon name="audio" size={17} />
                <span>{label("语音与播客音色", "Voice & podcast audio")}</span>
              </span>
              <span className="cp-m-more-row-right">
                <span className="cp-m-more-tag">{label("配置", "Setup")}</span>
                <Icon name="chevron-right" size={15} />
              </span>
            </button>

            <button
              type="button"
              className="cp-m-more-row"
              data-testid="mobile-more-workspace"
              onClick={() => {
                setMobileMoreOpen(false);
                setWsOpen(true);
              }}
            >
              <span className="cp-m-more-row-left">
                <Icon name="user" size={17} />
                <span>{label("管理全部工作区", "Manage workspaces")}</span>
              </span>
              <span className="cp-m-more-row-right">
                <span className="cp-m-more-tag">{displayName}</span>
                <Icon name="chevron-right" size={15} />
              </span>
            </button>

            <button
              type="button"
              className="cp-m-more-row"
              data-testid="mobile-more-settings"
              onClick={() => {
                setMobileMoreOpen(false);
                navigate("/settings");
              }}
            >
              <span className="cp-m-more-row-left">
                <Icon name="settings" size={17} />
                <span>{label("全部设置与账号", "Settings & account")}</span>
              </span>
              <Icon name="chevron-right" size={15} />
            </button>

            <button
              type="button"
              className="cp-m-more-row"
              data-testid="mobile-more-edge"
              onClick={() => {
                setMobileMoreOpen(false);
                openEdgePairingDrawer();
              }}
            >
              <span className="cp-m-more-row-left">
                <Icon name="terminal" size={17} />
                <span>{label("电脑端代码协同（可选）", "Desktop code sync (optional)")}</span>
              </span>
              <span className="cp-m-more-row-right">
                <span className="cp-m-more-tag">{label("云端已同步", "Cloud synced")}</span>
                <Icon name="chevron-right" size={15} />
              </span>
            </button>

            <button
              type="button"
              className="cp-m-more-row"
              data-testid="mobile-more-feedback"
              onClick={() => {
                setMobileMoreOpen(false);
                setMobileFeedbackSignal((n) => n + 1);
              }}
            >
              <span className="cp-m-more-row-left">
                <Icon name="chat" size={17} />
                <span>{label("意见反馈", "Send feedback")}</span>
              </span>
              <Icon name="chevron-right" size={15} />
            </button>

            {isOwner && (
              <Link
                to="/dev/telemetry"
                className="cp-m-more-row"
                data-testid="mobile-more-dev"
                onClick={() => setMobileMoreOpen(false)}
              >
                <span className="cp-m-more-row-left">
                  <Icon name="layers" size={17} />
                  <span>{label("开发者控制台", "Dev Telemetry")}</span>
                </span>
                <Icon name="chevron-right" size={15} />
              </Link>
            )}
          </div>

          <div className="cp-m-more-pref-grid">
            <div className="cp-m-more-pref-chip">
              <span>{label("外观", "Theme")}</span>
              <div className="cp-m-more-pref-seg" role="group" aria-label={label("外观主题", "Theme")}>
                <button
                  type="button"
                  data-testid="mobile-more-theme"
                  className={!dark ? "is-active" : ""}
                  aria-pressed={!dark}
                  onClick={() => setPreference("light")}
                >
                  {label("宣纸", "Paper")}
                </button>
                <button
                  type="button"
                  data-testid="mobile-more-theme-dark"
                  className={dark ? "is-active" : ""}
                  aria-pressed={dark}
                  onClick={() => setPreference("dark")}
                >
                  {label("松烟", "Soot")}
                </button>
              </div>
            </div>
            <div className="cp-m-more-pref-chip">
              <span>{label("语言", "Lang")}</span>
              <div className="cp-m-more-pref-seg" role="group" aria-label={label("界面语言", "Language")}>
                <button
                  type="button"
                  className={!english ? "is-active" : ""}
                  aria-pressed={!english}
                  onClick={() => setLocale("zh-CN")}
                >
                  中文
                </button>
                <button
                  type="button"
                  className={english ? "is-active" : ""}
                  aria-pressed={english}
                  onClick={() => setLocale("en")}
                >
                  EN
                </button>
              </div>
            </div>
          </div>
        </div>
      </MobileBottomSheet>

      <FeedbackDialog
        key={`${workspace}-mobile-root`}
        hideTrigger
        openSignal={mobileFeedbackSignal}
        send={
          workspaceApi
            ? (submission, signal) =>
                workspaceApi.send("/product-feedback", "POST", submission, {
                  signal,
                  mode: "same-origin",
                  redirect: "error",
                  expectedStatus: 200,
                })
            : sendLocalFeedback
        }
      />

      <CommandPalette
        open={cmdOpen}
        onClose={closeCmd}
        onOpenMemory={openMemory}
        onToggleTheme={toggleTheme}
        onReplayWizard={() => void replayWizard()}
        onReplayTour={() => void replayTour()}
        dark={dark}
      />
    </div>
  );
}
