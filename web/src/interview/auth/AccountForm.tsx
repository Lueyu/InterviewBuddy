import { useEffect, useRef, useState, type FormEvent } from 'react';
import {
  authApi,
  AuthRequestError,
  type AccountTier,
  type AuthProvidersResponse,
  type AuthSessionResponse,
  type OAuthProviderOption,
} from '../../api/auth';
import { useLocale } from '../../i18n';
import { Icon } from '../kit/Icon';
import { useSpotlightHover } from '../kit/tactileFeedback';
import { GitHubBrandIcon, GoogleBrandIcon, WeChatBrandIcon } from './OAuthIcons';

const USERNAME_RE = /^[a-zA-Z0-9_-]{3,32}$/;

export function evaluatePasswordStrength(pw: string): { tier: 0 | 1 | 2 | 3; zh: string; en: string } {
  if (!pw) {
    return {
      tier: 0,
      zh: '至少 8 位即可，无需强凑大小写或特殊符号',
      en: 'At least 8 characters — no symbol gymnastics required',
    };
  }
  if (pw.length < 8) {
    return {
      tier: 1,
      zh: `还差 ${8 - pw.length} 位（最低 8 位）`,
      en: `${8 - pw.length} more characters needed (min 8)`,
    };
  }
  const uniqueChars = new Set(pw).size;
  if (pw.length >= 12 && uniqueChars >= 6) {
    return {
      tier: 3,
      zh: `强度：优秀（${pw.length} 位短语密码）· 仅拦截常见弱口令`,
      en: `Strong (${pw.length}-char passphrase) · weak passwords blocked`,
    };
  }
  return {
    tier: 2,
    zh: `强度：良好（${pw.length} 位）· 符合 NIST 简化安全标准`,
    en: `Good (${pw.length} chars) · meets NIST simplified security rules`,
  };
}

function formatCountdown(seconds: number): string {
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

interface AccountFormProps {
  providers: AuthProvidersResponse | null;
  initialMode?: 'login' | 'register';
  initialError?: string | null;
  onAuthenticated: (resp: AuthSessionResponse, isNewRegistration: boolean) => void;
  onOpenReset: () => void;
  onOpenPat: () => void;
  onOpenWeChatQr: () => void;
}

export default function AccountForm({
  providers,
  initialMode = 'login',
  initialError = null,
  onAuthenticated,
  onOpenReset,
  onOpenPat,
  onOpenWeChatQr,
}: AccountFormProps) {
  const english = useLocale() === 'en';
  const text = (zh: string, en: string) => (english ? en : zh);
  const registrationEnabled = providers ? providers.registration_enabled : true;
  const oauthProviders = providers?.oauth ?? [];

  const usernameRef = useRef<HTMLInputElement>(null);
  const passwordRef = useRef<HTMLInputElement>(null);
  const confirmRef = useRef<HTMLInputElement>(null);
  const devTokenRef = useRef<HTMLInputElement>(null);
  const spotlight = useSpotlightHover();

  const [mode, setMode] = useState<'login' | 'register'>(() =>
    initialMode === 'register' && registrationEnabled ? 'register' : 'login',
  );
  const [registerStep, setRegisterStep] = useState<1 | 2>(1);
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [accountTier, setAccountTier] = useState<AccountTier>('standard');
  const [developerToken, setDeveloperToken] = useState('');
  const [showLoginDevToken, setShowLoginDevToken] = useState(false);
  const [showPassword, setShowPassword] = useState(false);
  const [rememberMe, setRememberMe] = useState(false);
  const [touched, setTouched] = useState({ username: false, password: false, confirm: false });
  const [submitted, setSubmitted] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<{ message: string; requestId?: string; isRateLimited?: boolean } | null>(
    initialError ? { message: initialError } : null,
  );
  const [cooldown, setCooldown] = useState(0);

  useEffect(() => {
    if (!registrationEnabled && mode === 'register') {
      setMode('login');
      setRegisterStep(1);
    }
  }, [registrationEnabled, mode]);

  useEffect(() => {
    if (cooldown <= 0) return;
    const id = window.setInterval(() => {
      setCooldown((prev) => (prev <= 1 ? 0 : prev - 1));
    }, 1000);
    return () => window.clearInterval(id);
  }, [cooldown]);

  const trimmedUsername = username.trim();
  const usernameValid = trimmedUsername.length > 0 && USERNAME_RE.test(trimmedUsername);
  const showUsernameError =
    mode === 'register' && (touched.username || submitted) && trimmedUsername.length > 0 && !usernameValid;
  const strength = evaluatePasswordStrength(password);
  const showPasswordWeakError = (touched.password || submitted) && strength.tier === 1;
  const shouldCheckConfirm =
    mode === 'register' &&
    registerStep === 2 &&
    (touched.confirm || submitted || (confirmPassword.length >= password.length && confirmPassword.length > 0));
  const confirmMismatch = shouldCheckConfirm && confirmPassword.length > 0 && password !== confirmPassword;
  const confirmMatched =
    mode === 'register' &&
    registerStep === 2 &&
    password.length >= 8 &&
    confirmPassword.length > 0 &&
    password === confirmPassword;

  function switchMode(nextMode: 'login' | 'register') {
    if (busy || mode === nextMode) return;
    setMode(nextMode);
    setRegisterStep(1);
    setError(null);
    setSubmitted(false);
    setTouched({ username: false, password: false, confirm: false });
  }

  function goToRegisterStep1() {
    if (busy) return;
    setRegisterStep(1);
    setError(null);
    setSubmitted(false);
  }

  function validateRegisterStep1(): boolean {
    if (!USERNAME_RE.test(trimmedUsername)) {
      setError({
        message: text(
          '用户名需为 3–32 位字母、数字、下划线或连字符。',
          'Username must be 3–32 letters, numbers, _ or -.',
        ),
      });
      usernameRef.current?.focus();
      return false;
    }
    if (accountTier === 'developer' && !developerToken.trim()) {
      setError({
        message: text(
          '创建开发者账号必须填写由实例管理员签发的开发者授权令牌 (cp_dev_live_...)。',
          'Developer accounts require an Owner-issued developer token (cp_dev_live_...).',
        ),
      });
      devTokenRef.current?.focus();
      return false;
    }
    return true;
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || cooldown > 0) return;
    setSubmitted(true);
    setError(null);

    if (mode === 'login') {
      if (!trimmedUsername) {
        setError({ message: text('请输入用户名。', 'Please enter your username.') });
        usernameRef.current?.focus();
        return;
      }
      if (!password) {
        setError({ message: text('请输入密码。', 'Please enter your password.') });
        passwordRef.current?.focus();
        return;
      }
    } else if (registerStep === 1) {
      if (!validateRegisterStep1()) return;
      setRegisterStep(2);
      setSubmitted(false);
      setTouched((prev) => ({ ...prev, password: false, confirm: false }));
      if (typeof window !== 'undefined' && typeof window.setTimeout === 'function') {
        window.setTimeout(() => passwordRef.current?.focus(), 0);
      }
      return;
    } else {
      if (!validateRegisterStep1()) {
        setRegisterStep(1);
        return;
      }
      if (password.length < 8) {
        setError({
          message: text('密码至少需要 8 位字符（无需特殊符号）。', 'Password must be at least 8 characters.'),
        });
        passwordRef.current?.focus();
        return;
      }
      if (password !== confirmPassword) {
        setError({ message: text('两次输入的密码不一致。', 'Passwords do not match.') });
        confirmRef.current?.focus();
        return;
      }
    }

    setBusy(true);
    try {
      if (mode === 'login') {
        const resp = await authApi.login({
          username: trimmedUsername,
          password,
          remember_me: rememberMe,
          ...(developerToken.trim() ? { developer_token: developerToken.trim() } : {}),
        });
        setPassword('');
        setDeveloperToken('');
        onAuthenticated(resp, false);
      } else {
        const resp = await authApi.register({
          username: trimmedUsername,
          password,
          remember_me: rememberMe,
          account_tier: accountTier,
          ...(accountTier === 'developer' ? { developer_token: developerToken.trim() } : {}),
        });
        setPassword('');
        setConfirmPassword('');
        setDeveloperToken('');
        onAuthenticated(resp, true);
      }
    } catch (err) {
      if (err instanceof AuthRequestError) {
        if (err.code?.startsWith('DEV_TOKEN') || err.message.includes('开发者')) {
          if (mode === 'login') {
            setShowLoginDevToken(true);
          } else {
            setRegisterStep(1);
          }
        } else if (
          mode === 'register' &&
          (err.status === 409 || err.code?.includes('USERNAME') || err.message.includes('用户名'))
        ) {
          setRegisterStep(1);
        }
        if (err.status === 429 && err.retryAfterSeconds) {
          setCooldown(err.retryAfterSeconds);
        }
        setError({
          message: err.message,
          requestId: err.requestId,
          isRateLimited: err.status === 429,
        });
      } else {
        setError({
          message: err instanceof Error ? err.message : text('网络异常，请稍后重试。', 'Network error, please try again.'),
        });
      }
    } finally {
      setBusy(false);
    }
  }

  function handleOAuthClick(item: OAuthProviderOption) {
    if (busy) return;
    if (item.id === 'wechat' || item.flow === 'qr') {
      onOpenWeChatQr();
      return;
    }
    window.location.assign(authApi.oauthRedirectUrl(item.id, 'login', '/chat'));
  }

  function renderOAuthIcon(id: OAuthProviderOption['id']) {
    if (id === 'google') return <GoogleBrandIcon />;
    if (id === 'wechat') return <WeChatBrandIcon />;
    return <GitHubBrandIcon />;
  }

  function oauthLabel(item: OAuthProviderOption) {
    if (item.id === 'wechat') return text('微信扫码', 'WeChat QR');
    return item.name;
  }

  const renderOptionsRow = () => (
    <div className="cp-auth-options-row">
      <button
        type="button"
        role="checkbox"
        aria-checked={rememberMe}
        className={`cp-auth-checkbox-label${rememberMe ? ' is-checked' : ''}`}
        onClick={() => setRememberMe((v) => !v)}
      >
        <span className="cp-auth-check-box" aria-hidden="true">
          {rememberMe && (
            <span className="cp-auth-icon-swap">
              <Icon name="check" size={11} />
            </span>
          )}
        </span>
        <span>{text('30 天内免登录', 'Keep me signed in (30 days)')}</span>
      </button>
    </div>
  );

  return (
    <section
      className="cp-auth-card cp-spotlight-card"
      aria-label={mode === 'login' ? text('账号登录', 'Sign in') : text('创建账号', 'Create account')}
      {...spotlight}
    >
      <div className="cp-auth-card-head">
        <h2>
          {mode === 'login'
            ? text('欢迎回来', 'Welcome back')
            : text('创建账号', 'Create account')}
        </h2>
        <p>
          {mode === 'login'
            ? text('继续你的面试实证工作区', 'Continue to your interview evidence workspace')
            : text('30 秒开启独立工作区，无需邮箱验证', 'Start a private workspace in 30s — no email required')}
        </p>
      </div>

      {registrationEnabled && (
        <div
          className="cp-auth-seg"
          role="tablist"
          aria-label={text('登录或注册模式', 'Auth mode')}
          data-active-index={mode === 'register' ? '1' : '0'}
        >
          <span className="cp-auth-seg-thumb" aria-hidden="true" />
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'login'}
            className={mode === 'login' ? 'is-active' : ''}
            disabled={busy}
            onClick={() => switchMode('login')}
          >
            {text('账号登录', 'Sign in')}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'register'}
            className={mode === 'register' ? 'is-active' : ''}
            disabled={busy}
            onClick={() => switchMode('register')}
          >
            {text('创建账号', 'Create account')}
          </button>
        </div>
      )}

      <form className="cp-auth-form" onSubmit={handleSubmit} noValidate>
        <div className="cp-auth-step-stage">
          {mode === 'login' && (
            <div className="cp-auth-step-pane" data-testid="cp-auth-login-pane">
              <div className="cp-auth-field">
                <div className="cp-auth-label-row">
                  <label htmlFor="cp-auth-username">{text('用户名', 'Username')}</label>
                </div>
                <div className="cp-auth-input-wrap">
                  <input
                    ref={usernameRef}
                    id="cp-auth-username"
                    name="username"
                    type="text"
                    autoComplete="username"
                    required
                    className="cp-auth-input"
                    placeholder={text('输入用户名', 'Enter your username')}
                    value={username}
                    onChange={(e) => setUsername(e.target.value)}
                    onBlur={() => setTouched((prev) => ({ ...prev, username: true }))}
                  />
                </div>
              </div>

              <div className="cp-auth-field">
                <div className="cp-auth-label-row">
                  <label htmlFor="cp-auth-password">{text('密码', 'Password')}</label>
                  <button type="button" className="cp-auth-link-btn" disabled={busy} onClick={onOpenReset}>
                    {text('忘记密码？', 'Forgot password?')}
                  </button>
                </div>
                <div className="cp-auth-input-wrap">
                  <input
                    ref={passwordRef}
                    id="cp-auth-password"
                    name="password"
                    type={showPassword ? 'text' : 'password'}
                    autoComplete="current-password"
                    required
                    className="cp-auth-input has-trailing"
                    placeholder="••••••••"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    onBlur={() => setTouched((prev) => ({ ...prev, password: true }))}
                  />
                  <button
                    type="button"
                    className="cp-auth-eye-btn"
                    aria-pressed={showPassword}
                    onClick={() => setShowPassword((v) => !v)}
                    aria-label={showPassword ? text('隐藏密码', 'Hide password') : text('显示密码', 'Show password')}
                  >
                    <span key={showPassword ? 'eye-off' : 'eye'} className="cp-auth-icon-swap">
                      <Icon name={showPassword ? 'eye-off' : 'eye'} size={16} />
                    </span>
                  </button>
                </div>
              </div>

              {showLoginDevToken && (
                <div className="cp-auth-field">
                  <div className="cp-auth-label-row">
                    <label htmlFor="cp-auth-dev-token">
                      {text('管理员签发的开发者授权令牌', 'Owner-issued developer token')}
                    </label>
                    <button
                      type="button"
                      className="cp-auth-link-btn"
                      disabled={busy}
                      onClick={() => {
                        setShowLoginDevToken(false);
                        setDeveloperToken('');
                      }}
                    >
                      {text('收起', 'Hide')}
                    </button>
                  </div>
                  <div className="cp-auth-input-wrap">
                    <input
                      ref={devTokenRef}
                      id="cp-auth-dev-token"
                      name="developer_token"
                      type="password"
                      autoComplete="off"
                      className="cp-auth-input is-mono"
                      placeholder="cp_dev_live_XXXX-XXXX-XXXX-XXXX-XXXX"
                      value={developerToken}
                      onChange={(e) => setDeveloperToken(e.target.value)}
                    />
                  </div>
                </div>
              )}

              <div className="cp-auth-stage-footer">
                <div className="cp-auth-options-row">
                  <button
                    type="button"
                    role="checkbox"
                    aria-checked={rememberMe}
                    className={`cp-auth-checkbox-label${rememberMe ? ' is-checked' : ''}`}
                    onClick={() => setRememberMe((v) => !v)}
                  >
                    <span className="cp-auth-check-box" aria-hidden="true">
                      {rememberMe && (
                        <span className="cp-auth-icon-swap">
                          <Icon name="check" size={11} />
                        </span>
                      )}
                    </span>
                    <span>{text('30 天内免登录', 'Keep me signed in (30 days)')}</span>
                  </button>
                  {!showLoginDevToken && (
                    <button
                      type="button"
                      className="cp-auth-link-btn cp-auth-link-btn--muted"
                      disabled={busy}
                      onClick={() => setShowLoginDevToken(true)}
                    >
                      {text('开发者令牌', 'Dev token')}
                    </button>
                  )}
                </div>
              </div>
            </div>
          )}

          {mode === 'register' && registerStep === 1 && (
            <div className="cp-auth-step-pane" data-testid="cp-register-step-1">
              <div className="cp-auth-stepper-row">
                <ol className="cp-auth-stepper" aria-label={text('注册步骤', 'Registration steps')}>
                  <li className="cp-auth-step-item is-active" aria-current="step">
                    <span className="cp-auth-step-num">1</span>
                    <span>{text('身份与账号', 'Role & username')}</span>
                  </li>
                  <li className="cp-auth-step-line" aria-hidden="true" />
                  <li className="cp-auth-step-item">
                    <span className="cp-auth-step-num">2</span>
                    <span>{text('设置密码', 'Set password')}</span>
                  </li>
                </ol>
                <span className="cp-auth-step-counter">1 / 2</span>
              </div>

              <div className="cp-auth-field">
                <div className="cp-auth-role-grid" role="radiogroup" aria-label={text('账号身份类型', 'Account role')}>
                  <button
                    type="button"
                    role="radio"
                    data-testid="role-card-standard"
                    aria-checked={accountTier === 'standard'}
                    className={`cp-auth-role-card${accountTier === 'standard' ? ' is-selected' : ''}`}
                    onClick={() => {
                      setAccountTier('standard');
                      setError(null);
                    }}
                  >
                    <div className="cp-auth-role-title">
                      <span>{text('普通用户', 'Standard')}</span>
                      <span className="cp-auth-role-badge">{text('推荐', 'Default')}</span>
                    </div>
                    <p className="cp-auth-role-desc">
                      {text(
                        '专注备考与多格式知识库，清爽无噪声。',
                        'Clean learning & multi-format KB workspace.',
                      )}
                    </p>
                  </button>

                  <button
                    type="button"
                    role="radio"
                    data-testid="role-card-developer"
                    aria-checked={accountTier === 'developer'}
                    className={`cp-auth-role-card is-dev${accountTier === 'developer' ? ' is-selected' : ''}`}
                    onClick={() => {
                      setAccountTier('developer');
                      setError(null);
                    }}
                  >
                    <div className="cp-auth-role-title">
                      <span>{text('开发者', 'Developer')}</span>
                      <span className="cp-auth-role-badge is-dev">{text('需签发令牌', 'Token gated')}</span>
                    </div>
                    <p className="cp-auth-role-desc">
                      {text(
                        '解锁切块透视与检索沙盒，需管理员令牌。',
                        'Unlocks chunk inspector & RAG sandbox.',
                      )}
                    </p>
                  </button>
                </div>
              </div>

              <div className="cp-auth-field">
                <div className="cp-auth-label-row">
                  <label htmlFor="cp-auth-username">{text('用户名', 'Username')}</label>
                  {usernameValid && (
                    <span className="cp-auth-inline-hint is-ok">{text('✓ 格式合法', '✓ Valid format')}</span>
                  )}
                  {showUsernameError && (
                    <span className="cp-auth-inline-hint is-error">
                      {text('3–32 位字母/数字/下划线/连字符', '3–32 letters, numbers, _ or -')}
                    </span>
                  )}
                </div>
                <div className="cp-auth-input-wrap">
                  <input
                    ref={usernameRef}
                    id="cp-auth-username"
                    name="username"
                    type="text"
                    autoComplete="username"
                    required
                    aria-invalid={showUsernameError || undefined}
                    className="cp-auth-input"
                    placeholder={text('输入用户名', 'Enter your username')}
                    value={username}
                    onChange={(e) => setUsername(e.target.value)}
                    onBlur={() => setTouched((prev) => ({ ...prev, username: true }))}
                  />
                </div>
              </div>

              <div className="cp-auth-stage-footer">
                {accountTier === 'developer' ? (
                  <div className="cp-auth-field">
                    <div className="cp-auth-label-row">
                      <label htmlFor="cp-auth-dev-token">
                        {text('管理员签发的开发者授权令牌', 'Owner-issued developer access token')}
                      </label>
                      <span className="cp-auth-inline-hint">HMAC-SHA256</span>
                    </div>
                    <div className="cp-auth-input-wrap">
                      <input
                        ref={devTokenRef}
                        id="cp-auth-dev-token"
                        name="developer_token"
                        type="password"
                        autoComplete="off"
                        required
                        className="cp-auth-input is-mono"
                        placeholder="cp_dev_live_XXXX-XXXX-XXXX-XXXX-XXXX"
                        value={developerToken}
                        onChange={(e) => setDeveloperToken(e.target.value)}
                      />
                    </div>
                  </div>
                ) : (
                  <div className="cp-auth-owner-banner" role="note" data-testid="cp-register-isolation-note">
                    <span className="cp-auth-owner-dot" aria-hidden="true" />
                    <span>
                      {text(
                        '注册后会为你创建求职工作区，按账号权限访问。',
                        'Your new workspace uses account permissions to control access.',
                      )}
                    </span>
                  </div>
                )}
              </div>
            </div>
          )}

          {mode === 'register' && registerStep === 2 && (
            <div className="cp-auth-step-pane" data-testid="cp-register-step-2">
              <div className="cp-auth-stepper-row">
                <ol className="cp-auth-stepper" aria-label={text('注册步骤', 'Registration steps')}>
                  <li className="cp-auth-step-item is-done">
                    <button
                      type="button"
                      className="cp-auth-step-jump"
                      disabled={busy}
                      onClick={goToRegisterStep1}
                    >
                      <span className="cp-auth-step-num" aria-hidden="true">
                        <Icon name="check" size={10} />
                      </span>
                      <span>{text('身份与账号', 'Role & username')}</span>
                    </button>
                  </li>
                  <li className="cp-auth-step-line is-done" aria-hidden="true" />
                  <li className="cp-auth-step-item is-active" aria-current="step">
                    <span className="cp-auth-step-num">2</span>
                    <span>{text('设置密码', 'Set password')}</span>
                  </li>
                </ol>
                <span className="cp-auth-step-summary" title={trimmedUsername}>
                  {accountTier === 'developer' ? text('开发者', 'Dev') : text('普通', 'Std')} · {trimmedUsername}
                </span>
              </div>

              <div className="cp-auth-field">
                <div className="cp-auth-label-row">
                  <label htmlFor="cp-auth-password">{text('密码（至少 8 位即可）', 'Password (8+ chars)')}</label>
                  <span className="cp-auth-inline-hint">{text('不强制大小写/特殊符号', 'No symbol rules')}</span>
                </div>
                <div className="cp-auth-field-control">
                  <div className="cp-auth-input-wrap">
                    <input
                      ref={passwordRef}
                      id="cp-auth-password"
                      name="password"
                      type={showPassword ? 'text' : 'password'}
                      autoComplete="new-password"
                      required
                      aria-invalid={showPasswordWeakError || undefined}
                      className="cp-auth-input has-trailing"
                      placeholder={text('好记的 8 位以上短语即可', 'Any memorable 8+ char passphrase')}
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      onBlur={() => setTouched((prev) => ({ ...prev, password: true }))}
                    />
                    <button
                      type="button"
                      className="cp-auth-eye-btn"
                      aria-pressed={showPassword}
                      onClick={() => setShowPassword((v) => !v)}
                      aria-label={showPassword ? text('隐藏密码', 'Hide password') : text('显示密码', 'Show password')}
                    >
                      <span key={showPassword ? 'eye-off' : 'eye'} className="cp-auth-icon-swap">
                        <Icon name={showPassword ? 'eye-off' : 'eye'} size={16} />
                      </span>
                    </button>
                  </div>

                  <div className="cp-auth-strength cp-auth-strength--compact" aria-live="polite">
                    <div className="cp-auth-strength-bars" aria-hidden="true">
                      {[1, 2, 3].map((idx) => (
                        <span
                          key={idx}
                          className={`cp-auth-strength-seg${
                            strength.tier >= idx
                              ? strength.tier === 1
                                ? showPasswordWeakError
                                  ? ' is-weak'
                                  : ' is-pending'
                                : strength.tier === 2
                                  ? ' is-good'
                                  : ' is-strong'
                              : ''
                          }`}
                        />
                      ))}
                    </div>
                    <span
                      className={`cp-auth-strength-note${
                        strength.tier === 3 ? ' is-strong' : showPasswordWeakError ? ' is-weak' : ''
                      }`}
                    >
                      {text(strength.zh, strength.en)}
                    </span>
                  </div>
                </div>
              </div>

              <div className="cp-auth-field">
                <div className="cp-auth-label-row">
                  <label htmlFor="cp-auth-confirm">{text('确认密码', 'Confirm password')}</label>
                  {confirmMismatch && (
                    <span className="cp-auth-inline-hint is-error">
                      {text('两次输入的密码不一致', 'Passwords do not match')}
                    </span>
                  )}
                  {confirmMatched && (
                    <span className="cp-auth-inline-hint is-ok">{text('✓ 密码一致', '✓ Matched')}</span>
                  )}
                </div>
                <div className="cp-auth-input-wrap">
                  <input
                    ref={confirmRef}
                    id="cp-auth-confirm"
                    name="confirm_password"
                    type={showPassword ? 'text' : 'password'}
                    autoComplete="new-password"
                    required
                    aria-invalid={confirmMismatch || undefined}
                    className="cp-auth-input"
                    placeholder="••••••••"
                    value={confirmPassword}
                    onChange={(e) => setConfirmPassword(e.target.value)}
                    onBlur={() => setTouched((prev) => ({ ...prev, confirm: true }))}
                  />
                </div>
              </div>

              <div className="cp-auth-stage-footer">{renderOptionsRow()}</div>
            </div>
          )}
        </div>

        <div className="cp-auth-submit-zone">
          <div className={`cp-auth-alert-slot cp-auth-collapse${error ? ' is-open' : ''}`} aria-live="polite">
            <div className="cp-auth-collapse-inner cp-auth-collapse-inner--alert">
              {error && (
                <div className="cp-auth-alert" role="alert">
                  <div className="cp-auth-alert-title">
                    <Icon name="alert" size={15} />
                    <span>
                      {error.isRateLimited
                        ? text('尝试次数过多 · 已触发安全节流 (429)', 'Too many attempts · Rate limited (429)')
                        : error.message}
                    </span>
                  </div>
                  {(cooldown > 0 || error.requestId) && (
                    <div className="cp-auth-alert-meta">
                      {cooldown > 0
                        ? text(`请等待 ${formatCountdown(cooldown)} 后重试`, `Retry in ${formatCountdown(cooldown)}`)
                        : null}
                      {cooldown > 0 && error.requestId ? ' · ' : ''}
                      {error.requestId ? `req_${error.requestId.slice(0, 10)}` : ''}
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>

          {mode === 'register' && registerStep === 2 ? (
            <div className="cp-auth-step-actions">
              <button
                type="button"
                className="cp-auth-secondary-btn cp-auth-step-back-btn"
                data-testid="cp-register-prev-btn"
                disabled={busy}
                onClick={goToRegisterStep1}
              >
                {text('← 上一步', '← Back')}
              </button>
              <button
                type="submit"
                className="cp-auth-primary-btn"
                data-testid="cp-register-submit-btn"
                disabled={busy || cooldown > 0}
                aria-busy={busy || undefined}
              >
                {busy && <span className="cp-auth-spinner" aria-hidden="true" />}
                <span>
                  {busy
                    ? text('正在安全验证…', 'Verifying…')
                    : cooldown > 0
                      ? text(`安全冷却中 (${formatCountdown(cooldown)})`, `Cooldown (${formatCountdown(cooldown)})`)
                      : text('创建账号并生成恢复码 →', 'Create account & recovery code →')}
                </span>
              </button>
            </div>
          ) : (
            <button
              type="submit"
              className="cp-auth-primary-btn"
              data-testid={mode === 'register' ? 'cp-register-next-btn' : undefined}
              disabled={busy || cooldown > 0}
              aria-busy={busy || undefined}
            >
              {busy && <span className="cp-auth-spinner" aria-hidden="true" />}
              <span>
                {busy
                  ? text('正在安全验证…', 'Verifying…')
                  : cooldown > 0
                    ? text(`安全冷却中 (${formatCountdown(cooldown)})`, `Cooldown (${formatCountdown(cooldown)})`)
                    : mode === 'login'
                      ? text('登录工作区', 'Sign in')
                      : text('下一步：设置密码 →', 'Next: Set password →')}
              </span>
            </button>
          )}
        </div>
      </form>

      {oauthProviders.length > 0 && (
        <>
          <div className="cp-auth-divider">{text('或使用第三方平台继续', 'Or continue with')}</div>
          <div className="cp-auth-oauth-grid">
            {oauthProviders.map((item) => (
              <button
                key={item.id}
                type="button"
                className="cp-auth-oauth-btn"
                disabled={busy}
                onClick={() => handleOAuthClick(item)}
              >
                {renderOAuthIcon(item.id)}
                <span>{oauthLabel(item)}</span>
              </button>
            ))}
          </div>
        </>
      )}

      <div className="cp-auth-card-footer">
        <button type="button" className="cp-auth-pat-trigger" disabled={busy} onClick={onOpenPat}>
          <Icon name="terminal" size={14} />
          <span>{text('开发者令牌登录（PAT）', 'Developer token (PAT)')}</span>
        </button>
      </div>
    </section>
  );
}
