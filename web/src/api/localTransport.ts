import { getLocale } from '../i18n';
import { encodeLocalByokHeader, LOCAL_BYOK_HEADER_NAME } from '../interview/settings/localByokVault';

function resolveDefaultApiBase(): string {
  const configured = import.meta.env?.VITE_API_BASE;
  if (configured) return configured;
  const isNodeRuntime =
    typeof globalThis !== 'undefined' &&
    Boolean((globalThis as { process?: { versions?: { node?: string } } }).process?.versions?.node);
  if (
    !isNodeRuntime &&
    typeof window !== 'undefined' &&
    window.location &&
    (window.location.protocol === 'http:' || window.location.protocol === 'https:') &&
    !['5173', '5174', '4173'].includes(window.location.port)
  ) {
    return `${window.location.origin}/api/v1`;
  }
  return 'http://127.0.0.1:8000/api/v1';
}

const base = resolveDefaultApiBase();
const initialWorkspace = import.meta.env?.VITE_WORKSPACE || 'personal';
export const workspaceLogin = import.meta.env?.VITE_AUTH_MODE === 'workspace';
export const requiresLocalLogin = true;

export function apiBaseUrl(): string {
  return resolveDefaultApiBase();
}

function normalizeWorkspaceSlug(slug?: string | null): string {
  const clean = (slug || '').trim();
  if (!clean || clean.toLowerCase() === 'demo') return 'personal';
  return clean;
}

function storedWorkspace(): string {
  return normalizeWorkspaceSlug(
    globalThis.sessionStorage?.getItem?.('cp-login-workspace') ||
      globalThis.localStorage?.getItem?.('cp-workspace') ||
      initialWorkspace,
  );
}

function storedAccount(): string {
  return globalThis.sessionStorage?.getItem?.('cp-login-account') || '';
}

function notifySessionChanged() {
  try {
    if (typeof globalThis.window?.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
      globalThis.window.dispatchEvent(new CustomEvent('cp-session-changed'));
    }
  } catch {
    /* ignore non-DOM environments */
  }
}

// Workspace selection via selectLocalWorkspace takes effect on MPA navigation.
// Explicit login (beginLocalSession / beginCookieWorkspace) or SPA switchLocalWorkspace
// updates the active document binding immediately.
let browserWorkspace = typeof window !== 'undefined' ? storedWorkspace() : undefined;
let browserAccount = typeof window !== 'undefined' ? storedAccount() || undefined : undefined;

export function localWorkspace(): string {
  return normalizeWorkspaceSlug(browserWorkspace ?? storedWorkspace());
}

export function localAccountScope(): string {
  return browserAccount ?? storedAccount();
}

export function beginLocalSession(slug: string, token: string) {
  const safeSlug = normalizeWorkspaceSlug(slug);
  globalThis.sessionStorage?.setItem?.('cp-login-workspace', safeSlug);
  if (token) {
    globalThis.sessionStorage?.setItem?.('cp-login-token', token);
    globalThis.sessionStorage?.setItem?.('cp-login-account', 'pat');
    globalThis.localStorage?.setItem?.('ib-has-session-v3', '1');
    browserAccount = 'pat';
  } else {
    globalThis.sessionStorage?.removeItem?.('cp-login-token');
    globalThis.sessionStorage?.removeItem?.('cp-login-account');
    globalThis.localStorage?.removeItem?.('ib-has-session-v3');
    browserAccount = undefined;
  }
  globalThis.localStorage?.setItem?.('cp-workspace', safeSlug);
  browserWorkspace = safeSlug;
  notifySessionChanged();
}

export function beginCookieWorkspace(slug: string, accountId?: number | string | null) {
  const safeSlug = normalizeWorkspaceSlug(slug);
  const acct = accountId != null && String(accountId) !== '' ? String(accountId) : 'cookie';
  globalThis.sessionStorage?.setItem?.('cp-login-workspace', safeSlug);
  globalThis.sessionStorage?.removeItem?.('cp-login-token');
  globalThis.sessionStorage?.setItem?.('cp-login-account', acct);
  globalThis.localStorage?.setItem?.('cp-workspace', safeSlug);
  globalThis.localStorage?.setItem?.('ib-has-session-v3', '1');
  browserWorkspace = safeSlug;
  browserAccount = acct;
  notifySessionChanged();
}

export function clearLocalSession() {
  globalThis.sessionStorage?.removeItem?.('cp-login-workspace');
  globalThis.sessionStorage?.removeItem?.('cp-login-token');
  globalThis.sessionStorage?.removeItem?.('cp-login-account');
  globalThis.localStorage?.removeItem?.('cp-workspace');
  globalThis.localStorage?.removeItem?.('ib-has-session-v3');
  browserWorkspace = undefined;
  browserAccount = undefined;
  notifySessionChanged();
}

export function selectLocalWorkspace(slug: string) {
  const safeSlug = normalizeWorkspaceSlug(slug);
  globalThis.localStorage?.setItem?.('cp-workspace', safeSlug);
  globalThis.sessionStorage?.setItem?.('cp-login-workspace', safeSlug);
}

export function switchLocalWorkspace(slug: string, options?: { silent?: boolean }) {
  const safeSlug = normalizeWorkspaceSlug(slug);
  globalThis.localStorage?.setItem?.('cp-workspace', safeSlug);
  globalThis.sessionStorage?.setItem?.('cp-login-workspace', safeSlug);
  browserWorkspace = safeSlug;
  if (!options?.silent) {
    notifySessionChanged();
  }
}

export function localFetch(path: string, options: RequestInit = {}) {
  const acct = localAccountScope();
  const rawWs = localWorkspace();
  const ws = rawWs === 'demo' ? 'personal' : rawWs;
  const isCookieSession = Boolean(acct && acct !== 'pat');
  const rawToken = globalThis.sessionStorage?.getItem?.('cp-login-token') || '';
  const tokenHeader: Record<string, string> = isCookieSession ? {} : { 'X-Api-Token': rawToken };

  const localByokHeader = encodeLocalByokHeader();

  return fetch(resolveDefaultApiBase() + path, {
    credentials: 'include',
    ...options,
    headers: {
      ...tokenHeader,
      'X-Workspace': ws,
      'Accept-Language': getLocale(),
      ...(localByokHeader ? { [LOCAL_BYOK_HEADER_NAME]: localByokHeader } : {}),
      ...options.headers,
    },
  });
}
