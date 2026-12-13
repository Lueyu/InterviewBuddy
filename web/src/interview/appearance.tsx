import {
  createContext,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { workspaceStorageKey } from "../api/client";
import {
  IB_THEME_STORAGE_KEY,
  setEditorialTheme,
  syncEditorialThemeFromPreference,
  useEditorialTheme,
} from "../public/editorialTheme";

export type ThemePreference = "light" | "dark" | "system";

export function currentTheme(): "light" | "dark" {
  try {
    const v3 = globalThis.localStorage?.getItem(IB_THEME_STORAGE_KEY);
    if (v3 === "day") return "light";
    if (v3 === "night") return "dark";
    const key = workspaceStorageKey("cp-theme");
    const saved =
      globalThis.localStorage?.getItem(key) ??
      (key !== "cp-theme" ? globalThis.localStorage?.getItem("cp-theme") : null);
    if (saved === "light" || saved === "dark") return saved;
    if (saved === "system" && typeof window !== "undefined" && typeof window.matchMedia === "function") {
      return window.matchMedia(darkQuery).matches ? "dark" : "light";
    }
    const existing = typeof document !== "undefined" ? document.documentElement?.dataset?.theme : undefined;
    if (existing === "light" || existing === "dark") return existing;
  } catch {
    /* storage unavailable */
  }
  return typeof document !== "undefined" && document.documentElement?.dataset?.theme === "dark" ? "dark" : "light";
}
type Appearance = {
  preference: ThemePreference;
  dark: boolean;
  setPreference: (value: ThemePreference) => void;
};

const AppearanceContext = createContext<Appearance | null>(null);
const darkQuery = "(prefers-color-scheme: dark)";

export function InterviewAppearance({ children }: { children: ReactNode }) {
  const key = workspaceStorageKey("cp-theme");
  const [editorialMode] = useEditorialTheme();
  const [preference, update] = useState<ThemePreference>(() => {
    try {
      const stored = globalThis.localStorage?.getItem(key);
      if (stored === "light" || stored === "dark" || stored === "system") return stored;
      const v3 = globalThis.localStorage?.getItem(IB_THEME_STORAGE_KEY);
      if (v3 === "day") return "light";
      if (v3 === "night") return "dark";
      return "system";
    } catch {
      return "system";
    }
  });
  const [systemDark, setSystemDark] = useState(() =>
    typeof window !== "undefined" && typeof window.matchMedia === "function"
      ? window.matchMedia(darkQuery).matches
      : false,
  );

  // Sync external editorialTheme changes (e.g. clicking [☀ 宣纸 | ☾ 松烟] in VoiceCallPod or PublicChrome)
  useEffect(() => {
    try {
      const explicitV3 = globalThis.localStorage?.getItem(IB_THEME_STORAGE_KEY);
      if (explicitV3 === "day" && preference === "dark") {
        update("light");
      } else if (explicitV3 === "night" && preference === "light") {
        update("dark");
      }
    } catch {
      /* ignore storage errors */
    }
  }, [editorialMode, preference]);

  const dark = preference === "system" ? systemDark : preference === "dark";
  const [transitioning, setTransitioning] = useState(false);
  const transitionTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (transitionTimerRef.current) clearTimeout(transitionTimerRef.current);
    };
  }, []);

  useLayoutEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const query = window.matchMedia(darkQuery);
    const changed = () => setSystemDark(query.matches);
    query.addEventListener("change", changed);
    changed();
    return () => query.removeEventListener("change", changed);
  }, []);

  useLayoutEffect(() => {
    if (typeof document === "undefined" || !document.documentElement) return;
    const root = document.documentElement;
    const previous = root.dataset.theme;
    const theme = dark ? "dark" : "light";
    root.dataset.theme = theme;
    root.dataset.ibTheme = dark ? "night" : "day";
    if (root.style) {
      root.style.colorScheme = theme;
      root.style.backgroundColor = dark ? "#141311" : "#F6F3EC";
    }
    return () => {
      if (previous) root.dataset.theme = previous;
      else delete root.dataset.theme;
    };
  }, [dark]);

  function setPreference(value: ThemePreference) {
    const nextDark = value === "system" ? systemDark : value === "dark";
    try {
      globalThis.localStorage?.setItem(key, value);
      globalThis.localStorage?.setItem("cp-theme", nextDark ? "dark" : "light");
    } catch {
      /* ignore storage errors */
    }
    if (value === "light" || value === "dark") {
      setEditorialTheme(value === "dark" ? "night" : "day");
    } else {
      syncEditorialThemeFromPreference(value, nextDark);
    }
    if (value !== preference) {
      setTransitioning(true);
      if (transitionTimerRef.current) clearTimeout(transitionTimerRef.current);
      transitionTimerRef.current = setTimeout(() => setTransitioning(false), 240);
    }
    update(value);
  }

  return (
    <AppearanceContext.Provider value={{ preference, dark, setPreference }}>
      <div
        className="interview-app"
        data-interview-theme={dark ? "dark" : "light"}
        data-ib-theme={dark ? "night" : "day"}
        data-theme-transition={transitioning ? "true" : undefined}
      >
        {children}
      </div>
    </AppearanceContext.Provider>
  );
}

export function useInterviewAppearance() {
  const appearance = useContext(AppearanceContext);
  if (!appearance) throw new Error("Interview appearance requires a workspace");
  return appearance;
}

export function useOptionalInterviewAppearance() {
  return useContext(AppearanceContext);
}
