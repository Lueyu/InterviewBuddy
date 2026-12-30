import { useEffect, useRef, useState } from "react";
import { api, normalizeError } from "../../api/client";
import { useLocale } from "../../i18n";
import { useAppQuery, useOptionalQueryClient } from "../../query/client";
import {
  queryKeys,
  settingsWebSearchQuery,
  type SettingsWebSearchPayload,
} from "../../query/keys";
import { Icon } from "../kit/Icon";
import { SkeletonRows } from "../kit/MotionFeedback";
import { HardwareToggle, TactileButton } from "../kit/TactileControls";

function formatProviderName(provider: string | null | undefined, english: boolean): string {
  switch ((provider || "").toLowerCase()) {
    case "bocha":
      return english ? "Bocha Search" : "博查搜索";
    case "tavily":
      return english ? "Tavily Search" : "Tavily 搜索";
    case "brave":
      return english ? "Brave Search" : "Brave 搜索";
    case "searxng":
      return english ? "SearXNG" : "SearXNG 检索";
    default:
      return english ? "Web Search" : "全网搜索";
  }
}

export function WebSearchSettingsCard({ focused = false }: { focused?: boolean }) {
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);
  const queryClient = useOptionalQueryClient();
  const wsQuery = useAppQuery(settingsWebSearchQuery());

  const [saving, setSaving] = useState(false);
  const [toggleError, setToggleError] = useState<string | null>(null);
  const [overrideData, setOverrideData] = useState<SettingsWebSearchPayload | null>(null);
  const cardRef = useRef<HTMLElement | null>(null);
  const didFocusRef = useRef(false);

  useEffect(() => {
    setOverrideData(null);
  }, [wsQuery.data]);

  const data = overrideData ?? wsQuery.data;

  useEffect(() => {
    if (!focused) {
      didFocusRef.current = false;
      return;
    }
    if (didFocusRef.current) return;
    didFocusRef.current = true;
    cardRef.current?.scrollIntoView?.({ behavior: "smooth", block: "nearest" });
  }, [focused]);

  async function handleToggle(nextEnabled: boolean) {
    if (saving || !data || data.is_demo || !data.provider_configured || data.spend_fuse_tripped) {
      return;
    }
    setSaving(true);
    setToggleError(null);
    try {
      const updated = await api.patch<SettingsWebSearchPayload>("/settings/web-search", {
        enabled: nextEnabled,
      });
      setOverrideData(updated);
      if (queryClient) {
        queryClient.setQueryData<SettingsWebSearchPayload>(queryKeys.settingsWebSearch(), updated);
        void queryClient.invalidateQueries({ queryKey: queryKeys.settingsWebSearch() });
      } else {
        void wsQuery.refetch();
      }
      if (typeof window !== "undefined") {
        window.dispatchEvent(new Event("interview-context-changed"));
      }
    } catch (err) {
      setToggleError(
        normalizeError(err).message ||
          label("更新联网搜索设置失败，请稍后重试。", "Failed to update web search setting."),
      );
    } finally {
      setSaving(false);
    }
  }

  const isLoading = wsQuery.isPending && !data;
  const loadFailed = Boolean(wsQuery.error && !data);

  const isDemo = Boolean(data?.is_demo);
  const providerReady = Boolean(data?.provider_configured);
  const fuseTripped = Boolean(data?.spend_fuse_tripped);
  const isOn = Boolean(data?.effective_enabled);
  const isInteractive = Boolean(data && !isDemo && providerReady && !fuseTripped);

  const statusBadge = !data
    ? null
    : isDemo
      ? { tone: "neutral" as const, zh: "演示只读", en: "Demo read-only", mobileZh: "演示只读" }
      : fuseTripped
        ? { tone: "seal" as const, zh: "今日额度已熔断", en: "Daily cap reached", mobileZh: "已熔断" }
        : !providerReady
          ? { tone: "warn" as const, zh: "未接入搜索引擎", en: "Search not configured", mobileZh: "未接入" }
          : null;

  const toggleStatusLabel = !data
    ? ""
    : !isInteractive
      ? label("未启用", "Unavailable")
      : isOn
        ? label("已开启", "On")
        : label("已关闭", "Off");

  const providerLabel = formatProviderName(data?.active_provider, english);
  const maxTurn = data?.limits?.max_calls_per_turn ?? 2;
  const dailyCap = data?.limits?.daily ?? 30;
  const snippetChars = data?.limits?.max_snippet_chars ?? 650;

  return (
    <section
      ref={cardRef}
      className="ia-settings-card ia-web-search-card"
      data-section="web-search"
      data-highlight={focused ? "true" : undefined}
      data-testid="settings-web-search-card"
    >
      <header className="ia-settings-card-head ia-web-search-head">
        <span className="ia-settings-icon ia-web-search-icon" aria-hidden="true">
          <Icon name="globe" size={18} />
        </span>

        <div className="ia-settings-card-title ia-web-search-title-col">
          <div className="ia-settings-card-title-row ia-web-search-title-row">
            <h2>{label("联网搜索", "Web Search")}</h2>
            {statusBadge ? (
              <span
                className={`ia-web-search-badge is-${statusBadge.tone}`}
                aria-label={label(statusBadge.zh, statusBadge.en)}
                data-testid="web-search-status-badge"
              >
                <span className="ia-web-search-badge-full" aria-hidden="true">
                  {label(statusBadge.zh, statusBadge.en)}
                </span>
                <span className="ia-web-search-badge-short" aria-hidden="true">
                  {label(statusBadge.mobileZh, statusBadge.en)}
                </span>
              </span>
            ) : null}
          </div>
          <p className="ia-web-search-desc">
            {label(
              "仅在查最新动态或本地缺失的公开文档时按需触发；经典原理与已上传资料优先走本地知识库。",
              "Triggered only for recent updates or public docs absent locally; fundamentals and uploaded docs use your workspace library first.",
            )}
          </p>
        </div>

        {!isLoading && !loadFailed ? (
          <div className="ia-settings-card-actions ia-web-search-toggle-area">
            <div className="ia-web-search-toggle-wrap">
              <HardwareToggle
                id="ia-web-search-toggle"
                testId="settings-web-search-toggle"
                checked={isOn}
                disabled={saving || !isInteractive}
                onChange={(next) => void handleToggle(next)}
                label={label("开启或关闭对话联网搜索", "Toggle external web search for chat")}
              />
              <span
                className={`ia-web-search-toggle-text${isOn ? " is-on" : ""}`}
                data-testid="web-search-toggle-label"
              >
                {toggleStatusLabel}
              </span>
            </div>
          </div>
        ) : null}
      </header>

      <div className="ia-web-search-divider" aria-hidden="true" />

      {isLoading ? (
        <SkeletonRows
          rows={2}
          compact
          label={label("正在读取联网搜索状态…", "Loading web search status…")}
        />
      ) : loadFailed ? (
        <div className="ia-web-search-error-row" role="alert" data-testid="web-search-load-error">
          <span>
            {label("暂时无法读取联网搜索配置状态。", "Unable to load web search status right now.")}
          </span>
          <TactileButton variant="secondary" onClick={() => void wsQuery.refetch()}>
            {label("重新加载", "Retry")}
          </TactileButton>
        </div>
      ) : (
        <div className="ia-web-search-footer">
          {toggleError ? (
            <div className="ia-agent-alert" role="alert" data-testid="web-search-toggle-error">
              {toggleError}
            </div>
          ) : null}

          {isDemo ? (
            <p className="ia-web-search-meta" data-testid="web-search-meta-line">
              {label(
                "演示工作区为只读模式，登录个人账号后即可随时开启或关闭联网搜索。",
                "Demo workspace is read-only. Sign in to toggle web search for your workspace.",
              )}
            </p>
          ) : fuseTripped ? (
            <p className="ia-web-search-meta is-seal" data-testid="web-search-meta-line">
              {label(
                "已触及全站日消费上限，联网搜索已自动暂停，次日 00:00 (UTC+8) 自动恢复。",
                "Daily spend cap reached; web search is paused and resumes automatically at 00:00 (UTC+8).",
              )}
            </p>
          ) : !providerReady ? (
            <p className="ia-web-search-meta is-warn" data-testid="web-search-meta-line">
              {label(
                "当前部署环境尚未接入全网搜索服务，需在环境配置中接入博查或 Tavily 后方可开启。",
                "No external search provider is configured in this deployment yet.",
              )}
            </p>
          ) : isOn ? (
            <div className="ia-web-search-meta-split" data-testid="web-search-meta-line">
              <span className="ia-web-search-meta-stats cp-tabular">
                <span className="ia-web-search-stats-desktop">
                  {english
                    ? `${providerLabel} · Max ${maxTurn}/turn · ${dailyCap}/day · ${snippetChars}-char snippet`
                    : `${providerLabel} · 单轮上限 ${maxTurn} 次 · 每日 ${dailyCap} 次 · 摘要 ${snippetChars} 字`}
                </span>
                <span className="ia-web-search-stats-mobile">
                  {english
                    ? `${providerLabel} · ${maxTurn}/turn · ${dailyCap}/day · Live`
                    : `${providerLabel} · ${maxTurn} 次/轮 · ${dailyCap} 次/日 · 即时生效`}
                </span>
              </span>
              <span className="ia-web-search-live-cue">
                {label("立即对当前与新对话生效", "Applies immediately to active & new chats")}
              </span>
            </div>
          ) : (
            <p className="ia-web-search-meta" data-testid="web-search-meta-line">
              {label(
                "已暂停外部联网检索，当前与新对话仅基于模型知识、个人资料库与已授权源码作答。",
                "External web search is paused; active and new chats use only model knowledge, your library, and authorized code.",
              )}
            </p>
          )}
        </div>
      )}
    </section>
  );
}
