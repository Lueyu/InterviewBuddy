import { useEffect, useState, type FormEvent } from "react";
import { authApi, type DeveloperTokenItem } from "../../api/auth";
import { beginCookieWorkspace } from "../../api/localTransport";
import { useWorkspaceSession } from "../../components/WorkspaceLogin";
import { useLocale } from "../../i18n";
import { evaluatePasswordStrength } from "../auth/passwordStrength";
import { Icon } from "../kit/Icon";
import { SkeletonRows } from "../kit/MotionFeedback";
import { useOnboarding } from "../onboarding/OnboardingContext";

export function OnboardingReplayCard() {
  const english = useLocale() === "en";
  const text = (zh: string, en: string) => (english ? en : zh);
  const { replayWizard, replayTour } = useOnboarding();

  return (
    <section
      className="ia-settings-card"
      data-section="onboarding"
      data-testid="cp-onboarding-replay-card"
    >
      <header className="ia-settings-card-head">
        <span className="ia-settings-icon" aria-hidden="true">
          <Icon name="sparkles" size={18} />
        </span>
        <div className="ia-settings-card-title">
          <div className="ia-settings-card-title-row">
            <h2>{text("新手向导与界面导览", "Onboarding & Product Tour")}</h2>
          </div>
          <p>
            {text(
              "重新设置岗位和练习方向，或查看界面导览。",
              "Update your role and practice topics or replay the product tour.",
            )}
          </p>
        </div>
      </header>
      <div className="cp-sec-btn-row">
        <button
          type="button"
          className="cp-auth-secondary-btn"
          onClick={() => void replayWizard()}
        >
          <Icon name="sparkles" size={14} />
          <span>{text("重新打开新手向导", "Replay setup wizard")}</span>
        </button>
        <button
          type="button"
          className="cp-auth-secondary-btn"
          onClick={() => void replayTour()}
        >
          <Icon name="target" size={14} />
          <span>{text("重播 5 步界面导览", "Replay 5-step tour")}</span>
        </button>
      </div>
    </section>
  );
}

export function DeveloperTokensCard() {
  const english = useLocale() === "en";
  const text = (zh: string, en: string) => (english ? en : zh);
  const { isOwner } = useWorkspaceSession();

  const [devTokens, setDevTokens] = useState<DeveloperTokenItem[]>([]);
  const [devNote, setDevNote] = useState("");
  const [devDays, setDevDays] = useState("90");
  const [minted, setMinted] = useState<{ id: number; token: string } | null>(null);
  const [busy, setBusy] = useState<"load" | "issue" | number | null>("load");
  const [failure, setFailure] = useState<"load" | "issue" | "revoke" | null>(null);

  useEffect(() => {
    if (!isOwner) return;
    let active = true;
    void authApi.listDeveloperTokens().then(
      ({ items }) => {
        if (active) {
          setDevTokens(items);
          setBusy(null);
        }
      },
      () => {
        if (active) {
          setFailure("load");
          setBusy(null);
        }
      },
    );
    return () => {
      active = false;
    };
  }, [isOwner]);

  async function issue(e: FormEvent) {
    e.preventDefault();
    if (busy !== null) return;
    setBusy("issue");
    setFailure(null);
    try {
      const { token, ...item } = await authApi.issueDeveloperToken({
        note: devNote.trim(),
        days: Number(devDays),
      });
      if (!token) {
        setFailure("issue");
        return;
      }
      setMinted({ id: item.id, token });
      setDevTokens((rows) => [item, ...rows]);
      setDevNote("");
    } catch {
      setFailure("issue");
    } finally {
      setBusy(null);
    }
  }

  async function revoke(id: number) {
    if (busy !== null) return;
    setBusy(id);
    setFailure(null);
    try {
      const result = await authApi.revokeDeveloperToken(id);
      setDevTokens((rows) => rows.map((row) => row.id === id ? { ...row, ...result } : row));
      setMinted((value) => value?.id === id ? null : value);
    } catch {
      setFailure("revoke");
    } finally {
      setBusy(null);
    }
  }

  function statusLabel(status: string) {
    if (status === "ACTIVE") return text("有效", "Active");
    if (status === "REVOKED") return text("已吊销", "Revoked");
    if (status === "EXPIRED") return text("已过期", "Expired");
    return text("状态未知", "Unknown");
  }

  if (!isOwner) return null;

  return (
    <section
      className="ia-settings-card"
      data-section="developer-tokens"
      data-testid="cp-developer-tokens-card"
    >
      <header className="ia-settings-card-head">
        <span className="ia-settings-icon" aria-hidden="true">
          <Icon name="terminal" size={18} />
        </span>
        <div className="ia-settings-card-title">
          <div className="ia-settings-card-title-row">
            <h2>
              {text(
                "开发者令牌",
                "Developer access tokens",
              )}
            </h2>
          </div>
          <p>
            {text(
              "仅管理员可签发。开发者注册和登录时需要令牌，吊销后对应会话立即失效。",
              "Only owners can issue tokens for developer sign-up and login. Revoking immediately invalidates bound sessions.",
            )}
          </p>
        </div>
      </header>

      <form className="cp-auth-form cp-sec-dev-form" onSubmit={issue}>
        <div className="cp-sec-dev-grid">
          <input
            type="text"
            className="cp-auth-input"
            maxLength={200}
            aria-label={text("令牌备注", "Token note")}
            value={devNote}
            onChange={(e) => setDevNote(e.target.value)}
            placeholder={text(
              "备注用途（例如：本地 RAG 调优账号）",
              "Note (e.g. Local RAG tuning)",
            )}
          />
          <label className="cp-sec-days-field">
            <span className="cp-sec-days-label">{text("有效天数", "Days")}</span>
            <input
              type="number"
              min={1}
              max={365}
              className="cp-auth-input is-mono"
              required
              value={devDays}
              onChange={(e) => setDevDays(e.target.value)}
              aria-label={text("有效天数", "Valid days")}
            />
          </label>
          <button type="submit" className="cp-auth-secondary-btn" disabled={busy !== null || failure === "load"}>
            {busy === "issue" ? text("签发中…", "Issuing…") : text("+ 签发令牌", "+ Issue token")}
          </button>
        </div>
      </form>

      {failure && (
        <div className="cp-auth-alert" role="alert">
          {failure === "load"
            ? text("令牌列表加载失败，请刷新页面。", "Could not load tokens. Reload the page.")
            : failure === "issue"
              ? text("未能确认签发，请先刷新核对令牌列表。", "Issuance unconfirmed. Reload and check the list first.")
              : text("未能确认吊销，请刷新核对状态。", "Revocation unconfirmed. Reload to check the status.")}
        </div>
      )}
      {minted && (
        <div className="cp-ob-prefill-banner cp-sec-mint-banner" role="status">
          <div>
            <strong>
              {text(
                "新令牌已生成（仅明文展示一次，请妥善复制）：",
                "New token issued (shown once): ",
              )}
            </strong>
            <code className="cp-sec-mint-code">{minted.token}</code>
          </div>
        </div>
      )}

      {busy === "load" && devTokens.length === 0 && (
        <SkeletonRows
          rows={2}
          compact
          label={text("正在加载开发者令牌…", "Loading developer tokens…")}
        />
      )}

      {devTokens.length > 0 && (
        <div className="cp-sec-token-list">
          {devTokens.map((tok) => (
            <div key={tok.id} className="cp-sec-token-row">
              <div className="cp-sec-token-meta">
                <code className="cp-sec-token-prefix">{tok.token_prefix}…</code>
                <span>
                  {tok.bound_username ? `@${tok.bound_username}` : text("未绑定", "Unbound")}
                </span>
                {tok.note && <span className="cp-sec-token-note">· {tok.note}</span>}
                <span className="ia-inspector-chip">{statusLabel(tok.status)}</span>
              </div>
              {tok.status === "ACTIVE" && (
                <button
                  type="button"
                  className="cp-auth-secondary-btn"
                  disabled={busy !== null}
                  onClick={() => revoke(tok.id)}
                >
                  {busy === tok.id ? text("吊销中…", "Revoking…") : text("吊销", "Revoke")}
                </button>
              )}
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

export interface AccountSecuritySectionProps {
  showOnboarding?: boolean;
  showSignOut?: boolean;
}

export default function AccountSecuritySection({
  showOnboarding = true,
  showSignOut = true,
}: AccountSecuritySectionProps) {
  const english = useLocale() === "en";
  const text = (zh: string, en: string) => (english ? en : zh);
  const {
    account,
    isOwner,
    accountTier,
    authMethod,
    canSignOut,
    signOut,
    refreshSession,
  } = useWorkspaceSession();
  const effectiveTier = accountTier ?? account?.account_tier ?? "standard";
  const methodLabel = authMethod === "password" ? text("密码", "Password")
    : authMethod === "pat" ? text("个人令牌", "Personal token")
    : authMethod === "oauth" ? text("第三方授权", "OAuth")
    : text("其他", "Other");

  // Explicit Owner claim state
  const [claimToken, setClaimToken] = useState("");
  const [claimBusy, setClaimBusy] = useState(false);
  const [claimMessage, setClaimMessage] = useState<{ ok: boolean; text: string } | null>(null);

  // Password change state
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [pwBusy, setPwBusy] = useState(false);
  const [pwMessage, setPwMessage] = useState<{ ok: boolean; text: string } | null>(null);

  async function handleChangePassword(e: FormEvent) {
    e.preventDefault();
    if (pwBusy) return;
    const strength = evaluatePasswordStrength(newPassword, account?.username);
    if (strength.tier < 2) {
      setPwMessage({ ok: false, text: text(strength.zh, strength.en) });
      return;
    }
    setPwBusy(true);
    setPwMessage(null);
    try {
      const res = await authApi.changePassword({
        current_password: account?.has_password ? currentPassword : undefined,
        new_password: newPassword,
      });
      setCurrentPassword("");
      setNewPassword("");
      setPwMessage({
        ok: true,
        text: res.recovery_code
          ? text(
              `密码已设置，已同步生成恢复码：${res.recovery_code}（已注销其他设备）`,
              `Password saved. Recovery code: ${res.recovery_code} (other devices signed out)`,
            )
          : text(
              "密码已更新，并已自动注销其他设备会话。",
              "Password updated and other sessions signed out.",
            ),
      });
      await refreshSession();
    } catch (err) {
      setPwMessage({
        ok: false,
        text:
          err instanceof Error
            ? err.message
            : text("修改密码失败。", "Failed to update password."),
      });
    } finally {
      setPwBusy(false);
    }
  }

  async function handleClaimOwner(e?: { preventDefault?: () => void }) {
    e?.preventDefault?.();
    if (claimBusy) return;
    const trimmed = claimToken.trim();
    if (!trimmed) {
      setClaimMessage({
        ok: false,
        text: text("请输入服务端配置的 API_TOKEN。", "Please enter the server API_TOKEN."),
      });
      return;
    }
    setClaimBusy(true);
    setClaimMessage(null);
    try {
      const resp = await authApi.claimOwner(trimmed);
      setClaimToken("");
      beginCookieWorkspace(resp.workspace.slug, resp.account?.id ?? account?.id ?? null);
      await refreshSession();
      if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
        window.dispatchEvent(new CustomEvent("interview-context-changed"));
      }
      setClaimMessage({
        ok: true,
        text: text(
          "已成功升级为站点管理员（Owner），现可进入开发者控制台管理全局观测与 RSI 闭环。",
          "Successfully claimed Owner privileges. You can now access the Developer Console and RSI flywheel.",
        ),
      });
    } catch (err) {
      setClaimMessage({
        ok: false,
        text:
          err instanceof Error
            ? err.message
            : text("认领失败，请核对 API_TOKEN。", "Owner claim failed."),
      });
    } finally {
      setClaimBusy(false);
    }
  }

  return (
    <div className="cp-sec-grid" data-testid="cp-account-security-section">
      {showOnboarding && <OnboardingReplayCard />}

      {/* Local Account Identity & Password / Recovery Code */}
      <section className="ia-settings-card" data-section="account-security">
        <header className="ia-settings-card-head">
          <span className="ia-settings-icon" aria-hidden="true">
            <Icon name="shield-check" size={18} />
          </span>
          <div className="ia-settings-card-title">
            <div className="ia-settings-card-title-row">
              <h2>{text("本地账号安全与密码管理", "Local Account Security & Password")}</h2>
              <span
                className="cp-sec-tier-badge"
                data-testid="cp-account-tier-badge"
              >
                {isOwner
                  ? text("实例管理员 Owner", "Instance Owner")
                  : effectiveTier === "developer"
                    ? text("开发者 Developer", "Developer")
                    : text("普通用户 Standard", "Standard")}
              </span>
            </div>
            <p>
              {account
                ? text(
                    `当前登录：${account.username}${account.is_owner ? "（管理员 Owner）" : ""} · 会话方式：${methodLabel}`,
                    `Signed in as ${account.username}${account.is_owner ? " (Owner)" : ""} · Method: ${methodLabel}`,
                  )
                : text(
                    "当前为管理员 PAT 令牌会话。",
                    "Signed in via Admin Personal Access Token.",
                  )}
            </p>
            <p className="cp-sec-tenant-summary" data-testid="cp-tenant-isolation-summary">
              {text(
                "单账号独享专属学习档案，数据按账号严格隔离。",
                "Your account owns a single dedicated private space with strict per-account isolation.",
              )}
            </p>
          </div>
        </header>

        {isOwner && claimMessage?.ok && (
          <div role="status" className="cp-ob-prefill-banner">
            <span>{claimMessage.text}</span>
          </div>
        )}

        {account && (
          <form className="cp-auth-form cp-sec-pw-form" onSubmit={handleChangePassword}>
            {account.has_password && (
              <div className="cp-auth-field">
                <div className="cp-auth-label-row">
                  <label htmlFor="cp-sec-cur-pw">{text("当前密码", "Current password")}</label>
                </div>
                <input
                  id="cp-sec-cur-pw"
                  autoComplete="current-password"
                  type="password"
                  required
                  className="cp-auth-input"
                  value={currentPassword}
                  onChange={(e) => setCurrentPassword(e.target.value)}
                />
              </div>
            )}
            <div className="cp-auth-field">
              <div className="cp-auth-label-row">
                <label htmlFor="cp-sec-new-pw">
                  {account.has_password
                    ? text(
                        "新密码（8–128 个字符，修改后注销其他设备）",
                        "New password (8–128 characters, signs out other devices)",
                      )
                    : text("补设登录密码（8–128 个字符，并生成恢复码）", "Set a password (8–128 characters)")}
                </label>
              </div>
              <input
                id="cp-sec-new-pw"
                autoComplete="new-password"
                type="password"
                required
                className="cp-auth-input"
                value={newPassword}
                onChange={(e) => setNewPassword(e.target.value)}
              />
            </div>
            {pwMessage && (
              <div
                role={pwMessage.ok ? "status" : "alert"}
                className={pwMessage.ok ? "cp-ob-prefill-banner" : "cp-auth-alert"}
              >
                <span>{pwMessage.text}</span>
              </div>
            )}
            <div className="cp-sec-btn-row">
              <button type="submit" className="cp-auth-secondary-btn" disabled={pwBusy}>
                {pwBusy ? text("保存中…", "Saving…") : text("更新密码", "Update password")}
              </button>
              {showSignOut && canSignOut && (
                <button type="button" className="cp-auth-secondary-btn" onClick={signOut}>
                  {text("安全退出登录", "Sign out")}
                </button>
              )}
            </div>
          </form>
        )}
      </section>

      {/* Explicit Owner Claim Gate (non-owner Cookie accounts only; quiet collapsed disclosure) */}
      {!isOwner && account !== null && (
        <details className="ib-v32-dossier-fold" data-testid="cp-claim-owner-card">
          <summary className="ib-v32-dossier-summary">
            <span>
              {text(
                "认领实例管理员（Owner）",
                "Claim instance ownership",
              )}
            </span>
            <span aria-hidden="true">▾</span>
          </summary>
          <div className="ib-v32-dossier-body">
            <section className="ia-settings-card">
              <header className="ia-settings-card-head">
                <span className="ia-settings-icon" aria-hidden="true">
                  <Icon name="user" size={18} />
                </span>
                <div className="ia-settings-card-title">
                  <div className="ia-settings-card-title-row">
                    <h2>
                      {text(
                        "认领实例管理员（Owner）",
                        "Claim instance ownership",
                      )}
                    </h2>
                  </div>
                  <p>
                    {text(
                      "仅限实例部署者。验证服务端 API_TOKEN 后将切换到管理员工作区，当前工作区的资料不会迁移，可能需要重新完成向导。",
                      "For the instance operator only. The server API_TOKEN switches you to the owner workspace. Existing materials will not move. You may see setup again.",
                    )}
                  </p>
                </div>
              </header>
              <form
                className="cp-auth-form cp-sec-pw-form"
                onSubmit={(e) => void handleClaimOwner(e)}
              >
                <div className="cp-auth-field">
                  <div className="cp-auth-label-row">
                    <label htmlFor="cp-claim-owner-token">
                      {text("服务端 API_TOKEN", "Server API_TOKEN")}
                    </label>
                  </div>
                  <input
                    id="cp-claim-owner-token"
                    data-testid="cp-claim-owner-input"
                    type="password"
                    autoComplete="off"
                    className="cp-auth-input is-mono"
                    placeholder={text("粘贴服务端配置的 API_TOKEN", "Paste server API_TOKEN")}
                    value={claimToken}
                    onChange={(e) => setClaimToken(e.target.value)}
                  />
                </div>
                {claimMessage && (
                  <div
                    role={claimMessage.ok ? "status" : "alert"}
                    className={claimMessage.ok ? "cp-ob-prefill-banner" : "cp-auth-alert"}
                  >
                    <span>{claimMessage.text}</span>
                  </div>
                )}
                <div className="cp-sec-btn-row">
                  <button
                    type="button"
                    data-testid="cp-claim-owner-btn"
                    className="cp-auth-secondary-btn"
                    disabled={claimBusy}
                    onClick={(e) => void handleClaimOwner(e)}
                  >
                    {claimBusy
                      ? text("验证认领中…", "Verifying…")
                      : text("验证并认领 Owner", "Verify & Claim Owner")}
                  </button>
                </div>
              </form>
            </section>
          </div>
        </details>
      )}
    </div>
  );
}
