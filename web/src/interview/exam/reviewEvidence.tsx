import { sanitizeReviewAnswer } from "../../lib/sanitizeReviewAnswer";
import { CodeDiffView } from "./CodeDiffView";
import type { ExamReviewAskPayload } from "./ExamReviewPane";
import { canonicalFormat, type Report, type useCopy } from "./examState";
import { formatSubmittedDisplay, type ReviewQuestion } from "./reviewScoring";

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
  const showReference = graded && report.status === "COMPLETED";
  const observation = showReference
    ? report.observations?.find((o) => o.order_no === item.order_no)
    : undefined;
  const correctSingle =
    item.correct_choice_index == null ? undefined : item.options?.[item.correct_choice_index];
  const correctMulti = item.correct_choice_indices
    ?.map((i) => `${String.fromCharCode(65 + i)}. ${item.options?.[i] ?? ""}`)
    .join("；");
  const hitTitles = (fb?.hit_points ?? [])
    .map((p) => (typeof p === "string" ? p : p.title))
    .filter(Boolean);
  const missedTitles = (fb?.missed_points ?? [])
    .map((p) => (typeof p === "string" ? p : p.title))
    .filter(Boolean);
  const frozenTitles = rubric?.criteria?.map((c) => c.title).filter(Boolean) ?? [];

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
          <div className="cp-accordion-block">
            <h4>{copy("我的原答", "My original answer")}</h4>
            <p className="ia-exam-original">
              {original.trim() ? original : copy("本题未作答。", "This question was unanswered.")}
            </p>
          </div>
          {showReference && (
            <div className="cp-accordion-block">
              <h4>{copy("标准答案对比", "Reference answer")}</h4>
              {correctSingle && (
                <p>
                  {copy("正确选项", "Correct option")} · {correctSingle}
                </p>
              )}
              {correctMulti && (
                <p>
                  {copy("正确选项集合", "Correct options")} · {correctMulti}
                </p>
              )}
              {item.correct_blanks && item.correct_blanks.length > 0 && (
                <ul>
                  {item.correct_blanks.map((slot, idx) => (
                    <li key={idx}>
                      <strong>{slot.label || copy(`空位 ${idx + 1}`, `Slot ${idx + 1}`)}</strong>:{" "}
                      {slot.accepted_keywords.join(" / ")}
                    </li>
                  ))}
                </ul>
              )}
              {item.reference_answer ? (
                <div
                  className="ia-exam-answer-html"
                  dangerouslySetInnerHTML={{ __html: storedReference(item.reference_answer) }}
                />
              ) : (
                !correctSingle &&
                !correctMulti &&
                !item.correct_blanks?.length && (
                  <p>{copy("此题暂无已保存的参考答案。", "No saved reference answer.")}</p>
                )
              )}
            </div>
          )}
        </>
      )}

      {(rubric || !graded) && (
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
              <p>{copy("暂无可核对的评分标准。", "No saved rubric available.")}</p>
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

      {graded && !fb?.criterion_scores?.length && report.status === "COMPLETED" && (
        <p>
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
                      {criterion.score} / {criterion.max_score}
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
                                  `考试 #${examId} 第 ${item.order_no} 题「${cTitle}」已得满分，请换一个情境，追问我这个评分项的适用边界。`,
                                  `I received full credit for "${cTitle}" in exam #${examId} Q${item.order_no}. Test its limits in a different scenario.`,
                                )
                              : copy(
                                  `针对考试 #${examId} 第 ${item.order_no} 题的评分项「${cTitle}」（当前得分 ${criterion.score}/${criterion.max_score}），请单独拆解我为什么没拿满分，以及怎么写/答才能拿满？`,
                                  `For exam #${examId} Q${item.order_no}, rubric criterion "${cTitle}" (${criterion.score}/${criterion.max_score}): break down exactly what I missed and how to achieve full marks.`,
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
          item.provenance?.question_version) && (
          <details className="cp-accordion-provenance">
            <summary>{copy("冻结版本与证据溯源", "Frozen version & provenance")}</summary>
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
          </details>
        )}
    </>
  );
}
