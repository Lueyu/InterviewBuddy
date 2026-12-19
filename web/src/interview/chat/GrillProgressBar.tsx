import { useLocale } from "../../i18n";
import type { GrillSessionState } from "./model";

export interface GrillProgressBarProps {
  grillState: GrillSessionState;
  disabled?: boolean;
  onExitGrill?: () => void;
}

export function GrillProgressBar({ grillState, disabled = false, onExitGrill }: GrillProgressBarProps) {
  const english = useLocale() === "en";
  if (!grillState?.active) return null;

  const isExp = grillState.target === "interview_exp";
  const stages = grillState.stages ?? [];
  const currentIdx = Math.max(0, Math.min(Math.max(0, stages.length - 1), grillState.current_stage_index ?? 0));
  const rubricLabel = english
    ? grillState.rubric_pack_label_en || grillState.rubric_pack_label_zh || "Grill Rubric"
    : grillState.rubric_pack_label_zh || grillState.rubric_pack_label_en || "深度拷打";
  const qProg = grillState.questions_progress;

  return (
    <section
      className="cp-grill-bar"
      data-testid="grill-progress-bar"
      data-grill-target={grillState.target}
      data-rubric-pack={grillState.rubric_pack_id || ""}
      aria-label={english ? "Grill session progress" : "Grill 拷打进度"}
    >
      <div className="cp-grill-bar-head">
        <div className="cp-grill-bar-badges">
          <span className="cp-grill-mode-badge">
            {isExp
              ? english
                ? "GRILL · INTERVIEW EXP"
                : "GRILL · 面经刷题"
              : english
                ? "GRILL · PROJECT DEEP-DIVE"
                : "GRILL · 项目深挖"}
          </span>
          {grillState.project_name && (
            <span className="cp-grill-meta-pill">
              {english ? `Project: ${grillState.project_name}` : `绑定项目：${grillState.project_name}`}
            </span>
          )}
          <span className="cp-grill-rubric-pill" data-testid="grill-rubric-pack-pill">
            {rubricLabel}
          </span>
          {grillState.stalled_this_turn && (
            <span className="cp-grill-assist-pill">
              {english ? "Visual & Code Assist Active" : "已触发图示/代码拆解与复测"}
            </span>
          )}
        </div>
        {onExitGrill && (
          <button
            type="button"
            className="cp-grill-exit-btn"
            disabled={disabled}
            onClick={onExitGrill}
          >
            {english ? "Exit Grill" : "退出 Grill"}
          </button>
        )}
      </div>

      {isExp && qProg ? (
        <div className="cp-grill-exp-progress" data-testid="grill-exp-progress">
          <div className="cp-grill-exp-meta cp-tabular">
            <strong>
              {english
                ? `Passed ${qProg.passed} / ${qProg.total} · Active Q${qProg.current_index + 1}`
                : `已通过 ${qProg.passed} / ${qProg.total} 题 · 当前第 ${qProg.current_index + 1} 题`}
            </strong>
            {qProg.source_label && <span>{qProg.source_label}</span>}
            {typeof qProg.notes_count === "number" && qProg.notes_count > 0 && (
              <span className="cp-grill-notes-pill">
                {english
                  ? `${qProg.notes_count} non-question notes separated`
                  : `已剥离 ${qProg.notes_count} 条非题目备忘`}
              </span>
            )}
          </div>
          <progress
            className="cp-grill-exp-meter"
            value={qProg.passed}
            max={Math.max(1, qProg.total)}
            aria-label={english ? "Interview experience progress" : "面经通关进度"}
          />
        </div>
      ) : stages.length > 0 ? (
        <ol className="cp-grill-stepper" data-testid="grill-stage-stepper">
          {stages.map((st, idx) => {
            const state = idx < currentIdx ? "done" : idx === currentIdx ? "active" : "pending";
            const stageTitle = english ? st.label_en : st.label_zh;
            const stageHint = english ? st.hint_en : st.hint_zh;
            return (
              <li key={st.id} className={`cp-grill-step is-${state}`}>
                <strong className="cp-grill-step-title">
                  {state === "done" ? "✓ " : state === "active" ? "● " : "○ "}
                  {stageTitle}
                </strong>
                {stageHint && <small className="cp-grill-step-hint">{stageHint}</small>}
              </li>
            );
          })}
        </ol>
      ) : null}
    </section>
  );
}

