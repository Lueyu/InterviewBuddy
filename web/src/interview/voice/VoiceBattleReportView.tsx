import { Link, useInRouterContext } from "react-router-dom";
import type { VoiceBattleReport, VoiceCoachingPlanItem } from "./usePracticeSession";
import "./voice.css";

interface Props {
  report: VoiceBattleReport;
  english?: boolean;
  layout?: "modal" | "page";
  regenerating?: boolean;
  onRegenerate?: () => void;
  onStartCoach?: (href: string) => void;
  onCoachPrompt?: (prompt: string) => void;
}

const READINESS_LABELS: Record<string, { zh: string; en: string; tone: "pass" | "amber" | "seal" }> = {
  ready: { zh: "可冲击面试", en: "Interview Ready", tone: "pass" },
  almost_ready: { zh: "接近达标", en: "Almost Ready", tone: "amber" },
  needs_work: { zh: "需要补强", en: "Needs Focus", tone: "seal" },
  foundational: { zh: "夯实基础", en: "Build Foundations", tone: "seal" },
};

const VERDICT_LABELS: Record<string, { zh: string; en: string; tone: "pass" | "amber" | "seal" }> = {
  STRONG: { zh: "优势项", en: "Strong", tone: "pass" },
  PASS: { zh: "达标", en: "Pass", tone: "pass" },
  PARTIAL: { zh: "部分达标", en: "Partial", tone: "amber" },
  WEAK: { zh: "需补强", en: "Needs Work", tone: "seal" },
};

const DEGRADED_HINTS: Record<string, { zh: string; en: string }> = {
  missing_key: {
    zh: "尚未配置评估模型密钥，已保存练习记录。配置后可重新生成报告。",
    en: "No evaluation model configured yet. Your transcript is saved — configure a model to generate the full report.",
  },
  quota: {
    zh: "评估模型额度不足，已保存练习记录。检查额度或切换模型后可重新生成报告。",
    en: "Model quota exhausted. Check your model settings and regenerate the report.",
  },
  invalid_output: {
    zh: "模型返回的报告格式有误。已保留作答，未评分，也未同步记忆。可重新生成。",
    en: "The report format was invalid. Answers were saved without scoring or memory updates. Try again.",
  },
  truncated: {
    zh: "模型报告被截断。已保留作答，未评分，也未同步记忆。可重新生成。",
    en: "The report was cut short. Answers were saved without scoring or memory updates. Try again.",
  },
  invalid_evidence: {
    zh: "报告引用与作答原文不符，或关联了错误的题目。未评分，也未同步记忆。可重新生成。",
    en: "The report did not match your answers or questions. No score or memory changes. Try again.",
  },
  denied: {
    zh: "评估模型拒绝访问。请检查模型设置后重新生成。本场未评分，也未同步记忆。",
    en: "Access to the model was denied. No score or memory updates. Check settings and retry.",
  },
  upstream: {
    zh: "评估服务暂时不可用。已保留作答，未评分，也未同步记忆。请稍后重新生成。",
    en: "The evaluation service is unavailable. Answers were saved without scoring or memory updates. Try again later.",
  },
  no_answered_turns: {
    zh: "本场没有可供评估的作答，无法生成能力诊断报告。",
    en: "No answers were available for assessment.",
  },
};

function coachPrompt(report: VoiceBattleReport, english: boolean): string {
  const weakSkills = (report.skill_assessments ?? [])
    .filter((s) => s.verdict === "WEAK" || s.verdict === "PARTIAL")
    .map((s) => s.skill_name)
    .slice(0, 3);
  return english
    ? `Coach me step-by-step on my latest voice mock report${weakSkills.length ? ` focusing on ${weakSkills.join(", ")}` : ""}, connecting my study materials and real projects.`
    : `请结合我刚完成的口述练习报告${weakSkills.length ? `（优先补强：${weakSkills.join("、")}）` : ""}，调取我的知识库资料和项目档案，用通俗易懂的方式由浅入深一对一辅导我，直到我能流畅高分作答。`;
}

function scoreTone(score: number): "pass" | "amber" | "seal" {
  if (score >= 80) return "pass";
  if (score >= 60) return "amber";
  return "seal";
}

export function VoiceBattleReportView({
  report,
  english = false,
  layout = "modal",
  regenerating = false,
  onRegenerate,
  onStartCoach,
  onCoachPrompt,
}: Props) {
  const inRouter = useInRouterContext();
  const t = (zh: string, en: string) => (english ? en : zh);
  const isEvaluated = report.generation_mode === "llm" && typeof report.overall_score === "number";

  const confirmedAnswers = report.calibration_results?.map((q) => (
    <details key={q.order_no} className="vp-report-transcript-item">
      <summary>{q.title}</summary>
      {q.assisted && <small>{t("含提示或修改", "Assisted or edited")}</small>}
      <p>{q.transcript || t("未回答", "Unanswered")}</p>
    </details>
  ));

  if (!isEvaluated) {
    const reasonKey = String(report.degraded_reason || "");
    const degradedHint = DEGRADED_HINTS[reasonKey];
    return (
      <section className="vp-report vp-report--unscored" data-testid="voice-pod-battle-report">
        <h2>{t("练习已完成", "Practice complete")}</h2>
        <p className="vp-report-lead" role="status">
          {degradedHint
            ? t(degradedHint.zh, degradedHint.en)
            : t("本场为练习，未做独立测评，不更新能力画像。", "Practice only. No score or skills update.")}
        </p>
        <p className="vp-report-meta-line">
          {t("有效作答轮次", "Answered turns")} · {report.valid_answer_count ?? 0}
          {(report.calibration_results?.length ?? 0) > 0 &&
          (report.calibration_results?.length ?? 0) !== (report.valid_answer_count ?? 0)
            ? t(
                `（含开场与追问，已核对重点题 ${report.calibration_results?.length ?? 0} 题）`,
                ` (incl. opening/follow-ups; ${report.calibration_results?.length ?? 0} structured items confirmed)`,
              )
            : ""}
        </p>
        {confirmedAnswers}
        <div className="vp-report-recovery-actions">
          {onRegenerate && reasonKey !== "no_answered_turns" ? (
            <button
              type="button"
              className="vp-coach-cta"
              data-testid="voice-report-regenerate-btn"
              disabled={regenerating}
              onClick={onRegenerate}
            >
              {regenerating ? t("正在生成深度报告…", "Generating report…") : t("重新生成深度报告", "Generate full report")}
            </button>
          ) : null}
          {reasonKey === "missing_key" || reasonKey === "quota" || reasonKey === "denied" ? (
            inRouter ? (
              <Link className="vp-secondary-link" to="/settings?tab=models">
                {t("去配置评估模型 →", "Configure model →")}
              </Link>
            ) : (
              <a className="vp-secondary-link" href="/settings?tab=models">
                {t("去配置评估模型 →", "Configure model →")}
              </a>
            )
          ) : null}
        </div>
      </section>
    );
  }

  const readinessMeta = READINESS_LABELS[String(report.readiness_level || "needs_work")] ?? READINESS_LABELS.needs_work;
  const sync = report.agent_sync;
  const defaultPrompt = coachPrompt(report, english);

  const renderLink = (prompt: string, labelText: string, className: string, testId?: string, subject?: string) => {
    const aria = subject ? labelText + " " + subject : undefined;
    if (onCoachPrompt) {
      return (
        <button type="button" className={className} data-testid={testId} aria-label={aria} onClick={() => onCoachPrompt(prompt)}>
          {labelText}
        </button>
      );
    }
    const params = new URLSearchParams();
    if (report.exam_id) params.set("report", String(report.exam_id));
    params.set("prompt", prompt);
    const href = `/chat?${params.toString()}`;
    const handleClick = onStartCoach ? () => onStartCoach(href) : undefined;
    return inRouter ? (
      <Link className={className} to={href} data-testid={testId} aria-label={aria} onClick={handleClick}>
        {labelText}
      </Link>
    ) : (
      <a className={className} href={href} data-testid={testId} aria-label={aria} onClick={handleClick}>
        {labelText}
      </a>
    );
  };

  const renderPlanAction = (item: VoiceCoachingPlanItem, idx: number) => {
    const prompt = item.suggested_chat_prompt?.trim() || defaultPrompt;
    return (
      <li
        key={`${item.priority}-${idx}`}
        className="vp-plan-item is-clickable"
        onClick={(e) => {
          if ((e?.target as HTMLElement | null)?.closest?.("a, button")) return;
          if (onCoachPrompt) {
            onCoachPrompt(prompt);
            return;
          }
          e?.currentTarget?.querySelector?.<HTMLElement>("a, button")?.click?.();
        }}
      >
        <div className="vp-plan-head">
          <span className="vp-plan-num cp-tabular">{String(item.priority).padStart(2, "0")}</span>
          <strong>{item.title}</strong>
        </div>
        <p className="vp-plan-why">{item.why}</p>
        {item.linked_doc_titles && item.linked_doc_titles.length > 0 ? (
          <p className="vp-plan-docs">
            {t("参考资料：", "Materials: ")}
            {item.linked_doc_titles.join(" · ")}
          </p>
        ) : null}
        {renderLink(prompt, t("让 Agent 带我练这一项 →", "Drill this with Agent →"), "vp-inline-coach-btn", undefined, item.title)}
      </li>
    );
  };

  return (
    <section
      className={`vp-report vp-report--${layout}`}
      data-testid="voice-pod-battle-report"
      data-generation-mode="llm"
    >
      <div className="vp-report-main-col">
        <div className="vp-report-hero">
          <div className="vp-score-row">
            <span className="vp-score-num cp-tabular" data-testid="voice-report-score">
              {report.overall_score}
            </span>
            <span className="vp-score-denom cp-tabular">/ 100</span>
            <span className={`vp-pill is-${readinessMeta.tone}`} data-testid="voice-report-readiness">
              {t(readinessMeta.zh, readinessMeta.en)}
            </span>
          </div>
          {report.executive_summary ? (
            <p className="vp-report-summary" data-testid="voice-report-summary">
              {report.executive_summary}
            </p>
          ) : null}

          {sync?.synced ? (
            <div className="vp-sync-strip" data-testid="voice-report-agent-sync">
              <strong className="vp-sync-title">
                {t("✓ 已同步至专属 Agent 记忆与训练计划", "✓ Synced to your Agent memory & coaching plan")}
              </strong>
              <span className="vp-sync-meta">
                {t(
                  `写入 ${sync.memories_synced ?? 0} 条能力记忆 · 评估 ${sync.skills_evaluated ?? 0} 个能力域 · 关联 ${sync.rag_docs_linked ?? 0} 份知识库资料 · 绑定 ${sync.projects_linked ?? 0} 个项目 · 生成 ${sync.tasks_created ?? 0} 项演练`,
                  `${sync.memories_synced ?? 0} memories · ${sync.skills_evaluated ?? 0} skills · ${sync.rag_docs_linked ?? 0} RAG docs · ${sync.projects_linked ?? 0} projects · ${sync.tasks_created ?? 0} drills`,
                )}
              </span>
            </div>
          ) : null}
        </div>

        {(report.dimension_scores?.length ?? 0) > 0 ? (
          <div className="vp-report-block" data-testid="voice-report-dimensions">
            <h3 className="vp-report-heading">{t("能力维度拆解", "Dimension Breakdown")}</h3>
            <ul className="vp-dim-list">
              {report.dimension_scores!.map((dim) => {
                const tone = scoreTone(dim.score);
                return (
                  <li key={dim.key} className="vp-dim-row">
                    <div className="vp-dim-head">
                      <span className="vp-dim-label">{dim.label}</span>
                      <span className={`vp-dim-score cp-tabular is-${tone}`}>{dim.score} / 100</span>
                    </div>
                    <div className="vp-bar-track" aria-hidden="true">
                      <span className={`vp-bar-fill is-${tone}`} style={{ width: `${Math.max(0, Math.min(100, dim.score))}%` }} />
                    </div>
                    <p className="vp-dim-analysis">{dim.analysis}</p>
                    {dim.evidence_quote ? (
                      <blockquote className="vp-quote">“{dim.evidence_quote}”</blockquote>
                    ) : null}
                  </li>
                );
              })}
            </ul>
          </div>
        ) : null}

        {(report.skill_assessments?.length ?? 0) > 0 ? (
          <div className="vp-report-block" data-testid="voice-report-skills">
            <h3 className="vp-report-heading">{t("本次练习的能力反馈", "Skill feedback for this practice")}</h3>
            <ul className="vp-skill-list">
              {report.skill_assessments!.map((sk) => {
                const vm = VERDICT_LABELS[sk.verdict] ?? VERDICT_LABELS.PARTIAL;
                return (
                  <li key={sk.skill_key} className="vp-skill-row">
                    <div className="vp-skill-head">
                      <strong>{sk.skill_name}</strong>
                      <div className="vp-skill-badges">
                        <span className="vp-mono-lvl cp-tabular">{Number(sk.observed_level).toFixed(1)} / 5.0</span>
                        <span className={`vp-pill is-${vm.tone}`}>{t(vm.zh, vm.en)}</span>
                      </div>
                    </div>
                    {sk.gaps && sk.gaps.length > 0 ? (
                      <p className="vp-skill-gap">{t("薄弱点：", "Gaps: ")}{sk.gaps.join("；")}</p>
                    ) : null}
                    {sk.strengths && sk.strengths.length > 0 ? (
                      <p className="vp-skill-strength">{t("亮点：", "Strengths: ")}{sk.strengths.join("；")}</p>
                    ) : null}
                  </li>
                );
              })}
            </ul>
          </div>
        ) : null}

        {(report.question_reviews?.length ?? 0) > 0 ? (
          <div className="vp-report-block" data-testid="voice-report-questions">
            <h3 className="vp-report-heading">{t("逐题复盘与 90 秒参考话术", "Question-by-Question Review & 90s Scripts")}</h3>
            <div className="vp-q-list">
              {report.question_reviews!.map((qr, idx) => {
                const vm = VERDICT_LABELS[qr.verdict] ?? VERDICT_LABELS.PARTIAL;
                return (
                  <details key={`${qr.turn_index}-${idx}`} className="vp-q-card" open={idx === 0}>
                    <summary className="vp-q-summary">
                      <span className="vp-q-title">
                        Q{qr.turn_index} · {qr.question}
                      </span>
                      <span className={`vp-pill is-${vm.tone} cp-tabular`}>
                        {qr.score_10}/10 · {t(vm.zh, vm.en)}
                      </span>
                    </summary>
                    <div className="vp-q-body">
                      {qr.user_answer_summary ? (
                        <p className="vp-q-line">
                          <strong>{t("你的回答要点：", "Your answer: ")}</strong>
                          {qr.user_answer_summary}
                        </p>
                      ) : null}
                      {qr.missing_points && qr.missing_points.length > 0 ? (
                        <p className="vp-q-line is-gap">
                          <strong>{t("缺失关键点：", "Missing points: ")}</strong>
                          {qr.missing_points.join("；")}
                        </p>
                      ) : null}
                      {qr.interviewer_insight ? (
                        <p className="vp-q-line">
                          <strong>{t("面试官真实顾虑：", "Interviewer lens: ")}</strong>
                          {qr.interviewer_insight}
                        </p>
                      ) : null}
                      {qr.improved_answer_90s ? (
                        <div className="vp-script-box">
                          <span className="vp-script-label">
                            {t("90 秒高分改口示范（请核实其中的个人经历和数据）", "90s retake example (verify personal details and figures)")}
                          </span>
                          <p className="vp-script-text">{qr.improved_answer_90s}</p>
                        </div>
                      ) : null}
                    </div>
                  </details>
                );
              })}
            </div>
          </div>
        ) : null}
        {confirmedAnswers?.length ? (
          <div className="vp-report-block">
            <h3 className="vp-report-heading">{t("核对后的重点题作答", "Confirmed answers")}</h3>
            {confirmedAnswers}
          </div>
        ) : null}
      </div>

      <aside className="vp-report-side-col">
        {report.jd_match?.summary ? (
          <div className="vp-side-card" data-testid="voice-report-jd">
            <div className="vp-side-head">
              <h3>{t("目标岗位匹配度", "Target Role Fit")}</h3>
              {typeof report.jd_match.score_pct === "number" ? (
                <span className="vp-mono-lvl cp-tabular">{report.jd_match.score_pct}%</span>
              ) : null}
            </div>
            <p className="vp-side-copy">{report.jd_match.summary}</p>
            {(report.jd_match.gap_points?.length ?? 0) > 0 ? (
              <p className="vp-skill-gap">{t("优先补齐：", "Priority gaps: ")}{report.jd_match.gap_points!.join("；")}</p>
            ) : null}
          </div>
        ) : null}

        {((report.rag_references?.length ?? 0) > 0 || (report.project_alignment?.length ?? 0) > 0) ? (
          <div className="vp-side-card" data-testid="voice-report-rag-projects">
            <h3>{t("关联资料库与项目档案", "Connected RAG Materials & Projects")}</h3>
            {report.rag_references?.map((doc, idx) => {
              const docHref =
                typeof doc.doc_id === "number" && Number.isSafeInteger(doc.doc_id) && doc.doc_id > 0
                  ? `/library/materials?tab=docs&doc=${doc.doc_id}`
                  : "/library/materials?tab=docs";
              return (
                <div
                  key={`${doc.doc_id ?? "doc"}-${idx}`}
                  className="vp-rag-card is-clickable"
                  onClick={(e) => {
                    if ((e?.target as HTMLElement | null)?.closest?.("a, button")) return;
                    e?.currentTarget?.querySelector?.<HTMLElement>("a")?.click?.();
                  }}
                >
                  <strong className="vp-rag-title">{t("资料命中 · ", "RAG Doc · ")}{doc.title}</strong>
                  {doc.snippet ? <p className="vp-rag-snippet">{doc.snippet}</p> : null}
                  {inRouter ? (
                    <Link className="vp-inline-link" to={docHref}>
                      {t("打开知识库复习 →", "Open knowledge base →")}
                    </Link>
                  ) : (
                    <a className="vp-inline-link" href={docHref}>
                      {t("打开知识库复习 →", "Open knowledge base →")}
                    </a>
                  )}
                </div>
              );
            })}
            {report.project_alignment?.map((proj, idx) => (
              <div key={`${proj.id ?? idx}`} className="vp-proj-chip">
                <strong>{t("关联项目 · ", "Project · ")}{proj.name}</strong>
                {proj.weak_point ? <p>{t("待补强防线：", "Defense focus: ")}{proj.weak_point}</p> : null}
              </div>
            ))}
          </div>
        ) : null}

        {(report.delivery_feedback?.length ?? 0) > 0 ? (
          <div className="vp-side-card" data-testid="voice-report-delivery">
            <h3>{t("口述表达习惯提醒", "Delivery Habits")}</h3>
            <ul className="vp-delivery-list">
              {report.delivery_feedback!.map((df, i) => (
                <li key={i}>
                  <strong>{df.issue}</strong>
                  {df.quote ? <span className="vp-delivery-quote">「{df.quote}」</span> : null}
                  <p>{df.fix}</p>
                </li>
              ))}
            </ul>
          </div>
        ) : null}

        {(report.coaching_plan?.length ?? 0) > 0 ? (
          <div className="vp-side-card" data-testid="voice-report-plan">
            <h3>{t("专属 Agent 进阶辅导计划", "Step-by-Step Coaching Plan")}</h3>
            <ul className="vp-plan-list">
              {report.coaching_plan!.map(renderPlanAction)}
            </ul>
          </div>
        ) : null}

        <div className="vp-cta-stack">
          {renderLink(
            defaultPrompt,
            t("和 Agent 复盘薄弱项 →", "Coach my weak spots with Agent →"),
            "vp-coach-cta",
            "voice-report-open-coach-btn",
          )}
          <div className="vp-cta-subrow">
            {inRouter ? (
              <Link className="vp-secondary-link" to="/twin">
                {t("查看数字分身档案", "View Digital Twin")}
              </Link>
            ) : (
              <a className="vp-secondary-link" href="/twin">
                {t("查看数字分身档案", "View Digital Twin")}
              </a>
            )}
            {onRegenerate ? (
              <button
                type="button"
                className="vp-quiet-btn"
                disabled={regenerating}
                onClick={onRegenerate}
              >
                {regenerating ? t("重新生成中…", "Regenerating…") : t("重新评估", "Re-evaluate")}
              </button>
            ) : null}
          </div>
          {report.model_id ? (
            <p className="vp-cost-footnote" data-testid="voice-pod-cost-summary">
              {report.model_id}
              {report.tokens_used != null && report.tokens_used > 0
                ? ` · ${report.tokens_used}\u00a0tokens`
                : t(" · 用量未知", " · Usage unavailable")}
            </p>
          ) : null}
        </div>
      </aside>
    </section>
  );
}
