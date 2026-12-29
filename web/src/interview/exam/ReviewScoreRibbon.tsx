import { triggerTactile } from "../kit/tactileFeedback";
import { durationLabel, type Report, type useCopy } from "./examState";
import { formatPoints, hasRealSkillBreakdown, type ReviewQuestion } from "./reviewScoring";

function ratioTone(ratio: number | null): "pass" | "partial" | "wrong" | "unknown" {
  if (ratio == null) return "unknown";
  if (ratio >= 0.8) return "pass";
  if (ratio >= 0.6) return "partial";
  return "wrong";
}

export interface ReviewScoreRibbonProps {
  report: Report;
  rows: ReviewQuestion[];
  counts: { total: number; pass: number; partial: number; wrong: number; unknown: number };
  showResults: boolean;
  elapsed: number;
  compact: boolean;
  practice: boolean;
  skillFilter: string | null;
  retestingKey: string | null;
  onSelectSkillFilter: (next: string | null) => void;
  onStartMicroRetest: (skillKey: string) => void;
  copy: ReturnType<typeof useCopy>;
}

export function ReviewScoreRibbon({
  report,
  rows,
  counts,
  showResults,
  elapsed,
  compact,
  practice,
  skillFilter,
  retestingKey,
  onSelectSkillFilter,
  onStartMicroRetest,
  copy,
}: ReviewScoreRibbonProps) {
  const total = Math.max(1, counts.total);
  const wrongPct = (counts.wrong / total) * 100;
  const partialPct = (counts.partial / total) * 100;
  const passPct = (counts.pass / total) * 100;
  const unknownPct = (counts.unknown / total) * 100;
  const showSkillBreakdown = hasRealSkillBreakdown(report.skill_breakdown);

  const scoreText =
    showResults && Number.isFinite(report.score) ? `${formatPoints(report.score, 100)}%` : "—";
  const pointsMeta =
    showResults && report.gained_points != null && report.total_points != null
      ? copy(
          `得分 ${formatPoints(report.gained_points, report.total_points)} / ${formatPoints(report.total_points)}`,
          `Score ${formatPoints(report.gained_points, report.total_points)} / ${formatPoints(report.total_points)}`,
        )
      : null;
  const timeMeta =
    Number.isFinite(elapsed) && elapsed >= 0
      ? copy(`用时 ${durationLabel(elapsed)}`, `Time ${durationLabel(elapsed)}`)
      : null;
  const modeMeta = practice && !compact ? copy("练习回顾", "Practice only") : null;
  const metaParts = [pointsMeta, timeMeta, modeMeta].filter(Boolean);

  return (
    <section
      className={`cp-score-ribbon${compact ? " is-compact" : ""}`}
      aria-label={copy("成绩总览", "Score summary")}
    >
      <div className="cp-score-ribbon-top">
        <div className="cp-score-ribbon-hero">
          <strong className="cp-score-ribbon-pct cp-tabular">{scoreText}</strong>
          {metaParts.length > 0 && (
            <span className="cp-score-ribbon-meta cp-tabular">
              {metaParts.join(" · ")}
            </span>
          )}
        </div>

        <div className="cp-score-ribbon-tallies" aria-label={copy("题目统计", "Question counts")}>
          <span className={`cp-ribbon-tally${counts.wrong > 0 ? " is-wrong" : " is-zero"}`}>
            <span>{copy("失分", "Gap")}</span>
            <strong className="cp-tabular">{counts.wrong}</strong>
          </span>
          <span className={`cp-ribbon-tally${counts.partial > 0 ? " is-partial" : " is-zero"}`}>
            <span>{copy("部分", "Partial")}</span>
            <strong className="cp-tabular">{counts.partial}</strong>
          </span>
          <span className={`cp-ribbon-tally${counts.pass > 0 ? " is-pass" : " is-zero"}`}>
            <span>{copy("达标", "Pass")}</span>
            <strong className="cp-tabular">{counts.pass}</strong>
          </span>
          {counts.unknown > 0 && (
            <span
              className="cp-ribbon-tally is-unknown"
              data-testid="kpi-unknown-card"
            >
              <span>{copy("未评分", "Unscored")}</span>
              <strong className="cp-tabular">
                {counts.unknown} / {counts.total}
              </strong>
            </span>
          )}
        </div>
      </div>

      <div className="cp-ribbon-bar" role="presentation" aria-hidden="true">
        {wrongPct > 0 && (
          <span className="cp-ribbon-seg is-wrong" style={{ width: `${wrongPct}%` }} />
        )}
        {partialPct > 0 && (
          <span className="cp-ribbon-seg is-partial" style={{ width: `${partialPct}%` }} />
        )}
        {passPct > 0 && (
          <span className="cp-ribbon-seg is-pass" style={{ width: `${passPct}%` }} />
        )}
        {unknownPct > 0 && (
          <span className="cp-ribbon-seg is-unknown" style={{ width: `${unknownPct}%` }} />
        )}
      </div>

      {showSkillBreakdown && report.skill_breakdown && (
        <div
          className="cp-skill-breakdown"
          data-testid="exam-skill-breakdown"
          aria-label={copy("能力域得分拆解", "Skill domain breakdown")}
        >
          {skillFilter && (
            <div className="cp-skill-breakdown-head">
              <span className="cp-skill-breakdown-title">{copy("按能力域筛选中", "Filtered by skill")}</span>
              <button
                type="button"
                className="cp-skill-clear-btn"
                onClick={() => onSelectSkillFilter(null)}
              >
                {copy("显示全部能力域", "Show all domains")}
              </button>
            </div>
          )}
          <div className="cp-skill-bars">
            {report.skill_breakdown.map((sk) => {
              const hasScore =
                showResults ||
                (sk.order_nos?.length > 0 &&
                  sk.order_nos.every((n) => rows.some((q) => q.item.order_no === n && q.graded)));
              const pct =
                hasScore && sk.ratio != null
                  ? (sk.percentage ?? Math.round(sk.ratio * 1000) / 10)
                  : null;
              const tone = ratioTone(hasScore ? sk.ratio : null);
              const filterValue = sk.skill_key || sk.skill_name;
              const isSelected = skillFilter === filterValue;
              return (
                <div
                  key={sk.skill_key || sk.skill_name}
                  className={`cp-skill-bar-row${isSelected ? " is-selected" : ""}`}
                >
                  <button
                    type="button"
                    className="cp-skill-bar-trigger"
                    aria-pressed={isSelected}
                    onClick={() => {
                      triggerTactile("tick");
                      onSelectSkillFilter(isSelected ? null : filterValue);
                    }}
                  >
                    <div className="cp-skill-bar-label">
                      <strong>{sk.skill_name}</strong>
                      <span className="cp-tabular">
                        {pct != null ? `${pct}%` : copy("未评分", "N/A")} · {sk.q_count} {copy("题", "Q")}
                      </span>
                    </div>
                    <div className="cp-skill-bar-track">
                      <div
                        className={`cp-skill-bar-fill is-${tone}`}
                        style={{ width: `${pct != null ? Math.max(4, Math.min(100, pct)) : 0}%` }}
                      />
                    </div>
                  </button>
                  {hasScore && sk.skill_key && (sk.ratio ?? 1) < 0.9 && (
                    <button
                      type="button"
                      className="cp-skill-retest-btn"
                      disabled={Boolean(retestingKey)}
                      onClick={() => onStartMicroRetest(sk.skill_key)}
                      title={copy(
                        `围绕「${sk.skill_name}」生成 2 题定向微复测`,
                        `Start 2Q micro-retest on ${sk.skill_name}`,
                      )}
                    >
                      {copy("微复测", "Retest")}
                    </button>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}
    </section>
  );
}
