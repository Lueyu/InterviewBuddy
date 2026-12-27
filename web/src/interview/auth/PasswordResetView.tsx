import { useState, type FormEvent } from 'react';
import { authApi, AuthRequestError, type AuthSessionResponse } from '../../api/auth';
import { useLocale } from '../../i18n';
import { Icon } from '../kit/Icon';
import { evaluatePasswordStrength } from './passwordStrength';

interface PasswordResetViewProps {
  onRecovered: (resp: AuthSessionResponse) => void;
  onBack: () => void;
}

export default function PasswordResetView({ onRecovered, onBack }: PasswordResetViewProps) {
  const english = useLocale() === 'en';
  const text = (zh: string, en: string) => (english ? en : zh);

  const [username, setUsername] = useState('');
  const [recoveryCode, setRecoveryCode] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [devToken, setDevToken] = useState('');
  const [needDevToken, setNeedDevToken] = useState(false);
  const [showPw, setShowPw] = useState(false);
  const [pwTouched, setPwTouched] = useState(false);
  const [submitted, setSubmitted] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const strength = evaluatePasswordStrength(newPassword, username);
  const showWeakError = (pwTouched || submitted) && strength.tier === 1;

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    setSubmitted(true);
    setError(null);

    if (!username.trim()) {
      setError(text('请输入用户名。', 'Please enter your username.'));
      return;
    }
    if (!recoveryCode.trim()) {
      setError(text('请输入 32 位安全恢复码。', 'Please enter your 32-character recovery code.'));
      return;
    }
    if (strength.tier < 2) {
      setError(text(strength.zh, strength.en));
      return;
    }

    setBusy(true);
    try {
      const resp = await authApi.recover({
        username: username.trim(),
        recovery_code: recoveryCode.trim(),
        new_password: newPassword,
        ...(devToken.trim() ? { developer_token: devToken.trim() } : {}),
      });
      setNewPassword('');
      setDevToken('');
      onRecovered(resp);
    } catch (err) {
      if (err instanceof AuthRequestError && (err.code?.startsWith('DEV_TOKEN') || err.message.includes('开发者'))) {
        setNeedDevToken(true);
      }
      setError(
        err instanceof AuthRequestError
          ? err.message
          : text('恢复失败，请检查用户名与 32 位恢复码。', 'Recovery failed. Check username and 32-char recovery code.'),
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="cp-auth-card" aria-label={text('恢复码重置密码', 'Reset password with recovery code')}>
      <div className="cp-auth-card-head">
        <h2>{text('使用恢复码重置密码', 'Reset password with recovery code')}</h2>
        <p>
          {text(
            '重置后将自动轮换新的 32 位恢复码，并强制注销其他已登录设备。',
            'Rotates your 32-char recovery code and signs out all other active devices.',
          )}
        </p>
      </div>

      <form className="cp-auth-form" onSubmit={handleSubmit} noValidate>
        <div className="cp-auth-field">
          <div className="cp-auth-label-row">
            <label htmlFor="cp-reset-user">{text('用户名', 'Username')}</label>
          </div>
          <input
            id="cp-reset-user"
            type="text"
            required
            autoComplete="username"
            className="cp-auth-input"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            placeholder={text('输入用户名', 'Enter your username')}
          />
        </div>

        <div className="cp-auth-field">
          <div className="cp-auth-label-row">
            <label htmlFor="cp-reset-code">{text('32 位安全恢复码', '32-character recovery code')}</label>
          </div>
          <input
            id="cp-reset-code"
            type="text"
            required
            className="cp-auth-input is-mono"
            value={recoveryCode}
            onChange={(e) => setRecoveryCode(e.target.value)}
            placeholder="XXXX-XXXX-XXXX-XXXX-..."
          />
        </div>

        <div className="cp-auth-field">
          <div className="cp-auth-label-row">
            <label htmlFor="cp-reset-pw">{text('设置新密码', 'New password')}</label>
          </div>
          <div className="cp-auth-input-wrap">
            <input
              id="cp-reset-pw"
              type={showPw ? 'text' : 'password'}
              required
              autoComplete="new-password"
              aria-invalid={showWeakError || undefined}
              className="cp-auth-input has-trailing"
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
              onBlur={() => setPwTouched(true)}
              placeholder="••••••••"
            />
            <button
              type="button"
              className="cp-auth-eye-btn"
              aria-pressed={showPw}
              onClick={() => setShowPw((v) => !v)}
              aria-label={showPw ? text('隐藏密码', 'Hide password') : text('显示密码', 'Show password')}
            >
              <span key={showPw ? 'eye-off' : 'eye'} className="cp-auth-icon-swap">
                <Icon name={showPw ? 'eye-off' : 'eye'} size={16} />
              </span>
            </button>
          </div>
          <div className="cp-auth-strength" aria-live="polite">
            <div className="cp-auth-strength-bars" aria-hidden="true">
              {[1, 2, 3].map((idx) => (
                <span
                  key={idx}
                  className={`cp-auth-strength-seg${
                    strength.tier >= idx
                      ? strength.tier === 1
                        ? showWeakError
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
                strength.tier === 3 ? ' is-strong' : showWeakError ? ' is-weak' : ''
              }`}
            >
              {text(strength.zh, strength.en)}
            </span>
          </div>
        </div>

        {needDevToken && (
          <div className="cp-auth-field cp-auth-dev-token-box">
            <div className="cp-auth-label-row">
              <label htmlFor="cp-reset-dev-tok">{text('开发者授权令牌', 'Developer access token')}</label>
            </div>
            <input
              id="cp-reset-dev-tok"
              type="password"
              required
              className="cp-auth-input is-mono"
              value={devToken}
              onChange={(e) => setDevToken(e.target.value)}
              placeholder="cp_dev_live_XXXX-XXXX-XXXX-XXXX-XXXX"
            />
          </div>
        )}

        <div className="cp-auth-submit-zone">
          <div className={`cp-auth-alert-slot cp-auth-collapse${error ? ' is-open' : ''}`} aria-live="polite">
            <div className="cp-auth-collapse-inner cp-auth-collapse-inner--alert">
              {error && (
                <div className="cp-auth-alert" role="alert">
                  <div className="cp-auth-alert-title">
                    <Icon name="alert" size={15} />
                    <span>{error}</span>
                  </div>
                </div>
              )}
            </div>
          </div>

          <button type="submit" className="cp-auth-primary-btn" disabled={busy} aria-busy={busy || undefined}>
            {busy && <span className="cp-auth-spinner" aria-hidden="true" />}
            <span>
              {busy ? text('正在验证…', 'Verifying…') : text('验证并重置密码 →', 'Verify & reset password →')}
            </span>
          </button>
        </div>
      </form>

      <button type="button" className="cp-auth-secondary-btn" disabled={busy} onClick={onBack}>
        {text('← 返回账号密码登录', '← Back to sign in')}
      </button>
    </section>
  );
}
