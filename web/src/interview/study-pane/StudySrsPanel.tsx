import { useMemo, useState } from "react";
import type {
  CurriculumNoteDetail,
  CurriculumProgressResponse,
  StudyCardItem,
  StudyMasteryState,
  StudyMasteryVerdict,
} from "../../api/curriculum";
import { Icon } from "../kit/Icon";
import { SkeletonRows } from "../kit/MotionFeedback";
import { UnifiedProse } from "../kit/UnifiedProse";
import { useIsMobile } from "../mobile/useMobileViewport";
import { InlineCodeText } from "../teaching/InlineCodeText";

export type SrsFilterScope = "lesson" | "due" | "weak";

interface StudySrsPanelProps {
  note: CurriculumNoteDetail;
  lessonCards: StudyCardItem[];
  allDueCards: StudyCardItem[];
  progress: CurriculumProgressResponse | null;
  cardsLoading: boolean;
  revealedAnswers: Record<number, string>;
  reviewingCardId: number | null;
  masteryGate: StudyMasteryState | null;
  gateBusy: boolean;
  initialFilter?: SrsFilterScope;
  english?: boolean;
  onRevealCard: (cardId: number) => void;
  onReviewCard: (cardId: number, rating: "again" | "hard" | "good") => void;
  onStartMasteryGate: (noteId: number, cardId?: number | null) => void;
  onAbortMasteryGate: () => void;
  onJumpToLessonRead: () => void;
  onSelectCardLesson?: (noteId: number) => void;
}

const STAGE_LABELS_ZH = ["1d", "3d", "7d", "14d", "熟"];
const STAGE_LABELS_EN = ["1d", "3d", "7d", "14d", "Max"];

function formatDelayLabel(
  rating: "again" | "hard" | "good",
  card: StudyCardItem,
  english: boolean,
): string {
  const preview = card.next_intervals?.[rating];
  if (!preview) {
    if (rating === "again") return english ? "Again · 10m" : "没答出 · 10 分钟";
    if (rating === "hard") return english ? "Hard · 1d" : "磕绊 · 1 天后";
    return english ? "Good · Advance" : "讲透 · 升阶";
  }
  const mins = preview.delay_minutes;
  const delayText =
    mins < 60
      ? english
        ? `${mins}m`
        : `${mins} 分钟`
      : english
        ? `${preview.interval_days}d`
        : `${preview.interval_days} 天后`;
  if (rating === "again") {
    return english ? `Again · Reset (${delayText})` : `没答出 · 重置第 0 阶（${delayText}）`;
  }
  if (rating === "hard") {
    return english ? `Hard · Hold (${delayText})` : `磕绊 · 保阶（${delayText}）`;
  }
  if (preview.next_stage >= 4) {
    return english ? `Good · Mastered (${delayText})` : `讲透 · 熟练维持（${delayText}）`;
  }
  return english
    ? `Good · Stage ${preview.next_stage} (${delayText})`
    : `讲透 · 升第 ${preview.next_stage} 阶（${delayText}）`;
}

function VerdictScorecard({
  verdict,
  scoreCap,
  english,
  gateBusy,
  onRestart,
  onOpenRead,
}: {
  verdict: StudyMasteryVerdict;
  scoreCap: number;
  english: boolean;
  gateBusy: boolean;
  onRestart: () => void;
  onOpenRead: () => void;
}) {
  const copy = (zh: string, en: string) => (english ? en : zh);
  const isDegraded = verdict.generation_mode === "degraded_no_llm";
  const isPassed = verdict.passed;

  return (
    <section
      className={`cp-study-verdict-card${isPassed ? " is-passed" : isDegraded ? " is-degraded" : " is-capped"}`}
      data-testid="study-mastery-verdict-card"
    >
      <div className="cp-study-verdict-head">
        <div className="cp-study-verdict-score-group">
          <div className={`cp-study-verdict-score cp-tabular${isPassed ? " is-passed" : ""}`}>
            <strong>{verdict.final_score !== null ? verdict.final_score : "—"}</strong>
            <span>
              {isDegraded
                ? copy("人工自评", "Manual")
                : verdict.capped && verdict.raw_score !== null
                  ? copy(`原分 ${verdict.raw_score} · 封顶`, `Raw ${verdict.raw_score} · Cap`)
                  : isPassed
                    ? copy("通关升阶", "Passed")
                    : copy("待巩固", "Retry")}
            </span>
          </div>
          <div className="cp-study-verdict-headline">
            <h4>
              {isDegraded
                ? copy("未配置模型密钥 · 请对照参考答案人工自评", "No Model Key · Please Self-Review Manually")
                : isPassed
                  ? copy("3 问通关达标 · 卡片已推进艾宾浩斯阶梯", "Mastery Gate Passed · SRS Stage Advanced")
                  : verdict.capped
                    ? copy(`未通关 · 触发必填维度/防偷看硬封顶（≤ ${scoreCap} 分判重来）`, `Capped at ${scoreCap} · Required Dimension Missing or Peeked`)
                    : copy("未达通关线 · 请按缺口补漏后重测", "Below Pass Threshold · Review Gaps & Retry")}
            </h4>
            <p>{verdict.summary}</p>
          </div>
        </div>
        <span className={`cp-study-peek-pill${verdict.peeked ? " is-peeked" : ""}`}>
          {verdict.peeked ? copy("本轮已偷看", "Peeked") : copy("闭卷未偷看", "Closed-Book")}
        </span>
      </div>

      {verdict.dimensions.length > 0 ? (
        <div className="cp-study-verdict-dims">
          {verdict.dimensions.map((dim) => (
            <div
              key={dim.key}
              className={`cp-study-verdict-dim${dim.covered ? " is-ok" : " is-gap"}`}
              data-testid={`verdict-dim-${dim.key}`}
            >
              <div className="cp-study-verdict-dim-top">
                <strong>{english ? dim.label_en : dim.label_zh}</strong>
                <span className={`cp-study-verdict-badge${dim.covered ? " is-ok" : " is-gap"}`}>
                  {dim.covered
                    ? copy("达标", "Covered")
                    : isDegraded
                      ? copy("待人工核对", "Check Manually")
                      : copy("缺失 · 触发封顶", "Missing · Capped")}
                </span>
              </div>
              {dim.covered && dim.verbatim_quote ? (
                <p className="cp-study-verdict-detail">
                  {copy("引述：", "Quote: ")}「{dim.verbatim_quote}」
                </p>
              ) : dim.gap ? (
                <p className="cp-study-verdict-detail">
                  {copy("缺口：", "Gap: ")}
                  {dim.gap}
                </p>
              ) : null}
            </div>
          ))}
        </div>
      ) : null}

      {verdict.weak_tags.length > 0 ? (
        <div className="cp-study-weak-row">
          <span className="cp-study-weak-label">{copy("已记薄弱项：", "Recorded weak tags:")}</span>
          {verdict.weak_tags.map((tag) => (
            <span key={tag} className="cp-study-weak-chip">
              {tag}
            </span>
          ))}
        </div>
      ) : null}

      <div className="cp-study-verdict-actions">
        <button
          type="button"
          className="cp-study-gate-primary-btn"
          data-testid="study-mastery-retry-btn"
          disabled={gateBusy}
          onClick={onRestart}
        >
          {copy("再战一轮 3 问通关", "Retry 3-Question Gate")}
        </button>
        <button
          type="button"
          className="cp-study-reveal-btn"
          onClick={onOpenRead}
        >
          {copy("回到精读正文补漏", "Review Lesson Prose")}
        </button>
      </div>
    </section>
  );
}

export function StudySrsPanel({
  note,
  lessonCards,
  allDueCards,
  progress,
  cardsLoading,
  revealedAnswers,
  reviewingCardId,
  masteryGate,
  gateBusy,
  initialFilter = "lesson",
  english = false,
  onRevealCard,
  onReviewCard,
  onStartMasteryGate,
  onAbortMasteryGate,
  onJumpToLessonRead,
  onSelectCardLesson,
}: StudySrsPanelProps) {
  const copy = (zh: string, en: string) => (english ? en : zh);
  const isMobile = useIsMobile();
  const [scope, setScope] = useState<SrsFilterScope>(initialFilter);

  const gateActiveHere = Boolean(masteryGate?.active && masteryGate.note_id === note.id);
  const gateActiveElsewhere = Boolean(masteryGate?.active && masteryGate.note_id !== note.id);
  const lastVerdictForNote =
    !gateActiveHere &&
    masteryGate?.note_id === note.id &&
    masteryGate?.status !== "aborted" &&
    masteryGate?.last_verdict &&
    ((Boolean(masteryGate.run_id) && masteryGate.last_verdict.run_id === masteryGate.run_id) ||
      masteryGate.status === "completed" ||
      masteryGate.status === "degraded_no_llm")
      ? masteryGate.last_verdict
      : null;

  const weakCards = useMemo(() => progress?.weak_cards ?? [], [progress]);

  const visibleCards = useMemo(() => {
    if (scope === "due") return allDueCards;
    if (scope === "weak") return weakCards;
    return lessonCards;
  }, [allDueCards, lessonCards, scope, weakCards]);

  const activeCountForLesson = lessonCards.filter((c) => c.status === "ACTIVE").length;

  return (
    <div className="cp-study-srs-panel" data-testid="study-srs-panel">
      {/* Top Mastery Gate Control / Stepper / Scorecard */}
      {gateActiveHere && masteryGate ? (
        <section className="cp-study-gate-card is-active" data-testid="study-mastery-active-card">
          <div className="cp-study-gate-top">
            <div>
              <h3>
                {copy(
                  `无情 3 问通关进行中 · 第 ${Math.min(masteryGate.current_round, masteryGate.questions_per_gate)} / ${masteryGate.questions_per_gate} 问`,
                  `Mastery Gate Active · Round ${Math.min(masteryGate.current_round, masteryGate.questions_per_gate)} / ${masteryGate.questions_per_gate}`,
                )}
              </h3>
              <p>
                {masteryGate.peeked
                  ? copy(
                      `检测到中途偷看讲义，本轮终评将封顶 ${masteryGate.missing_dimension_score_cap} 分判重来。`,
                      `Peek recorded — this round will cap at ${masteryGate.missing_dimension_score_cap} (Again).`,
                    )
                  : isMobile
                    ? copy(
                        `请切换到「AI 精讲对话」文字或语音口述回答；缺任一必填维度将封顶 ${masteryGate.missing_dimension_score_cap} 分判重来。`,
                        `Switch to AI Tutor Chat to answer by text or voice. Missing any required dimension caps score at ${masteryGate.missing_dimension_score_cap}.`,
                      )
                    : copy(
                        `请在左侧对话区文字或语音口述回答；缺任一必填维度将封顶 ${masteryGate.missing_dimension_score_cap} 分判重来。`,
                        `Answer in chat by text or voice. Missing any required dimension caps score at ${masteryGate.missing_dimension_score_cap}.`,
                      )}
              </p>
            </div>
            <div className="cp-study-gate-head-actions">
              <span className={`cp-study-peek-pill${masteryGate.peeked ? " is-peeked" : ""}`}>
                {masteryGate.peeked
                  ? copy(`已偷看 · 封顶 ${masteryGate.missing_dimension_score_cap}`, `Peeked · Cap ${masteryGate.missing_dimension_score_cap}`)
                  : copy("防偷看已锁定", "Anti-Peek Locked")}
              </span>
              <button
                type="button"
                className="cp-study-gate-abort-btn"
                data-testid="study-mastery-abort-btn"
                disabled={gateBusy}
                onClick={onAbortMasteryGate}
              >
                {copy("放弃本轮", "Abort Gate")}
              </button>
            </div>
          </div>

          <div className="cp-study-gate-dims">
            {masteryGate.required_dimensions.map((dim, idx) => {
              const roundNum = idx + 1;
              const isDone = (masteryGate.turns?.length ?? 0) >= roundNum;
              const isCurrent = !isDone && masteryGate.current_round === roundNum;
              return (
                <div
                  key={dim.key}
                  className={`cp-study-gate-dim-pill${isDone ? " is-done" : isCurrent ? " is-current" : ""}`}
                >
                  <span className="cp-tabular">{roundNum}.</span>
                  <span>{english ? dim.label_en : dim.label_zh}</span>
                  <small>
                    {isDone
                      ? copy("已回答", "Answered")
                      : isCurrent
                        ? copy("追问中", "Probing")
                        : copy("待检验", "Pending")}
                  </small>
                </div>
              );
            })}
          </div>
        </section>
      ) : lastVerdictForNote ? (
        <VerdictScorecard
          verdict={lastVerdictForNote}
          scoreCap={masteryGate?.missing_dimension_score_cap ?? 60}
          english={english}
          gateBusy={gateBusy}
          onRestart={() => onStartMasteryGate(note.id, null)}
          onOpenRead={onJumpToLessonRead}
        />
      ) : (
        <section className="cp-study-gate-card" data-testid="study-mastery-launch-card">
          <div className="cp-study-gate-top">
            <div>
              <h3>{copy("无情 3 问闭卷通关", "Ruthless 3-Question Mastery Gate")}</h3>
              <p>
                {gateActiveElsewhere
                  ? copy(
                      `当前会话正在进行「${masteryGate?.note_title}」的通关，开考本讲将切换当前通关进度。`,
                      `A gate is active for "${masteryGate?.note_title}". Starting here switches your current gate progress.`,
                    )
                  : copy(
                      "AI 按当前职业包通关标尺连追 3 问；支持语音口述，缺任一必填维度或偷看讲义封顶 60 分。",
                      "AI probes 3 rounds against your active career pack's required rubric (text or voice). Missing any dimension or peeking caps score at 60.",
                    )}
              </p>
            </div>
            <button
              type="button"
              className="cp-study-gate-primary-btn"
              data-testid="study-start-mastery-gate-btn"
              disabled={gateBusy || activeCountForLesson === 0}
              onClick={() => onStartMasteryGate(note.id, null)}
            >
              <Icon name="sparkles" size={14} />
              <span>
                {gateBusy
                  ? copy("准备考题中…", "Starting…")
                  : copy("开始本讲 3 问通关 →", "Start 3-Question Gate →")}
              </span>
            </button>
          </div>
        </section>
      )}

      {/* Filter Bar + 5-Stage Legend */}
      <div className="cp-study-srs-filter-bar">
        <div className="cp-study-srs-filters" role="tablist" aria-label={copy("抽查卡片范围筛选", "SRS card filter")}>
          <button
            type="button"
            role="tab"
            aria-selected={scope === "lesson"}
            data-testid="srs-filter-lesson"
            className={`cp-study-srs-filter-pill${scope === "lesson" ? " is-active" : ""}`}
            onClick={() => setScope("lesson")}
          >
            {copy(`本讲卡片 · ${lessonCards.length}`, `This Lesson · ${lessonCards.length}`)}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={scope === "due"}
            data-testid="srs-filter-due"
            className={`cp-study-srs-filter-pill${scope === "due" ? " is-active" : ""}`}
            onClick={() => setScope("due")}
          >
            {copy(`全库今日到期 · ${allDueCards.length}`, `All Due · ${allDueCards.length}`)}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={scope === "weak"}
            data-testid="srs-filter-weak"
            className={`cp-study-srs-filter-pill${scope === "weak" ? " is-active" : ""}`}
            onClick={() => setScope("weak")}
          >
            {copy(`薄弱易错 · ${weakCards.length}`, `Weak · ${weakCards.length}`)}
          </button>
        </div>
        <span className="cp-study-srs-legend cp-tabular">
          {copy("5 阶艾宾浩斯：1d → 3d → 7d → 14d → 掌握", "5-Stage SRS: 1d → 3d → 7d → 14d → Mastered")}
        </span>
      </div>

      {/* Card List */}
      {cardsLoading ? (
        <SkeletonRows rows={3} compact label={copy("加载抽查卡片中…", "Loading SRS cards…")} />
      ) : visibleCards.length === 0 ? (
        <p className="cp-study-srs-empty" data-testid="study-srs-empty">
          {scope === "due"
            ? copy("今日全库暂无到期卡片，保持得好！可切换到「本讲卡片」主动加练 3 问通关。", "No due cards across the workspace today.")
            : scope === "weak"
              ? copy("当前暂无薄弱易错记录。每次 3 问通关或自评遗忘都会自动汇总到这里。", "No weak cards recorded yet.")
              : copy("导入配套抽查卡或开始本讲练习后将自动生成。", "Import companion cards or start practicing this lesson to generate review cards.")}
        </p>
      ) : (
        <div className="cp-study-srs-list">
          {visibleCards.map((card) => {
            const revealed = revealedAnswers[card.id];
            const stage = Math.max(0, Math.min(4, card.stage ?? 0));
            const streak = card.streak ?? 0;
            const lapses = card.lapses ?? 0;
            const isDue =
              card.is_due ??
              (card.next_review_at ? new Date(card.next_review_at) <= new Date() : false);
            const weakTags = card.weak_tags ?? [];
            const otherLesson = card.note_id !== note.id;

            return (
              <article
                key={card.id}
                className="cp-study-srs-card"
                data-testid={`study-srs-card-${card.id}`}
              >
                <div className="cp-study-srs-card-meta">
                  <div className="cp-study-srs-meta-left">
                    <span className="cp-study-srs-kp">{card.knowledge_point}</span>
                    <span
                      className="cp-study-stage-ladder"
                      aria-label={copy(`当前艾宾浩斯第 ${stage} 阶`, `Ebbinghaus stage ${stage}`)}
                    >
                      {(english ? STAGE_LABELS_EN : STAGE_LABELS_ZH).map((lbl, idx) => {
                        const stateCls =
                          idx < stage ? " is-reached" : idx === stage ? " is-current" : "";
                        return (
                          <span key={lbl} className={`cp-study-stage-pip cp-tabular${stateCls}`}>
                            {lbl}
                          </span>
                        );
                      })}
                    </span>
                  </div>
                  <div className="cp-study-srs-meta-right">
                    <span className="cp-study-srs-stats cp-tabular">
                      {copy(`连胜 ${streak} · 遗忘 ${lapses}`, `Streak ${streak} · Lapses ${lapses}`)}
                    </span>
                    <span className={`cp-study-srs-due cp-tabular${isDue ? " is-due" : ""}`}>
                      {isDue
                        ? copy("已到期", "Due now")
                        : card.next_review_at
                          ? new Date(card.next_review_at).toLocaleDateString()
                          : copy("待排期", "Pending")}
                    </span>
                  </div>
                </div>

                {otherLesson && card.note_title ? (
                  <button
                    type="button"
                    className="cp-study-srs-origin-link"
                    onClick={() => onSelectCardLesson?.(card.note_id)}
                  >
                    {copy(`所属讲次：${card.note_title} →`, `Lesson: ${card.note_title} →`)}
                  </button>
                ) : null}

                <p className="cp-study-srs-q">
                  <InlineCodeText text={card.question} />
                </p>

                {weakTags.length > 0 ? (
                  <div className="cp-study-weak-row">
                    <span className="cp-study-weak-label">{copy("薄弱记录：", "Weak tags:")}</span>
                    {weakTags.map((wt) => (
                      <span key={wt} className="cp-study-weak-chip">
                        {wt}
                      </span>
                    ))}
                  </div>
                ) : null}

                {revealed !== undefined ? (
                  <div className="cp-study-srs-a">
                    <div className="cp-study-srs-a-body">
                      <UnifiedProse text={revealed} allowLinks />
                    </div>
                    <div className="cp-study-srs-ratings">
                      <button
                        type="button"
                        className="cp-study-rate-btn is-again"
                        data-testid={`srs-rate-again-${card.id}`}
                        disabled={reviewingCardId === card.id}
                        onClick={() => onReviewCard(card.id, "again")}
                      >
                        {formatDelayLabel("again", card, english)}
                      </button>
                      <button
                        type="button"
                        className="cp-study-rate-btn is-hard"
                        data-testid={`srs-rate-hard-${card.id}`}
                        disabled={reviewingCardId === card.id}
                        onClick={() => onReviewCard(card.id, "hard")}
                      >
                        {formatDelayLabel("hard", card, english)}
                      </button>
                      <button
                        type="button"
                        className="cp-study-rate-btn is-good"
                        data-testid={`srs-rate-good-${card.id}`}
                        disabled={reviewingCardId === card.id}
                        onClick={() => onReviewCard(card.id, "good")}
                      >
                        {formatDelayLabel("good", card, english)}
                      </button>
                    </div>
                  </div>
                ) : (
                  <div className="cp-study-srs-actions">
                    <button
                      type="button"
                      className={`cp-study-reveal-btn${gateActiveHere ? " is-warn" : ""}`}
                      data-testid={`srs-reveal-${card.id}`}
                      onClick={() => onRevealCard(card.id)}
                    >
                      {gateActiveHere
                        ? copy("揭晓答案（将记为偷看）", "Reveal (Counts as Peek)")
                        : copy("揭晓参考答案", "Reveal Answer")}
                    </button>
                    <button
                      type="button"
                      className="cp-study-ask-card-btn"
                      data-testid={`srs-start-card-gate-${card.id}`}
                      disabled={gateBusy}
                      onClick={() => onStartMasteryGate(card.note_id, card.id)}
                    >
                      {copy("单卡 3 问考我 →", "3-Question Drill →")}
                    </button>
                  </div>
                )}
              </article>
            );
          })}
        </div>
      )}
    </div>
  );
}
