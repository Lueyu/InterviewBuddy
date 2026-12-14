import { useEffect, useRef, useState } from 'react';
import { useLocale } from '../../i18n';
import { Icon } from '../kit/Icon';

function formatRecoveryChunks(code: string): string[] {
  const clean = code.replace(/[^A-Za-z0-9]/g, '').toUpperCase();
  const chunks: string[] = [];
  for (let i = 0; i < clean.length; i += 8) {
    const part = clean.slice(i, i + 8);
    chunks.push(part.length > 4 ? `${part.slice(0, 4)}-${part.slice(4)}` : part);
  }
  return chunks.length > 0 ? chunks : [code];
}

interface RecoveryCeremonyProps {
  username: string;
  recoveryCode: string;
  isPasswordReset?: boolean;
  onContinue: () => void;
}

export default function RecoveryCeremony({
  username,
  recoveryCode,
  isPasswordReset = false,
  onContinue,
}: RecoveryCeremonyProps) {
  const english = useLocale() === 'en';
  const text = (zh: string, en: string) => (english ? en : zh);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const [copied, setCopied] = useState(false);
  const [copyError, setCopyError] = useState(false);
  const [downloaded, setDownloaded] = useState(false);
  const [confirmed, setConfirmed] = useState(false);

  useEffect(() => {
    headingRef.current?.focus();
  }, []);

  const chunks = formatRecoveryChunks(recoveryCode);

  async function handleCopy() {
    setCopyError(false);
    try {
      if (!navigator.clipboard?.writeText) {
        throw new Error('Clipboard API unavailable');
      }
      await navigator.clipboard.writeText(recoveryCode);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2400);
    } catch {
      setCopied(false);
      setCopyError(true);
    }
  }

  function handleDownload() {
    const body = [
      'InterviewBuddy Security Recovery Code',
      `Account: ${username}`,
      `Recovery Code: ${recoveryCode}`,
      `Saved At: ${new Date().toISOString()}`,
      '',
      'Keep this file in a password manager or offline safe place.',
      'This code can reset your password once and rotates immediately after use.',
    ].join('\n');
    const blob = new Blob([body], { type: 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `interviewbuddy-recovery-${username}.txt`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    setDownloaded(true);
  }

  return (
    <section className="cp-auth-card" aria-labelledby="cp-recovery-title" data-testid="cp-recovery-ceremony">
      <div className="cp-auth-card-head">
        <div className="cp-auth-warning-badge" role="note">
          <Icon name="alert" size={14} />
          <span>{text('仅此一次明文展示 · 离开后无法再次查看', 'Shown once only · Cannot be retrieved later')}</span>
        </div>
        <h2 ref={headingRef} id="cp-recovery-title" tabIndex={-1}>
          {isPasswordReset
            ? text('密码已重置 · 请保存新的 32 位恢复码', 'Password reset · Save your new recovery code')
            : text('账号已创建 · 请保存 32 位恢复码', 'Account ready · Save your 32-char recovery code')}
        </h2>
        <p>
          {text(
            '零邮件依赖的唯一密码找回凭证——请立即复制或下载备份卡妥善保管。',
            'Your only offline password recovery key — copy or download it before continuing.',
          )}
        </p>
      </div>

      <div className="cp-auth-recovery-vault">
        <div className="cp-auth-recovery-grid" aria-label={text('32 位安全恢复码', '32-character recovery code')}>
          {chunks.map((chunk, idx) => (
            <code key={idx} className="cp-auth-recovery-chunk">
              {chunk}
            </code>
          ))}
        </div>

        <div className="cp-auth-recovery-actions">
          <button type="button" className="cp-auth-secondary-btn" onClick={handleCopy}>
            <Icon name={copied ? 'check' : 'clipboard'} size={14} />
            <span>{copied ? text('已复制', 'Copied') : text('一键复制恢复码', 'Copy code')}</span>
          </button>
          <button type="button" className="cp-auth-secondary-btn" onClick={handleDownload}>
            <Icon name={downloaded ? 'check' : 'file'} size={14} />
            <span>{downloaded ? text('已下载 .txt', 'Downloaded') : text('下载 .txt 备份卡', 'Download .txt')}</span>
          </button>
        </div>

        {copyError && (
          <p className="cp-auth-copy-fallback" role="status" aria-live="polite">
            {text(
              '当前浏览器环境无法自动写入剪贴板，请手动选中上方恢复码复制或点击下载 .txt 备份卡。',
              'Clipboard access is restricted here. Please select the recovery code manually or download the .txt backup.',
            )}
          </p>
        )}
      </div>

      <label className={`cp-auth-checkbox-label${confirmed ? ' is-checked' : ''}`}>
        <input
          type="checkbox"
          className="cp-auth-sr-checkbox"
          checked={confirmed}
          onChange={(e) => setConfirmed(e.target.checked)}
        />
        <span className="cp-auth-check-box" aria-hidden="true">
          {confirmed && (
            <span className="cp-auth-icon-swap">
              <Icon name="check" size={11} />
            </span>
          )}
        </span>
        <span>
          {text(
            '我已妥善保存恢复码（忘记密码时可用于重置账号）',
            'I have saved this recovery code safely (needed to reset my password if forgotten)',
          )}
        </span>
      </label>

      <button
        type="button"
        className="cp-auth-primary-btn"
        disabled={!confirmed}
        onClick={onContinue}
      >
        {isPasswordReset
          ? text('进入工作台 →', 'Enter workbench →')
          : text('继续 · 进入 60 秒就绪向导 →', 'Continue to 60s setup wizard →')}
      </button>
    </section>
  );
}
