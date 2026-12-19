import { useState } from "react";
import { api } from "../../api/client";
import { useLocale } from "../../i18n";
import { Icon } from "../kit/Icon";
import { errorText, type MemoryEvent } from "./model";

export interface MemoryWritePillProps {
  events: MemoryEvent[];
  onOpenMemory?: () => void;
  onMutated?: () => void;
}

const MEMORY_TYPE_LABELS: Record<string, [string, string]> = {
  KnowledgeGapSignal: ["能力短板", "Knowledge Gap"],
  ProjectUnderstanding: ["项目理解", "Project Understanding"],
  LearningObservation: ["学习观察", "Learning Observation"],
  CareerGoal: ["求职目标", "Career Goal"],
  StandingRule: ["常驻原则", "Standing Rule"],
  WorkingFocus: ["近期聚焦", "Working Focus"],
  Identity: ["背景画像", "Identity"],
  Preference: ["偏好设置", "Preference"],
  LearningPreference: ["讲解偏好", "Learning Preference"],
  ProjectDecision: ["项目决策", "Project Decision"],
  ProjectIssue: ["项目待补强", "Project Issue"],
  EpisodicNote: ["复盘备忘", "Note"],
  Feedback: ["反馈建议", "Feedback"],
  TaskCompletion: ["任务完成记录", "Task Milestone"],
  BankReviewFeedback: ["题库偏好反馈", "Question Feedback"],
  DeliveryHabit: ["表达习惯", "Delivery Habit"],
  RubricCalibration: ["评分标尺校准", "Rubric Calibration"],
  InterviewDebrief: ["面试复盘", "Interview Debrief"],
};

export function memoryTypeLabel(mtype: string | undefined, english: boolean): string {
  const clean = (mtype || "").trim();
  if (!clean) return english ? "Memory" : "记忆";
  const pair = MEMORY_TYPE_LABELS[clean];
  if (pair) return english ? pair[1] : pair[0];
  const lower = clean.toLowerCase();
  for (const [k, v] of Object.entries(MEMORY_TYPE_LABELS)) {
    if (k.toLowerCase() === lower) return english ? v[1] : v[0];
  }
  const spaced = clean
    .replace(/_/g, " ")
    .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
    .trim();
  return spaced || (english ? "Memory" : "记忆");
}

function tierBadgeLabel(tier: string, english: boolean): string {
  if (tier === "core") return english ? "Global Core" : "全局常驻";
  if (tier === "short_term") return english ? "Short-Term · 14d" : "短期 · 14天";
  return english ? "Long-Term" : "长期语义";
}

function actionLabel(action: string, english: boolean): string {
  switch (action) {
    case "updated":
      return english ? "Updated" : "已更新";
    case "merged":
      return english ? "Reinforced" : "已合并";
    case "promoted":
      return english ? "Promoted to Long-Term" : "已晋升长期";
    case "forgotten":
      return english ? "Forgotten" : "已遗忘";
    default:
      return english ? "Remembered" : "已记住";
  }
}

export function MemoryWritePill({ events, onOpenMemory, onMutated }: MemoryWritePillProps) {
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);
  const [expanded, setExpanded] = useState(false);
  const [undoneIds, setUndoneIds] = useState<Set<number>>(() => new Set());
  const [busyIds, setBusyIds] = useState<Set<number>>(() => new Set());
  const [error, setError] = useState("");

  if (!events.length) return null;

  const activeEvents = events.filter((e) => !undoneIds.has(e.memory_id));
  const hasConflictUpdate = activeEvents.some((e) => e.action === "updated" && e.superseded_id);
  const allUndone = activeEvents.length === 0;

  const coreCount = activeEvents.filter((e) => e.tier === "core").length;
  const shortCount = activeEvents.filter((e) => e.tier === "short_term").length;
  const longCount = activeEvents.filter((e) => e.tier !== "core" && e.tier !== "short_term").length;

  async function undoOne(ev: MemoryEvent) {
    if (busyIds.has(ev.memory_id) || undoneIds.has(ev.memory_id)) return;
    setError("");
    setBusyIds((prev) => new Set(prev).add(ev.memory_id));
    try {
      await api.post(`/memory/${ev.memory_id}/rollback`);
      setUndoneIds((prev) => new Set(prev).add(ev.memory_id));
      window.dispatchEvent(new Event("interview-context-changed"));
      onMutated?.();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusyIds((prev) => {
        const next = new Set(prev);
        next.delete(ev.memory_id);
        return next;
      });
    }
  }

  async function undoAll() {
    for (const ev of activeEvents) {
      if (ev.action === "forgotten") continue;
      await undoOne(ev);
    }
  }

  const tone = allUndone ? "undone" : hasConflictUpdate ? "conflict" : "default";

  return (
    <div className={`cp-mem-pill cp-mem-pill--${tone}`} data-memory-pill={tone}>
      <div className="cp-mem-pill-bar">
        <button
          type="button"
          className="cp-mem-pill-toggle"
          aria-expanded={expanded}
          onClick={() => setExpanded((v) => !v)}
        >
          <span className="cp-mem-pill-icon" aria-hidden="true">
            <Icon name="memory" size={14} />
          </span>
          {allUndone ? (
            <span className="cp-mem-pill-summary">
              {label("已撤销本次自主记忆写入（未影响长期档案）", "Undid autonomous memory writes for this turn")}
            </span>
          ) : (
            <span className="cp-mem-pill-summary">
              {hasConflictUpdate
                ? label(
                    `已自主更新 ${activeEvents.length} 条记忆（原子替代旧版）`,
                    `Autonomously updated ${activeEvents.length} memor${activeEvents.length === 1 ? "y" : "ies"}`,
                  )
                : label(
                    `已自主记住 ${activeEvents.length} 条 · 立即生效`,
                    `Autonomously remembered ${activeEvents.length} item${activeEvents.length === 1 ? "" : "s"}`,
                  )}
            </span>
          )}
          {!allUndone && (
            <span className="cp-mem-pill-counts">
              {coreCount > 0 && (
                <span className="cp-mem-tier-chip is-core">
                  {label(`全局常驻 ×${coreCount}`, `Core ×${coreCount}`)}
                </span>
              )}
              {shortCount > 0 && (
                <span className="cp-mem-tier-chip is-short">
                  {label(`短期14d ×${shortCount}`, `Short ×${shortCount}`)}
                </span>
              )}
              {longCount > 0 && (
                <span className="cp-mem-tier-chip is-long">
                  {label(`长期 ×${longCount}`, `Long ×${longCount}`)}
                </span>
              )}
            </span>
          )}
          <span className="cp-mem-pill-chevron">
            {expanded ? label("收起 ▴", "Hide ▴") : label("查看 / 撤销 ▾", "Inspect / Undo ▾")}
          </span>
        </button>

        {!allUndone && (
          <div className="cp-mem-pill-quick">
            {onOpenMemory && (
              <button type="button" className="cp-mem-pill-link" onClick={onOpenMemory}>
                {label("记忆库", "Memory")}
              </button>
            )}
            <button
              type="button"
              className="cp-mem-pill-undo"
              onClick={() => void undoAll()}
              disabled={busyIds.size > 0}
            >
              {hasConflictUpdate ? label("全部回滚", "Rollback all") : label("全部撤销", "Undo all")}
            </button>
          </div>
        )}
      </div>

      {error && (
        <p role="alert" className="cp-mem-pill-error">
          {error}
        </p>
      )}

      {expanded && (
        <ul className="cp-mem-pill-list">
          {events.map((ev) => {
            const isUndone = undoneIds.has(ev.memory_id);
            const isBusy = busyIds.has(ev.memory_id);
            const tierCls =
              ev.tier === "core" ? "is-core" : ev.tier === "short_term" ? "is-short" : "is-long";
            return (
              <li
                key={`${ev.memory_id}:${ev.action}`}
                className={`cp-mem-pill-item${isUndone ? " is-undone" : ""}`}
                data-memory-event-id={ev.memory_id}
              >
                <span className={`cp-mem-tier-chip ${tierCls}`}>
                  {tierBadgeLabel(ev.tier, english)}
                </span>
                <span className="cp-mem-pill-item-body">
                  <strong>{memoryTypeLabel(ev.mtype, english)}</strong> · {ev.content}
                  {ev.superseded_preview && !isUndone ? (
                    <small className="cp-mem-pill-supersede">
                      {label(`（替代旧版：${ev.superseded_preview}）`, `(replaces: ${ev.superseded_preview})`)}
                    </small>
                  ) : null}
                </span>
                <span className="cp-mem-pill-item-actions">
                  <span className="cp-mem-pill-status">
                    {isUndone ? label("已撤销", "Undone") : actionLabel(ev.action, english)}
                  </span>
                  {!isUndone && ev.action !== "forgotten" && (
                    <button
                      type="button"
                      className="cp-mem-pill-undo"
                      disabled={isBusy}
                      onClick={() => void undoOne(ev)}
                    >
                      {ev.superseded_id ? label("回滚旧版", "Rollback") : label("撤销", "Undo")}
                    </button>
                  )}
                </span>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
