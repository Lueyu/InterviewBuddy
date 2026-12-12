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
  switchLocalWorkspace,
} from '../../api/localTransport';
import { useLocale, useT } from '../../i18n';
import { InterviewAppearance } from '../appearance';
import { BrandEmblem } from '../kit/BrandEmblem';
import '../styles/tokens-v4.css';
import '../kit/kit.css';
import './auth.css';
import '../mobile/mobile-auth.css';
import AccountForm from './AccountForm';
import AuthStage from './AuthStage';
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

export function canInspectPromptDiagnostics(input: PromptDiagnosticsAccessInput): boolean {
  if (input.isDemo || input.activeWorkspace === 'demo') {
    return false;
  }
  return Boolean(input.isOwner || input.isDeveloper || input.accountTier === 'developer');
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
  // A tab change drops ?demo=1. Keep the selected read-only workspace through
  // navigation, while explicit login and registration still open the auth flow.
  const wantsDemo = !isExplicitAuthRoute && (
    new URLSearchParams(nav.search).get('demo') === '1' || localWorkspace() === 'demo'
  );
  if (wantsDemo && localWorkspace() !== 'demo') {
    try {
      switchLocalWorkspace('demo', { silent: true });
    } catch {
      /* ignore storage errors */
    }
  }

  const initialReady = !requiresLocalLogin || hasStoredPatSession();
  const [ready, setReady] = useState(initialReady);
  const [checking, setChecking] = useState(() => requiresLocalLogin && !initialReady);
  const [session, setSession] = useState<AuthSessionResponse | null>(null);
  const [providers, setProviders] = useState<AuthProvidersResponse | null>(null);
  const [screen, setScreen] = useState<AuthScreenMode>('account');
  const [pendingRecovery, setPendingRecovery] = useState<{
    session: AuthSessionResponse;
    code: string;
    isReset: boolean;
  } | null>(null);
  const [wechatOpen, setWechatOpen] = useState(false);
  const [activeWorkspace, setActiveWorkspace] = useState<string>(() => localWorkspace());
  const [accountScope, setAccountScope] = useState<string>(() => localAccountScope());

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') return;
    const onSessionChanged = () => {
      setActiveWorkspace(localWorkspace());
      setAccountScope(localAccountScope());
    };
    window.addEventListener('cp-session-changed', onSessionChanged);
    return () => window.removeEventListener('cp-session-changed', onSessionChanged);
  }, []);

  const oauthError = useMemo(() => {
    const params = new URLSearchParams(nav.search);
    return params.get('oauth_error');
  }, [nav.search]);

  const syncWorkspaceAndPodcast = useCallback((resp: AuthSessionResponse, rawPat?: string) => {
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

  const switchWorkspace = useCallback((slug: string) => {
    const nextSlug = slug.trim();
    if (!nextSlug) return;
    switchLocalWorkspace(nextSlug);
    setActiveWorkspace(nextSlug);
    setAccountScope(localAccountScope());
  }, []);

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
    if (wantsDemo) {
      setActiveWorkspace((prev) => (prev === 'demo' ? prev : 'demo'));
    }
    let active = true;
    if (!requiresLocalLogin) {
      setChecking(false);
      void (async () => {
        try {
          const [prov, me] = await Promise.all([
            authApi.providers().catch(() => null),
            authApi.me().catch(() => null),
          ]);
          if (!active) return;
          if (prov) setProviders(prov);
          if (me && (me.workspace || me.account || me.demo_readonly !== undefined)) {
            setSession(me);
          }
        } catch {
          /* best-effort topology probe on local dev */
        }
      })();
      return () => {
        active = false;
      };
    }
    void (async () => {
      try {
        if (!initialReady && !wantsDemo) {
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
      } catch {
        if (!active) return;
        if (!initialReady) {
          if (!wantsDemo) {
            try {
              clearLocalSession();
            } catch {
              /* ignore storage errors */
            }
          }
          setSession(null);
          setReady(false);
          try {
            const prov = await authApi.providers();
            if (active) setProviders(prov);
          } catch {
            /* fallback to default providers */
          }
        }
      } finally {
        if (active) setChecking(false);
      }
    })();
    return () => {
      active = false;
    };
  }, [initialReady, syncWorkspaceAndPodcast, wantsDemo]);

  const signOut = useCallback(() => {
    if (!requiresLocalLogin) return;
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
  const isDeveloper = acct ? accountTier === 'developer' : Boolean(session?.is_owner);

  const sessionNamespaceKey = useMemo(() => {
    const who =
      accountScope ||
      (session?.account?.id != null ? String(session.account.id) : session?.auth_method || 'init');
    return `${who}:${activeWorkspace}`;
  }, [accountScope, session?.account?.id, session?.auth_method, activeWorkspace]);

  const requireAccount = Boolean(session?.require_account ?? providers?.require_account ?? false);
  const demoReadonly = Boolean(session?.demo_readonly ?? providers?.demo_readonly ?? false);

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
          <span>{text('正在恢复安全工作区会话…', 'Restoring secure workspace session…')}</span>
        </div>
      </InterviewAppearance>
    );
  }

  const isDemoWorkspace =
    Boolean(session?.workspace?.is_demo) ||
    session?.workspace?.kind === 'demo' ||
    activeWorkspace === 'demo';

  if (ready && !pendingRecovery && !(isExplicitAuthRoute && session?.authenticated === false)) {
    return (
      <WorkspaceSessionContext.Provider value={contextValue}>
        {isDemoWorkspace && demoReadonly && !session?.authenticated && (
          <div
            className="cp-demo-readonly-banner"
            role="status"
            style={{
              padding: '6px 14px',
              fontSize: '12px',
              background: 'var(--bg-canvas, #faf8f3)',
              color: 'var(--text-accent, #2a5568)',
              borderBottom: '1px solid var(--border-hairline, #ddd7c8)',
              textAlign: 'center',
            }}
          >
            {text(
              '当前处于 Demo 只读体验工作区 — 注册或登录个人账号后可保存练习与诊断记录。',
              'Demo read-only mode — register or sign in to save your workspace data.',
            )}
          </div>
        )}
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
      <AuthStage>
        {screen === 'recovery' && pendingRecovery ? (
          <RecoveryCeremony
            username={pendingRecovery.session.account?.username || 'account'}
            recoveryCode={pendingRecovery.code}
            isPasswordReset={pendingRecovery.isReset}
            onContinue={() => {
              const nextSession = pendingRecovery.session;
              const shouldOnboard = !pendingRecovery.isReset && Boolean(nextSession.requires_onboarding);
              syncWorkspaceAndPodcast(nextSession);
              setPendingRecovery(null);
              setScreen('account');
              setSession(nextSession);
              setReady(true);
              nav.go(shouldOnboard ? '/onboarding' : '/chat', true);
            }}
          />
        ) : screen === 'reset' ? (
          <PasswordResetView
            onRecovered={(resp) => {
              if (resp.recovery_code) {
                setPendingRecovery({ session: resp, code: resp.recovery_code, isReset: true });
                setScreen('recovery');
              } else {
                syncWorkspaceAndPodcast(resp);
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
              syncWorkspaceAndPodcast(resp, rawPat);
              setSession(resp);
              setReady(true);
              nav.go('/chat', true);
            }}
            onBack={() => setScreen('account')}
          />
        ) : (
          <AccountForm
            providers={providers}
            initialMode={nav.pathname === '/register' ? 'register' : 'login'}
            initialError={oauthError}
            onAuthenticated={(resp, isNewRegistration) => {
              if (isNewRegistration && resp.recovery_code) {
                setPendingRecovery({ session: resp, code: resp.recovery_code, isReset: false });
                setScreen('recovery');
                return;
              }
              syncWorkspaceAndPodcast(resp);
              setSession(resp);
              setReady(true);
              if (resp.requires_onboarding) {
                nav.go('/onboarding', true);
              } else if (nav.pathname === '/login' || nav.pathname === '/register') {
                nav.go('/chat', true);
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
