import { useState, type FormEvent, type RefObject } from "react";
import { Link } from "react-router-dom";
import type {
  CurriculumListResponse,
  CurriculumProgressResponse,
  StudyMasteryState,
} from "../../api/curriculum";
import { useT } from "../../i18n";
import { Icon as KitIcon } from "../kit/Icon";
import { VoiceCallPod } from "../voice/VoiceCallPod";
import type { ChatQuestion } from "./chatWorkspaceHelpers";
import { DebriefPanel } from "./DebriefPanel";
import type { ImportStagingItem, ImportStagingState, InterviewerPressure } from "./model";
import { Card } from "./ui";
import type { RetestTaskMeta } from "./useRetestAndClientEffects";

export function AnswerQuestion({
  question,
  submit,
  disabled,
}: {
  question: ChatQuestion;
  submit: (answer: string) => Promise<boolean>;
  disabled: boolean;
}) {
  const t = useT();
  const [answer, setAnswer] = useState("");
  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (!answer.trim() || disabled) return;
    if (await submit(answer.trim())) setAnswer("");
  }
  return (
    <div className="ia-chat-output">
      <p>{t("interview.answer.hint")}</p>
      <Card title={t("interview.answer.title")}>
        <p className="ia-chat-question">{question.title}</p>
        <form className="ia-chat-form" onSubmit={(event) => void onSubmit(event)}>
          <label>
            {t("interview.answer.mine")}
            <textarea
              value={answer}
              rows={4}
              maxLength={6000}
              onChange={(event) => setAnswer(event.target.value)}
            />
          </label>
          <button className="ia-chat-primary" disabled={disabled || !answer.trim()}>
            {t("interview.answer.submit")}
          </button>
        </form>
      </Card>
    </div>
  );
}

export function ChatMasteryGateBanner({
  gate,
  english,
  onOpenProgress,
}: {
  gate: StudyMasteryState;
  english: boolean;
  onOpenProgress: () => void;
}) {
  const label = (zh: string, en: string) => (english ? en : zh);
  return (
    <div
      className={`cp-chat-mastery-banner${gate.peeked ? " is-peeked" : ""}`}
      data-testid="chat-mastery-gate-banner"
      role="status"
    >
      <div className="cp-chat-mastery-banner-main">
        <strong>
          {label(
            `无情 3 问通关 · 第 ${Math.min(gate.current_round, gate.questions_per_gate)}/${gate.questions_per_gate} 问`,
            `3-Question Gate · Round ${Math.min(gate.current_round, gate.questions_per_gate)}/${gate.questions_per_gate}`,
          )}
        </strong>
        <span>{gate.note_title}</span>
      </div>
      <div className="cp-chat-mastery-banner-meta">
        <span className={`cp-study-peek-pill${gate.peeked ? " is-peeked" : ""}`}>
          {gate.peeked
            ? label(
                `已偷看 · 封顶 ${gate.missing_dimension_score_cap}`,
                `Peeked · Cap ${gate.missing_dimension_score_cap}`,
              )
            : label("正文防偷看已锁定", "Anti-Peek Locked")}
        </span>
        <button type="button" className="cp-chat-mastery-open-btn" onClick={onOpenProgress}>
          {label("看进度", "Progress")}
        </button>
      </div>
    </div>
  );
}

export function ChatRetestTaskBanner({
  retestTaskId,
  retestTaskMeta,
  retestError,
  retestLaunching,
  english,
  onLaunch,
  onDismiss,
}: {
  retestTaskId: number;
  retestTaskMeta: RetestTaskMeta | null;
  retestError: string | null;
  retestLaunching: boolean;
  english: boolean;
  onLaunch: () => void;
  onDismiss: () => void;
}) {
  const label = (zh: string, en: string) => (english ? en : zh);
  return (
    <div
      className="ib-v5-retest-banner"
      data-testid="chat-retest-task-banner"
      data-task-id={retestTaskId}
      role="region"
      aria-label={label("定向复测任务入口", "Bound retest task")}
    >
      <div className="ib-v5-retest-banner-copy">
        <div className="ib-v5-retest-banner-title">
          <strong>{retestTaskMeta?.title || label("独立复测任务", "Independent Retest")}</strong>
        </div>
        <span className="ib-v5-retest-banner-sub">
          {retestTaskMeta?.due_date
            ? label(
                `计划日期 ${retestTaskMeta.due_date} · 点击下方按钮启动绑定复测（不回退为普通测评）`,
                `Scheduled ${retestTaskMeta.due_date} · Launch bound retest directly`,
              )
            : label(
                "点击下方按钮直接启动该任务的独立复测场次（不回退为普通测评）",
                "Launch the bound independent retest attempt directly",
              )}
        </span>
        {retestError ? (
          <div className="ib-v5-inline-error" role="alert" data-testid="chat-retest-error">
            {retestError}
          </div>
        ) : null}
      </div>
      <div className="ib-v5-retest-banner-actions">
        <button
          type="button"
          className="ib-v5-btn ib-v5-btn--primary ib-v5-btn--sm"
          data-testid="chat-retest-launch-btn"
          disabled={retestLaunching}
          onClick={onLaunch}
        >
          {retestLaunching
            ? label("正在创建复测…", "Starting retest…")
            : label("开始复测", "Start Retest")}
        </button>
        <Link to="/twin" className="ib-v5-btn ib-v5-btn--sm">
          {label("查看备战档案", "Open Prep Dossier")}
        </Link>
        <button type="button" className="ib-v5-btn ib-v5-btn--sm" onClick={onDismiss}>
          {label("收起", "Dismiss")}
        </button>
      </div>
    </div>
  );
}

export function ChatGithubConnectedNotice({
  english,
  onFillPrompt,
  onDismiss,
}: {
  english: boolean;
  onFillPrompt: () => void;
  onDismiss: () => void;
}) {
  const label = (zh: string, en: string) => (english ? en : zh);
  return (
    <div className="cp-cfg-secret-alert" role="status">
      <span>
        {label(
          "GitHub 授权已连接成功！你可以直接说“列出我的 GitHub 仓库并导入”来勾选私有或公开项目。",
          "GitHub connected! Ask to list your GitHub repositories to import public or private projects.",
        )}
      </span>{" "}
      <button type="button" className="cp-cfg-card__ghost" onClick={onFillPrompt}>
        {label("一键填入指令", "Fill Prompt")}
      </button>{" "}
      <button type="button" className="cp-cfg-card__ghost" onClick={onDismiss}>
        {label("关闭", "Dismiss")}
      </button>
    </div>
  );
}

export function ChatGuidedImportBar({
  activeStaging,
  busy,
  english,
  onSelectQuestion,
  onStartGrill,
  onStartMock,
  onOpenCommitCard,
  onAdvanceQuestion,
  onToggleSelectCurrent,
  onTryAnswering,
}: {
  activeStaging: ImportStagingState;
  busy: boolean;
  english: boolean;
  onSelectQuestion: (index: number, item: ImportStagingItem) => void;
  onStartGrill: () => void;
  onStartMock: () => void;
  onOpenCommitCard: () => void;
  onAdvanceQuestion: () => void;
  onToggleSelectCurrent: () => void;
  onTryAnswering: (item: ImportStagingItem) => void;
}) {
  const label = (zh: string, en: string) => (english ? en : zh);
  const items = activeStaging.items;
  const curIdx = Math.max(0, Math.min(items.length - 1, activeStaging.active_index ?? 0));
  const curItem = items[curIdx];
  const coveredCount = items.filter((it) => it.teach_status === "covered").length;
  const isFreshImport =
    Boolean((activeStaging as ImportStagingState & { just_imported?: boolean }).just_imported) ||
    (coveredCount === 0 && items[0]?.teach_status === "pending");
  const nextIdx = items.findIndex((it, idx) => idx > curIdx && it.teach_status !== "covered");
  const selectedCount = items.filter((it) => it.selected_to_save && !it.saved_question_id).length;

  return (
    <div className="cp-guided-step-bar" data-testid="guided-import-action-bar">
      {activeStaging.parse_mode === "ocr_fallback" && (
        <span className="cp-import-mode-chip is-ocr_fallback">
          {label("OCR 文字识别", "OCR Text Recognition")}
        </span>
      )}
      {isFreshImport ? (
        <>
          <button
            type="button"
            className="cp-guided-action-btn is-primary"
            disabled={busy}
            onClick={() => onSelectQuestion(0, items[0])}
          >
            {label("精讲第 1 题 →", "Explain Q1 →")}
          </button>
          <button
            type="button"
            className="cp-guided-action-btn"
            disabled={busy}
            onClick={onStartGrill}
          >
            {label("/grill 拷打", "/grill Probe")}
          </button>
          <button
            type="button"
            className="cp-guided-action-btn"
            disabled={busy}
            onClick={onStartMock}
          >
            {label("模拟面试", "Mock Interview")}
          </button>
          <button
            type="button"
            className="cp-guided-action-btn"
            disabled={busy}
            onClick={onOpenCommitCard}
          >
            {label(`勾选入库 (${selectedCount})`, `Save to Bank (${selectedCount})`)}
          </button>
        </>
      ) : (
        <>
          {nextIdx >= 0 ? (
            <button
              type="button"
              className="cp-guided-action-btn is-primary"
              disabled={busy}
              onClick={onAdvanceQuestion}
            >
              {label(
                `继续讲第 ${items[nextIdx].order_no} 题 →`,
                `Next: Question ${items[nextIdx].order_no} →`,
              )}
            </button>
          ) : (
            <button
              type="button"
              className="cp-guided-action-btn is-primary"
              disabled={busy}
              onClick={onOpenCommitCard}
            >
              {label("全部讲完 · 勾选入库 →", "All covered · Save to Bank →")}
            </button>
          )}
          {curItem && !curItem.saved_question_id && (
            <button
              type="button"
              className={`cp-guided-action-btn${curItem.selected_to_save ? " is-selected" : ""}`}
              disabled={busy}
              onClick={onToggleSelectCurrent}
            >
              {curItem.selected_to_save
                ? label(`✓ 第 ${curItem.order_no} 题已待入库`, `✓ Q${curItem.order_no} queued`)
                : label(`+ 勾选第 ${curItem.order_no} 题入库`, `+ Queue Q${curItem.order_no}`)}
            </button>
          )}
          {curItem && (
            <button
              type="button"
              className="cp-guided-action-btn"
              disabled={busy}
              onClick={() => onTryAnswering(curItem)}
            >
              {label("我来试答这题", "Try answering")}
            </button>
          )}
          <button
            type="button"
            className="cp-guided-action-btn"
            disabled={busy}
            onClick={onOpenCommitCard}
          >
            {label(`勾选入库确认 (${selectedCount})`, `Review & Save (${selectedCount})`)}
          </button>
        </>
      )}
    </div>
  );
}

export function ChatHeroStudyCapsule({
  heroCurriculum,
  heroProgress,
  english,
}: {
  heroCurriculum: CurriculumListResponse | null;
  heroProgress: CurriculumProgressResponse | null;
  english: boolean;
}) {
  if (!heroCurriculum || !Array.isArray(heroCurriculum.items) || heroCurriculum.items.length === 0) {
    return null;
  }
  const validLessons = heroCurriculum.items.filter(
    (item) =>
      item &&
      typeof item.id === "number" &&
      typeof item.title === "string" &&
      item.title.trim().length > 0,
  );
  if (validLessons.length === 0) return null;

  const label = (zh: string, en: string) => (english ? en : zh);
  const nextLesson =
    validLessons.find((item) => item.mastery_status === "IN_PROGRESS") ?? validLessons[0];
  const cleanTitle = nextLesson.title.trim();
  const hasPrefix = /^(?:第\s*\d+\s*讲|Lesson\s*\d+|L\d+)/i.test(cleanTitle);
  const displayTitle =
    !hasPrefix && nextLesson.order_no != null
      ? `第 ${nextLesson.order_no} 讲 · ${cleanTitle}`
      : cleanTitle;
  const basePath = nextLesson.last_study_session_id
    ? `/chat/${nextLesson.last_study_session_id}`
    : "/chat";
  const readHref = `${basePath}?study_note=${nextLesson.id}&tab=read`;
  const srsDueHref = `${basePath}?study_note=${nextLesson.id}&tab=srs&srs_filter=due`;
  const srsWeakHref = `${basePath}?study_note=${nextLesson.id}&tab=srs&srs_filter=weak`;
  const progSummary = heroProgress?.summary;
  const dueCount = progSummary?.due_cards ?? heroCurriculum.total_due_cards ?? 0;
  const weakCount = progSummary?.weak_cards_count ?? 0;
  const masteredCount =
    progSummary?.mastered_lessons ??
    validLessons.filter((l) => l.mastery_status === "MASTERED").length;
  const totalLessonsCount = progSummary?.total_lessons ?? validLessons.length;

  return (
    <div className="cp-hero-study-capsule" data-testid="hero-study-capsule">
      <div className="cp-hero-study-left">
        <span
          className="cp-hero-study-progress-pill cp-tabular"
          data-testid="hero-study-progress-pill"
        >
          {label(
            `精讲 ${masteredCount}/${totalLessonsCount}`,
            `${masteredCount}/${totalLessonsCount} mastered`,
          )}
        </span>
        <Link to={readHref} className="cp-hero-study-main" data-testid="hero-continue-study-btn">
          <KitIcon name="book" size={15} />
          <span>{label(`继续精读：${displayTitle}`, `Continue Study: ${nextLesson.title}`)}</span>
        </Link>
      </div>
      <div className="cp-hero-study-right">
        {dueCount > 0 ? (
          <Link
            to={srsDueHref}
            className="cp-hero-study-srs-btn is-due cp-tabular"
            data-testid="hero-due-srs-btn"
          >
            {label(`今日到期抽查 · ${dueCount} 张 →`, `Due SRS · ${dueCount} →`)}
          </Link>
        ) : null}
        {weakCount > 0 ? (
          <Link
            to={srsWeakHref}
            className="cp-hero-study-srs-btn is-weak cp-tabular"
            data-testid="hero-weak-srs-btn"
          >
            {label(`薄弱项 · ${weakCount}`, `Weak · ${weakCount}`)}
          </Link>
        ) : null}
      </div>
    </div>
  );
}

export function ChatOverlays({
  voiceCallOpen,
  debriefOpen,
  debriefCardRef,
  sessionId,
  voiceMockDuration,
  pressure,
  english,
  busy,
  onCloseVoiceCall,
  onCloseDebrief,
  onDebriefCommitted,
}: {
  voiceCallOpen: boolean;
  debriefOpen: boolean;
  debriefCardRef: RefObject<HTMLDivElement>;
  sessionId?: number;
  voiceMockDuration: number;
  pressure: InterviewerPressure;
  english: boolean;
  busy: boolean;
  onCloseVoiceCall: (acceptedId?: number) => void;
  onCloseDebrief: () => void;
  onDebriefCommitted: () => void;
}) {
  const label = (zh: string, en: string) => (english ? en : zh);
  return (
    <>
      {voiceCallOpen && (
        <VoiceCallPod
          sessionId={sessionId}
          defaultDurationMinutes={voiceMockDuration}
          pressure={pressure}
          english={english}
          busy={busy}
          onClose={onCloseVoiceCall}
        />
      )}
      {debriefOpen && (
        <div
          className="cp-debrief-modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-labelledby="cp-debrief-label"
        >
          <div className="cp-debrief-modal-card" ref={debriefCardRef}>
            <div className="cp-debrief-modal-head">
              <strong id="cp-debrief-label">{label("面试复盘", "Interview debrief")}</strong>
              <button
                type="button"
                className="ia-minimal-action-btn"
                data-testid="close-debrief-panel-btn"
                onClick={onCloseDebrief}
              >
                {label("关闭", "Close")}
              </button>
            </div>
            <DebriefPanel
              sessionId={sessionId}
              english={english}
              onCommitted={onDebriefCommitted}
            />
          </div>
        </div>
      )}
    </>
  );
}
