import { useCallback, useEffect, useState } from 'react';
import { authApi, type OAuthStartPayload } from '../../api/auth';
import { useLocale } from '../../i18n';
import { Icon } from '../kit/Icon';
import { WeChatBrandIcon } from './OAuthIcons';

interface WeChatQrModalProps {
  open: boolean;
  intent?: 'login' | 'link';
  redirectTo?: string;
  onClose: () => void;
}

export default function WeChatQrModal({
  open,
  intent = 'login',
  redirectTo = '/chat',
  onClose,
}: WeChatQrModalProps) {
  const english = useLocale() === 'en';
  const text = (zh: string, en: string) => (english ? en : zh);
  const [payload, setPayload] = useState<OAuthStartPayload | null>(null);
  const [remaining, setRemaining] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadQr = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await authApi.startOAuthJson('wechat', intent, redirectTo);
      setPayload(data);
      setRemaining(Math.min(data.expires_in || 180, 300));
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : english
            ? 'Unable to start WeChat QR login.'
            : '无法生成微信二维码，请稍后重试。',
      );
    } finally {
      setLoading(false);
    }
  }, [intent, redirectTo, english]);

  useEffect(() => {
    if (!open) return;
    void loadQr();
  }, [open, loadQr]);

  useEffect(() => {
    if (!open || remaining <= 0) return;
    const id = window.setInterval(() => {
      setRemaining((s) => (s <= 1 ? 0 : s - 1));
    }, 1000);
    return () => window.clearInterval(id);
  }, [open, remaining]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  if (!open) return null;

  const mm = String(Math.floor(remaining / 60)).padStart(2, '0');
  const ss = String(remaining % 60).padStart(2, '0');

  return (
    <div
      className="cp-auth-modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="cp-wechat-qr-title"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="cp-auth-qr-modal">
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <WeChatBrandIcon width={20} height={20} />
          <h3 id="cp-wechat-qr-title" style={{ margin: 0, fontSize: 17 }}>
            {text('微信安全扫码登录', 'WeChat QR Sign In')}
          </h3>
        </div>
        <p style={{ margin: 0, fontSize: 12, color: 'var(--cp-text-muted)' }}>
          {text(
            '打开手机微信扫一扫，确认后自动登录个人账号',
            'Scan with WeChat on your phone to sign in or create an isolated workspace',
          )}
        </p>

        <div className="cp-auth-qr-frame">
          {loading ? (
            <span style={{ fontSize: 12, color: '#52525B' }}>{text('正在准备微信二维码…', 'Preparing QR…')}</span>
          ) : error ? (
            <div style={{ padding: 16, fontSize: 12, color: '#B91C1C' }}>{error}</div>
          ) : payload ? (
            <iframe
              title={text('微信开放平台扫码登录', 'WeChat QR Connect')}
              src={payload.authorize_url}
              sandbox="allow-scripts allow-same-origin allow-top-navigation"
            />
          ) : null}
        </div>

        {!error && payload && (
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <span
              className="cp-tabular"
              style={{
                fontSize: 12,
                padding: '4px 10px',
                borderRadius: 999,
                background: remaining > 0 ? 'var(--cp-status-pass-bg)' : 'var(--cp-status-partial-bg)',
                color: remaining > 0 ? 'var(--cp-status-pass-fg)' : 'var(--cp-status-partial-fg)',
              }}
            >
              {remaining > 0
                ? text(`二维码有效 · 剩余 ${mm}:${ss}`, `Valid · ${mm}:${ss}`)
                : text('二维码已过期', 'QR expired')}
            </span>
            <button type="button" className="cp-auth-link-btn" onClick={() => void loadQr()}>
              {text('刷新二维码', 'Refresh')}
            </button>
          </div>
        )}

        <div style={{ display: 'flex', gap: 10, width: '100%' }}>
          {payload && (
            <a
              href={payload.authorize_url}
              className="cp-auth-secondary-btn"
              style={{ flex: 1, textDecoration: 'none' }}
            >
              <Icon name="arrow-right" size={14} />
              <span>{text('微信官网页扫码', 'Open WeChat page')}</span>
            </a>
          )}
          <button type="button" className="cp-auth-secondary-btn" style={{ flex: 1 }} onClick={onClose}>
            {text('返回', 'Back')}
          </button>
        </div>
      </div>
    </div>
  );
}
