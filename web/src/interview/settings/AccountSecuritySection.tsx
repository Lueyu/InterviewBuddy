import { useEffect, useState, type FormEvent } from "react";
import { authApi, type DeveloperTokenItem } from "../../api/auth";
import { getWorkspace } from "../../api/client";
import { beginCookieWorkspace } from "../../api/localTransport";
import { useWorkspaceSession } from "../../components/WorkspaceLogin";
import { useLocale } from "../../i18n";
import { Icon } from "../kit/Icon";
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
              "随时重新体验 60 秒工作区校准向导或 5 步聚光灯交互导览。",
              "Replay the 60-second setup wizard or the 5-step interactive spotlight tour anytime.",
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
          <span>{text("重新体验 60 秒就绪向导", "Replay 60s setup wizard")}</span>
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
  const [devDays, setDevDays] = useState(90);
  const [newlyMintedToken, setNewlyMintedToken] = useState<string | null>(null);
  const [devBusy, setDevBusy] = useState(false);

  useEffect(() => {
    if (!isOwner) return;
    let active = true;
    void authApi
      .listDeveloperTokens()
      .then((res) => {
        if (active) setDevTokens(Array.isArray(res?.items) ? res.items : []);
      })
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, [isOwner]);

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
                "开发者授权令牌签发与吊销（Owner 专属）",
                "Developer Access Tokens (Owner Only)",
              )}
            </h2>
          </div>
          <p>
            {text(
              "签发高熵令牌 (cp_dev_live_...) 供开发者账号注册与登录以解锁知识库工程透视台。吊销后对应开发者会话立即失效。",
              "Issue high-entropy tokens (cp_dev_live_...) for Developer accounts. Revoking immediately invalidates bound sessions.",
            )}
          </p>
        </div>
      </header>

      <form
        className="cp-auth-form cp-sec-dev-form"
        onSubmit={async (e) => {
          e.preventDefault();
          if (devBusy) return;
          setDevBusy(true);
          try {
            const created = await authApi.issueDeveloperToken({
              note: devNote.trim(),
              days: devDays,
            });
            setNewlyMintedToken(created.token || null);
            setDevNote("");
            const refreshed = await authApi.listDeveloperTokens();
            setDevTokens(Array.isArray(refreshed?.items) ? refreshed.items : []);
          } finally {
            setDevBusy(false);
          }
        }}
      >
        <div className="cp-sec-dev-grid">
          <input
            type="text"
            className="cp-auth-input"
            value={devNote}
            onChange={(e) => setDevNote(e.target.value)}
            placeholder={text(
              "备注用途（例如：本地 RAG 调优账号）",
              "Note (e.g. Local RAG tuning)",
            )}
          />
          <input
            type="number"
            min={1}
            max={365}
            className="cp-auth-input is-mono"
            value={devDays}
            onChange={(e) => setDevDays(Number(e.target.value) || 90)}
            aria-label={text("有效天数", "Valid days")}
          />
          <button type="submit" className="cp-auth-secondary-btn" disabled={devBusy}>
            {devBusy ? text("签发中…", "Issuing…") : text("+ 签发令牌", "+ Issue token")}
          </button>
        </div>
      </form>

      {newlyMintedToken && (
        <div className="cp-ob-prefill-banner cp-sec-mint-banner" role="status">
          <div>
            <strong>
              {text(
                "新令牌已生成（仅明文展示一次，请妥善复制）：",
                "New token issued (shown once): ",
              )}
            </strong>
            <code className="cp-sec-mint-code">{newlyMintedToken}</code>
          </div>
        </div>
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
                <span className="ia-inspector-chip">{tok.status}</span>
              </div>
              {tok.status === "ACTIVE" && (
                <button
                  type="button"
                  className="cp-auth-secondary-btn"
                  onClick={async () => {
                    await authApi.revokeDeveloperToken(tok.id);
                    const refreshed = await authApi.listDeveloperTokens();
                    setDevTokens(Array.isArray(refreshed?.items) ? refreshed.items : []);
                  }}
                >
                  {text("吊销", "Revoke")}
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
}

export default function AccountSecuritySection({
  showOnboarding = true,
}: AccountSecuritySectionProps) {
  const english = useLocale() === "en";
  const text = (zh: string, en: string) => (english ? en : zh);
  const {
    account,
    isOwner,
    accountTier,
    activeWorkspace,
    authMethod,
    canSignOut,
    signOut,
    refreshSession,
  } = useWorkspaceSession();
  const effectiveTier = accountTier ?? account?.account_tier ?? "standard";
  const currentWorkspace = activeWorkspace || getWorkspace();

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
          `已成功认领实例管理员（Owner），并已切换至 ${resp.workspace.slug} 工作区。`,
          `Successfully claimed Owner privileges and switched to ${resp.workspace.slug}.`,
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
                    `当前登录：${account.username}${account.is_owner ? "（管理员 Owner）" : ""} · 会话方式：${authMethod}`,
                    `Signed in as ${account.username}${account.is_owner ? " (Owner)" : ""} · Method: ${authMethod}`,
                  )
                : text(
                    "当前为开发者 PAT 令牌会话。",
                    "Signed in via Developer Personal Access Token.",
                  )}
            </p>
            <p className="cp-sec-tenant-summary" data-testid="cp-tenant-isolation-summary">
              {text(
                `当前工作区为 ${currentWorkspace}。资料按工作区权限访问。非管理员账号最多可拥有 3 个工作区。`,
                `You are in ${currentWorkspace}. Workspace permissions control access. Non-admin accounts can own up to 3 workspaces.`,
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
                        "新密码（≥8 位，修改后注销其他设备并可同步恢复码）",
                        "New password (8+ chars, signs out other devices)",
                      )
                    : text("补设登录密码（≥8 位，并生成恢复码）", "Set a password (8+ chars)")}
                </label>
              </div>
              <input
                id="cp-sec-new-pw"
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
              {canSignOut && (
                <button type="button" className="cp-auth-secondary-btn" onClick={signOut}>
                  {text("安全退出登录", "Sign out")}
                </button>
              )}
            </div>
          </form>
        )}
      </section>

      {/* Explicit Owner Claim Gate (non-owner Cookie accounts only) */}
      {!isOwner && account !== null && (
        <section className="ia-settings-card" data-testid="cp-claim-owner-card">
          <header className="ia-settings-card-head">
            <span className="ia-settings-icon" aria-hidden="true">
              <Icon name="user" size={18} />
            </span>
            <div className="ia-settings-card-title">
              <div className="ia-settings-card-title-row">
                <h2>
                  {text(
                    "实例管理员（Owner）显式认领门禁",
                    "Explicit Instance Owner Claim Gate",
                  )}
                </h2>
              </div>
              <p>
                {text(
                  "公网注册默认不自动授予管理员权限。若你是本实例部署者，请输入服务端环境变量配置的 API_TOKEN 显式认领 Owner 身份并接管 personal 工作区。",
                  "Public sign-ups never auto-claim Owner rights. Enter the server API_TOKEN to explicitly claim Owner privileges and take over the personal workspace.",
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
      )}
    </div>
  );
}
