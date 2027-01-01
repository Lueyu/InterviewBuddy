import { Link } from "react-router-dom";

export type QuestionsEmptyStateProps =
  | {
      kind: "cold-start";
      importHref: string;
      drawHref: string;
    }
  | {
      kind: "filtered";
      onClearFilters: () => void;
    };

function EmptyBankDoodle() {
  return (
    <svg
      className="cp-q-empty-doodle"
      width="56"
      height="44"
      viewBox="0 0 56 44"
      fill="none"
      aria-hidden="true"
    >
      <rect
        x="7"
        y="9"
        width="30"
        height="26"
        rx="4"
        stroke="currentColor"
        strokeWidth="1.4"
        transform="rotate(-4 22 22)"
      />
      <rect
        x="15"
        y="6"
        width="32"
        height="28"
        rx="4"
        fill="var(--cp-surface-card, #fffefa)"
        stroke="currentColor"
        strokeWidth="1.4"
      />
      <path
        d="M22 15h18M22 21h13M22 27h9"
        stroke="currentColor"
        strokeWidth="1.4"
        strokeLinecap="round"
        opacity="0.72"
      />
      <circle cx="43" cy="31" r="3" fill="var(--text-seal, #a8382b)" />
      <path
        d="M36 37l5-5"
        stroke="currentColor"
        strokeWidth="1.4"
        strokeLinecap="round"
      />
    </svg>
  );
}

export default function QuestionsEmptyState(props: QuestionsEmptyStateProps) {
  if (props.kind === "cold-start") {
    return (
      <div
        className="cp-q-empty"
        data-testid="questions-empty-state"
        data-empty-kind="cold-start"
      >
        <EmptyBankDoodle />
        <strong className="cp-q-empty-title">题库还是空的</strong>
        <p className="cp-q-empty-desc">
          粘贴面经自动拆题，或先从公共题库抽题开练
        </p>
        <div className="cp-q-empty-actions">
          <Link className="cp-q-empty-btn is-primary" to={props.importHref}>
            导入题目
          </Link>
          <Link
            className="cp-q-empty-btn"
            data-testid="questions-empty-draw-btn"
            to={props.drawHref}
          >
            从题库抽题
          </Link>
        </div>
      </div>
    );
  }

  return (
    <div
      className="cp-q-empty"
      data-testid="questions-empty-state"
      data-empty-kind="filtered"
    >
      <strong className="cp-q-empty-title">没有符合条件的题目</strong>
      <p className="cp-q-empty-desc">试试调整关键词、难度或题目范围</p>
      <div className="cp-q-empty-actions">
        <button
          type="button"
          className="cp-q-empty-btn"
          data-testid="questions-empty-clear-btn"
          onClick={props.onClearFilters}
        >
          清空筛选
        </button>
      </div>
    </div>
  );
}
