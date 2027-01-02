import type { ReactNode } from "react";
import type {
  RsiFlywheelStagesData,
  RsiLedgerData,
  RsiOverviewData,
} from "../../api/devTelemetry";
import { blindHoldoutReasonLabel, rollbackReasonLabel, statusLabel, watchdogActionLabel, watchdogSignalLabel } from "./consoleLabels";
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
  headline: ReactNode;
  detail: string;
}

function fmtAmount(val: number): string {
  if (!Number.isFinite(val)) return "--";
  return Number.isInteger(val) ? String(val) : val.toFixed(1);
}

function resolveStagesFromContract(
  fs: RsiFlywheelStagesData,
  judgeConfigured: boolean,
  fuseTripped: boolean,
): ResolvedStage[] {
  // Stage 1: Signals
  const w24 = fs.stage1_signals.window_24h;
  const w7d = fs.stage1_signals.window_7d;
  const total24h =
    (w24?.judge_bad_cases ?? 0) +
    (w24?.tool_error_clusters ?? 0) +
    (w24?.system_error_clusters ?? 0) +
    (w24?.open_user_feedback ?? 0);
  const total7d =
    (w7d?.judge_bad_cases ?? 0) +
    (w7d?.tool_error_clusters ?? 0) +
    (w7d?.system_error_clusters ?? 0) +
    (w7d?.open_user_feedback ?? 0);
  const openFbTotal = fs.stage1_signals.open_user_feedback_total ?? 0;

  const s1Tone: StageTone = fuseTripped
    ? "err"
    : !judgeConfigured
      ? "warn"
      : total24h > 0 || total7d > 0 || openFbTotal > 0
        ? "ok"
        : "idle";
  const s1Badge = fuseTripped
    ? "已熔断"
    : !judgeConfigured
      ? "未配密钥"
      : total24h > 0 || total7d > 0 || openFbTotal > 0
        ? "采集中"
        : "待命";

  // Stage 2: Triage & Cooldown
  const triage = fs.stage2_triage;
  const cooldownCount = triage.active_cooldown_domains?.length ?? 0;
  const eligibleCount = (triage.eligible_top_tracks ?? []).filter((t) => t.eligible).length;
  const cap = triage.daily_budget_cap_cny ?? 0;
  const spent = triage.daily_budget_spent_cny ?? 0;
  const remaining = triage.daily_budget_remaining_cny ?? 0;
  const budgetExhausted = cap > 0 && remaining <= 0;
  const budgetLow = cap > 0 && !budgetExhausted && remaining / cap <= 0.2;

  const s2Tone: StageTone = budgetExhausted
    ? "err"
    : cooldownCount > 0 || budgetLow
      ? "warn"
      : eligibleCount > 0
        ? "ok"
        : "idle";
  const s2Badge = budgetExhausted
    ? "预算耗尽"
    : cooldownCount > 0
      ? "含冷却域"
      : budgetLow
        ? "预算紧张"
        : eligibleCount > 0
          ? "可进化"
          : "队列清空";

  // Stage 3: Anti-Cheating Holdout Gate & Tier-3 Fuse
  const gates = fs.stage3_gates;
  const holdout = gates.blind_holdout;
  const holdoutStatus = String(holdout?.status ?? "").toUpperCase();
  const tier3Unsafe = gates.tier3_evolution_fused_off === false;

  let s3Tone: StageTone = "idle";
  let s3Badge = "待验收";
  if (tier3Unsafe) {
    s3Tone = "err";
    s3Badge = "Tier3 熔断未锁";
  } else if (holdoutStatus === "HASH_MISMATCH") {
    s3Tone = "err";
    s3Badge = "盲测哈希异常";
  } else if (holdoutStatus === "IO_ERROR") {
    s3Tone = "err";
    s3Badge = "盲测校验失败";
  } else if (holdoutStatus === "MISSING_ON_RUNTIME") {
    s3Tone = "warn";
    s3Badge = "运行态缺盲测集";
  } else if (holdoutStatus === "VERIFIED" || holdout?.verified) {
    s3Tone = "ok";
    s3Badge = "盲测已校验";
  }

  const tier3Text = gates.tier3_evolution_fused_off ? "Tier3 熔断已锁" : "Tier3 熔断未锁";
  const s3Detail =
    holdout?.reason && (holdoutStatus === "HASH_MISMATCH" || holdoutStatus === "IO_ERROR" || holdoutStatus === "MISSING_ON_RUNTIME")
      ? `${blindHoldoutReasonLabel(holdout.reason)} · ${tier3Text}`
      : `放弃 ${gates.discard_count} · 回滚 ${gates.rollback_count} · ${tier3Text}`;

  // Stage 4: Rollout & Watchdog
  const rollout = fs.stage4_rollout;
  const wdStatus = String(rollout.watchdog_status ?? "IDLE").toUpperCase();
  const s4Tone: StageTone =
    wdStatus === "BREACHED"
      ? "err"
      : wdStatus === "WARNING"
        ? "warn"
        : wdStatus === "HEALTHY"
          ? "ok"
          : "idle";
  const s4Badge =
    wdStatus === "BREACHED"
      ? "触发自愈阻断"
      : wdStatus === "WARNING"
        ? "巡检预警"
        : wdStatus === "HEALTHY"
          ? "巡检健康"
          : "无活跃灰度";

  const soakDisplay =
    rollout.soak_stage && rollout.soak_stage !== "NONE"
      ? statusLabel(rollout.soak_stage)
      : "待命";

  let s4Detail = "24h 看门狗守卫中，异常自动回滚";
  if (rollout.watchdog_reasons?.length > 0) {
    s4Detail = `阻断：${rollbackReasonLabel(rollout.watchdog_reasons[0])}`;
  } else if (rollout.watchdog_warnings?.length > 0) {
    s4Detail = `预警：${watchdogSignalLabel(rollout.watchdog_warnings[0])}`;
  } else if (rollout.latest_watchdog_event) {
    const ev = rollout.latest_watchdog_event;
    const toLabel = ev.to_status ? ` → ${statusLabel(ev.to_status)}` : "";
    s4Detail = `最近巡检：实验 #${ev.experiment_id} ${watchdogActionLabel(ev.action)}${toLabel}`;
  }

  return [
    {
      key: "signals",
      index: "01",
      title: "生产信号采集",
      subtitle: "Signals",
      tone: s1Tone,
      badge: s1Badge,
      headline: (
        <span className="cp-dev-rsi-window-metric">
          <span className="cp-dev-rsi-window-pair">
            <span className="cp-dev-rsi-window-label">24h</span>{" "}
            <strong className="cp-dev-rsi-window-count">{total24h}</strong>
          </span>
          <span className="cp-dev-rsi-window-sep" aria-hidden="true">{" · "}</span>
          <span className="cp-dev-rsi-window-pair">
            <span className="cp-dev-rsi-window-label">7d</span>{" "}
            <strong className="cp-dev-rsi-window-count">{total7d}</strong>
          </span>
        </span>
      ),
      detail: `低分 ${w7d?.judge_bad_cases ?? 0} · 工具簇 ${w7d?.tool_error_clusters ?? 0} · 系统错 ${w7d?.system_error_clusters ?? 0} · 待处理反馈 ${openFbTotal}`,
    },
    {
      key: "triage",
      index: "02",
      title: "统一分诊与冷却",
      subtitle: "Triage",
      tone: s2Tone,
      badge: s2Badge,
      headline: `${eligibleCount} 域可进化 · ${cooldownCount} 域冷却`,
      detail:
        cap > 0
          ? `日预算 ${fmtAmount(spent)} / ${fmtAmount(cap)} 元（余 ${fmtAmount(remaining)} 元）`
          : `活跃冷却域 ${cooldownCount} 个`,
    },
    {
      key: "holdout_gate",
      index: "03",
      title: "反作弊盲测门禁",
      subtitle: "Holdout Gate",
      tone: s3Tone,
      badge: s3Badge,
      headline: `保留 ${gates.keep_count} / ${gates.total_runs} 轮`,
      detail: s3Detail,
    },
    {
      key: "watchdog",
      index: "04",
      title: "灰度放量与自愈",
      subtitle: "Watchdog",
      tone: s4Tone,
      badge: s4Badge,
      headline: `${rollout.active_experiments_count} 项放量 · ${soakDisplay}`,
      detail: s4Detail,
    },
  ];
}

function resolveFallbackStages(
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
  const keepCount = ledgerSummary?.keep ?? 0;
  const totalRuns = ledgerSummary?.total ?? 0;
  const sameFamilyHigh = sameFamilyRatio !== null && sameFamilyRatio > 25;
  const rollbackTotal = Math.max(rolledBackExps.length, ledgerSummary?.rolled_back ?? 0);

  return [
    {
      key: "signals",
      index: "01",
      title: "生产信号采集",
      subtitle: "Signals",
      tone: fuseTripped ? "err" : !judgeConfigured ? "warn" : totalEvaluated > 0 ? "ok" : "idle",
      badge: fuseTripped ? "已熔断" : !judgeConfigured ? "未配密钥" : totalEvaluated > 0 ? "采集中" : "待命",
      headline: `${totalEvaluated} 条已评`,
      detail: `低分信号 ${lowEvals.length} 条 · 窗口 ${overview?.window_days ?? 14} 天`,
    },
    {
      key: "triage",
      index: "02",
      title: "统一分诊与冷却",
      subtitle: "Triage",
      tone: cooldownDomains > 0 ? "warn" : lowEvals.length > 0 ? "ok" : "idle",
      badge: cooldownDomains > 0 ? "含冷却域" : lowEvals.length > 0 ? "待分诊" : "队列清空",
      headline: `${lowEvals.length} 条待分诊`,
      detail: `冷却域 ${cooldownDomains} 个 · 台账共 ${totalRuns} 轮`,
    },
    {
      key: "holdout_gate",
      index: "03",
      title: "反作弊盲测门禁",
      subtitle: "Holdout Gate",
      tone: !judgeConfigured || sameFamilyHigh ? "warn" : totalRuns > 0 || totalEvaluated > 0 ? "ok" : "idle",
      badge: !judgeConfigured ? "降级跳过" : sameFamilyHigh ? "同源偏高" : totalRuns > 0 ? "门禁守卫" : "待验收",
      headline: totalRuns > 0 ? `保留 ${keepCount}/${totalRuns}` : `同源 ${fmtPct(sameFamilyRatio)}`,
      detail: `异构评委校验 · 保留率 ${totalRuns > 0 ? fmtPct((keepCount / totalRuns) * 100) : "--"}`,
    },
    {
      key: "watchdog",
      index: "04",
      title: "灰度放量与自愈",
      subtitle: "Watchdog",
      tone: fuseTripped || rolledBackExps.length > 0 ? "warn" : activeExperiments.length > 0 ? "ok" : "idle",
      badge: fuseTripped ? "熔断保护" : rolledBackExps.length > 0 ? "曾触发回滚" : activeExperiments.length > 0 ? "巡检中" : "无灰度",
      headline: `${activeExperiments.length} 项放量中`,
      detail: `历史回滚 ${rollbackTotal} 次 · 24h 自动止血`,
    },
  ];
}

function resolveFlywheelStages(
  overview: RsiOverviewData | null,
  ledger?: RsiLedgerData | null,
): ResolvedStage[] {
  const fs = overview?.flywheel_stages;
  if (fs && fs.stage1_signals && fs.stage2_triage && fs.stage3_gates && fs.stage4_rollout) {
    const fuse = overview?.online_judge?.safety_fuse;
    return resolveStagesFromContract(fs, fuse?.judge_configured !== false, Boolean(fuse?.tripped));
  }
  return resolveFallbackStages(overview, ledger);
}

function tonePillClass(tone: StageTone): string {
  if (tone === "warn") return "is-warn";
  if (tone === "err") return "is-err";
  return "is-quiet";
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
                {(stage.tone === "warn" || stage.tone === "err") && <span className="cp-dev-dot" />}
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
