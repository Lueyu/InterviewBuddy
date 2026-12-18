import { Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link, NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import {
  authApi,
  normalizePackCatalogResponse,
  resolveActivePack,
  type DomainPackItem,
} from "../api/auth";
import { getWorkspace, sendLocalFeedback, workspaceStorageKey } from "../api/client";
import { openEdgePairingDrawer } from "../api/devices";
import { useAppState } from "../components/AppState";
import FeedbackDialog from "../components/FeedbackDialog";
import { canInspectPromptDiagnostics, useWorkspaceSession } from "../components/WorkspaceLogin";
import { setLocale, useLocale } from "../i18n";
import {
  useAppQuery,
  useOptionalQueryClient,
} from "../query/client";
import {
  packsListQuery,
  queryKeys,
  recentSessionsQuery,
  settingsOverviewQuery,
  type RecentSessionItem,
} from "../query/keys";
import {
  sessionActivityEvent,
  type SessionActivityDetail,
} from "./chat/useConversation";
import { prefetchRoute, scheduleWorkspaceWarmup } from "../query/prefetch";
import CommandPalette from "./CommandPalette";
import { useInterviewAppearance } from "./appearance";
import { SkeletonCard } from "./kit/MotionFeedback";
import { BrandEmblem } from "./kit/BrandEmblem";
import { Icon } from "./kit/Icon";
import { Keycap } from "./kit/TactileControls";
import GettingStartedChecklist from "./onboarding/GettingStartedChecklist";
import { EdgeStatusCapsule } from "./layout/EdgeStatusCapsule";
import { useAutoSyncLegacyByokToCloud } from "./settings/cloudByokSync";
import { useOnboarding } from "./onboarding/OnboardingContext";
import { TaskCenterProvider, useTaskCenter } from "./tasks/TaskCenterContext";
import { TaskCenterDrawer } from "./tasks/TaskCenterDrawer";
import { MobileBottomSheet } from "./mobile/MobileBottomSheet";
import { MobileFullscreenAction } from "./mobile/MobileFullscreenAction";
import { useIsMobile, useMediaQuery, useMobileKeyboardOpen } from "./mobile/useMobileViewport";
import { MoonIcon, SunIcon } from "../public/EditorialArtwork";
import {
  SidebarBrushMark,
  SidebarPaperPlaneWatermark,
  YunlongStationeryBackdrop,
} from "./kit/ConsoleArtwork";
import {
  formatDocumentTitle,
  matchSidebarDestinationIndex,
  MOBILE_NAV_DESTINATIONS,
  resolveRouteTitle,
  SIDEBAR_NAV_DESTINATIONS,
} from "./routes";

const FOCUSABLE_SELECTOR =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

type Recent = RecentSessionItem;
type Focusable = { focus: () => void; isConnected?: boolean };

const RAIL_WIDTH_MIN = 196;
const RAIL_WIDTH_MAX = 420;
const RAIL_WIDTH_DEFAULT = 224;

function clampRailWidth(raw: number): number {
  if (!Number.isFinite(raw)) return RAIL_WIDTH_DEFAULT;
  return Math.max(RAIL_WIDTH_MIN, Math.min(RAIL_WIDTH_MAX, Math.round(raw)));
}

function readRailWidth(storageKey: string): number {
  try {
    const value = localStorage.getItem(storageKey);
    if (!value) return RAIL_WIDTH_DEFAULT;
    const parsed = Number(value);
    return Number.isFinite(parsed) && parsed > 0 ? clampRailWidth(parsed) : RAIL_WIDTH_DEFAULT;
  } catch {
    return RAIL_WIDTH_DEFAULT;
  }
}

function isFocusable(value: unknown): value is Focusable {
  return (
    typeof value === "object" && value !== null && typeof (value as Focusable).focus === "function"
  );
}

function readRailCollapsed(storageKey: string): boolean | null {
  try {
    const value = localStorage.getItem(storageKey);
    return value === "true" || value === "false" ? value === "true" : null;
  } catch {
    return null;
  }
}

function matchDestinationIndex(pathname: string): number {
  return matchSidebarDestinationIndex(pathname);
}

interface SlidingSidebarNavProps {
  className: string;
  pathname: string;
  collapsed: boolean;
  tourId?: string;
  ariaLabel: string;
  label: (zh: string, en: string) => string;
  onNavigate?: () => void;
  onPrefetch?: (to: string) => void;
}

function SlidingSidebarNav({
  className,
  pathname,
  collapsed,
  tourId,
  ariaLabel,
  label,
  onNavigate,
  onPrefetch,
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
    const measure = () => {
      const rowHeight = el?.offsetHeight || 40;
      const height = Math.max(16, Math.round(rowHeight / 2));
      const rowTop = el?.offsetHeight ? el.offsetTop : activeIndex * 44;
      const top = rowTop + Math.round((rowHeight - height) / 2);
      setActiveBar(prev => prev.top === top && prev.height === height ? prev : { top, height });
    };
    measure();
    // Row labels can wrap temporarily while the rail expands, or after a font change.
    if (!el?.parentElement || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(el.parentElement);
    return () => observer.disconnect();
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
      {SIDEBAR_NAV_DESTINATIONS.map((item, idx) => {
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
            onMouseEnter={(e) => {
              handleItemHover(idx, e.currentTarget);
              onPrefetch?.(item.to);
            }}
            onFocus={(e) => {
              handleItemHover(idx, e.currentTarget);
              onPrefetch?.(item.to);
            }}
            onTouchStart={() => onPrefetch?.(item.to)}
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
  const { wsOpen } = useAppState();
  const session = useWorkspaceSession();
  const { canSignOut, signOut, account, isOwner, activeWorkspace } = session;
  const {
    state: onboardingState,
    refresh: refreshOnboarding,
    replayWizard,
    replayTour,
    markCompetencyVisited,
  } = useOnboarding();
  const workspace = activeWorkspace || getWorkspace();
  const railStorageKey = workspaceStorageKey("cp-rail-collapsed");
  const railWidthStorageKey = workspaceStorageKey("cp-rail-width");

  const queryClient = useOptionalQueryClient();
  const overviewQuery = useAppQuery(settingsOverviewQuery());
  const overview = overviewQuery.data;
  const workspaceMetaLoaded = Boolean(overview || onboardingState);
  const isDemoWorkspace =
    workspace === "demo" ||
    Boolean(overview?.workspace?.is_demo || onboardingState?.workspace?.is_demo);
  useAutoSyncLegacyByokToCloud({
    enabled: workspaceMetaLoaded && !isDemoWorkspace,
    workspace,
  });
  const packsQuery = useAppQuery(packsListQuery());
  const [optimisticPackId, setOptimisticPackId] = useState<string | null>(null);
  const packCatalog = useMemo(() => normalizePackCatalogResponse(packsQuery.data), [packsQuery.data]);
  const [packMenuOpen, setPackMenuOpen] = useState(false);
  const [switchingPack, setSwitchingPack] = useState(false);
  const packSwitcherRef = useRef<HTMLDivElement>(null);
  const recentQuery = useAppQuery(recentSessionsQuery(6));
  const recent: Recent[] = recentQuery.data ?? [];
  const [liveWorkingSessions, setLiveWorkingSessions] = useState<
    Record<number, { generating: boolean; stage?: string | null; at: number }>
  >({});
  const railResizeCleanupRef = useRef<(() => void) | null>(null);
  const [railPreference, setRailPreference] = useState<boolean | null>(() =>
    readRailCollapsed(railStorageKey),
  );
  const [railWidth, setRailWidth] = useState<number>(() => readRailWidth(railWidthStorageKey));
  const [railResizing, setRailResizing] = useState(false);
  const railWidthRef = useRef(railWidth);
  railWidthRef.current = railWidth;
  const [cmdOpen, setCmdOpen] = useState(false);
  const [mobileDrawerOpen, setMobileDrawerOpen] = useState(false);
  const [mobileMoreOpen, setMobileMoreOpen] = useState(false);
  const [mobileFeedbackSignal, setMobileFeedbackSignal] = useState(0);
  const [promptInspectorOpen, setPromptInspectorOpen] = useState(false);
  const isMobile = useIsMobile();
  const narrow = useMediaQuery("(max-width: 980px)");
  const location = useLocation();
  const urlSearch = new URLSearchParams(location.search);
  const urlHasStudySplit =
    location.pathname.startsWith("/chat") &&
    urlSearch.has("study_note") &&
    !urlSearch.has("report");
  const [studySplitActive, setStudySplitActive] = useState(false);
  useEffect(() => {
    const onStudySplit = (ev: Event) => {
      const detail = (ev as CustomEvent<{ open?: boolean }>).detail;
      setStudySplitActive(Boolean(detail?.open));
    };
    window.addEventListener("cp-study-split-changed", onStudySplit);
    return () => window.removeEventListener("cp-study-split-changed", onStudySplit);
  }, []);
  const railCollapsed =
    (studySplitActive || urlHasStudySplit) && !isMobile
      ? true
      : (railPreference ?? (narrow && !isMobile));
  useMobileKeyboardOpen(isMobile);

  const mobileMenuBtnRef = useRef<HTMLButtonElement>(null);
  const mobileMoreBtnRef = useRef<HTMLButtonElement>(null);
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

  const navigate = useNavigate();
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);

  const matchedHubIdx = matchDestinationIndex(location.pathname);
  const page = matchedHubIdx >= 0 ? SIDEBAR_NAV_DESTINATIONS[matchedHubIdx] : undefined;
  const currentTitle = resolveRouteTitle(location.pathname, english, isMobile);
  const stageRef = useRef<HTMLElement>(null);
  const settingsTab = location.pathname === "/settings" ? new URLSearchParams(location.search).get("tab") : null;

  useLayoutEffect(() => {
    if (!location.hash && stageRef.current) stageRef.current.scrollTop = 0;
  }, [location.pathname, settingsTab, location.hash]);
  const isChat = matchedHubIdx === 0;

  useEffect(() => {
    if (typeof document !== "undefined") {
      document.title = formatDocumentTitle(location.pathname, english);
    }
  }, [location.pathname, english]);
  const displayName =
    account?.display_name ||
    account?.username ||
    overview?.account?.display_name ||
    overview?.workspace?.name ||
    "InterviewBuddy";
  const avatar = Array.from(displayName)[0] ?? "C";

  useEffect(() => {
    if (location.pathname === "/twin") {
      void markCompetencyVisited();
    }
  }, [location.pathname, markCompetencyVisited]);

  useEffect(() => {
    setRailPreference(readRailCollapsed(railStorageKey));
    setLiveWorkingSessions({});
  }, [railStorageKey]);

  useEffect(() => {
    setRailWidth(readRailWidth(railWidthStorageKey));
  }, [railWidthStorageKey]);

  useEffect(() => () => {
    railResizeCleanupRef.current?.();
  }, []);

  // Listen to immediate session generation activity events so the sidebar working badge updates with 0ms lag
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.addEventListener !== "function") return;
    const onActivity = (event: Event) => {
      const detail = (event as CustomEvent<SessionActivityDetail>).detail;
      if (!detail || typeof detail.sessionId !== "number") return;
      const now = Date.now();
      setLiveWorkingSessions((prev) => {
        const cur = prev[detail.sessionId];
        if (cur?.generating === detail.generating && cur?.stage === (detail.stage ?? null)) return prev;
        return {
          ...prev,
          [detail.sessionId]: { generating: detail.generating, stage: detail.stage ?? null, at: now },
        };
      });
    };
    window.addEventListener(sessionActivityEvent, onActivity);
    return () => window.removeEventListener(sessionActivityEvent, onActivity);
  }, []);

  const recentRefetchRef = useRef(recentQuery.refetch);
  recentRefetchRef.current = recentQuery.refetch;
  const recentDataUpdatedAt = (recentQuery as { dataUpdatedAt?: number }).dataUpdatedAt ?? 0;

  // Reconcile optimistic sidebar activity overrides once fresh server session data catches up
  useEffect(() => {
    if (!recentQuery.data) return;
    const serverTs = recentDataUpdatedAt || Date.now();
    const byId = new Map<number, Recent>();
    for (const item of recentQuery.data) byId.set(item.id, item);
    setLiveWorkingSessions((prev) => {
      const keys = Object.keys(prev);
      if (keys.length === 0) return prev;
      let changed = false;
      const next: Record<number, { generating: boolean; stage?: string | null; at: number }> = {};
      const now = Date.now();
      for (const key of keys) {
        const sid = Number(key);
        const entry = prev[sid];
        if (!entry) continue;
        const srv = byId.get(sid);
        if (srv) {
          const srvGen = Boolean(srv.is_generating);
          if (srvGen === entry.generating || serverTs >= entry.at + 1500) {
            changed = true;
            continue;
          }
        } else if (now - entry.at > 15_000) {
          changed = true;
          continue;
        }
        next[sid] = entry;
      }
      return changed ? next : prev;
    });
  }, [recentQuery.data, recentDataUpdatedAt]);

  const isSessionWorking = useCallback(
    (item: Recent): boolean => {
      const live = liveWorkingSessions[item.id];
      if (live !== undefined) return live.generating;
      return Boolean(item.is_generating);
    },
    [liveWorkingSessions],
  );

  const anySessionWorking = useMemo(
    () =>
      recent.some((item) => isSessionWorking(item)) ||
      Object.values(liveWorkingSessions).some((entry) => entry.generating),
    [recent, isSessionWorking, liveWorkingSessions],
  );

  // Gently reconcile sidebar session working states only while at least one session is actively generating
  useEffect(() => {
    if (!anySessionWorking) return;
    const timer = setInterval(() => {
      if (queryClient) {
        void queryClient.invalidateQueries({ queryKey: queryKeys.recentSessions(6) });
      } else {
        void recentRefetchRef.current();
      }
    }, 4000);
    return () => clearInterval(timer);
  }, [anySessionWorking, queryClient]);

  const persistRailWidth = useCallback(
    (nextWidth: number) => {
      const clamped = clampRailWidth(nextWidth);
      setRailWidth(clamped);
      try {
        localStorage.setItem(railWidthStorageKey, String(clamped));
      } catch {
        /* ignore private storage errors */
      }
    },
    [railWidthStorageKey],
  );

  const startRailResize = useCallback(
    (event: React.PointerEvent<HTMLDivElement>) => {
      if (railCollapsed || isMobile || event.button !== 0) return;
      event.preventDefault();
      railResizeCleanupRef.current?.();
      const startX = event.clientX;
      const startWidth = railWidthRef.current;
      setRailResizing(true);
      const prevCursor = document.body.style.cursor;
      const prevSelect = document.body.style.userSelect;
      document.body.style.cursor = "col-resize";
      document.body.style.userSelect = "none";

      const onMove = (moveEvt: PointerEvent) => {
        const next = clampRailWidth(startWidth + (moveEvt.clientX - startX));
        setRailWidth(next);
      };
      const cleanup = (commit: boolean) => {
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", onUp);
        window.removeEventListener("pointercancel", onUp);
        document.body.style.cursor = prevCursor;
        document.body.style.userSelect = prevSelect;
        railResizeCleanupRef.current = null;
        setRailResizing(false);
        if (commit) {
          persistRailWidth(railWidthRef.current);
        }
      };
      const onUp = () => cleanup(true);
      railResizeCleanupRef.current = () => cleanup(false);
      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
      window.addEventListener("pointercancel", onUp);
    },
    [railCollapsed, isMobile, persistRailWidth],
  );

  useEffect(() => {
    setMobileDrawerOpen(false);
    setMobileMoreOpen(false);
    if (!location.pathname.startsWith("/chat")) {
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
    if (!isMobile) {
      setMobileDrawerOpen(false);
      setMobileMoreOpen(false);
    }
  }, [isMobile]);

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

  const { refetch: refetchOverview } = overviewQuery;
  const { refetch: refetchPacks } = packsQuery;
  const { refetch: refetchRecent } = recentQuery;

  useEffect(() => {
    return scheduleWorkspaceWarmup({ client: queryClient, isOwner });
  }, [queryClient, isOwner, workspace]);

  // Fallback listeners only when mounted standalone in unit tests without AppQueryProvider
  useEffect(() => {
    if (queryClient) return;
    const refreshOverview = () => {
      void refetchOverview();
    };
    const refreshPacks = () => {
      void refetchPacks();
    };
    window.addEventListener("interview-context-changed", refreshOverview);
    window.addEventListener("interview-context-changed", refreshPacks);
    window.addEventListener("interview-pack-changed", refreshPacks);
    return () => {
      window.removeEventListener("interview-context-changed", refreshOverview);
      window.removeEventListener("interview-context-changed", refreshPacks);
      window.removeEventListener("interview-pack-changed", refreshPacks);
    };
  }, [queryClient, refetchOverview, refetchPacks]);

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
    activePackId: optimisticPackId ?? packCatalog.activePackId,
    industryKey:
      (typeof ovWs?.industry_key === "string" ? ovWs.industry_key : null) ??
      onboardingState?.workspace?.industry_key ??
      null,
    showRepoConnector: onboardingState?.workspace?.show_repo_connector ?? null,
  });
  async function handleSelectPack(pack: DomainPackItem) {
    setPackMenuOpen(false);
    if (switchingPack || pack.id === activePack.id) return;
    setOptimisticPackId(pack.id);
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
      setOptimisticPackId(null);
      window.dispatchEvent(new CustomEvent("interview-pack-changed", { detail: { packId: pack.id } }));
      window.dispatchEvent(new Event("interview-context-changed"));
    } catch {
      /* non-blocking: refresh packs to restore server truth */
      setOptimisticPackId(null);
      void refetchPacks();
    } finally {
      setSwitchingPack(false);
    }
  }

  // Fallback listener only when mounted standalone without AppQueryProvider
  useEffect(() => {
    if (queryClient) return;
    const refresh = () => {
      void refetchRecent();
    };
    window.addEventListener("study-history-changed", refresh);
    return () => {
      window.removeEventListener("study-history-changed", refresh);
    };
  }, [queryClient, refetchRecent]);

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

  const canInspectPrompt = canInspectPromptDiagnostics({ ...session, activeWorkspace: workspace });

  const openMemory = useCallback(() => {
    if (!canInspectPrompt) {
      navigate("/library/memory");
      return;
    }
    if (isChat) {
      window.dispatchEvent(new CustomEvent("interview-memory-open"));
    } else {
      navigate("/chat?memory=1");
    }
  }, [canInspectPrompt, isChat, navigate]);

  const toggleTheme = useCallback(() => {
    setPreference(dark ? "light" : "dark");
  }, [dark, setPreference]);

  const closeCmd = useCallback(() => {
    setCmdOpen(false);
  }, []);

  function toggleRail() {
    const next = !railCollapsed;
    setRailPreference(next);
    try {
      localStorage.setItem(railStorageKey, String(next));
    } catch {
      /* Storage may be unavailable in private browsing. */
    }
  }

  const handlePrefetchRoute = useCallback(
    (to: string) => {
      prefetchRoute(to, { client: queryClient, isOwner });
    },
    [queryClient, isOwner],
  );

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
          ariaLabel={label("主导航", "Main navigation")}
          label={label}
          onNavigate={options?.onNavigate}
          onPrefetch={handlePrefetchRoute}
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
        {MOBILE_NAV_DESTINATIONS.map((item) => {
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
              onMouseEnter={() => handlePrefetchRoute(item.to)}
              onFocus={() => handlePrefetchRoute(item.to)}
              onTouchStart={() => handlePrefetchRoute(item.to)}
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
    <div
      className="ia-shell"
      data-rail-collapsed={railCollapsed ? "true" : "false"}
      data-rail-resizing={railResizing ? "true" : "false"}
      style={{ "--ia-rail-width": `${railWidth}px` } as React.CSSProperties}
    >
      <a
        href="#ia-main-content"
        className="ia-skip-link"
        data-testid="skip-to-main-link"
      >
        {label("跳至正文内容", "Skip to main content")}
      </a>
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

        <div className="ia-rail-scroll">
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

          {railCollapsed && (
            <FeedbackDialog
              key={`${workspace}-collapsed`}
              triggerClassName="ia-rail-feedback"
              triggerLabelClassName="ib-v32-sr-only"
              triggerTestId="shell-global-feedback-trigger"
              send={sendLocalFeedback}
            />
          )}

          {!railCollapsed && (
            <div className="ia-rail-activity">
              <section className="ia-recent" aria-label={label("最近对话", "Recent conversations")}>
                <h2>{label("最近对话", "Recent conversations")}</h2>
                {recent.length === 0 && (
                  <p>{label("保存的对话会显示在这里", "Saved conversations appear here")}</p>
                )}
                {recent.map((item) => {
                  const working = isSessionWorking(item);
                  return (
                    <NavLink
                      end
                      key={item.id}
                      to={"/chat/" + item.id}
                      title={working ? `${item.title} (${label("工作中", "Working")})` : item.title}
                      data-working={working ? "true" : undefined}
                      onMouseEnter={() => handlePrefetchRoute("/chat/" + item.id)}
                      onFocus={() => handlePrefetchRoute("/chat/" + item.id)}
                    >
                      {working ? (
                        <span
                          className="ia-recent-working-spinner"
                          aria-hidden="true"
                          data-testid="recent-session-working-spinner"
                        />
                      ) : (
                        <Icon name="chat" size={14} />
                      )}
                      <span className="ia-recent-title">{item.title}</span>
                      {working && (
                        <span
                          className="ia-recent-working-badge"
                          data-testid="recent-session-working-badge"
                          aria-label={label("正在生成回复", "Generating reply")}
                        >
                          {label("工作中", "Working")}
                        </span>
                      )}
                    </NavLink>
                  );
                })}
              </section>
              <GettingStartedChecklist />
            </div>
          )}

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
                  title={label("切换行业能力包", "Switch Domain Pack")}
                  disabled={switchingPack}
                  onClick={() => setPackMenuOpen((open) => !open)}
                >
                  <span className="ib-v32-rail-pack-label">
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
                          ? label("案例推演 · 图表分析", "Case · Exhibit Analysis")
                          : label("代码实证 · 本地插件", "Code Proof · Local Plugins");
                        return (
                          <button
                            key={pack.id}
                            type="button"
                            role="menuitemradio"
                            aria-checked={selected}
                            disabled={switchingPack || pack.id !== "ai-engineering"}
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
                  </div>
                )}
              </div>
              <div className="ib-v5-rail-links">
                <Link to="/docs" className="ib-v5-rail-link" data-testid="rail-docs-link">
                  {label("架构文档", "Docs")}
                </Link>
                <Link to="/welcome" className="ib-v5-rail-link" data-testid="rail-welcome-link">
                  {label("产品首页", "Home")}
                </Link>
                <FeedbackDialog
                  key={workspace}
                  triggerClassName="ib-v5-rail-link ib-v32-rail-feedback-btn"
                  triggerLabelClassName="ib-v32-rail-feedback-label"
                  triggerTestId="shell-global-feedback-trigger"
                  send={sendLocalFeedback}
                />
              </div>
            </div>
          )}
        </div>

        <div className="ia-account">
          {isOwner && (
            <Link
              to="/dev/telemetry"
              className="ia-dev-entry"
              data-testid="owner-dev-telemetry-link"
              title={label("开发者控制台", "Developer Console")}
              aria-label={label("开发者控制台", "Developer Console")}
            >
              <Icon name="layers" size={15} />
              {!railCollapsed && <span>{label("开发者控制台", "Dev Console")}</span>}
            </Link>
          )}
          <button
            type="button"
            onClick={() => navigate("/settings?tab=account")}
            className="ia-account-switch"
            data-testid="cp-account-profile-trigger"
            title={label("账号与资料设置", "Account & profile settings")}
            aria-label={label("账号与资料设置", "Account & profile settings")}
          >
            <span className="ia-avatar">{avatar}</span>
            {!railCollapsed && (
              <span className="ia-account-meta">
                <strong title={displayName}>{displayName}</strong>
                <small>{label("账号与资料设置", "Account & profile")}</small>
              </span>
            )}
          </button>
          {canSignOut && (
            <button
              type="button"
              className="ia-signout"
              onClick={signOut}
              title={label("退出登录", "Sign out")}
              aria-label={label("退出登录", "Sign out")}
            >
              <Icon name="logout" size={16} />
            </button>
          )}
        </div>
        {!railCollapsed && !isMobile && (
          <div
            role="separator"
            tabIndex={0}
            aria-orientation="vertical"
            aria-label={label("拖动调整侧边栏宽度，双击重置", "Drag to resize sidebar, double-click to reset")}
            aria-valuemin={RAIL_WIDTH_MIN}
            aria-valuemax={RAIL_WIDTH_MAX}
            aria-valuenow={railWidth}
            data-testid="sidebar-rail-resizer"
            className={`ia-rail-resizer${railResizing ? " is-dragging" : ""}`}
            title={label("拖动调整侧边栏宽度（双击恢复默认）", "Drag to resize sidebar (double-click to reset)")}
            onPointerDown={startRailResize}
            onDoubleClick={() => persistRailWidth(RAIL_WIDTH_DEFAULT)}
            onKeyDown={(event) => {
              if (event.key === "ArrowRight") {
                event.preventDefault();
                persistRailWidth(railWidth + 16);
              } else if (event.key === "ArrowLeft") {
                event.preventDefault();
                persistRailWidth(railWidth - 16);
              } else if (event.key === "Home") {
                event.preventDefault();
                persistRailWidth(RAIL_WIDTH_DEFAULT);
              }
            }}
          />
        )}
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
          </div>
          <div className="ia-top-tools">
            <EdgeStatusCapsule />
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
            {canInspectPrompt && isChat && (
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
              <TaskCenterTopbarButton
                onBeforeOpen={() => {
                  if (mobileDrawerOpen) drawerSkipFocusRestoreRef.current = true;
                  setMobileDrawerOpen(false);
                  setMobileMoreOpen(false);
                }}
              />
              <Link
                to="/settings"
                className={`cp-m-topbar-icon-btn cp-m-topbar-settings-btn${location.pathname.startsWith("/settings") || location.pathname.startsWith("/plugins") ? " is-active" : ""}`}
                data-testid="mobile-topbar-settings-btn"
                aria-label={label("设置", "Settings")}
                title={label("设置", "Settings")}
              >
                <Icon name="settings" size={18} />
              </Link>
              <button
                type="button"
                className={`cp-m-topbar-icon-btn cp-m-topbar-more-btn${promptInspectorOpen ? " has-indicator" : ""}`}
                data-testid="mobile-topbar-more-trigger"
                ref={mobileMoreBtnRef}
                aria-expanded={mobileMoreOpen}
                aria-label={label("更多操作", "More actions")}
                title={label("更多操作", "More actions")}
                onClick={() => {
                  // WebKit may leave focus on the page when a button is tapped.
                  mobileMoreBtnRef.current?.focus({ preventScroll: true });
                  setMobileDrawerOpen(false);
                  setMobileMoreOpen((open) => !open);
                }}
              >
                <Icon name="more" size={20} />
              </button>
            </div>
          </div>
        </header>
        <main
          id="ia-main-content"
          ref={stageRef}
          tabIndex={-1}
          className="ia-stage ib-v32-paper-stage"
          data-page={page?.icon}
        >
          <YunlongStationeryBackdrop />
          <Suspense
            fallback={
              <div
                className="cp-workspace-suspense"
                role="status"
                aria-label={label("正在加载视图…", "Loading view…")}
              >
                <SkeletonCard lines={3} />
              </div>
            }
          >
            <Outlet />
          </Suspense>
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
              {recent.map((item) => {
                const working = isSessionWorking(item);
                return (
                  <NavLink
                    end
                    key={item.id}
                    to={"/chat/" + item.id}
                    title={working ? `${item.title} (${label("工作中", "Working")})` : item.title}
                    data-working={working ? "true" : undefined}
                    onClick={() => setMobileDrawerOpen(false)}
                  >
                    {working ? (
                      <span
                        className="ia-recent-working-spinner"
                        aria-hidden="true"
                      />
                    ) : (
                      <Icon name="chat" size={14} />
                    )}
                    <span className="ia-recent-title">{item.title}</span>
                    {working && (
                      <span className="ia-recent-working-badge">
                        {label("工作中", "Working")}
                      </span>
                    )}
                  </NavLink>
                );
              })}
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
                  navigate("/settings?tab=account");
                }}
              >
                <span className="ia-avatar">{avatar}</span>
                <span className="ia-account-meta">
                  <strong>{displayName}</strong>
                  <small>{label("账号与资料设置", "Account & profile")}</small>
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
                  <span>{label("退出登录", "Sign out")}</span>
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

            <MobileFullscreenAction onClose={() => setMobileMoreOpen(false)} />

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
              data-testid="mobile-more-settings"
              onClick={() => {
                setMobileMoreOpen(false);
                navigate("/settings");
              }}
            >
              <span className="cp-m-more-row-left">
                <Icon name="settings" size={17} />
                <span>{label("账号与全部设置", "Settings & account")}</span>
              </span>
              <span className="cp-m-more-row-right">
                <span className="cp-m-more-tag">{displayName}</span>
                <Icon name="chevron-right" size={15} />
              </span>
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
        send={sendLocalFeedback}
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
