import { getLocale } from '../i18n';
import { type LocalByokKind, bindLocalByokScope, clearPatVaults, encodeLocalByokHeader, LOCAL_BYOK_HEADER_NAME } from '../interview/settings/localByokVault';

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

// A cookie is shared by tabs. Never let a stale tab send its previous user's credentials.
const COOKIE_ACCOUNT = 'cp-cookie-account';

export function staleCookieSession(): boolean {
  const account = localAccountScope();
  return Boolean(account && account !== 'pat' && globalThis.localStorage?.getItem(COOKIE_ACCOUNT) !== account);
}

function syncVaultScope() {
  bindLocalByokScope(localAccountScope(), localWorkspace(), staleCookieSession);
}

if (browserAccount === 'pat' && globalThis.sessionStorage?.getItem('cp-login-token')) syncVaultScope();

export function beginLocalSession(slug: string, token: string) {
  const safeSlug = normalizeWorkspaceSlug(slug);
  globalThis.sessionStorage?.setItem?.('cp-login-workspace', safeSlug);
  if (token !== globalThis.sessionStorage?.getItem?.('cp-login-token')) clearPatVaults();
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
  syncVaultScope();
  notifySessionChanged();
}

export function beginCookieWorkspace(slug: string, accountId?: number | string | null) {
  const safeSlug = normalizeWorkspaceSlug(slug);
  const acct = accountId != null && String(accountId) !== '' ? String(accountId) : 'cookie';
  globalThis.sessionStorage?.setItem?.('cp-login-workspace', safeSlug);
  clearPatVaults();
  globalThis.sessionStorage?.removeItem?.('cp-login-token');
  globalThis.sessionStorage?.setItem?.('cp-login-account', acct);
  globalThis.localStorage?.setItem?.(COOKIE_ACCOUNT, acct);
  globalThis.localStorage?.setItem?.('cp-workspace', safeSlug);
  globalThis.localStorage?.setItem?.('ib-has-session-v3', '1');
  browserWorkspace = safeSlug;
  browserAccount = acct;
  syncVaultScope();
  notifySessionChanged();
}

export function clearLocalSession() {
  if (!staleCookieSession()) {
    if (localAccountScope() !== 'pat') globalThis.localStorage?.removeItem?.(COOKIE_ACCOUNT);
    globalThis.localStorage?.removeItem?.('cp-workspace');
    globalThis.localStorage?.removeItem?.('ib-has-session-v3');
  }
  clearPatVaults();
  globalThis.sessionStorage?.removeItem?.('cp-login-workspace');
  globalThis.sessionStorage?.removeItem?.('cp-login-token');
  globalThis.sessionStorage?.removeItem?.('cp-login-account');
  browserWorkspace = undefined;
  browserAccount = undefined;
  syncVaultScope();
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
  syncVaultScope();
  if (!options?.silent) {
    notifySessionChanged();
  }
}

// Only consumers of the request-scoped vault belong here. In particular, an
// SSE reconnect reads an existing reply and does not start another model call.
const modelReads = new Set([
  '/settings/overview', '/settings/llm', '/settings/llm/readiness',
  '/settings/workspace-llm', '/onboarding/state', '/twin/profile',
]);
const modelWrites = new Set([
  'bank', 'benchmark', 'captures', 'exams', 'knowledge', 'learning',
  'memory', 'projects', 'question-generation', 'twin',
]);

const chatRequest = /^\/study\/sessions\/\d+\/messages(?:\/\d+\/retry)?$/;

function studyCredentials(route: string): LocalByokKind[] {
  if (chatRequest.test(route)) return ['llm', 'tts'];
  // Import can use a different verified vision model for images.
  if (/^\/study\/sessions\/\d+\/import-materials$/.test(route)) return ['llm', 'catalogue'];
  if (/^\/study\/sessions\/\d+\/(?:note-jobs|interview-question|import-staging\/commit)$/.test(route)) {
    return ['llm'];
  }
  // Practice answers enqueue grading immediately. Hints and reference reads use the saved lesson.
  return /^\/study\/(?:practices\/\d+\/answers|note-jobs\/\d+\/retry|notes\/\d+\/cards)$/.test(route)
    ? ['llm'] : [];
}

function podcastCredentials(route: string, body: RequestInit['body']): LocalByokKind[] {
  if (route === '/podcasts/import') return ['llm'];
  if (/^\/podcasts\/episodes\/\d+\/retry$/.test(route)) return ['llm', 'tts'];
  if (/^\/podcasts\/episodes\/\d+\/(?:synthesize|regenerate-stream)$/.test(route)) return ['tts'];
  if (route !== '/podcasts/commute' || typeof body !== 'string') return [];
  try {
    const request = JSON.parse(body);
    if (!request || typeof request !== 'object' || Array.isArray(request)) return [];
    // Confirming an approved script can start audio, but never calls the language model again.
    if (request.confirm_save_question === true) return request.preview ? ['tts'] : [];
    if (request.preview || ![undefined, false].includes(request.confirm_save_question)) return [];
    return ['llm', 'tts'];
  } catch {
    return [];
  }
}

const trajectoryRequest = /^\/ops\/trajectories\/\d+\/(replay|fork)$/;

function trajectoryCredentials(route: string, body: RequestInit['body']): LocalByokKind[] {
  if (typeof body !== 'string') return [];
  try {
    const request = JSON.parse(body);
    if (!request || typeof request !== 'object' || Array.isArray(request)) return [];
    // Recorded replay never calls a provider. Fork and frozen-tools replay do.
    if (route.endsWith('/replay') && request.replay_mode !== 'frozen_tools') return [];
    if (request.model_override != null && typeof request.model_override !== 'string') return [];
    return ['replay'];
  } catch {
    return [];
  }
}

function credentialsFor(route: string, method = 'GET', body?: RequestInit['body'], approvalTool?: string): LocalByokKind[] {
  const [, group, action] = route.split('/');
  switch (method.toUpperCase()) {
    case 'GET':
      if (route === '/settings/models') return ['llm', 'catalogue'];
      if (route === '/audio/capabilities' || route === '/library/summary') return ['asr', 'tts'];
      if (route === '/settings/asr') return ['asr'];
      if (route === '/settings/tts') return ['tts'];
      return modelReads.has(route) ? ['llm'] : [];
    case 'PATCH':
    case 'PUT':
      return group === 'onboarding' || group === 'memory' || group === 'projects' ? ['llm'] : [];
    case 'POST':
      if (route === '/audio/transcribe') return ['asr'];
      if (route === '/audio/speech') return ['tts'];
      if (route === '/onboarding/starter-pack/generate') return ['llm'];
      if (group === 'tasks') {
        return action === 'errors' || route.endsWith('/cancel') ? [] : ['llm'];
      }
      if (group === 'exams' && (route.endsWith('/answers') || route.endsWith('/abort'))) return [];
      if (group === 'study') return studyCredentials(route);
      // Voice sessions may resume a model selected on an earlier chat turn.
      if (group === 'voice-mock') return ['llm', 'catalogue', 'asr', 'tts'];
      if (group === 'voice-companion') {
        if (route === '/voice-companion/sessions') return ['asr', 'tts'];
        if (/^\/voice-companion\/sessions\/\d+\/finish-note$/.test(route)) return ['llm', 'catalogue'];
        return [];
      }
      if (group === 'podcasts') return podcastCredentials(route, body);
      if (/^\/debrief\/\d+\/audit$/.test(route)) return ['llm'];
      // Only generic operations can start inference or speech on approval. Dedicated
      // committers persist the already reviewed results and do not need the vault.
      if (/^\/tool-invocations\/\d+\/approve$/.test(route)
        && (approvalTool === 'run_workflow' || approvalTool === 'propose_resource_change')) return ['llm', 'tts'];
      if (trajectoryRequest.test(route)) return trajectoryCredentials(route, body);
      return modelWrites.has(group) ? ['llm'] : [];
    default:
      return [];
  }
}

function requestModel(body: RequestInit['body'], field: 'model_id' | 'model_override'): string | undefined {
  if (typeof body !== 'string') return undefined;
  try {
    const id = JSON.parse(body)?.[field];
    return typeof id === 'string' ? id.trim() : undefined;
  } catch {
    return undefined;
  }
}

export async function localFetch(path: string, options: RequestInit = {}, approvalTool?: string) {
  const acct = localAccountScope();
  const rawWs = localWorkspace();
  const ws = rawWs === 'demo' ? 'personal' : rawWs;
  const isCookieSession = Boolean(acct && acct !== 'pat');
  const rawToken = globalThis.sessionStorage?.getItem?.('cp-login-token') || '';
  const tokenHeader: Record<string, string> = isCookieSession ? {} : { 'X-Api-Token': rawToken };

  const auth = path.startsWith('/auth/');
  if (!auth && staleCookieSession()) {
    return Promise.reject(new Error('当前账号已变更，请重新登录。'));
  }
  const route = path.split(/[?#]/, 1)[0].replace(/\/$/, '');
  const kinds = credentialsFor(route, options.method, options.body, approvalTool);
  const target = kinds.includes('replay')
    ? requestModel(options.body, 'model_override')
    : chatRequest.test(route) && kinds.includes('llm') ? requestModel(options.body, 'model_id') : undefined;
  const localByokHeader = encodeLocalByokHeader(kinds, target);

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
