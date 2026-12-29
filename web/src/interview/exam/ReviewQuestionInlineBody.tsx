import { Icon } from "../kit/Icon";
import { canonicalFormat, type Report, type useCopy } from "./examState";
import {
  buildFillBlankSlots,
  buildOptionStates,
  formatSubmittedDisplay,
  hasChoiceOptions,
  isDeterministicBoilerplate,
  spotBugReasonText,
  type ReviewOptionState,
  type ReviewQuestion,
} from "./reviewScoring";

function optionStateTag(state: ReviewOptionState, copy: ReturnType<typeof useCopy>) {
  switch (state) {
    case "hit":
      return { label: copy("选对", "Correct"), icon: "check" as const };
    case "missed":
      return { label: copy("漏选 · 正确", "Missed · Key"), icon: "alert" as const };
    case "wrong":
      return { label: copy("错选", "Wrong pick"), icon: "close" as const };
    case "correct-key":
      return { label: copy("正确答案", "Correct answer"), icon: "check" as const };
    case "selected":
      return { label: copy("已选", "Selected"), icon: null };
    default:
      return null;
  }
}

export interface ReviewQuestionInlineBodyProps {
  report: Report;
  row: ReviewQuestion;
  copy: ReturnType<typeof useCopy>;
  fullAnswer?: boolean;
}

export function ReviewQuestionInlineBody({
  report,
  row,
  copy,
  fullAnswer = false,
}: ReviewQuestionInlineBodyProps) {
  const { item, graded, verdict, feedback: fb } = row;
  const fmt = canonicalFormat(item.answer_format ?? item.qtype);
  const showReference = graded && report.status === "COMPLETED";

  // 1. Choice-based questions (single_choice / multi_choice / spot_bug with options)
  if (hasChoiceOptions(item)) {
    const options = buildOptionStates(item, showReference);
    const reason = fmt === "spot_bug" ? spotBugReasonText(item) : "";
    const reasoning =
      graded && fb?.judge_reasoning && !isDeterministicBoilerplate(fb.judge_reasoning)
        ? fb.judge_reasoning
        : graded && fb?.advice && !isDeterministicBoilerplate(fb.advice)
          ? fb.advice
          : "";

    return (
      <div className="cp-review-inline-body">
        {fmt === "spot_bug" && item.code_snippet && (
          <pre className="cp-review-inline-snippet">
            <code>{item.code_snippet}</code>
          </pre>
        )}

        <ol
          className="cp-review-options"
          data-testid={`review-options-${item.order_no}`}
          aria-label={copy("题目选项与批改状态", "Question options and grading status")}
        >
          {options.map((opt) => {
            const tag = optionStateTag(opt.state, copy);
            return (
              <li
                key={opt.index}
                className={`cp-review-option is-${opt.state}`}
                data-option-state={opt.state}
              >
                <span className="cp-review-option-key cp-tabular">
                  {opt.letter}
                </span>
                <div className="cp-review-option-main">
                  <span className="cp-review-option-text">{opt.text}</span>
                  {tag && (
                    <span className={`cp-review-option-tag is-${opt.state}`}>
                      {tag.icon && <Icon name={tag.icon} size={11} />}
                      <span>{tag.label}</span>
                    </span>
                  )}
                </div>
              </li>
            );
          })}
        </ol>

        {fmt === "spot_bug" && reason && (
          <div className="cp-review-answer-inline">
            <span className="cp-review-answer-label">
              {copy("我的排错理由", "My diagnosis")}
            </span>
            <p className={`cp-review-answer-text${fullAnswer ? "" : " is-clamped"}`}>{reason}</p>
          </div>
        )}

        {reasoning && (
          <p className="cp-report-item-summary">{reasoning}</p>
        )}
      </div>
    );
  }

  // 2. Fill-in-the-blank inline slot comparison
  if (fmt === "fill_blank") {
    const slots = buildFillBlankSlots(item, showReference, verdict, copy);
    const reasoning =
      graded && fb?.judge_reasoning && !isDeterministicBoilerplate(fb.judge_reasoning)
        ? fb.judge_reasoning
        : graded && fb?.advice && !isDeterministicBoilerplate(fb.advice)
          ? fb.advice
          : "";
    return (
      <div className="cp-review-inline-body">
        {slots.length > 0 && (
          <ul
            className="cp-review-blanks"
            data-testid={`review-blanks-${item.order_no}`}
            aria-label={copy("填空作答对照", "Fill-in-the-blank comparison")}
          >
            {slots.map((slot) => (
              <li key={slot.index} className={`cp-review-blank-row is-${slot.state}`}>
                <span className="cp-review-blank-key cp-tabular">{slot.label}:</span>{" "}
                <span className="cp-review-blank-val">
                  {slot.userValue || copy("未填", "Blank")}
                </span>
                {showReference && slot.state === "hit" && (
                  <span className="cp-review-option-tag is-hit">
                    <Icon name="check" size={11} />
                    <span>{copy("正确", "Correct")}</span>
                  </span>
                )}
                {showReference && slot.state !== "hit" && slot.acceptedKeywords.length > 0 && (
                  <span className="cp-review-blank-key-ans">
                    {copy("标答：", "Key: ")}
                    {slot.acceptedKeywords.join(" / ")}
                  </span>
                )}
                {"\n"}
              </li>
            ))}
          </ul>
        )}
        {reasoning && <p className="cp-report-item-summary">{reasoning}</p>}
      </div>
    );
  }

  // 3. Open / Case Proposal / Code questions — show inline original answer + gap takeaway
  const original = formatSubmittedDisplay(item, copy).trim();
  const missedTitles = (fb?.missed_points ?? [])
    .map((p) => (typeof p === "string" ? p : p.title))
    .filter(Boolean);
  const rawReasoning =
    graded && !isDeterministicBoilerplate(fb?.judge_reasoning)
      ? fb?.judge_reasoning
      : graded && !isDeterministicBoilerplate(fb?.advice)
        ? fb?.advice
        : "";
  const takeaway = !graded
    ? row.rubric
      ? copy("本题尚未有效评分，可展开查看交卷时的评分标准。", "Not graded yet. Expand to inspect the saved rubric.")
      : copy("本题尚未有效评分，已保存你的原答。", "Not graded yet. Your answer is saved.")
    : showReference && missedTitles.length > 0
      ? missedTitles.join(copy("；", "; "))
      : rawReasoning || "";

  return (
    <div className="cp-review-inline-body">
      {original ? (
        <div
          className={`cp-review-answer-inline${fmt === "code" ? " is-code" : ""}`}
          data-testid={`review-inline-answer-${item.order_no}`}
        >
          <span className="cp-review-answer-label">{copy("我的原答", "My answer")}</span>
          {fmt === "code" ? (
            <pre className={`cp-review-answer-code${fullAnswer ? "" : " is-clamped"}`}>
              <code>{original}</code>
            </pre>
          ) : (
            <p className={`cp-review-answer-text${fullAnswer ? "" : " is-clamped"}`}>{original}</p>
          )}
        </div>
      ) : (
        <div
          className="cp-review-answer-empty"
          data-testid={`review-inline-answer-${item.order_no}`}
        >
          {showReference
            ? copy(
                "交卷时未填写本题作答 · 可展开查看参考答案或进入 AI 精讲",
                "No answer submitted · Expand to review the reference or tutor with AI",
              )
            : copy("交卷时未填写本题作答。", "No answer was submitted for this question.")}
        </div>
      )}

      {takeaway && (
        <div className="cp-review-takeaway">
          {showReference && missedTitles.length > 0 && (
            <span className="cp-review-takeaway-tag is-gap">{copy("缺口", "Gap")}</span>
          )}
          <p className="cp-report-item-summary">{takeaway}</p>
        </div>
      )}
    </div>
  );
}
