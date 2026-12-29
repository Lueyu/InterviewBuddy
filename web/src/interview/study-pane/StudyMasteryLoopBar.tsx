import { Link } from "react-router-dom";
import { cleanCurriculumLessonTitle, type CurriculumNoteDetail } from "../../api/curriculum";
import { attemptRouteStatuses, examHref, noteExamHref } from "../exam/examState";

interface StudyMasteryLoopBarProps {
  note: CurriculumNoteDetail;
  english?: boolean;
  locked?: boolean;
  demoReadonly?: boolean;
  onTutorGaps?: () => void;
  onPatchFromExam?: () => void;
}

function formatScore(val: number | null | undefined): string {
  if (typeof val !== "number" || !Number.isFinite(val)) return "--";
  return `${Math.round(val * 10) / 10}%`;
}

function formatHakeLabel(
  hakeGain: number | null | undefined,
  status: string | undefined,
  english: boolean,
): { text: string; tone: "neutral" | "good" | "warn" | "bad" } {
  if (status === "baseline_full") {
    return { text: english ? "Baseline 100%" : "基线满分", tone: "good" };
  }
  if (typeof hakeGain !== "number" || !Number.isFinite(hakeGain)) {
    return { text: "--", tone: "neutral" };
  }
  const pct = Math.round(hakeGain * 1000) / 10;
  const sign = pct > 0 ? "+" : "";
  if (pct < 0) return { text: `${sign}${pct}%`, tone: "bad" };
  if (status === "mastered" || pct >= 50) return { text: `${sign}${pct}%`, tone: "good" };
  return { text: `${sign}${pct}%`, tone: "warn" };
}

export function StudyMasteryLoopBar({
  note,
  english = false,
  locked = false,
  demoReadonly = false,
  onTutorGaps,
  onPatchFromExam,
}: StudyMasteryLoopBarProps) {
  const copy = (zh: string, en: string) => (english ? en : zh);
  const loop = note.mastery_loop;
  if (!loop || note.kind !== "curriculum") return null;

  const cleanTitle = cleanCurriculumLessonTitle(note.title) || note.title;
  const preExam = loop.pre_exam;
  const postExam = loop.post_exam;
  const activeExam = loop.active_exam;
  const hake = formatHakeLabel(loop.hake_gain, loop.hake_status, english);
  const gapCount = loop.latest_gaps?.length ?? 0;
  const zeroHoles = loop.zero_rubric_holes ?? 0;

  const preUrl = noteExamHref(note.id, "pre", {
    topic: cleanTitle,
    skillKey: note.domain_id,
    sessionId: note.last_study_session_id,
  });
  const postUrl = noteExamHref(note.id, "post", {
    topic: cleanTitle,
    skillKey: note.domain_id,
    sessionId: note.last_study_session_id,
  });

  const hasAnyScore = Boolean(preExam || postExam);

  return (
    <div
      className="cp-study-mastery-bar"
      data-testid="study-mastery-loop-bar"
      aria-label={copy("学前学后掌握闭环", "Pre-to-Post Mastery Loop")}
    >
      <div className="cp-study-mastery-metrics cp-tabular">
        {hasAnyScore ? (
          <>
            <span className="cp-study-mastery-item">
              <span className="cp-study-mastery-k">{copy("学前", "Pre")}</span>
              {preExam ? (
                <Link
                  to={examHref(preExam.exam_id, true)}
                  className="cp-study-mastery-v is-link"
                  data-testid="study-mastery-pre-score"
                >
                  {formatScore(preExam.score)}
                </Link>
              ) : (
                <span className="cp-study-mastery-v">--</span>
              )}
            </span>
            <span className="cp-study-mastery-arrow" aria-hidden="true">→</span>
            <span className="cp-study-mastery-item">
              <span className="cp-study-mastery-k">{copy("学后", "Post")}</span>
              {postExam ? (
                <Link
                  to={examHref(postExam.exam_id, true)}
                  className="cp-study-mastery-v is-link"
                  data-testid="study-mastery-post-score"
                >
                  {formatScore(postExam.score)}
                </Link>
              ) : (
                <span className="cp-study-mastery-v">--</span>
              )}
            </span>
            <span className="cp-study-mastery-sep" aria-hidden="true">·</span>
            <span className="cp-study-mastery-item" data-testid="study-mastery-hake">
              <span className="cp-study-mastery-k">Hake ⟨g⟩</span>
              <span className={`cp-study-mastery-v is-${hake.tone}`}>{hake.text}</span>
            </span>
            {zeroHoles > 0 ? (
              <span className="cp-study-mastery-hole" data-testid="study-mastery-holes">
                {copy(`0分漏块 ${zeroHoles}`, `${zeroHoles} zero-holes`)}
              </span>
            ) : loop.passed ? (
              <span className="cp-study-mastery-pass" data-testid="study-mastery-passed">
                {copy("迁移达标", "Transfer passed")}
              </span>
            ) : null}
          </>
        ) : (
          <span className="cp-study-mastery-empty" data-testid="study-mastery-untested">
            {copy("闭卷摸底：尚未前测 · 均衡 5 题 / 25m", "Closed-book loop: not pre-tested · 5Q / 25m")}
          </span>
        )}
      </div>

      <div className="cp-study-mastery-actions">
        {activeExam ? (
          <Link
            to={examHref(activeExam.exam_id, !attemptRouteStatuses.has(activeExam.status))}
            className="cp-study-mastery-btn is-primary"
            data-testid="study-mastery-resume-btn"
          >
            {activeExam.status === "CREATED"
              ? copy("开始考试", "Start exam")
              : activeExam.status === "ACTIVE"
                ? copy("继续作答", "Resume exam")
                : copy("查看评分进度", "View scoring")}
          </Link>
        ) : !preExam && !postExam ? (
          <Link
            to={preUrl}
            className="cp-study-mastery-btn is-primary"
            data-testid="study-mastery-start-pre-btn"
            aria-disabled={locked || demoReadonly}
            tabIndex={locked || demoReadonly ? -1 : undefined}
            onClick={(e) => {
              if (locked || demoReadonly) e.preventDefault();
            }}
          >
            {copy("开始学前测", "Start pre-test")}
          </Link>
        ) : (
          <>
            {gapCount > 0 && onTutorGaps ? (
              <button
                type="button"
                className="cp-study-mastery-btn"
                data-testid="study-mastery-tutor-gaps-btn"
                disabled={locked || demoReadonly}
                onClick={onTutorGaps}
              >
                {copy(`推演 ${gapCount} 处失分`, `Drill ${gapCount} gaps`)}
              </button>
            ) : null}
            {!loop.passed && gapCount > 0 && onPatchFromExam && !demoReadonly ? (
              <button
                type="button"
                className="cp-study-mastery-btn is-warn"
                data-testid="study-patch-from-exam-btn"
                disabled={locked}
                onClick={onPatchFromExam}
              >
                {copy("按失分补洞", "Patch gaps")}
              </button>
            ) : null}
            <Link
              to={postUrl}
              className="cp-study-mastery-btn is-primary"
              data-testid="study-mastery-start-post-btn"
              aria-disabled={locked || demoReadonly}
              tabIndex={locked || demoReadonly ? -1 : undefined}
              onClick={(e) => {
                if (locked || demoReadonly) e.preventDefault();
              }}
            >
              {postExam
                ? copy("再做迁移后测", "Retake post-test")
                : copy("陌生域后测", "Transfer post-test")}
            </Link>
          </>
        )}
      </div>
    </div>
  );
}
