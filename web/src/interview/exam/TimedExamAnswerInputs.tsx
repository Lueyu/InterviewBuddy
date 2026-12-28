import type { MutableRefObject } from "react";
import type { StructuredExamAnswer } from "../../api/client";
import type { ExamDraftValue } from "../../lib/coreLoop";
import { Icon } from "../kit/Icon";
import { Keycap } from "../kit/TactileControls";
import { triggerTactile } from "../kit/tactileFeedback";
import { HoldToTalkButton } from "../voice/HoldToTalkButton";
import { parseBlankSegments, type Attempt, type CanonicalQuestionFormat } from "./examState";
import type { CopyFn } from "./useTimedExamSandbox";

const CASE_FRAMEWORKS: readonly {
  id: string;
  zh: string;
  en: string;
  sections: readonly { key: string; zh: string; en: string; phZh: string; phEn: string }[];
}[] = [
  {
    id: "mece_case",
    zh: "MECE 商业拆解",
    en: "MECE Case",
    sections: [
      {
        key: "diagnosis",
        zh: "01 · 核心问题界定与关键假设",
        en: "01 · Problem Framing & Key Hypotheses",
        phZh: "明确业务目标、核心矛盾、边界条件与待验证假设…",
        phEn: "Define objective, core bottleneck, constraints & key hypotheses…",
      },
      {
        key: "analysis",
        zh: "02 · 多维拆解与数据/逻辑推演",
        en: "02 · Structured Breakdown & Sizing",
        phZh: "按客群、漏斗、成本收益或竞争格局进行互不重叠的拆解推演…",
        phEn: "Break down mutually exclusive drivers with quantitative reasoning…",
      },
      {
        key: "proposal",
        zh: "03 · 分阶段落地方案、风险与验收指标",
        en: "03 · Action Plan, Risks & Success Metrics",
        phZh: "给出短中长期落地动作、资源权衡、护栏风险与北极星验收指标…",
        phEn: "Propose phased actions, trade-offs, guardrails & North Star metrics…",
      },
    ],
  },
  {
    id: "policy_action",
    zh: "问题-原因-对策（申论/综合）",
    en: "Issue-Cause-Policy",
    sections: [
      {
        key: "diagnosis",
        zh: "01 · 现象概括与本质定性",
        en: "01 · Situation Summary & Core Nature",
        phZh: "紧扣材料提炼核心问题、涉及主体与现实意义…",
        phEn: "Summarize core issues, stakeholders & policy significance…",
      },
      {
        key: "analysis",
        zh: "02 · 多维成因与机制剖析",
        en: "02 · Root-Cause & Institutional Analysis",
        phZh: "从制度机制、资源配置、协同执行等维度剖析深层原因…",
        phEn: "Analyze institutional, resource & coordination root causes…",
      },
      {
        key: "proposal",
        zh: "03 · 针对性对策与长效保障",
        en: "03 · Actionable Countermeasures & Safeguards",
        phZh: "提出主体明确、权责清晰、可闭环督办的具体举措与长效机制…",
        phEn: "Provide concrete, accountable measures and long-term safeguards…",
      },
    ],
  },
  {
    id: "star_retro",
    zh: "STAR 实战方案推演",
    en: "STAR Proposal",
    sections: [
      {
        key: "diagnosis",
        zh: "01 · 情境挑战与目标约束 (S/T)",
        en: "01 · Situation & Target Constraints (S/T)",
        phZh: "界定业务背景、资源时限约束与必须达成的量化目标…",
        phEn: "Define context, resource/time constraints & measurable target…",
      },
      {
        key: "analysis",
        zh: "02 · 关键决策与推进策略 (A)",
        en: "02 · Key Decisions & Execution Strategy (A)",
        phZh: "阐述方案选型取舍、跨部门协同动作与关键卡点突破…",
        phEn: "Detail trade-offs, cross-team alignment & bottleneck resolution…",
      },
      {
        key: "proposal",
        zh: "03 · 预期结果与复盘沉淀 (R)",
        en: "03 · Expected Outcomes & Guardrails (R)",
        phZh: "量化预期业务产出、风险预案与可复用的方法论沉淀…",
        phEn: "Quantify expected impact, fallback plans & reusable takeaways…",
      },
    ],
  },
];

export function TimedExamAnswerInputs({
  attemptId,
  order,
  index,
  question,
  fmt,
  entryValue,
  multiSelected,
  disabled,
  english,
  canCodeIde,
  blankInputRefs,
  onEdit,
  onToggleMultiOption,
  copy,
}: {
  attemptId: number;
  order: number;
  index: number;
  question: Attempt["questions"][number];
  fmt: CanonicalQuestionFormat;
  entryValue: ExamDraftValue | undefined;
  multiSelected: number[];
  disabled: boolean;
  english: boolean;
  canCodeIde: boolean;
  blankInputRefs: MutableRefObject<Map<string, HTMLInputElement>>;
  onEdit: (index: number, value: ExamDraftValue) => void;
  onToggleMultiOption: (optionIndex: number) => void;
  copy: CopyFn;
}) {
  const blankSegments =
    fmt === "fill_blank" ? parseBlankSegments(question.title, question.blanks_count ?? 1) : [];
  const slotCount = blankSegments.filter((seg) => seg.kind === "blank").length;
  const blanksValues =
    entryValue && typeof entryValue === "object" && Array.isArray(entryValue.blanks)
      ? entryValue.blanks
      : [];
  const spotBugVal: StructuredExamAnswer =
    entryValue && typeof entryValue === "object"
      ? entryValue
      : { choice_index: null, reason: typeof entryValue === "string" ? entryValue : "" };

  return (
    <>
      {fmt === "fill_blank" ? (
        <div className="cp-blank-sentence" id="ia-exam-question-title">
          {(() => {
            let renderedBlankOrdinal = 0;
            return blankSegments.map((seg, sIdx) => {
              if (seg.kind === "text") {
                return <span key={`${order}-t-${sIdx}`}>{seg.text}</span>;
              }
              const ordinal = renderedBlankOrdinal++;
              const refKey = `${order}:${ordinal}`;
              return (
                <input
                  key={`${order}-b-${sIdx}-${seg.index}`}
                  ref={(el) => {
                    if (el) {
                      blankInputRefs.current.set(refKey, el);
                    } else {
                      blankInputRefs.current.delete(refKey);
                    }
                  }}
                  type="text"
                  enterKeyHint={ordinal + 1 < slotCount ? "next" : "done"}
                  className={`cp-blank-slot${(blanksValues[seg.index] ?? "").trim() ? " is-filled" : ""}`}
                  aria-label={copy(`第 ${seg.index + 1} 空`, `Blank ${seg.index + 1}`)}
                  placeholder={copy(`第 ${seg.index + 1} 空…`, `Slot ${seg.index + 1}…`)}
                  disabled={disabled}
                  value={blanksValues[seg.index] ?? ""}
                  onChange={(event) => {
                    const count = Math.max(
                      question.blanks_count ?? 1,
                      seg.index + 1,
                      blanksValues.length,
                    );
                    const next = Array.from({ length: count }, (_, idx) =>
                      idx === seg.index ? event.target.value : String(blanksValues[idx] ?? ""),
                    );
                    onEdit(index, { blanks: next });
                  }}
                  onKeyDown={(event) => {
                    if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
                    if ((event.key === "Tab" || event.key === "Enter") && !event.shiftKey) {
                      const nextInput = blankInputRefs.current.get(`${order}:${ordinal + 1}`);
                      if (nextInput) {
                        event.preventDefault();
                        triggerTactile("tick");
                        nextInput.focus();
                      } else if (event.key === "Enter") {
                        event.preventDefault();
                        event.currentTarget.blur();
                      }
                    }
                  }}
                />
              );
            });
          })()}
        </div>
      ) : (
        <h2 id="ia-exam-question-title" className="cp-exam-q-title">
          {question.order_no}. {question.title}
        </h2>
      )}

      {question.code_snippet ? (
        fmt === "case_proposal" ? (
          <div
            className="cp-case-exhibit"
            role="region"
            aria-label={copy("案例背景材料", "Case exhibit")}
          >
            <span className="cp-case-exhibit-tag">
              {copy("案例背景与已知条件", "Case Exhibit & Given Facts")}
            </span>
            <p className="cp-case-exhibit-body">{question.code_snippet}</p>
          </div>
        ) : (
          <pre className="cp-exam-snippet">
            <code>{question.code_snippet}</code>
          </pre>
        )
      ) : null}

      <fieldset
        className="cp-exam-answer-fieldset"
        aria-labelledby="ia-exam-question-title"
        disabled={disabled}
      >
        {fmt === "single_choice" && (
          <div className="cp-exam-options">
            {question.options?.map((option, optIdx) => {
              const selected = entryValue === optIdx;
              return (
                <label
                  key={optIdx}
                  className={`cp-exam-option${selected ? " is-selected" : ""}`}
                >
                  <input
                    type="radio"
                    name={`ia-exam-answer-${order}`}
                    checked={selected}
                    onChange={() => {
                      triggerTactile("tick");
                      onEdit(index, optIdx);
                    }}
                  />
                  <span className="cp-exam-option-radio" aria-hidden="true" />
                  <Keycap>
                    {optIdx < 26 ? String.fromCharCode(65 + optIdx) : optIdx + 1}
                  </Keycap>
                  <span className="cp-exam-option-text">{option}</span>
                </label>
              );
            })}
          </div>
        )}

        {fmt === "multi_choice" && (
          <div className="cp-exam-options">
            {question.options?.map((option, optIdx) => {
              const checked = multiSelected.includes(optIdx);
              return (
                <label
                  key={optIdx}
                  className={`cp-exam-option is-multi${checked ? " is-selected" : ""}`}
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={() => onToggleMultiOption(optIdx)}
                  />
                  <span
                    className={`cp-exam-option-box${checked ? " is-checked" : ""}`}
                    aria-hidden="true"
                  >
                    {checked ? <Icon name="check" size={12} /> : null}
                  </span>
                  <Keycap>
                    {optIdx < 26 ? String.fromCharCode(65 + optIdx) : optIdx + 1}
                  </Keycap>
                  <span className="cp-exam-option-text">{option}</span>
                </label>
              );
            })}
          </div>
        )}

        {fmt === "spot_bug" && (
          <div className="cp-spot-bug-wrap">
            {question.options && question.options.length > 0 && (
              <div className="cp-exam-options">
                {question.options.map((option, optIdx) => {
                  const selected = spotBugVal.choice_index === optIdx;
                  return (
                    <label
                      key={optIdx}
                      className={`cp-exam-option${selected ? " is-selected" : ""}`}
                    >
                      <input
                        type="radio"
                        name={`ia-exam-spot-${order}`}
                        checked={selected}
                        onChange={() => {
                          triggerTactile("tick");
                          onEdit(index, {
                            choice_index: optIdx,
                            reason: spotBugVal.reason ?? "",
                          });
                        }}
                      />
                      <span className="cp-exam-option-radio" aria-hidden="true" />
                      <Keycap>
                        {optIdx < 26 ? String.fromCharCode(65 + optIdx) : optIdx + 1}
                      </Keycap>
                      <span className="cp-exam-option-text">{option}</span>
                    </label>
                  );
                })}
              </div>
            )}
            <div className="cp-exam-voice-row">
              <span>{copy("根因与修复说明", "Root cause & fix")}</span>
              <HoldToTalkButton
                key={`${attemptId}-${order}`}
                variant="compact"
                english={english}
                disabled={disabled}
                testId="exam-spotbug-voice-btn"
                onTranscript={(spoken) => {
                  const prev = spotBugVal.reason ?? "";
                  const sep = prev && !prev.endsWith(" ") ? " " : "";
                  onEdit(index, {
                    choice_index: spotBugVal.choice_index ?? null,
                    reason: `${prev}${sep}${spoken}`,
                  });
                }}
              />
            </div>
            <textarea
              rows={4}
              maxLength={10000}
              className="cp-exam-textarea"
              aria-label={copy("简述根因与修复方案", "Explain root cause and fix")}
              placeholder={copy(
                "简述触发根因及生产修复方案…",
                "Briefly explain the root cause and fix…",
              )}
              value={spotBugVal.reason ?? ""}
              onChange={(event) =>
                onEdit(index, {
                  choice_index: spotBugVal.choice_index ?? null,
                  reason: event.target.value,
                })
              }
            />
          </div>
        )}

        {fmt === "case_proposal" &&
          (() => {
            const curObj =
              entryValue && typeof entryValue === "object" && Array.isArray(entryValue.sections)
                ? entryValue
                : null;
            const activeFwId = curObj?.framework ?? "mece_case";
            const activeFw = CASE_FRAMEWORKS.find((f) => f.id === activeFwId) ?? CASE_FRAMEWORKS[0];
            const curSections = activeFw.sections.map((tpl, sIdx) => {
              const matched =
                curObj?.sections?.find((s: { key?: string; body?: string }) => s.key === tpl.key) ??
                curObj?.sections?.[sIdx];
              return {
                key: tpl.key,
                title: copy(tpl.zh, tpl.en),
                body:
                  matched?.body ??
                  (sIdx === 0 && typeof entryValue === "string" ? entryValue : ""),
                placeholder: copy(tpl.phZh, tpl.phEn),
              };
            });

            const selectFramework = (fwId: string) => {
              const nextFw = CASE_FRAMEWORKS.find((f) => f.id === fwId) ?? CASE_FRAMEWORKS[0];
              onEdit(index, {
                framework: nextFw.id,
                sections: nextFw.sections.map((tpl, sIdx) => ({
                  key: tpl.key,
                  title: copy(tpl.zh, tpl.en),
                  body: curSections[sIdx]?.body ?? "",
                })),
              });
            };

            const updateSectionBody = (secIdx: number, nextBody: string) => {
              onEdit(index, {
                framework: activeFw.id,
                sections: curSections.map((sec, i) => ({
                  key: sec.key,
                  title: sec.title,
                  body: i === secIdx ? nextBody : sec.body,
                })),
              });
            };

            return (
              <div className="cp-case-studio" data-testid="cp-case-proposal-studio">
                <div className="cp-case-toolbar">
                  <span className="cp-case-toolbar-label">
                    {copy("作答结构模板：", "Structure template:")}
                  </span>
                  <div
                    className="cp-case-fw-pills"
                    role="tablist"
                    aria-label={copy("案例结构框架", "Case frameworks")}
                  >
                    {CASE_FRAMEWORKS.map((fw) => (
                      <button
                        key={fw.id}
                        type="button"
                        role="tab"
                        aria-selected={activeFw.id === fw.id}
                        className={`cp-case-fw-pill${activeFw.id === fw.id ? " is-active" : ""}`}
                        onClick={() => selectFramework(fw.id)}
                      >
                        {copy(fw.zh, fw.en)}
                      </button>
                    ))}
                  </div>
                </div>
                <div className="cp-case-sections">
                  {curSections.map((sec, secIdx) => (
                    <div key={sec.key} className="cp-case-section-card">
                      <label
                        className="cp-case-section-label"
                        htmlFor={`cp-case-sec-${order}-${sec.key}`}
                      >
                        <span>{sec.title}</span>
                        <small className="cp-tabular">
                          {sec.body.length} {copy("字", "chars")}
                        </small>
                      </label>
                      <textarea
                        id={`cp-case-sec-${order}-${sec.key}`}
                        rows={4}
                        maxLength={10000}
                        className="cp-exam-textarea cp-case-textarea"
                        aria-label={sec.title}
                        placeholder={sec.placeholder}
                        value={sec.body}
                        onChange={(e) => updateSectionBody(secIdx, e.target.value)}
                      />
                    </div>
                  ))}
                </div>
              </div>
            );
          })()}

        {fmt === "open" && (
          <div className="cp-exam-open-wrap">
            <div className="cp-exam-voice-row">
              <span>{copy("结构化作答", "Structured answer")}</span>
              <HoldToTalkButton
                key={`${attemptId}-${order}`}
                variant="compact"
                english={english}
                disabled={disabled}
                testId="exam-open-voice-btn"
                onTranscript={(spoken) => {
                  const prev = typeof entryValue === "string" ? entryValue : "";
                  const sep = prev && !prev.endsWith(" ") ? " " : "";
                  onEdit(index, `${prev}${sep}${spoken}`);
                }}
              />
            </div>
            <textarea
              rows={8}
              maxLength={30000}
              className="cp-exam-textarea"
              spellCheck={true}
              aria-label={copy("我的答案", "My answer")}
              placeholder={
                canCodeIde
                  ? copy(
                      "在此清晰阐述你的架构思路、取舍与边界处理…",
                      "Write your structured technical answer here…",
                    )
                  : copy(
                      "请按「结论先行 → MECE 拆解 → 定量测算 → 风险与落地」结构化作答…",
                      "Structure your answer: Recommendation → MECE breakdown → Sizing → Risks & Next steps…",
                    )
              }
              value={typeof entryValue === "string" ? entryValue : ""}
              onChange={(event) => onEdit(index, event.target.value)}
            />
          </div>
        )}
      </fieldset>
    </>
  );
}
