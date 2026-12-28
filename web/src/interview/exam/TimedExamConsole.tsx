import type { ExamDraftValue } from "../../lib/coreLoop";
import { ExamChronometer } from "../kit/ExamChronometer";
import { Keycap, TactileButton } from "../kit/TactileControls";
import { MobileBottomSheet } from "../mobile/MobileBottomSheet";
import { answered, formatLabel, type Attempt, type CanonicalQuestionFormat } from "./examState";
import type { CopyFn } from "./useTimedExamSandbox";

export function TimedExamConsole({
  remaining,
  totalSeconds,
  complete,
  questions,
  entries,
  markedOrders,
  index,
  fmt,
  formatGroups,
  onSelect,
  copy,
}: {
  remaining: number | undefined;
  totalSeconds: number;
  complete: number;
  questions: Attempt["questions"];
  entries: readonly { value: ExamDraftValue }[];
  markedOrders: number[];
  index: number;
  fmt: CanonicalQuestionFormat;
  formatGroups: { format: CanonicalQuestionFormat; indices: number[] }[];
  onSelect: (newOrder: number) => void;
  copy: CopyFn;
}) {
  return (
    <aside
      className="cp-exam-console"
      aria-label={copy("考试仪表与题目矩阵", "Exam console and question matrix")}
    >
      <div className="cp-exam-chrono-wrap">
        <ExamChronometer
          remainingSeconds={remaining ?? totalSeconds}
          totalSeconds={totalSeconds}
          answeredCount={complete}
          totalQuestions={questions.length}
          label={copy("REMAINING", "REMAINING")}
          size={168}
        />
      </div>

      {formatGroups.length > 1 && (
        <div className="cp-exam-group-list">
          <h3>
            {copy(
              `题型分布进度（${questions.length} 题）`,
              `Format progress (${questions.length})`,
            )}
          </h3>
          <ul>
            {formatGroups.map((group) => {
              const doneCount = group.indices.filter((idx) =>
                answered(entries[idx]?.value, questions[idx]),
              ).length;
              const activeInGroup = group.indices.includes(index);
              return (
                <li key={group.format} className={activeInGroup ? "is-active" : undefined}>
                  <button
                    type="button"
                    onClick={() => onSelect(questions[group.indices[0]].order_no)}
                  >
                    <span className="cp-exam-group-name">{formatLabel(group.format, copy)}</span>
                    <span
                      className={`cp-exam-group-stat cp-tabular${doneCount === group.indices.length ? " is-done" : ""}`}
                    >
                      {doneCount}/{group.indices.length}
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        </div>
      )}

      <nav className="cp-exam-matrix-wrap" aria-label={copy("题目矩阵", "Question matrix")}>
        <div className="cp-exam-matrix">
          {questions.map((item, offset) => {
            const isDone = answered(entries[offset]?.value, questions[offset]);
            const isFlagged = markedOrders.includes(item.order_no);
            const isCurrent = index === offset;
            return (
              <button
                type="button"
                key={item.order_no}
                className={`cp-matrix-key cp-tabular${isCurrent ? " is-current" : ""}${isDone ? " is-done" : ""}${isFlagged ? " is-flagged" : ""}`}
                aria-current={isCurrent ? "step" : undefined}
                data-answered={isDone}
                data-marked={isFlagged}
                onClick={() => onSelect(item.order_no)}
                aria-label={
                  copy(`第 ${item.order_no} 题`, `Question ${item.order_no}`) +
                  (isDone ? copy("，已答", ", answered") : "") +
                  (isFlagged ? copy("，已标星", ", flagged") : "")
                }
              >
                <span>{item.order_no}</span>
                <span className="cp-matrix-led" aria-hidden="true" />
              </button>
            );
          })}
        </div>
      </nav>

      <div className="cp-exam-hotkeys" aria-hidden="true">
        {fmt === "fill_blank" ? (
          <span>
            <Keycap livePress shortcutKey="TAB">
              TAB
            </Keycap>{" "}
            {copy("跳空", "Next slot")}
          </span>
        ) : null}
        <span>
          <Keycap livePress shortcutKey="←">
            ←
          </Keycap>
          <Keycap livePress shortcutKey="→">
            →
          </Keycap>{" "}
          {copy("切题", "Nav")}
        </span>
        <span>
          <Keycap livePress shortcutKey="F">
            F
          </Keycap>{" "}
          {copy("标星", "Flag")}
        </span>
      </div>
    </aside>
  );
}

export function TimedExamMobileMatrixSheet({
  open,
  onClose,
  complete,
  order,
  index,
  questions,
  entries,
  markedOrders,
  submitDisabled,
  onSelect,
  onOpenSubmitConfirm,
  copy,
}: {
  open: boolean;
  onClose: () => void;
  complete: number;
  order: number;
  index: number;
  questions: Attempt["questions"];
  entries: readonly { value: ExamDraftValue }[];
  markedOrders: number[];
  submitDisabled: boolean;
  onSelect: (newOrder: number) => void;
  onOpenSubmitConfirm: () => void;
  copy: CopyFn;
}) {
  return (
    <MobileBottomSheet
      open={open}
      onClose={onClose}
      title={copy(
        `题目矩阵（已答 ${complete} / ${questions.length}）`,
        `Question Matrix (${complete} / ${questions.length})`,
      )}
      testId="mobile-exam-matrix-sheet"
      closeLabel={copy("关闭题目矩阵", "Close question matrix")}
      footer={
        <div className="cp-m-matrix-foot">
          <TactileButton variant="secondary" size="md" onClick={onClose}>
            {copy("继续答题", "Keep answering")}
          </TactileButton>
          <TactileButton
            variant="primary"
            size="md"
            disabled={submitDisabled}
            onClick={() => {
              onClose();
              onOpenSubmitConfirm();
            }}
          >
            {copy("交卷并评分", "Submit & grade")}
          </TactileButton>
        </div>
      }
    >
      <div className="cp-m-matrix-legend">
        <span>
          <i className="is-done" /> {copy(`已答 ${complete}`, `Done ${complete}`)}
        </span>
        <span>
          <i className="is-current" /> {copy(`当前 #${order}`, `Now #${order}`)}
        </span>
        <span>
          <i className="is-flagged" /> {copy(`疑难 ${markedOrders.length}`, `Flagged ${markedOrders.length}`)}
        </span>
        <span>
          <i className="is-todo" />{" "}
          {copy(`未答 ${questions.length - complete}`, `Left ${questions.length - complete}`)}
        </span>
      </div>
      <div className="cp-m-matrix-grid">
        {questions.map((item, offset) => {
          const isDone = answered(entries[offset]?.value, questions[offset]);
          const isFlagged = markedOrders.includes(item.order_no);
          const isCurrent = index === offset;
          return (
            <button
              type="button"
              key={item.order_no}
              className={`cp-m-matrix-tile cp-tabular${isCurrent ? " is-current" : ""}${isDone ? " is-done" : ""}${isFlagged ? " is-flagged" : ""}`}
              onClick={() => {
                onSelect(item.order_no);
                onClose();
              }}
            >
              <strong>{String(item.order_no).padStart(2, "0")}</strong>
              <small>
                {isCurrent
                  ? copy("当前", "Now")
                  : isFlagged
                    ? copy("疑难", "Flag")
                    : isDone
                      ? copy("已答", "Done")
                      : copy("未答", "Todo")}
              </small>
            </button>
          );
        })}
      </div>
    </MobileBottomSheet>
  );
}
