import { useSyncExternalStore } from 'react';
import { workspaceStorageKey } from '../api/client';

export type EditorialThemeMode = 'day' | 'night';
export type OsCommandTab = 'powershell' | 'posix';

export const IB_THEME_STORAGE_KEY = 'ib-theme-v3';
export const IB_OS_TAB_STORAGE_KEY = 'ib-os-tab-v3';
export const IB_SESSION_HINT_KEY = 'ib-has-session-v3';

const themeListeners = new Set<() => void>();
const osTabListeners = new Set<() => void>();

function notifyThemeListeners(): void {
  for (const listener of themeListeners) {
    listener();
  }
}

function notifyOsTabListeners(): void {
  for (const listener of osTabListeners) {
    listener();
  }
}

export function readEditorialTheme(): EditorialThemeMode {
  try {
    const v3 = globalThis.localStorage?.getItem?.(IB_THEME_STORAGE_KEY);
    if (v3 === 'day' || v3 === 'night') return v3;

    const wsKey = workspaceStorageKey('cp-theme');
    const legacy =
      globalThis.localStorage?.getItem?.(wsKey) ??
      globalThis.localStorage?.getItem?.('cp-theme');
    if (legacy === 'dark') return 'night';
    if (legacy === 'light') return 'day';
  } catch {
    /* storage unavailable */
  }
  return 'day';
}

export function applyEditorialThemeToDom(mode: EditorialThemeMode): void {
  if (typeof document === 'undefined' || !document.documentElement) return;
  const root = document.documentElement;
  const legacyTheme = mode === 'night' ? 'dark' : 'light';
  root.dataset.ibTheme = mode;
  root.dataset.theme = legacyTheme;
  if (root.style) {
    root.style.colorScheme = legacyTheme;
    root.style.backgroundColor = mode === 'night' ? '#141311' : '#F6F3EC';
  }
}

export function setEditorialTheme(mode: EditorialThemeMode): void {
  const legacyTheme = mode === 'night' ? 'dark' : 'light';
  try {
    globalThis.localStorage?.setItem?.(IB_THEME_STORAGE_KEY, mode);
    globalThis.localStorage?.setItem?.('cp-theme', legacyTheme);
    const wsKey = workspaceStorageKey('cp-theme');
    if (wsKey !== 'cp-theme') {
      globalThis.localStorage?.setItem?.(wsKey, legacyTheme);
    }
  } catch {
    /* storage unavailable */
  }
  applyEditorialThemeToDom(mode);
  notifyThemeListeners();
}

export function syncEditorialThemeFromPreference(pref: 'light' | 'dark' | 'system', resolvedDark: boolean): void {
  const mode: EditorialThemeMode =
    pref === 'dark' ? 'night' : pref === 'light' ? 'day' : resolvedDark ? 'night' : 'day';
  try {
    globalThis.localStorage?.setItem?.(IB_THEME_STORAGE_KEY, mode);
    globalThis.localStorage?.setItem?.('cp-theme', mode === 'night' ? 'dark' : 'light');
  } catch {
    /* storage unavailable */
  }
  if (typeof document !== 'undefined' && document.documentElement) {
    document.documentElement.dataset.ibTheme = mode;
  }
  notifyThemeListeners();
}

export function useEditorialTheme(): [EditorialThemeMode, (next: EditorialThemeMode) => void] {
  const mode = useSyncExternalStore(
    (listener) => {
      themeListeners.add(listener);
      return () => themeListeners.delete(listener);
    },
    readEditorialTheme,
    () => 'day' as EditorialThemeMode,
  );
  return [mode, setEditorialTheme];
}

export function detectDefaultOsTab(): OsCommandTab {
  try {
    const ua = globalThis.navigator?.userAgent || '';
    const platform = globalThis.navigator?.platform || '';
    if (/Win/i.test(ua) || /Win/i.test(platform)) return 'powershell';
    if (/Mac|Linux|X11|Ubuntu|Debian|Fedora/i.test(ua) || /Mac|Linux/i.test(platform)) return 'posix';
  } catch {
    /* non-browser env */
  }
  return 'powershell';
}

export function readPersistedOsTab(): OsCommandTab {
  try {
    const saved = globalThis.localStorage?.getItem?.(IB_OS_TAB_STORAGE_KEY);
    if (saved === 'powershell' || saved === 'posix') return saved;
  } catch {
    /* storage unavailable */
  }
  return detectDefaultOsTab();
}

export function setPersistedOsTab(tab: OsCommandTab): void {
  try {
    globalThis.localStorage?.setItem?.(IB_OS_TAB_STORAGE_KEY, tab);
  } catch {
    /* storage unavailable */
  }
  notifyOsTabListeners();
}

export function usePersistedOsTab(): [OsCommandTab, (next: OsCommandTab) => void] {
  const tab = useSyncExternalStore(
    (listener) => {
      osTabListeners.add(listener);
      return () => osTabListeners.delete(listener);
    },
    readPersistedOsTab,
    () => 'powershell' as OsCommandTab,
  );
  return [tab, setPersistedOsTab];
}

export function resolveServerOrigin(): string {
  try {
    const configured = import.meta.env?.VITE_API_BASE;
    const origin = configured && /^https?:\/\//i.test(configured)
      ? new URL(configured).origin
      : globalThis.window?.location?.origin;
    if (origin && origin !== 'null' && /^https?:\/\//i.test(origin)) {
      return origin.replace(/\/+$/, '');
    }
  } catch {
    /* fallback below */
  }
  return 'https://interview-buddy.com';
}

export function hasStoredAuthSession(): boolean {
  try {
    const token = globalThis.sessionStorage?.getItem?.('cp-login-token');
    if (token) return true;
    const acct = globalThis.sessionStorage?.getItem?.('cp-login-account');
    if (acct) return true;
    const hint = globalThis.localStorage?.getItem?.(IB_SESSION_HINT_KEY);
    if (hint === '1') return true;
    const ws =
      globalThis.sessionStorage?.getItem?.('cp-login-workspace') ||
      globalThis.localStorage?.getItem?.('cp-workspace');
    if (ws === 'demo') return true;
  } catch {
    /* storage unavailable */
  }
  return false;
}

export function markStoredAuthSession(active: boolean): void {
  try {
    if (active) {
      globalThis.localStorage?.setItem?.(IB_SESSION_HINT_KEY, '1');
    } else {
      globalThis.localStorage?.removeItem?.(IB_SESSION_HINT_KEY);
    }
  } catch {
    /* storage unavailable */
  }
}

export function isZeroCostPublicRoute(pathname: string, search = ''): boolean {
  if (pathname === '/welcome' || pathname === '/docs' || pathname.startsWith('/docs/')) {
    return true;
  }
  if (pathname === '/') {
    const params = new URLSearchParams(search);
    if (
      params.get('login') === '1' ||
      params.get('auth') === '1' ||
      params.get('demo') === '1' ||
      Boolean(params.get('oauth_error'))
    ) {
      return false;
    }
    return !hasStoredAuthSession();
  }
  return false;
}
