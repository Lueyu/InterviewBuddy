import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react';
import { useInRouterContext, useLocation, useNavigate } from 'react-router-dom';
import {
  authApi,
  AuthRequestError,
  type AccountTier,
  type AuthAccountInfo,
  type AuthMethod,
  type AuthProvidersResponse,
  type AuthSessionResponse,
  type LinkedIdentity,
} from '../../api/auth';
import { requiresLocalLogin } from '../../api/client';
import {
  beginCookieWorkspace,
  beginLocalSession,
  clearLocalSession,
  localAccountScope,
  localWorkspace,
  staleCookieSession,
  switchLocalWorkspace,
} from '../../api/localTransport';
import { useLocale, useT } from '../../i18n';
import { InterviewAppearance } from '../appearance';
import { BrandEmblem } from '../kit/BrandEmblem';
import '../styles/tokens-v4.css';
import '../kit/kit.css';

const _UNSAFE_NEXT_CHARS = /[\u0000-\u001f\\]/;

export function sanitizeNextPath(raw: string | null | undefined, fallback = '/chat'): string {
  if (!raw || typeof raw !== 'string') return fallback;
  if (_UNSAFE_NEXT_CHARS.test(raw) || !raw.startsWith('/') || raw.startsWith('//')) {
    return fallback;
  }
  try {
    const parsed = new URL(raw, 'https://local.invalid');
    if (parsed.origin !== 'https://local.invalid') return fallback;
    if (parsed.pathname === '/login' || parsed.pathname === '/register') return fallback;
    return `${parsed.pathname}${parsed.search}${parsed.hash}`;
  } catch {
    return fallback;
  }
}
import './auth.css';
import '../mobile/mobile-auth.css';
import '../mobile/mobile-controls.css';
import AccountForm from './AccountForm';
import AuthStage from './AuthStage';
import { CONSULTING_PACK_ID } from '../packCapabilities';
import DeveloperPatView from './DeveloperPatView';
import PasswordResetView from './PasswordResetView';
import RecoveryCeremony from './RecoveryCeremony';
import WeChatQrModal from './WeChatQrModal';

export interface WorkspaceSessionValue {
  canSignOut: boolean;
  signOut: () => void;
  account: AuthAccountInfo | null;
  isOwner: boolean;
  accountTier: AccountTier;
  isDeveloper: boolean;
  authMethod: AuthMethod;
  identities: LinkedIdentity[];
  activeWorkspace: string;
  sessionNamespaceKey: string;
  switchWorkspace: (slug: string) => void;
  refreshSession: () => Promise<void>;
  requireAccount?: boolean;
  demoReadonly?: boolean;
}

export interface PromptDiagnosticsAccessInput {
  isOwner?: boolean;
  isDeveloper?: boolean;
  accountTier?: AccountTier | string;
  activeWorkspace?: string;
  isDemo?: boolean;
}

export function canOpenWorkspaceDiagnostics(input: PromptDiagnosticsAccessInput): boolean {
  if (input.isDemo || input.activeWorkspace === 'demo') {
    return false;
  }
  return Boolean(input.isOwner || input.isDeveloper || input.accountTier === 'developer');
}

export function canInspectPromptDiagnostics(
  input: PromptDiagnosticsAccessInput & Pick<WorkspaceSessionValue, 'account'>,
): boolean {
  if (!canOpenWorkspaceDiagnostics(input)) return false;
  // Match AuthenticatedPrincipal.can_view_developer_diagnostics. A claimed
  // owner still has an account, whereas an owner PAT has no account.
  if (input.accountTier !== 'developer') return Boolean(input.isOwner && !input.account);
  return !input.account || Boolean(input.isOwner) || input.account.workspace_slug === input.activeWorkspace;
}

export const WorkspaceSessionContext = createContext<WorkspaceSessionValue>({
  canSignOut: false,
  signOut: () => {},
  account: null,
  isOwner: true,
  accountTier: 'standard',
  isDeveloper: false,
  authMethod: 'password',
  identities: [],
  activeWorkspace: 'personal',
  sessionNamespaceKey: 'anon:personal',
  switchWorkspace: () => {},
  refreshSession: async () => {},
  requireAccount: false,
  demoReadonly: false,
});

export function WorkspaceSessionProviderForTest({
  children,
  isOwner = false,
  isDeveloper = false,
  accountTier = 'standard',
  activeWorkspace = 'personal',
}: {
  children: ReactNode;
  isOwner?: boolean;
  isDeveloper?: boolean;
  accountTier?: AccountTier;
  activeWorkspace?: string;
}) {
  const val = useMemo<WorkspaceSessionValue>(
    () => ({
      canSignOut: false,
      signOut: () => {},
      account: null,
      isOwner,
      accountTier,
      isDeveloper,
      authMethod: 'password',
      identities: [],
      activeWorkspace,
      sessionNamespaceKey: `test:${activeWorkspace}`,
      switchWorkspace: () => {},
      refreshSession: async () => {},
    }),
    [isOwner, isDeveloper, accountTier, activeWorkspace],
  );
  return <WorkspaceSessionContext.Provider value={val}>{children}</WorkspaceSessionContext.Provider>;
}

export function useWorkspaceSession(): WorkspaceSessionValue {
  return useContext(WorkspaceSessionContext);
}

type AuthScreenMode = 'account' | 'reset' | 'pat' | 'recovery';

function hasStoredPatSession(): boolean {
  try {
    const acct = globalThis.sessionStorage?.getItem?.('cp-login-account');
    if (acct && acct !== 'pat') return false;
    const token = globalThis.sessionStorage?.getItem?.('cp-login-token');
    return Boolean(token);
  } catch {
    return false;
  }
}

function RouterBindings({
  children,
}: {
  children: (nav: { pathname: string; search: string; go: (to: string, replace?: boolean) => void }) => ReactNode;
}) {
  const location = useLocation();
  const navigate = useNavigate();
  const go = useCallback(
    (to: string, replace = false) => {
      navigate(to, { replace });
    },
    [navigate],
  );
  return <>{children({ pathname: location.pathname, search: location.search, go })}</>;
}

function SafeRouterBridge({
  children,
}: {
  children: (nav: { pathname: string; search: string; go: (to: string, replace?: boolean) => void }) => ReactNode;
}) {
  const inRouter = useInRouterContext();
  if (inRouter) {
    return <RouterBindings>{children}</RouterBindings>;
  }
  const pathname = typeof window !== 'undefined' ? window.location?.pathname || '/' : '/';
  const search = typeof window !== 'undefined' ? window.location?.search || '' : '';
  const go = (to: string) => {
    if (typeof window !== 'undefined' && typeof window.location?.assign === 'function') {
      window.location.assign(to);
    }
  };
  return <>{children({ pathname, search, go })}</>;
}

export function AuthGate({
  children,
  hideTopSignOut = false,
}: {
  children: ReactNode;
  hideTopSignOut?: boolean;
}) {
  return (
    <SafeRouterBridge>
      {(nav) => (
        <AuthGateCore hideTopSignOut={hideTopSignOut} nav={nav}>
          {children}
        </AuthGateCore>
      )}
    </SafeRouterBridge>
  );
}

export default AuthGate;

function AuthGateCore({
  children,
  hideTopSignOut,
  nav,
}: {
  children: ReactNode;
  hideTopSignOut: boolean;
  nav: { pathname: string; search: string; go: (to: string, replace?: boolean) => void };
}) {
  const t = useT();
  const english = useLocale() === 'en';
  const text = (zh: string, en: string) => (english ? en : zh);

  const isExplicitAuthRoute = nav.pathname === '/login' || nav.pathname === '/register';

  const [ready, setReady] = useState(false);
  const [checking, setChecking] = useState(true);
  const [sessionCheckFailed, setSessionCheckFailed] = useState(false);
  const [session, setSession] = useState<AuthSessionResponse | null>(null);
  const [providers, setProviders] = useState<AuthProvidersResponse | null>(null);
  const [screen, setScreen] = useState<AuthScreenMode>('account');
  const [pendingRecovery, setPendingRecovery] = useState<{
    session: AuthSessionResponse;
    code: string;
    isReset: boolean;
  } | null>(null);
  const [wechatOpen, setWechatOpen] = useState(false);
  const [activeWorkspace, setActiveWorkspace] = useState<string>(() => {
    const cur = localWorkspace();
    return cur === 'demo' ? 'personal' : cur;
  });
  const [accountScope, setAccountScope] = useState<string>(() => localAccountScope());

  useEffect(() => {
    if (localWorkspace() === 'demo') {
      try {
        switchLocalWorkspace('personal', { silent: true });
      } catch {
        /* storage optional */
      }
    }
  }, []);

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') return;
    const onSessionChanged = () => {
      setActiveWorkspace(localWorkspace());
      setAccountScope(localAccountScope());
    };
    const checkAccount = () => {
      if (!staleCookieSession()) return;
      clearLocalSession();
      setReady(false);
      setSession(null);
      setPendingRecovery(null);
      setScreen('account');
    };
    window.addEventListener('cp-session-changed', onSessionChanged);
    window.addEventListener('storage', checkAccount);
    window.addEventListener('pageshow', checkAccount);
    return () => {
      window.removeEventListener('cp-session-changed', onSessionChanged);
      window.removeEventListener('storage', checkAccount);
      window.removeEventListener('pageshow', checkAccount);
    };
  }, []);

  const navParams = useMemo(() => new URLSearchParams(nav.search), [nav.search]);
  const oauthError = navParams.get('oauth_error');
  const initialStagePackId = useMemo<string | null>(() => {
    if (nav.pathname !== '/register') return null;
    const pack = navParams.get('pack')?.trim().toLowerCase();
    if (pack === CONSULTING_PACK_ID || pack === 'management_consulting' || pack === 'consulting') {
      return CONSULTING_PACK_ID;
    }
    return null;
  }, [nav.pathname, navParams]);
  const [stagePackOverride, setStagePackOverride] = useState<{
    routeKey: string;
    packId: string | null;
  } | null>(null);
  const routeKey = `${nav.pathname}:${nav.search}`;
  const effectiveStagePackId =
    stagePackOverride && stagePackOverride.routeKey === routeKey
      ? stagePackOverride.packId
      : initialStagePackId;
  const handleStageTrackChange = useCallback(
    (packId: string | null) => {
      setStagePackOverride((prev) =>
        prev && prev.routeKey === routeKey && prev.packId === packId
          ? prev
          : { routeKey, packId },
      );
    },
    [routeKey],
  );
  const isSwitchTrackRegister =
    nav.pathname === '/register' &&
    (navParams.get('switch_track') === '1' || Boolean(navParams.get('pack')));

  const syncWorkspaceAndPodcast = useCallback((resp: AuthSessionResponse, rawPat?: string) => {
    setSessionCheckFailed(false);
    const slug = resp.workspace?.slug || 'personal';
    try {
      const existingPat =
        rawPat ||
        (resp.auth_method === 'pat' ? globalThis.sessionStorage?.getItem?.('cp-login-token') || '' : '');
      if (existingPat) {
        beginLocalSession(slug, existingPat);
      } else if (resp.authenticated === false) {
        switchLocalWorkspace(slug);
      } else {
        beginCookieWorkspace(slug, resp.account?.id ?? null);
      }
      setActiveWorkspace(localWorkspace());
      setAccountScope(localAccountScope());
    } catch {
      /* storage optional */
    }
  }, []);

  const switchWorkspace = useCallback(
    (slug: string) => {
      const nextSlug = slug.trim();
      if (!nextSlug || nextSlug === 'demo') return;
      switchLocalWorkspace(nextSlug);
      setActiveWorkspace(nextSlug);
      setAccountScope(localAccountScope());
    },
    [],
  );

  const refreshSession = useCallback(async () => {
    try {
      const me = await authApi.me();
      syncWorkspaceAndPodcast(me);
      setSession(me);
      setReady(true);
    } catch {
      setSession(null);
      setReady(false);
    }
  }, [syncWorkspaceAndPodcast]);

  useEffect(() => {
    let active = true;
    void (async () => {
      const storedPat = hasStoredPatSession();
      try {
        if (!storedPat) {
          const prov = await authApi.providers();
          if (!active) return;
          setProviders(prov);
          if (prov.session_cookie_present === false) {
            clearLocalSession();
            setSession(null);
            setReady(false);
            return;
          }
        }
        const me = await authApi.me();
        if (!active) return;
        syncWorkspaceAndPodcast(me);
        setSession(me);
        setReady(true);
      } catch (error) {
        if (!active) return;
        // Interrupted reads during navigation say nothing about the shared login.
        if (error instanceof AuthRequestError && (error.status === 401 || error.status === 403)) {
          try {
            clearLocalSession();
            // PAT validation skips discovery. Fetch login options only on confirmed expiry.
            if (storedPat) {
              const prov = await authApi.providers();
              if (active) setProviders(prov);
            }
          } catch {
            if (active) setSessionCheckFailed(true);
          }
        } else {
          setSessionCheckFailed(true);
        }
        setSession(null);
        setReady(false);
      } finally {
        if (active) setChecking(false);
      }
    })();
    return () => {
      active = false;
    };
  }, [syncWorkspaceAndPodcast]);

  const signOut = useCallback(() => {
    void authApi.logout().catch(() => undefined);
    try {
      clearLocalSession();
    } finally {
      setSession(null);
      setPendingRecovery(null);
      setScreen('account');
      setReady(false);
      // Keep cached providers visible to prevent async OAuth layout pop-in, then refresh quietly
      void authApi.providers().then((next) => setProviders((prev) => next ?? prev)).catch(() => undefined);
    }
  }, []);

  const acct = session?.account ?? null;
  const accountTier: AccountTier = acct?.account_tier === 'developer' ? 'developer' : 'standard';
  const isDeveloper = Boolean(session?.is_owner) || accountTier === 'developer';

  const sessionNamespaceKey = useMemo(() => {
    const who =
      accountScope ||
      (session?.account?.id != null ? String(session.account.id) : session?.auth_method || 'init');
    return `${who}:${activeWorkspace}`;
  }, [accountScope, session?.account?.id, session?.auth_method, activeWorkspace]);

  const requireAccount = Boolean(session?.require_account ?? providers?.require_account ?? false);
  const demoReadonly = false;

  const contextValue = useMemo<WorkspaceSessionValue>(
    () => ({
      canSignOut: requiresLocalLogin,
      signOut,
      account: acct,
      isOwner: Boolean(session?.is_owner),
      accountTier,
      isDeveloper,
      authMethod: session?.auth_method ?? 'pat',
      identities: session?.identities ?? [],
      activeWorkspace,
      sessionNamespaceKey,
      switchWorkspace,
      refreshSession,
      requireAccount,
      demoReadonly,
    }),
    [
      session,
      acct,
      signOut,
      accountTier,
      isDeveloper,
      activeWorkspace,
      sessionNamespaceKey,
      switchWorkspace,
      refreshSession,
      requireAccount,
      demoReadonly,
    ],
  );

  if (checking) {
    return (
      <InterviewAppearance>
        <div className="cp-auth-splash" role="status" aria-live="polite">
          <BrandEmblem size={42} />
          <span>{text('正在恢复安全登录会话…', 'Restoring secure session…')}</span>
        </div>
      </InterviewAppearance>
    );
  }

  if (ready && !pendingRecovery && !isSwitchTrackRegister && !(isExplicitAuthRoute && session?.authenticated === false)) {
    return (
      <WorkspaceSessionContext.Provider value={contextValue}>
        {requiresLocalLogin && !hideTopSignOut && (
          <button type="button" className="btn btn-outline" onClick={signOut}>
            {t('shell.signOutWorkspace')}
          </button>
        )}
        {children}
      </WorkspaceSessionContext.Provider>
    );
  }

  return (
    <InterviewAppearance>
      <AuthStage selectedPackId={screen === 'account' || screen === 'recovery' ? effectiveStagePackId : null}>
        {screen === 'recovery' && pendingRecovery ? (
          <RecoveryCeremony
            username={pendingRecovery.session.account?.username || 'account'}
            recoveryCode={pendingRecovery.code}
            isPasswordReset={pendingRecovery.isReset}
            onContinue={() => {
              const nextSession = pendingRecovery.session;
              const shouldOnboard = !pendingRecovery.isReset && Boolean(nextSession.requires_onboarding);
              const safeNext = sanitizeNextPath(navParams.get('next'));
              syncWorkspaceAndPodcast(nextSession);
              setPendingRecovery(null);
              setScreen('account');
              setSession(nextSession);
              setReady(true);
              nav.go(shouldOnboard ? '/onboarding' : safeNext, true);
            }}
          />
        ) : screen === 'reset' ? (
          <PasswordResetView
            onRecovered={(resp) => {
              syncWorkspaceAndPodcast(resp);
              if (resp.recovery_code) {
                setPendingRecovery({ session: resp, code: resp.recovery_code, isReset: true });
                setScreen('recovery');
              } else {
                setSession(resp);
                setReady(true);
                nav.go('/chat', true);
              }
            }}
            onBack={() => setScreen('account')}
          />
        ) : screen === 'pat' ? (
          <DeveloperPatView
            onAuthenticated={(resp, rawPat) => {
              const safeNext = sanitizeNextPath(navParams.get('next'));
              syncWorkspaceAndPodcast(resp, rawPat);
              setSession(resp);
              setReady(true);
              nav.go(safeNext, true);
            }}
            onBack={() => setScreen('account')}
          />
        ) : (
          <AccountForm
            key={`${nav.pathname}:${nav.search}`}
            providers={providers}
            initialMode={nav.pathname === '/register' ? 'register' : 'login'}
            initialSearch={nav.search}
            onCancelSwitchTrack={ready && isSwitchTrackRegister ? () => nav.go('/settings?tab=account', true) : undefined}
            onTrackChange={handleStageTrackChange}
            initialError={oauthError ?? (sessionCheckFailed
              ? text('无法验证登录状态，请检查网络后刷新页面。', 'Could not verify your session. Check the connection and reload.')
              : null)}
            onAuthenticated={(resp, isNewRegistration) => {
              syncWorkspaceAndPodcast(resp);
              if (isNewRegistration && resp.recovery_code) {
                setPendingRecovery({ session: resp, code: resp.recovery_code, isReset: false });
                setScreen('recovery');
                return;
              }
              setSession(resp);
              setReady(true);
              if (resp.requires_onboarding) {
                nav.go('/onboarding', true);
              } else if (nav.pathname === '/login' || nav.pathname === '/register') {
                nav.go(sanitizeNextPath(navParams.get('next')), true);
              }
            }}
            onOpenReset={() => setScreen('reset')}
            onOpenPat={() => setScreen('pat')}
            onOpenWeChatQr={() => setWechatOpen(true)}
          />
        )}

        <WeChatQrModal
          open={wechatOpen}
          intent="login"
          redirectTo="/chat"
          onClose={() => setWechatOpen(false)}
        />
      </AuthStage>
    </InterviewAppearance>
  );
}
