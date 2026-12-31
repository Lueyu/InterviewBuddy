import { useState } from "react";
import { api, normalizeError } from "../../api/client";
import { useOptionalQueryClient } from "../../query/client";
import { queryKeys } from "../../query/keys";
import {
  formatShortMonthDay,
  type TwinDueRetest,
  type TwinProfileData,
  type TwinSprintTimeline,
} from "./twinTypes";

interface TwinSprintFooterProps {
  sprintTimeline: TwinSprintTimeline | null | undefined;
  nextUpcoming: TwinDueRetest | null;
  isEn: boolean;
  isDemo?: boolean;
  onSprintTimelineUpdated?: (next: TwinSprintTimeline) => void;
}

const MIN_DAILY_MINUTES = 35;
const MAX_DAILY_MINUTES = 480;
const MAX_PLAN_DAYS = 180;

function shanghaiTodayIso(offsetDays = 0): string {
  const shanghaiMs = Date.now() + 8 * 3600 * 1000 + offsetDays * 86400 * 1000;
  return new Date(shanghaiMs).toISOString().slice(0, 10);
}

export function TwinSprintFooter({
  sprintTimeline,
  nextUpcoming,
  isEn,
  isDemo = false,
  onSprintTimelineUpdated,
}: TwinSprintFooterProps) {
  const queryClient = useOptionalQueryClient();
  const [editingCadence, setEditingCadence] = useState(false);
  const [minutesDraft, setMinutesDraft] = useState("");
  const [deadlineDraft, setDeadlineDraft] = useState("");
  const [savingCadence, setSavingCadence] = useState(false);
  const [cadenceError, setCadenceError] = useState<string | null>(null);

  const milestones = (sprintTimeline?.milestones ?? []).slice(0, 3);
  const dailyMinutes = sprintTimeline?.daily_minutes ?? 60;

  if (!milestones.length && !nextUpcoming && !sprintTimeline?.target_date && !sprintTimeline?.daily_minutes) {
    return null;
  }

  function openCadenceEditor() {
    setMinutesDraft(String(dailyMinutes));
    setDeadlineDraft(sprintTimeline?.target_date || shanghaiTodayIso(30));
    setCadenceError(null);
    setEditingCadence(true);
  }

  function closeCadenceEditor() {
    setEditingCadence(false);
    setCadenceError(null);
  }

  async function handleSaveCadence(e: { preventDefault: () => void }) {
    e.preventDefault();
    if (savingCadence || isDemo) return;
    const rawMins = minutesDraft.trim();
    const parsedMinutes = rawMins ? Number(rawMins) : Number.NaN;
    if (!Number.isInteger(parsedMinutes) || parsedMinutes < MIN_DAILY_MINUTES || parsedMinutes > MAX_DAILY_MINUTES) {
      setCadenceError(
        isEn
          ? `Daily study budget must be an integer between ${MIN_DAILY_MINUTES}–${MAX_DAILY_MINUTES} minutes.`
          : `每日学习时长需为 ${MIN_DAILY_MINUTES}–${MAX_DAILY_MINUTES} 之间的整数分钟。`,
      );
      return;
    }
    const deadlineVal = deadlineDraft.trim();
    const minDate = shanghaiTodayIso(0);
    const maxDate = shanghaiTodayIso(MAX_PLAN_DAYS);
    if (!/^\d{4}-\d{2}-\d{2}$/.test(deadlineVal) || deadlineVal < minDate || deadlineVal > maxDate) {
      setCadenceError(
        isEn
          ? `Choose a target date between today and the next ${MAX_PLAN_DAYS} days.`
          : `请选择今天起 ${MAX_PLAN_DAYS} 天内的目标日期。`,
      );
      return;
    }
    setSavingCadence(true);
    setCadenceError(null);
    try {
      const res = await api.put<{ sprint_timeline?: TwinSprintTimeline }>(
        "/learning/daily-plan",
        { deadline: deadlineVal, daily_minutes: parsedMinutes },
      );
      // Preserve current milestones shape (the /twin/profile view omits plan-derived milestones).
      const nextTimeline: TwinSprintTimeline = {
        ...(res?.sprint_timeline ?? {
          ...sprintTimeline,
          target_date: deadlineVal,
          daily_minutes: parsedMinutes,
        }),
        milestones: sprintTimeline?.milestones ?? [],
      };
      onSprintTimelineUpdated?.(nextTimeline);
      if (queryClient) {
        queryClient.setQueryData<TwinProfileData>(queryKeys.twinProfile(), (prev) =>
          prev ? { ...prev, sprint_timeline: nextTimeline } : prev,
        );
        void queryClient.invalidateQueries(
          { queryKey: queryKeys.resource("/learning/daily-plan") },
          { cancelRefetch: false },
        );
      }
      setEditingCadence(false);
    } catch (err) {
      setCadenceError(
        normalizeError(err).message ||
          (isEn
            ? "Could not save study cadence. Please try again."
            : "保存学习节奏失败，请检查输入后重试。"),
      );
    } finally {
      setSavingCadence(false);
    }
  }

  return (
    <footer className="ib-v5-sprint-strip" data-testid="twin-sprint-timeline">
      {editingCadence ? (
        <form
          className="ib-v5-sprint-edit-form"
          data-testid="twin-sprint-edit-form"
          onSubmit={(e) => void handleSaveCadence(e)}
          onKeyDown={(e) => {
            if (e.key === "Escape") {
              e.stopPropagation();
              closeCadenceEditor();
            }
          }}
          noValidate
        >
          <div className="ib-v5-sprint-edit-fields">
            <label className="ib-v5-sprint-field">
              <span>{isEn ? "Daily min" : "每日分钟"}</span>
              <input
                type="number"
                inputMode="numeric"
                min={MIN_DAILY_MINUTES}
                max={MAX_DAILY_MINUTES}
                step={5}
                className="ib-v5-input ib-v5-sprint-input is-minutes cp-tabular"
                data-testid="twin-sprint-minutes-input"
                value={minutesDraft}
                onChange={(e) => setMinutesDraft(e.target.value)}
                disabled={savingCadence}
              />
            </label>
            <label className="ib-v5-sprint-field">
              <span>{isEn ? "Target date" : "目标日期"}</span>
              <input
                type="date"
                min={shanghaiTodayIso(0)}
                max={shanghaiTodayIso(MAX_PLAN_DAYS)}
                className="ib-v5-input ib-v5-sprint-input is-date cp-tabular"
                data-testid="twin-sprint-deadline-input"
                value={deadlineDraft}
                onChange={(e) => setDeadlineDraft(e.target.value)}
                disabled={savingCadence}
              />
            </label>
          </div>
          <div className="ib-v5-sprint-edit-actions">
            <button
              type="submit"
              className="ib-v5-btn ib-v5-btn--primary ib-v5-btn--sm ib-v5-sprint-form-btn"
              data-testid="twin-sprint-save-btn"
              disabled={savingCadence}
            >
              {savingCadence
                ? isEn
                  ? "Saving…"
                  : "保存中…"
                : isEn
                  ? "Save cadence"
                  : "保存节奏"}
            </button>
            <button
              type="button"
              className="ib-v5-btn ib-v5-btn--sm ib-v5-sprint-form-btn"
              data-testid="twin-sprint-cancel-btn"
              disabled={savingCadence}
              onClick={closeCadenceEditor}
            >
              {isEn ? "Cancel" : "取消"}
            </button>
          </div>
          {cadenceError ? (
            <p
              className="ib-v5-sprint-edit-error"
              role="alert"
              data-testid="twin-sprint-edit-error"
            >
              {cadenceError}
            </p>
          ) : null}
        </form>
      ) : (
        <>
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
              <span className="ib-v5-sprint-cadence cp-tabular" data-testid="twin-sprint-cadence">
                {isEn ? `Daily cadence ${dailyMinutes} min` : `每日节奏 ${dailyMinutes} 分钟`}
                {sprintTimeline?.target_date ? (
                  <span className="ib-v5-sprint-target-mobile">
                    {isEn ? ` · Target ${sprintTimeline.target_date}` : ` · 目标 ${sprintTimeline.target_date}`}
                  </span>
                ) : null}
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
            {!isDemo ? (
              <button
                type="button"
                className="ib-v5-quiet-link ib-v5-sprint-edit-btn"
                data-testid="twin-sprint-edit-btn"
                onClick={openCadenceEditor}
              >
                {isEn ? "Edit cadence →" : "调整节奏 →"}
              </button>
            ) : null}
          </div>
        </>
      )}
    </footer>
  );
}
