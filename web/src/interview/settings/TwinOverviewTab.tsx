import { Fragment, useRef, useState, type MutableRefObject } from "react";
import { Link, useInRouterContext, useNavigate } from "react-router-dom";
import { api, normalizeError } from "../../api/client";
import { invalidateExamState } from "../../query/client";
import { humanizeInlineTokens } from "../kit/EditorialProvenance";
import {
  formatDomainSectionTitle,
  formatShortMonthDay,
  type TwinCompetencyDomain,
  type TwinDueRetest,
  type TwinSprintTimeline,
} from "./twinTypes";

interface TwinOverviewTabProps {
  domains: TwinCompetencyDomain[];
  dueRetests: TwinDueRetest[];
  sprintTimeline: TwinSprintTimeline | null | undefined;
  autoNoiseCount: number;
  pendingCandidatesCount: number;
  isEn: boolean;
  onOpenMemoryTab: () => void;
}

type DomainVisualStatus = "verified" | "estimated" | "weak" | "unknown";

function resolveDomainVisualStatus(domain: TwinCompetencyDomain): DomainVisualStatus {
  const raw = String(domain.status || "").trim().toLowerCase();
  // Never label uncalibrated domains as verified.
  if (raw === "verified" && domain.calibrated) return "verified";
  if (raw === "verified" && !domain.calibrated) return "estimated";
  if (raw === "estimated") return "estimated";
  if (raw === "weak") return "weak";
  return "unknown";
}

function filledPipsForDomain(domain: TwinCompetencyDomain, visual: DomainVisualStatus): number {
  if (visual === "verified") return 3;
  if (visual === "estimated") {
    return domain.independent_count >= 2 ? 2 : 1;
  }
  if (visual === "weak") return 1;
  return 0;
}

function statusCopy(visual: DomainVisualStatus, isEn: boolean): string {
  switch (visual) {
    case "verified":
      return isEn ? "Verified" : "已验证";
    case "estimated":
      return isEn ? "Estimated" : "近期估计";
    case "weak":
      return isEn ? "Needs Focus" : "薄弱待补";
    default:
      return isEn ? "Untested" : "未测评";
  }
}

function actionLabel(visual: DomainVisualStatus, domain: TwinCompetencyDomain, isEn: boolean): string {
  if (visual === "unknown") return isEn ? "Start Check →" : "开始测评 →";
  if (visual === "weak") {
    return (domain.recent_misses?.length ?? 0) > 0
      ? isEn
        ? "Review Misses →"
        : "去复盘 →"
      : isEn
        ? "Drill Now →"
        : "去练习 →";
  }
  if (visual === "estimated") return isEn ? "Calibrate →" : "加测校准 →";
  return isEn ? "Keep Fresh →" : "保持复测 →";
}

function evidenceSummaryText(
  domain: TwinCompetencyDomain,
  visual: DomainVisualStatus,
  dueCountForDomain: number,
  isEn: boolean,
): string {
  const missCount = domain.recent_misses?.length ?? 0;
  if (dueCountForDomain > 0 && visual === "weak") {
    return isEn ? `${dueCountForDomain} retest due` : `待复测 ${dueCountForDomain} 项`;
  }
  if (missCount > 0 && visual === "weak") {
    return isEn ? `${missCount} recent misses` : `近 ${missCount} 次失分`;
  }
  if (visual === "verified" && domain.independent_count > 0) {
    return isEn ? `${domain.independent_count} passed` : `${domain.independent_count} 题通过`;
  }
  if (domain.independent_count > 0) {
    return isEn ? `${domain.independent_count} independent` : `${domain.independent_count} 题独立`;
  }
  return isEn ? "No record" : "暂无记录";
}

function RouterNavigateRegistrar({
  navRef,
}: {
  navRef: MutableRefObject<((to: string) => void) | null>;
}) {
  const navigate = useNavigate();
  navRef.current = navigate;
  return null;
}

export function TwinOverviewTab({
  domains,
  dueRetests,
  sprintTimeline,
  autoNoiseCount,
  pendingCandidatesCount,
  isEn,
  onOpenMemoryTab,
}: TwinOverviewTabProps) {
  const inRouter = useInRouterContext();
  const navRef = useRef<((to: string) => void) | null>(null);
  const [expandedDomainKey, setExpandedDomainKey] = useState<string | null>(null);
  const [launchingTaskId, setLaunchingTaskId] = useState<number | null>(null);
  const [retestError, setRetestError] = useState<string | null>(null);

  const dueNow = dueRetests.filter((r) => r.is_due);
  const upcomingRetests = dueRetests.filter((r) => !r.is_due);
  const nextUpcoming = upcomingRetests[0] ?? null;

  const dueCountByDomain = new Map<string, number>();
  for (const r of dueNow) {
    if (r.domain_key) {
      dueCountByDomain.set(r.domain_key, (dueCountByDomain.get(r.domain_key) ?? 0) + 1);
    }
  }

  async function handleStartRetest(task: TwinDueRetest) {
    if (launchingTaskId !== null) return;
    setLaunchingTaskId(task.task_id);
    setRetestError(null);
    try {
      const res = await api.post<{ exam_id?: number; attempt_id?: number; id?: number }>(
        `/learning/tasks/${task.task_id}/retest`,
        {},
      );
      invalidateExamState();
      const attemptId = res?.exam_id ?? res?.attempt_id ?? res?.id;
      if (!attemptId) {
        throw new Error(
          isEn
            ? "Server did not return a valid retest attempt ID."
            : "服务端未返回有效的复测场次编号，请稍后重试。",
        );
      }
      if (navRef.current) {
        navRef.current(`/exam/${attemptId}`);
      } else if (typeof window !== "undefined") {
        window.location.assign(`/exam/${attemptId}`);
      }
    } catch (err) {
      const msg =
        normalizeError(err).message ||
        (isEn
          ? "Could not launch retest. Please check if this task is due."
          : "无法启动复测，请确认该任务是否已到期或已绑定能力域。");
      setRetestError(msg);
    } finally {
      setLaunchingTaskId(null);
    }
  }

  const milestones = (sprintTimeline?.milestones ?? []).slice(0, 3);
  const stageSummary = (() => {
    if (!sprintTimeline) return null;
    if (typeof sprintTimeline.days_remaining === "number" && sprintTimeline.target_date) {
      const mins = sprintTimeline.daily_minutes ? ` · ${sprintTimeline.daily_minutes}m/d` : "";
      return isEn
        ? `Target ${formatShortMonthDay(sprintTimeline.target_date)} · ${sprintTimeline.days_remaining}d left${mins}`
        : `目标 ${sprintTimeline.target_date.slice(0, 7)} · 剩余 ${sprintTimeline.days_remaining} 天`;
    }
    return null;
  })();

  const showWhisper = autoNoiseCount > 0 || pendingCandidatesCount > 0;
  const whisperCopy = (() => {
    if (autoNoiseCount > 0 && pendingCandidatesCount > 0) {
      return isEn
        ? `Detected ${autoNoiseCount} legacy auto-saved notes and ${pendingCandidatesCount} new preferences waiting for review`
        : `检测到 ${autoNoiseCount} 条历史自动沉淀的低价值记忆，另有 ${pendingCandidatesCount} 条新偏好待你确认`;
    }
    if (autoNoiseCount > 0) {
      return isEn
        ? `Detected ${autoNoiseCount} legacy auto-saved notes ready for hygiene review`
        : `检测到 ${autoNoiseCount} 条历史自动沉淀的低价值记忆`;
    }
    return isEn
      ? `${pendingCandidatesCount} newly distilled preferences awaiting your confirmation`
      : `有 ${pendingCandidatesCount} 条新提炼的偏好待你确认入库`;
  })();

  const renderLink = (to: string, className: string, label: string, testId?: string) =>
    inRouter ? (
      <Link
        to={to}
        className={className}
        data-testid={testId}
        onClick={(e) => e.stopPropagation()}
      >
        {label}
      </Link>
    ) : (
      <a
        href={to}
        className={className}
        data-testid={testId}
        onClick={(e) => e.stopPropagation()}
      >
        {label}
      </a>
    );

  return (
    <div className="ib-v5-twin-stack" data-testid="twin-overview-tab">
      {inRouter ? <RouterNavigateRegistrar navRef={navRef} /> : null}
      {/* Focal Card: Today's Due Retests + Integrated Sprint Timeline Footer */}
      <section
        className="ib-v5-focal-card"
        data-testid="twin-due-retests-card"
        aria-label={isEn ? "Due Retests Today" : "今日到期复测"}
      >
        <div className="ib-v5-focal-head">
          <div className="ib-v5-focal-title-group">
            <span
              className={`ib-v5-dot ${dueNow.length > 0 ? "is-seal" : "is-verified"}`}
              aria-hidden="true"
            />
            <h2 className="ib-v5-focal-title">
              {isEn ? "Due Retests Today" : "今日到期复测"}
            </h2>
            <span className="ib-v5-focal-count cp-tabular">
              {isEn ? `${dueNow.length} due` : `${dueNow.length} 项待验证`}
            </span>
          </div>
          {stageSummary ? (
            <span className="ib-v5-focal-stage cp-tabular">{stageSummary}</span>
          ) : null}
        </div>

        {retestError ? (
          <div
            className="ib-v5-receipt-box is-error"
            role="alert"
            data-testid="twin-retest-error"
          >
            {retestError}
          </div>
        ) : null}

        {dueNow.length === 0 ? (
          <div className="ib-v5-retest-empty" data-testid="twin-due-retests-empty">
            <p>
              {isEn
                ? "No independent retests are due today. Start a focused check or schedule a 1/3/7d follow-up after coaching."
                : "今日暂无到期的独立复测任务。可发起一场专项测评，或在伴学复盘后安排 1/3/7 天间隔复测。"}
            </p>
            {renderLink(
              "/exam",
              "ib-v5-quiet-link",
              isEn ? "Open Focused Assessment →" : "前往专项测评 →",
            )}
          </div>
        ) : (
          <ul className="ib-v5-retest-list">
            {dueNow.map((item, idx) => {
              const isLaunching = launchingTaskId === item.task_id;
              const originText = item.source_exam_id
                ? isEn
                  ? "From Assessment · Independent Retest"
                  : "来源：专项测评 · 独立复测"
                : isEn
                  ? "Scheduled Review · Independent Retest"
                  : "来源：间隔复测排程 · 独立复测";
              return (
                <li
                  key={item.task_id}
                  className="ib-v5-retest-row"
                  data-testid={`twin-retest-item-${item.task_id}`}
                >
                  <button
                    type="button"
                    data-testid={`twin-start-retest-${item.task_id}`}
                    disabled={launchingTaskId !== null}
                    onClick={() => void handleStartRetest(item)}
                    style={{
                      display: "flex",
                      flexDirection: "inherit",
                      alignItems: "inherit",
                      justifyContent: "space-between",
                      gap: "inherit",
                      width: "100%",
                      padding: 0,
                      border: 0,
                      background: "transparent",
                      color: "inherit",
                      font: "inherit",
                      textAlign: "left",
                      cursor: launchingTaskId !== null ? "not-allowed" : "pointer",
                    }}
                  >
                    <div className="ib-v5-retest-meta">
                      <div className="ib-v5-retest-copy">
                        <strong className="ib-v5-retest-title">{item.title}</strong>
                        <span className="ib-v5-retest-origin">
                          {originText}
                          {item.due_at ? ` · ${formatShortMonthDay(item.due_at)}` : ""}
                        </span>
                      </div>
                    </div>
                    <span
                      className={`ib-v5-btn ib-v5-retest-cta${idx === 0 ? " ib-v5-btn--primary" : " ib-v5-btn--soft"}`}
                      aria-hidden="true"
                    >
                      {isLaunching
                        ? isEn
                          ? "Launching…"
                          : "启动中…"
                        : isEn
                          ? "Start Retest"
                          : "开始复测"}
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        )}

        {(milestones.length > 0 || nextUpcoming || sprintTimeline?.target_date) && (
          <footer className="ib-v5-sprint-strip" data-testid="twin-sprint-timeline">
            <div className="ib-v5-sprint-stages">
              {milestones.length > 0 ? (
                milestones.map((ms, idx) => (
                  <span
                    key={`${ms.stage}-${idx}`}
                    className={`ib-v5-sprint-stage${idx === 0 ? " is-active" : ""}`}
                  >
                    <span className="ib-v5-sprint-dot" aria-hidden="true" />
                    <span>
                      {ms.date ? `${formatShortMonthDay(ms.date)} · ` : ""}
                      {ms.stage}
                    </span>
                  </span>
                ))
              ) : (
                <span className="ib-v5-sprint-stage is-active">
                  <span className="ib-v5-sprint-dot" aria-hidden="true" />
                  <span>
                    {isEn
                      ? `Daily cadence ${sprintTimeline?.daily_minutes ?? 60}m · Target ${sprintTimeline?.target_date ?? ""}`
                      : `每日节奏 ${sprintTimeline?.daily_minutes ?? 60} 分钟 · 目标 ${sprintTimeline?.target_date ?? ""}`}
                  </span>
                </span>
              )}
            </div>
            <div className="ib-v5-sprint-next cp-tabular">
              {nextUpcoming ? (
                <span>
                  {isEn ? "Next: " : "下一项："}
                  {nextUpcoming.due_at ? `${formatShortMonthDay(nextUpcoming.due_at)} ` : ""}
                  {nextUpcoming.title}
                </span>
              ) : typeof sprintTimeline?.completed_count === "number" &&
                typeof sprintTimeline?.total_count === "number" &&
                sprintTimeline.total_count > 0 ? (
                <span>
                  {isEn
                    ? `Progress ${sprintTimeline.completed_count}/${sprintTimeline.total_count}`
                    : `已完成 ${sprintTimeline.completed_count} / ${sprintTimeline.total_count} 项`}
                </span>
              ) : null}
            </div>
          </footer>
        )}
      </section>

      {/* Open Swiss Hairline Table: Dynamic Pack-Configurable Capability Domains */}
      <section
        className="ib-v5-domains-section"
        data-testid="twin-competency-domains"
        aria-label={formatDomainSectionTitle(domains.length, isEn)}
      >
        <div className="ib-v5-domains-head">
          <div>
            <h2 className="ib-v5-section-serif" data-testid="twin-domains-heading">
              {formatDomainSectionTitle(domains.length, isEn)}
            </h2>
            <p className="ib-v5-domains-sub">
              {isEn
                ? "Independent answers only; guided demos and assisted drills do not raise mastery."
                : "仅计入独立作答；看示范与提示练习不计入掌握度"}
            </p>
          </div>
          <div className="ib-v5-status-legend" aria-hidden="true">
            <span className="ib-v5-legend-item">
              <span className="ib-v5-dot is-verified" />
              {isEn ? "Verified" : "已验证"}
            </span>
            <span className="ib-v5-legend-item">
              <span className="ib-v5-dot is-estimated" />
              {isEn ? "Estimated" : "近期估计"}
            </span>
            <span className="ib-v5-legend-item">
              <span className="ib-v5-dot is-weak" />
              {isEn ? "Focus" : "薄弱待补"}
            </span>
            <span className="ib-v5-legend-item">
              <span className="ib-v5-dot is-unknown" />
              {isEn ? "Untested" : "未测评"}
            </span>
          </div>
        </div>

        {domains.length === 0 ? (
          <div className="ib-v5-domains-empty" data-testid="twin-domains-empty">
            <p>
              {isEn
                ? "No skill assessments yet. Take a quick baseline exam to map your strengths and top focus areas."
                : "还没有能力评估记录。完成一次 15 分钟摸底测评，即可建立真实能力坐标与优先补强项。"}
            </p>
            {renderLink(
              "/exam",
              "ib-v5-btn ib-v5-btn--primary ib-v5-btn--sm",
              isEn ? "Start Baseline Exam" : "开始摸底测评",
            )}
          </div>
        ) : (
          <div className="ib-v5-domain-table" role="list">
            {domains.map((domain, idx) => {
              const visual = resolveDomainVisualStatus(domain);
              const filledPips = filledPipsForDomain(domain, visual);
              const isExpanded = expandedDomainKey === domain.key;
              const displayName = isEn
                ? domain.name_en || domain.name_zh || domain.key
                : domain.name_zh || domain.name_en || domain.key;
              const dueCount = dueCountByDomain.get(domain.key) ?? 0;
              const evText = evidenceSummaryText(domain, visual, dueCount, isEn);
              const actionTo = `/exam?skill=${encodeURIComponent(domain.key)}&topic=${encodeURIComponent(displayName)}`;

              return (
                <Fragment key={domain.key}>
                  <div
                    role="listitem"
                    className={`ib-v5-domain-item${isExpanded ? " is-expanded" : ""}`}
                    data-testid={`twin-domain-row-${domain.key}`}
                  >
                    <button
                      type="button"
                      className="ib-v5-domain-row-btn"
                      aria-expanded={isExpanded}
                      data-testid={`twin-domain-toggle-${domain.key}`}
                      onClick={() =>
                        setExpandedDomainKey((prev) => (prev === domain.key ? null : domain.key))
                      }
                    >
                      <span className="ib-v5-dom-idx cp-tabular">
                        {String(idx + 1).padStart(2, "0")}
                      </span>
                      <span className="ib-v5-dom-name">{displayName}</span>
                      <span
                        className={`ib-v5-pips is-${visual}`}
                        aria-hidden={visual === "unknown" || undefined}
                        aria-label={
                          visual === "unknown"
                            ? undefined
                            : isEn
                              ? `${filledPips} of 3 mastery beads`
                              : `掌握度 ${filledPips}/3`
                        }
                      >
                        {[0, 1, 2].map((pipIdx) => (
                          <span
                            key={pipIdx}
                            className={`ib-v5-pip${pipIdx < filledPips ? " is-filled" : ""}`}
                            aria-hidden="true"
                          />
                        ))}
                      </span>
                      <span
                        className={`ib-v5-dom-status is-${visual}`}
                        data-testid={`twin-domain-status-${domain.key}`}
                      >
                        <span className={`ib-v5-dot is-${visual}`} aria-hidden="true" />
                        <span>{statusCopy(visual, isEn)}</span>
                      </span>
                      <span className="ib-v5-dom-ev cp-tabular">{evText}</span>
                      <span className="ib-v5-dom-chevron" aria-hidden="true">
                        {isExpanded ? "▾" : "▸"}
                      </span>
                    </button>
                    <div className="ib-v5-dom-action-cell">
                      {renderLink(
                        actionTo,
                        "ib-v5-quiet-link",
                        actionLabel(visual, domain, isEn),
                        `twin-domain-action-${domain.key}`,
                      )}
                    </div>
                  </div>

                  {isExpanded ? (
                    <div
                      className="ib-v5-domain-expand"
                      data-testid={`twin-domain-details-${domain.key}`}
                    >
                      <div className="ib-v5-domain-expand-metrics cp-tabular">
                        <span>
                          {isEn ? "Target Level:" : "目标水位："}L
                          {domain.target_level != null ? domain.target_level.toFixed(1) : "3.5"}
                        </span>
                        <span>
                          {isEn ? "Independent Estimate:" : "独立估计："}
                          {domain.score_estimate != null
                            ? `L${domain.score_estimate.toFixed(1)}${domain.calibrated ? "" : isEn ? " (uncalibrated)" : "（待校准）"}`
                            : isEn
                              ? "Not calibrated"
                              : "暂无独立估计"}
                        </span>
                        {typeof domain.weight_pct === "number" ? (
                          <span>
                            {isEn ? "Weight:" : "权重："}
                            {domain.weight_pct}%
                          </span>
                        ) : null}
                      </div>

                      {domain.dimensions && domain.dimensions.length > 0 ? (
                        <div className="ib-v5-domain-subdims">
                          <span className="ib-v5-subdim-label">
                            {isEn ? "Sub-dimensions:" : "细分维度："}
                          </span>
                          <div className="ib-v5-subdim-list">
                            {domain.dimensions.map((dim, dIdx) => (
                              <span key={dIdx} className="ib-v5-subdim-chip">
                                {dim}
                              </span>
                            ))}
                          </div>
                        </div>
                      ) : null}

                      {domain.recent_misses && domain.recent_misses.length > 0 ? (
                        <div className="ib-v5-domain-misses">
                          <span className="ib-v5-subdim-label">
                            {isEn ? "Recent independent misses:" : "近期独立失分："}
                          </span>
                          <ul>
                            {domain.recent_misses.map((miss, mIdx) => (
                              <li key={mIdx}>{humanizeInlineTokens(miss, isEn)}</li>
                            ))}
                          </ul>
                        </div>
                      ) : null}

                      <div className="ib-v5-domain-expand-mobile-cta">
                        {renderLink(
                          actionTo,
                          "ib-v5-quiet-link",
                          actionLabel(visual, domain, isEn),
                        )}
                      </div>
                    </div>
                  ) : null}
                </Fragment>
              );
            })}
          </div>
        )}
      </section>

      {/* Quiet 1-line Bottom Whisper Bar for Memory Hygiene */}
      {showWhisper ? (
        <aside
          className="ib-v5-whisper-bar"
          data-testid="twin-memory-whisper-bar"
          role="status"
        >
          <span className="ib-v5-whisper-copy">
            <span className="ib-v5-dot is-amber" aria-hidden="true" />
            <span>{whisperCopy}</span>
          </span>
          <button
            type="button"
            className="ib-v5-quiet-link ib-v5-whisper-btn"
            data-testid="twin-whisper-open-memory"
            onClick={onOpenMemoryTab}
          >
            {isEn ? "Review & Clean Memory →" : "进入记忆体检清理 →"}
          </button>
        </aside>
      ) : null}
    </div>
  );
}
