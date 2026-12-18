import { createRequestId } from "../../lib/requestId";
import { useLocalSpeech } from "../voice/useLocalSpeech";
import { useRef, useState, type CSSProperties } from "react";
import { Link, useInRouterContext } from "react-router-dom";
import { api, normalizeError } from "../../api/client";
import { useLocale } from "../../i18n";
import {
  DegradedNoLlmBanner,
  ProvenanceBadge,
  humanizeInlineTokens,
  humanizeInternalEnum,
} from "../kit/EditorialProvenance";
import {
  formatCompactScheduleDates,
  isVerifiedCodeAnchor,
  parseScheduleRetestReceipt,
  type AnchorProvenanceMeta,
  type ScheduleRetestApiResponse,
  type ScheduleRetestReceipt,
} from "../kit/retestSchedule";
import { useIsMobile } from "../mobile/useMobileViewport";

export interface CoachDeliveryIssue {
  habit_id: string;
  user_quote: string;
  coach_tip: string;
  dismiss_action?: string;
  memory_id?: number;
}

export interface CoachRetakeCardData {
  id?: string;
  type: "coach_retake_card";
  title?: string;
  summary?: string;
  content_points: string[];
  script_90s?: string | null;
  evidence_anchors?: string[];
  verified_anchors?: string[];
  code_evidence_anchors?: string[];
  verified_code_anchors?: string[];
  has_code_evidence?: boolean;
  source_badge?: string | null;
  anchor_metadata?: AnchorProvenanceMeta[];
  domain_key?: string | null;
  skill_key?: string | null;
  delivery_issue?: CoachDeliveryIssue | null;
  covered_mode_available?: boolean;
  force_retake?: boolean;
  generation_mode?: string | null;
  degraded?: boolean | null;
  degraded_reason?: string | null;
}

interface CoachRetakeCardProps {
  block: CoachRetakeCardData;
  language?: "zh-CN" | "en";
  sessionId?: number;
  onSubmitRetake?: (payload: {
    session_id?: number;
    user_answer: string;
    covered_mode: boolean;
    force_retake: boolean;
    client_submission_key: string;
  }) => void | Promise<void>;
  onDismissHabit?: (habit: CoachDeliveryIssue) => void | Promise<void>;
}

const CARD_STYLE: CSSProperties = {
  border: "1px solid var(--cp-border-default, #DDD7C8)",
  borderRadius: 14,
  padding: 16,
  background: "var(--cp-surface-card, #FFFEFA)",
  color: "var(--cp-text-primary, #1C1A17)",
  display: "flex",
  flexDirection: "column",
  gap: 12,
  minWidth: 0,
  maxWidth: "100%",
  overflowWrap: "anywhere",
};

export function CoachRetakeCard({
  block,
  language,
  sessionId,
  onSubmitRetake,
  onDismissHabit,
}: CoachRetakeCardProps) {
  const ctxLocale = useLocale();
  const inRouter = useInRouterContext();
  const lang = language || (ctxLocale === "en" ? "en" : "zh-CN");
  const isEn = lang === "en";

  const [coverRequested, setCoverRequested] = useState(false);
  const [retakeText, setRetakeText] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [submittedNotice, setSubmittedNotice] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [habitDismissed, setHabitDismissed] = useState(false);
  const [dismissing, setDismissing] = useState(false);
  const [dismissError, setDismissError] = useState<string | null>(null);

  const [scheduling, setScheduling] = useState(false);
  const [scheduleReceipt, setScheduleReceipt] = useState<ScheduleRetestReceipt | null>(null);
  const [scheduleError, setScheduleError] = useState<string | null>(null);

  const pendingRetake = useRef<{
    signature: string;
    key: string;
    covered: boolean;
    anchors: string[];
    points: string[];
  } | null>(null);
  const scheduleSubmissionKeyRef = useRef<string | null>(null);

  const mqMobile = useIsMobile();
  const isStrictMobile =
    mqMobile ||
    (typeof window !== "undefined" &&
      typeof window.innerWidth === "number" &&
      window.innerWidth > 0 &&
      window.innerWidth <= 768);

  const anchors = Array.isArray(block.evidence_anchors)
    ? block.evidence_anchors.map((a) => String(a ?? "").trim()).filter(Boolean)
    : [];
  const points = Array.isArray(block.content_points) ? block.content_points.filter(Boolean) : [];
  const script = anchors.length && typeof block.script_90s === "string" ? block.script_90s.trim() : "";
  const canCover = Boolean(script) && block.covered_mode_available !== false;
  const coveredMode = canCover && coverRequested;
  const speech = useLocalSpeech(coveredMode ? "" : script, isEn);
  const issue = !habitDismissed && block.delivery_issue ? block.delivery_issue : null;

  function editRetake(text: string) {
    setRetakeText(text);
    setSubmitError(null);
    setSubmittedNotice(null);
  }

  async function handleSubmit() {
    const trimmed = retakeText.trim();
    if (!trimmed || submitting) return;
    // A retry after a lost response must replay the first attempt, even if the script was hidden since.
    const signature = JSON.stringify([sessionId, block.id, block.title || "", trimmed]);
    if (pendingRetake.current?.signature !== signature) {
      pendingRetake.current = { signature, key: createRequestId(), covered: coveredMode, anchors, points };
    }
    const attempt = pendingRetake.current;
    setSubmitting(true);
    setSubmitError(null);
    setSubmittedNotice(null);
    try {
      const payload = {
        session_id: sessionId,
        question: block.title || "",
        user_answer: trimmed,
        covered_mode: attempt.covered,
        force_retake: true,
        client_submission_key: attempt.key,
      };
      if (onSubmitRetake) {
        await onSubmitRetake(payload);
      } else {
        await api.post("/twin/retake", {
          ...payload,
          evidence_anchors: attempt.anchors,
          content_points: attempt.points,
        });
      }
      setSubmittedNotice(
        isEn
          ? "Logged as assisted practice (independent mastery unchanged)."
          : "已记为辅助练习（不升级独立掌握）。",
      );
      setRetakeText("");
      pendingRetake.current = null;
    } catch (err) {
      const detail =
        normalizeError(err).message || (isEn ? "Request failed" : "服务暂不可用");
      setSubmitError(
        isEn
          ? `Submission failed (${detail}). Your draft is preserved.`
          : `提交失败（${detail}），原稿已保留。`,
      );
    } finally {
      setSubmitting(false);
    }
  }

  async function handleDismissIssue() {
    if (!issue || dismissing) return;
    setDismissing(true);
    setDismissError(null);
    try {
      if (onDismissHabit) {
        await onDismissHabit(issue);
      } else if (issue.memory_id) {
        await api.post(`/twin/habits/${issue.memory_id}/dismiss`, {});
      }
      setHabitDismissed(true);
    } catch (err) {
      const detail =
        normalizeError(err).message || (isEn ? "Service unavailable" : "服务暂不可用");
      setDismissError(
        isEn
          ? `Failed to dismiss habit (${detail}). Please try again.`
          : `标记失败（${detail}），请稍后重试。`,
      );
    } finally {
      setDismissing(false);
    }
  }

  async function handleEnqueueRetest() {
    if (scheduling || scheduleReceipt) return;
    if (!scheduleSubmissionKeyRef.current) {
      scheduleSubmissionKeyRef.current = createRequestId();
    }
    const submissionKey = scheduleSubmissionKeyRef.current;
    setScheduling(true);
    setScheduleError(null);
    try {
      const res = await api.post<ScheduleRetestApiResponse>("/learning/retests/schedule", {
        title: block.title || (isEn ? "Coach Retake" : "改口重练专项"),
        intervals_days: [1, 3, 7],
        evidence_anchors: anchors,
        domain_key: block.domain_key ?? block.skill_key ?? undefined,
        source_type: "coach_retake",
        client_submission_key: submissionKey,
      });
      const receipt = parseScheduleRetestReceipt(res, isEn);
      setScheduleReceipt(receipt);
    } catch (err) {
      const detail =
        normalizeError(err).message || (isEn ? "Service unavailable" : "服务暂不可用");
      setScheduleError(detail);
    } finally {
      setScheduling(false);
    }
  }

  const compactDates = scheduleReceipt ? formatCompactScheduleDates(scheduleReceipt.scheduledDates) : "";
  const practiceNote = script && !coveredMode
    ? (isEn ? "Guided reference shown · Assisted practice only. Independent mastery stays unchanged." : "含示范参考 · 记为辅助练习（不升级独立掌握）")
    : (isEn ? "Assisted practice only. Independent mastery stays unchanged." : "辅助练习，不计入独立掌握。");

  return (
    <section
      className="cp-coach-retake-card ib-v5-honest-card"
      style={CARD_STYLE}
      aria-label={block.title || "Coach Retake"}
    >
      <DegradedNoLlmBanner
        generationMode={block.generation_mode}
        degraded={block.degraded}
        degradedReason={block.degraded_reason}
        testId="coach-retake-degraded-banner"
      />
      <div className="ib-v5-section-head">
        <strong className="ib-v5-honest-card-title">
          {block.title || (isEn ? "Coach Retake Card" : "改口重练建议")}
        </strong>
        <div className="ib-v5-hub-toolbar">
          {script && !coveredMode ? (
            <button
              type="button"
              className="ib-v5-btn ib-v5-btn--sm"
              data-testid="coach-retake-tts-btn"
              onClick={speech.toggle}
            >
              {speech.status === "starting" ? (isEn ? "Cancel" : "取消朗读") : speech.active
                ? isEn
                  ? "Stop Audio"
                  : "停止朗读"
                : isEn
                  ? "▶ Listen 90s Model"
                  : "▶ 朗读 90s 口语示范"}
            </button>
          ) : null}
          {!scheduleReceipt ? (
            <button
              type="button"
              className="ib-v5-btn ib-v5-btn--sm"
              data-testid="coach-retake-enqueue-retest-btn"
              disabled={scheduling}
              onClick={() => void handleEnqueueRetest()}
            >
              {scheduling
                ? isEn
                  ? "Scheduling…"
                  : "正在排期…"
                : isEn
                  ? "+ Schedule 1/3/7d Retest"
                  : "+ 排 1/3/7 天复测"}
            </button>
          ) : null}
          {canCover && (
            <button
              type="button"
              className={`ib-v5-btn ib-v5-btn--sm${coveredMode ? " ib-v5-btn--primary" : ""}`}
              data-testid="coach-retake-cover-toggle-btn"
              aria-pressed={coveredMode}
              disabled={submitting}
              onClick={() => setCoverRequested((v) => !v)}
            >
              {isEn ? "Practice Covered" : "遮住重说"}
            </button>
          )}
        </div>
      </div>

      {speech.notice && <p role="status">{speech.notice}</p>}
      {points.length > 0 && (
        <div>
          <div style={{ fontSize: 12, fontWeight: 600, opacity: 0.8, marginBottom: 4 }}>
            {isEn ? "Key Content Skeleton" : "答题内容骨架"}
          </div>
          <ul style={{ margin: 0, paddingLeft: 18, display: "flex", flexDirection: "column", gap: 4 }}>
            {points.map((pt, i) => (
              <li key={i} style={{ fontSize: 13 }}>{pt}</li>
            ))}
          </ul>
        </div>
      )}

      {anchors.length > 0 && (
        <div className="ib-v5-hub-toolbar" data-testid="coach-retake-anchors">
          <span className="ib-v5-section-sub">{isEn ? "References:" : "参考依据："}</span>
          {anchors.map((a, i) => {
            const verifiedCode = isVerifiedCodeAnchor(a, {
              verifiedCodeAnchors: block.verified_code_anchors,
              codeEvidenceAnchors: block.code_evidence_anchors,
              hasCodeEvidence: block.has_code_evidence,
              anchorMetadata: block.anchor_metadata,
            });
            return verifiedCode ? (
              <ProvenanceBadge
                key={i}
                source="code_ast"
                anchor={a}
                testId={`coach-retake-code-badge-${i}`}
              />
            ) : (
              <span
                key={i}
                className="ib-v5-prov-badge is-note"
                data-testid={`coach-retake-anchor-note-${i}`}
              >
                {humanizeInlineTokens(a, isEn)}
              </span>
            );
          })}
        </div>
      )}

      {script ? (
        <div
          className="ib-v5-script-box"
          aria-hidden={coveredMode}
          style={{
            padding: 12,
            borderRadius: 10,
            background: "var(--cp-bg-surface, #FAF8F3)",
            filter: coveredMode ? "blur(5px)" : "none",
            userSelect: coveredMode ? "none" : "text",
          }}
        >
          <div style={{ fontSize: 12, fontWeight: 600, marginBottom: 4 }}>
            {isEn ? "90s Reference Script" : "90 秒参考逐字稿"}
          </div>
          <p style={{ margin: 0, fontSize: 13, lineHeight: 1.55 }}>{script}</p>
        </div>
      ) : (
        <div style={{ fontSize: 12, opacity: 0.72 }}>
          {isEn ? "No reference script for this round." : "本轮没有参考逐字稿。"}
        </div>
      )}

      {scheduleReceipt ? (
        <div
          className="ib-v5-receipt-box is-success"
          role="status"
          data-testid="coach-retake-schedule-receipt"
          data-task-id={scheduleReceipt.taskId}
        >
          <div className="ib-v5-receipt-head">
            <strong>
              {isEn
                ? "Created learning task"
                : "已创建学习任务"}
            </strong>
            {compactDates ? (
              <span className="ib-v5-receipt-dates cp-tabular">{compactDates}</span>
            ) : null}
          </div>
          <p className="ib-v5-receipt-sub">
            {isEn
              ? "Retest scheduled. Your private question bank is unchanged."
              : "本次仅建复测任务，未自动写入私题库"}
          </p>
          <div className="ib-v5-receipt-foot">
            {inRouter ? (
              <Link to="/twin" className="ib-v5-quiet-link" data-testid="coach-retake-twin-link">
                {isEn ? "View due retests in Prep Dossier →" : "在备战档案查看今日复测 →"}
              </Link>
            ) : (
              <a href="/twin" className="ib-v5-quiet-link" data-testid="coach-retake-twin-link">
                {isEn ? "View due retests in Prep Dossier →" : "在备战档案查看今日复测 →"}
              </a>
            )}
          </div>
        </div>
      ) : null}

      {scheduleError ? (
        <div
          className="ib-v5-receipt-box is-error"
          role="alert"
          data-testid="coach-retake-schedule-error"
        >
          <div className="ib-v5-receipt-head">
            <strong>
              {isEn
                ? `Failed to save schedule (${scheduleError}); your draft is preserved.`
                : `排期保存失败（${scheduleError}），原稿已保留`}
            </strong>
          </div>
          <p className="ib-v5-receipt-sub">
            {isEn
              ? "Retrying reuses the same submission key to prevent duplicate tasks."
              : "点击重试将沿用同一提交键，避免网络抖动造成重复建单。"}
          </p>
          <div className="ib-v5-receipt-foot">
            <span className="ib-v5-receipt-meta">
              {isEn ? "Status: Not persisted" : "当前状态：未入库"}
            </span>
            <button
              type="button"
              className="ib-v5-btn ib-v5-btn--primary ib-v5-btn--sm"
              data-testid="coach-retake-schedule-retry-btn"
              disabled={scheduling}
              onClick={() => void handleEnqueueRetest()}
            >
              {scheduling ? (isEn ? "Retrying…" : "重试中…") : isEn ? "Retry Save" : "重试保存"}
            </button>
          </div>
        </div>
      ) : null}

      {issue && (
        <div className="ib-v5-card">
          <div className="ib-v5-section-head">
            <span className="ib-v5-section-title">
              {isEn
                ? `Delivery Habit Reminder (${humanizeInternalEnum(issue.habit_id, true)})`
                : `习惯提醒（${humanizeInternalEnum(issue.habit_id, false)}）`}
            </span>
            <button
              type="button"
              className="ib-v5-btn ib-v5-btn--sm"
              data-testid="coach-retake-dismiss-habit-btn"
              disabled={dismissing}
              onClick={() => void handleDismissIssue()}
            >
              {dismissing
                ? isEn
                  ? "Saving…"
                  : "提交中…"
                : issue.dismiss_action || (isEn ? "Inaccurate" : "这条不准")}
            </button>
          </div>
          <div className="ib-v5-section-sub">
            {isEn ? `Verbatim quote: "${issue.user_quote}"` : `你的原话：「${issue.user_quote}」`}
          </div>
          <div>{issue.coach_tip}</div>
          {dismissError ? (
            <p className="ib-v5-inline-err" role="alert" data-testid="coach-retake-dismiss-error">
              {dismissError}
            </p>
          ) : null}
        </div>
      )}

      <div className="ib-v5-hairline-list">
        {isStrictMobile ? (
          <input
            type="text"
            className="ib-v5-plugin-scope-input"
            data-testid="coach-retake-input"
            aria-label={isEn ? "Assisted retake" : "改口重练作答（辅助练习）"}
            value={retakeText}
            readOnly={submitting}
            onChange={(e) => editRetake(e.target.value)}
            placeholder={
              coveredMode
                ? isEn
                  ? "Retell from the outline…"
                  : "遮住示范，按骨架复述…"
                : isEn
                  ? "Enter your retake…"
                  : "输入改口重练后的作答…"
            }
          />
        ) : (
          <textarea
            value={retakeText}
            data-testid="coach-retake-input"
            aria-label={isEn ? "Assisted retake" : "改口重练作答（辅助练习）"}
            readOnly={submitting}
            onChange={(e) => editRetake(e.target.value)}
            rows={2}
            className="cp-exam-textarea"
            placeholder={
              coveredMode
                ? isEn
                  ? "Speak/type your covered retake here (assisted practice, does not upgrade mastery)..."
                  : "遮住示范后按骨架复述一版（记为辅助练习，不升级独立掌握）..."
                : isEn
                  ? "Refine and retake your answer (assisted practice)..."
                  : "输入改口重练后的作答（记为辅助练习）..."
            }
          />
        )}

        {submitError ? (
          <div
            className="ib-v5-receipt-box is-error"
            role="alert"
            data-testid="coach-retake-submit-error"
          >
            <div className="ib-v5-receipt-foot">
              <span>{submitError}</span>
              <button
                type="button"
                className="ib-v5-btn ib-v5-btn--primary ib-v5-btn--sm"
                data-testid="coach-retake-submit-retry-btn"
                disabled={submitting || !retakeText.trim()}
                onClick={() => void handleSubmit()}
              >
                {submitting ? (isEn ? "Retrying…" : "重试中…") : isEn ? "Retry Submit" : "重试提交"}
              </button>
            </div>
          </div>
        ) : null}

        <div className="ib-v5-section-head">
          <span
            className="ib-v5-assisted-note"
            data-testid="coach-retake-assisted-notice"
          >
            <span className="ib-v5-dot is-amber" aria-hidden="true" />
            <span role="status">{submittedNotice || practiceNote}</span>
          </span>
          <button
            type="button"
            className="ib-v5-btn ib-v5-btn--primary ib-v5-btn--sm"
            data-testid="coach-retake-submit-btn"
            disabled={submitting || !retakeText.trim()}
            onClick={() => void handleSubmit()}
          >
            {submitting
              ? isEn
                ? "Submitting…"
                : "提交中…"
              : isEn
                ? "Submit Assisted Retake"
                : "帮我改口重练"}
          </button>
        </div>
      </div>
    </section>
  );
}

export default CoachRetakeCard;
