import type {
  RsiFlywheelStagePayload,
  RsiLedgerData,
  RsiOverviewData,
} from "../../api/devTelemetry";
import { ACTIVE_STATUSES, fmtPct } from "./rsiHelpers";

type StageKey = "signals" | "triage" | "holdout_gate" | "watchdog";
type StageTone = "ok" | "warn" | "err" | "idle";

interface ResolvedStage {
  key: StageKey;
  index: string;
  title: string;
  subtitle: string;
  tone: StageTone;
  badge: string;
  headline: string;
  detail: string;
}

const STAGE_ALIASES: Record<StageKey, readonly string[]> = {
  signals: ["signals", "signal", "collect", "collection", "stage1", "1"],
  triage: ["triage", "cooldown", "triage_cooldown", "stage2", "2"],
  holdout_gate: ["holdout_gate", "holdout", "gate", "blind_gate", "offline_gate", "stage3", "3"],
  watchdog: ["watchdog", "rollout", "canary", "canary_watchdog", "stage4", "4"],
};

function findRemoteStage(
  raw: RsiOverviewData["flywheel_stages"],
  key: StageKey,
): RsiFlywheelStagePayload | null {
  if (!raw) return null;
  const aliases = STAGE_ALIASES[key];
  if (Array.isArray(raw)) {
    for (const item of raw) {
      if (!item || typeof item !== "object") continue;
      const token = String(item.key ?? item.stage ?? item.id ?? "").toLowerCase();
      if (aliases.includes(token)) return item;
    }
    const order: StageKey[] = ["signals", "triage", "holdout_gate", "watchdog"];
    const idx = order.indexOf(key);
    const positional = raw[idx];
    if (positional && typeof positional === "object" && !positional.key && !positional.stage && !positional.id) {
      return positional;
    }
    return null;
  }
  if (typeof raw === "object") {
    for (const alias of aliases) {
      const hit = (raw as Record<string, RsiFlywheelStagePayload | undefined>)[alias];
      if (hit && typeof hit === "object") return hit;
    }
  }
  return null;
}

function resolveToneAndBadge(rawStatus: string | undefined, fallbackTone: StageTone, fallbackBadge: string): {
  tone: StageTone;
  badge: string;
} {
  if (!rawStatus) return { tone: fallbackTone, badge: fallbackBadge };
  const s = rawStatus.trim().toLowerCase();
  if (["ok", "healthy", "pass", "passed", "ready", "active", "running", "green"].includes(s)) {
    return { tone: "ok", badge: s === "active" || s === "running" ? "运行中" : "健康" };
  }
  if (["warn", "warning", "degraded", "cooldown", "pending", "attention", "yellow"].includes(s)) {
    return { tone: "warn", badge: s === "cooldown" ? "冷却中" : "需关注" };
  }
  if (["err", "error", "blocked", "tripped", "failed", "rollback", "red"].includes(s)) {
    return { tone: "err", badge: s === "tripped" ? "已熔断" : "已阻断" };
  }
  if (["idle", "empty", "none", "standby"].includes(s)) {
    return { tone: "idle", badge: "待命" };
  }
  return { tone: fallbackTone, badge: fallbackBadge };
}

function resolveFlywheelStages(
  overview: RsiOverviewData | null,
  ledger?: RsiLedgerData | null,
): ResolvedStage[] {
  const judge = overview?.online_judge;
  const fuse = judge?.safety_fuse;
  const experiments = overview?.experiments ?? [];
  const activeExperiments = experiments.filter((exp) => ACTIVE_STATUSES.has(exp.status));
  const rolledBackExps = experiments.filter((exp) => exp.status === "ROLLED_BACK");
  const lowEvals = overview?.low_score_evals ?? [];
  const ledgerSummary = ledger?.summary;
  const cooldownDomains = ledgerSummary?.cooldown_domains ?? 0;

  const totalEvaluated = judge?.total_evaluated ?? 0;
  const judgeConfigured = fuse?.judge_configured !== false;
  const fuseTripped = Boolean(fuse?.tripped);
  const sameFamilyRatio = judge?.same_family_ratio ?? null;

  // Fallback derivations when overview.flywheel_stages is not yet supplied by backend
  const fallbackSignals = {
    tone: (fuseTripped ? "err" : !judgeConfigured ? "warn" : totalEvaluated > 0 ? "ok" : "idle") as StageTone,
    badge: fuseTripped ? "已熔断" : !judgeConfigured ? "未配密钥" : totalEvaluated > 0 ? "采集中" : "待命",
    headline: `${totalEvaluated} 条已评`,
    detail: `低分信号 ${lowEvals.length} 条 · 窗口 ${overview?.window_days ?? 14} 天`,
  };

  const fallbackTriage = {
    tone: (cooldownDomains > 0 ? "warn" : lowEvals.length > 0 ? "ok" : "idle") as StageTone,
    badge: cooldownDomains > 0 ? "含冷却域" : lowEvals.length > 0 ? "待分诊" : "队列清空",
    headline: `${lowEvals.length} 条待分诊`,
    detail: `冷却域 ${cooldownDomains} 个 · 台账共 ${ledgerSummary?.total ?? 0} 轮`,
  };

  const keepCount = ledgerSummary?.keep ?? 0;
  const totalRuns = ledgerSummary?.total ?? 0;
  const sameFamilyHigh = sameFamilyRatio !== null && sameFamilyRatio > 25;
  const fallbackHoldout = {
    tone: (!judgeConfigured || sameFamilyHigh ? "warn" : totalRuns > 0 || totalEvaluated > 0 ? "ok" : "idle") as StageTone,
    badge: !judgeConfigured ? "降级跳过" : sameFamilyHigh ? "同源偏高" : totalRuns > 0 ? "门禁守卫" : "待验收",
    headline: totalRuns > 0 ? `保留 ${keepCount}/${totalRuns}` : `同源 ${fmtPct(sameFamilyRatio)}`,
    detail: `异构评委校验 · 保留率 ${totalRuns > 0 ? fmtPct((keepCount / totalRuns) * 100) : "--"}`,
  };

  const fallbackWatchdog = {
    tone: (fuseTripped || rolledBackExps.length > 0 ? "warn" : activeExperiments.length > 0 ? "ok" : "idle") as StageTone,
    badge: fuseTripped ? "熔断保护" : rolledBackExps.length > 0 ? "曾触发回滚" : activeExperiments.length > 0 ? "巡检中" : "无灰度",
    headline: `${activeExperiments.length} 项放量中`,
    detail: `历史回滚 ${rolledBackExps.length + (ledgerSummary?.rolled_back ?? 0)} 次 · 24h 自动止血`,
  };

  const specs: Array<{
    key: StageKey;
    index: string;
    title: string;
    subtitle: string;
    fallback: typeof fallbackSignals;
  }> = [
    { key: "signals", index: "01", title: "生产信号采集", subtitle: "Signals", fallback: fallbackSignals },
    { key: "triage", index: "02", title: "统一分诊与冷却", subtitle: "Triage", fallback: fallbackTriage },
    { key: "holdout_gate", index: "03", title: "反作弊盲测门禁", subtitle: "Holdout Gate", fallback: fallbackHoldout },
    { key: "watchdog", index: "04", title: "灰度放量与自愈", subtitle: "Watchdog", fallback: fallbackWatchdog },
  ];

  return specs.map(({ key, index, title, subtitle, fallback }) => {
    const remote = findRemoteStage(overview?.flywheel_stages, key);
    if (!remote) {
      return { key, index, title, subtitle, ...fallback };
    }
    const { tone, badge } = resolveToneAndBadge(
      remote.status ?? remote.health,
      fallback.tone,
      fallback.badge,
    );
    const remoteHeadline =
      remote.metric !== undefined && remote.metric !== null && String(remote.metric).trim() !== ""
        ? String(remote.metric)
        : typeof remote.count === "number"
          ? `${remote.count}`
          : fallback.headline;
    const remoteDetail =
      (typeof remote.summary === "string" && remote.summary.trim()) ||
      (typeof remote.detail === "string" && remote.detail.trim()) ||
      fallback.detail;
    return {
      key,
      index,
      title: (typeof remote.title === "string" && remote.title.trim()) || title,
      subtitle,
      tone,
      badge,
      headline: remoteHeadline,
      detail: remoteDetail,
    };
  });
}

function tonePillClass(tone: StageTone): string {
  if (tone === "ok") return "is-ok";
  if (tone === "warn") return "is-warn";
  if (tone === "err") return "is-err";
  return "";
}

export function RsiFlywheelOverview({
  overview,
  ledger,
}: {
  overview: RsiOverviewData | null;
  ledger?: RsiLedgerData | null;
}) {
  const stages = resolveFlywheelStages(overview, ledger);

  return (
    <section
      className="cp-dev-card cp-dev-rsi-flywheel"
      data-testid="rsi-flywheel-strip"
      aria-label="RSI 四阶段进化飞轮状态"
    >
      <div className="cp-dev-card-head">
        <div>
          <h3>RSI 四阶段闭环飞轮</h3>
          <span className="cp-dev-card-sub">
            从脱敏生产信号采集、冷却分诊、反作弊盲测门禁到灰度放量与自动回滚的全链路状态。
          </span>
        </div>
      </div>
      <ol className="cp-dev-rsi-flywheel-grid">
        {stages.map((stage) => (
          <li
            key={stage.key}
            className={`cp-dev-rsi-stage is-${stage.tone}`}
            data-testid={`rsi-flywheel-stage-${stage.key}`}
          >
            <div className="cp-dev-rsi-stage-head">
              <span className="cp-dev-rsi-stage-index cp-dev-mono">{stage.index}</span>
              <span className={`cp-dev-status-pill ${tonePillClass(stage.tone)}`}>
                <span className="cp-dev-dot" />
                {stage.badge}
              </span>
            </div>
            <div className="cp-dev-rsi-stage-title">
              <strong>{stage.title}</strong>
              <span className="cp-dev-rsi-stage-sub">{stage.subtitle}</span>
            </div>
            <div className="cp-dev-rsi-stage-metric cp-dev-tabular">{stage.headline}</div>
            <p className="cp-dev-rsi-stage-detail">{stage.detail}</p>
          </li>
        ))}
      </ol>
    </section>
  );
}
