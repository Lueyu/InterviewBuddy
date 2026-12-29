import { sanitizeReviewAnswer } from "../../lib/sanitizeReviewAnswer";
import { looksLikeHtml, UnifiedProse } from "../kit/UnifiedProse";
import { CodeDiffView } from "./CodeDiffView";
import type { ExamReviewAskPayload } from "./ExamReviewPane";
import { canonicalFormat, type Report, type useCopy } from "./examState";
import {
  formatPoints,
  formatSubmittedDisplay,
  hasChoiceOptions,
  isDeterministicBoilerplate,
  type ReviewQuestion,
} from "./reviewScoring";

function storedReference(html: string) {
  return sanitizeReviewAnswer(html)
    .replace(/<a\b[^>]*>/gi, "<span>")
    .replace(/<\/a\s*>/gi, "</span>");
}

export function reviewEvidence(
  report: Report,
  row: ReviewQuestion,
  copy: ReturnType<typeof useCopy>,
  dispatchAsk: (payload: ExamReviewAskPayload) => void,
  mobile = false,
) {
  const { item, feedback: fb, verdict, rubric, graded } = row;
  const examId = report.id;
  const original = formatSubmittedDisplay(item, copy);
  const fmt = canonicalFormat(item.answer_format ?? item.qtype);
  const choiceQuestion = hasChoiceOptions(item);
  const showReference = graded && report.status === "COMPLETED";
  const observation = showReference
    ? report.observations?.find((o) => o.order_no === item.order_no)
    : undefined;
  const hitTitles = (fb?.hit_points ?? [])
    .map((p) => (typeof p === "string" ? p : p.title))
    .filter(Boolean);
  const missedTitles = (fb?.missed_points ?? [])
    .map((p) => (typeof p === "string" ? p : p.title))
    .filter(Boolean);
  const frozenTitles = rubric?.criteria?.map((c) => c.title).filter(Boolean) ?? [];
  const showRubricBlock = !graded || frozenTitles.length > 0;
  const foldRubricVersionIntoProvenance =
    !showRubricBlock && Boolean(rubric?.rubric_version);
  const reasoningText =
    graded && fb?.judge_reasoning && !isDeterministicBoilerplate(fb.judge_reasoning)
      ? fb.judge_reasoning.trim()
      : "";
  const adviceText =
    graded &&
    fb?.advice &&
    !isDeterministicBoilerplate(fb.advice) &&
    fb.advice.trim() !== reasoningText
      ? fb.advice.trim()
      : "";
  // Show judge reasoning & study advice in the expanded review whenever they add context beyond the collapsed summary.
  const showJudgeSummaryHere =
    showReference &&
    (Boolean(adviceText) ||
      (Boolean(reasoningText) &&
        (!choiceQuestion && fmt !== "fill_blank" ? missedTitles.length > 0 : false)));

  return (
    <>
      {showReference && fmt === "code" ? (
        <CodeDiffView
          myCode={original}
          referenceCode={item.reference_answer}
          language={item.code_language}
        />
      ) : (
        <>
          {showReference && (
            <div className="cp-accordion-block">
              <h4>{copy("参考答案与解析", "Reference answer & explanation")}</h4>
              {item.reference_answer ? (
                looksLikeHtml(item.reference_answer) ? (
                  <div
                    className="ia-exam-answer-html"
                    dangerouslySetInnerHTML={{ __html: storedReference(item.reference_answer) }}
                  />
                ) : (
                  <div className="ia-exam-answer-html">
                    <UnifiedProse text={item.reference_answer} allowLinks={false} />
                  </div>
                )
              ) : (
                !choiceQuestion &&
                !item.correct_blanks?.length && (
                  <p className="cp-accordion-muted">
                    {copy("此题暂无已保存的参考答案。", "No saved reference answer.")}
                  </p>
                )
              )}
              {choiceQuestion && !item.reference_answer && (
                <p className="cp-accordion-muted">
                  {copy("此题暂无文字解析，可直接点击「进入 AI 精讲」拆解选项。", "No written explanation saved. Use AI tutoring to walk through each option.")}
                </p>
              )}
            </div>
          )}
        </>
      )}

      {showJudgeSummaryHere && (
        <div className="cp-accordion-block" data-testid={`review-judge-summary-${item.order_no}`}>
          <h4>{copy("评分说明与改进建议", "Grading notes & advice")}</h4>
          {reasoningText && <p>{reasoningText}</p>}
          {adviceText && <p>{adviceText}</p>}
        </div>
      )}

      {showRubricBlock && (rubric || !graded) && (
        <div className="cp-accordion-block">
          <h4>{copy("交卷时的评分标准", "Rubric at submission")}</h4>
          {frozenTitles.length > 0 ? (
            <ul>
              {frozenTitles.map((title, i) => (
                <li key={i}>{title}</li>
              ))}
            </ul>
          ) : (
            !rubric?.rubric_version && (
              <p className="cp-accordion-muted">
                {copy("暂无可核对的评分标准。", "No saved rubric available.")}
              </p>
            )
          )}
          {rubric?.rubric_version && (
            <details className="cp-accordion-provenance">
              <summary>{copy("核对评分标准版本", "Check rubric version")}</summary>
              <code>{rubric.rubric_version}</code>
            </details>
          )}
        </div>
      )}

      {graded &&
        !choiceQuestion &&
        fmt !== "fill_blank" &&
        !fb?.criterion_scores?.length &&
        report.status === "COMPLETED" && (
          <p className="cp-accordion-muted">
            {copy(
              "这次评分没有逐项引用原答，只显示已保存的结果。",
              "No per-criterion quotes were recorded. Only saved results are shown.",
            )}
          </p>
        )}

      {!!fb?.strengths?.length && (
        <div className="cp-accordion-block">
          <h4>{copy("作答亮点", "Strengths")}</h4>
          <ul>
            {fb.strengths.map((point, i) => (
              <li key={i}>{point}</li>
            ))}
          </ul>
        </div>
      )}

      {(hitTitles.length > 0 || missedTitles.length > 0) && (
        <div className="cp-accordion-points">
          {hitTitles.length > 0 && (
            <div className="cp-point-box is-hit">
              <h4>{copy("已覆盖要点", "Covered")}</h4>
              <ul>
                {hitTitles.map((pt, i) => (
                  <li key={i}>{pt}</li>
                ))}
              </ul>
            </div>
          )}
          {missedTitles.length > 0 && (
            <div className="cp-point-box is-missed">
              <h4>{copy("缺失 / 待改进要点", "Missed / Needs work")}</h4>
              <ul>
                {missedTitles.map((pt, i) => (
                  <li key={i}>{pt}</li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}

      {fb?.criterion_scores && fb.criterion_scores.length > 0 && (
        <div className="cp-accordion-block">
          <h4>{copy("逐项评分依据", "Per-criterion rubric breakdown")}</h4>
          <ul className="cp-rubric-list">
            {fb.criterion_scores.map((criterion) => {
              const cTitle =
                criterion.title ||
                rubric?.criteria?.find((c) => c.criterion_id === criterion.criterion_id)?.title ||
                copy("评分项", "Criterion");
              const isFull = criterion.score >= criterion.max_score;
              return (
                <li
                  key={criterion.criterion_id}
                  className={`cp-rubric-item${isFull ? " is-full" : " is-gap"}`}
                >
                  <div className="cp-rubric-item-head">
                    <strong>{cTitle}</strong>
                    <span className="cp-tabular">
                      {formatPoints(criterion.score, criterion.max_score)} / {formatPoints(criterion.max_score)}
                    </span>
                    {showReference && (
                      <button
                        type="button"
                        className="cp-rubric-ask-btn"
                        data-testid={`${mobile ? "mobile-" : ""}ask-rubric-${item.order_no}-${criterion.criterion_id}`}
                        onClick={() =>
                          dispatchAsk({
                            examId,
                            examTitle: report.title,
                            orderNo: item.order_no,
                            questionTitle: item.title,
                            verdict,
                            rubricCriterion: cTitle,
                            prompt: isFull
                              ? copy(
                                  `这份试卷第 ${item.order_no} 题「${cTitle}」已得满分，请换一个情境，追问我这个评分项的适用边界。`,
                                  `I received full credit for "${cTitle}" in this exam Q${item.order_no}. Test its limits in a different scenario.`,
                                )
                              : copy(
                                  `针对这份试卷第 ${item.order_no} 题的评分项「${cTitle}」（当前得分 ${formatPoints(criterion.score, criterion.max_score)}/${formatPoints(criterion.max_score)}），请单独拆解我为什么没拿满分，以及怎么写/答才能拿满？`,
                                  `For this exam Q${item.order_no}, rubric criterion "${cTitle}" (${formatPoints(criterion.score, criterion.max_score)}/${formatPoints(criterion.max_score)}): break down exactly what I missed and how to achieve full marks.`,
                                ),
                          })
                        }
                      >
                        {mobile
                          ? copy("追问此项 →", "Ask AI →")
                          : copy("针对此评分项问 AI →", "Ask AI on this criterion →")}
                      </button>
                    )}
                  </div>
                  {criterion.max_score === 4 && criterion.score > 0 && criterion.score < 3 && (
                    <p>
                      {copy(
                        "已有部分依据，尚未达标。",
                        "Partial evidence, below the passing threshold.",
                      )}
                    </p>
                  )}
                  {criterion.reasoning_summary && <p>{criterion.reasoning_summary}</p>}
                  {criterion.why_not_higher && (
                    <p className="cp-rubric-why">{criterion.why_not_higher}</p>
                  )}
                  {!!criterion.missing_points?.length && (
                    <p>{criterion.missing_points.join(copy("；", "; "))}</p>
                  )}
                  {criterion.answer_quotes?.map((qText, qi) => (
                    <blockquote key={qi}>{qText}</blockquote>
                  ))}
                </li>
              );
            })}
          </ul>
        </div>
      )}

      {showReference &&
        (observation?.independent != null ||
          observation?.evidence_interpretation ||
          item.answer?.evidence_refs?.length ||
          item.provenance?.question_version ||
          foldRubricVersionIntoProvenance) && (
          <details className="cp-accordion-provenance">
            <summary>{copy("版本与评分溯源", "Version & grading provenance")}</summary>
            {observation?.independent === false && (
              <p>{copy("此作答未计为独立验证。", "Not counted as independent evidence.")}</p>
            )}
            {observation?.evidence_interpretation && <p>{observation.evidence_interpretation}</p>}
            {!!item.answer?.evidence_refs?.length && (
              <p className="cp-tabular">
                {copy("证据编号", "Evidence refs")} · {item.answer.evidence_refs.join(" · ")}
              </p>
            )}
            {item.provenance?.question_version && (
              <p className="cp-tabular">
                <code>{item.short_code}</code> · <code>{item.provenance.question_version}</code>
              </p>
            )}
            {foldRubricVersionIntoProvenance && rubric?.rubric_version && (
              <p className="cp-tabular">
                {copy("评分标准版本", "Rubric version")} · <code>{rubric.rubric_version}</code>
              </p>
            )}
          </details>
        )}
    </>
  );
}
