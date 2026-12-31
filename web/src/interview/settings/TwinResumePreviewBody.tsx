import { Link, useInRouterContext } from "react-router-dom";
import type {
  ResumeExperienceItem,
  ResumeParsePreviewResponse,
  ResumeProjectDraftItem,
} from "./twinTypes";

interface TwinResumePreviewBodyProps {
  preview: ResumeParsePreviewResponse;
  draftProjects: ResumeProjectDraftItem[];
  setDraftProjects: React.Dispatch<React.SetStateAction<ResumeProjectDraftItem[]>>;
  draftExperiences: ResumeExperienceItem[];
  setDraftExperiences: React.Dispatch<React.SetStateAction<ResumeExperienceItem[]>>;
  applyTargetFocus: boolean;
  setApplyTargetFocus: (next: boolean) => void;
  errorMsg: string | null;
  isEn: boolean;
  onClose: () => void;
}

export function TwinResumePreviewBody({
  preview,
  draftProjects,
  setDraftProjects,
  draftExperiences,
  setDraftExperiences,
  applyTargetFocus,
  setApplyTargetFocus,
  errorMsg,
  isEn,
  onClose,
}: TwinResumePreviewBodyProps) {
  const inRouter = useInRouterContext();
  const activeProjectCount = draftProjects.filter(
    (p) => p.selected !== false && p.action !== "skip",
  ).length;

  const degradedReason = preview.degraded_reason || "";
  const isNoCredentials =
    !degradedReason ||
    degradedReason === "NO_ACTIVE_LLM_CREDENTIALS" ||
    degradedReason === "LLM_SHARING_DISABLED";
  const degradedTitle =
    degradedReason === "EXTERNAL_MODEL_NOT_GRANTED"
      ? isEn
        ? "Offline basic excerpt (AI parsing turned off)"
        : "当前为离线规则摘录（未开启 AI 拆解）"
      : isNoCredentials
        ? isEn
          ? "No active model connected — offline excerpt fallback"
          : "未连接可用模型，当前为离线规则摘录"
        : degradedReason === "OUTPUT_TRUNCATED"
          ? isEn
            ? `Model output truncated (${preview.model_id || "LLM"}) — offline excerpt fallback`
            : `模型输出达到上限被截断（${preview.model_id || "当前模型"}），已回退为离线基础摘录`
          : degradedReason === "LLM_TIMEOUT"
            ? isEn
              ? `Model request timed out (${preview.model_id || "LLM"}) — offline excerpt fallback`
              : `模型解析超时（${preview.model_id || "当前模型"}），已回退为离线基础摘录`
            : degradedReason === "SCHEMA_VALIDATION_FAILED"
              ? isEn
                ? `Structured output validation failed (${preview.model_id || "LLM"})`
                : `模型返回的结构化格式未通过校验（${preview.model_id || "当前模型"}），已回退为离线摘录`
              : isEn
                ? `Model parsing failed (${degradedReason}) — offline excerpt fallback`
                : `模型拆解失败（${preview.model_id ? `${preview.model_id} · ` : ""}${degradedReason}），已回退为离线摘录`;
  const degradedLead =
    isNoCredentials || degradedReason === "EXTERNAL_MODEL_NOT_GRANTED"
      ? isEn
        ? "Offline rules cannot reliably split multi-column resumes into individual projects. Configure a model to re-parse, or save this sanitized text snapshot."
        : "离线规则无法精确拆分多栏/复杂排版中的多段项目与指标，建议开启/配置模型后重新拆解，或仅保存以下脱敏基础快照。"
      : isEn
        ? "Your model is connected, but this parse did not complete structured extraction. Return to the previous step to retry, switch to a model with higher output capacity, or save this sanitized text snapshot."
        : "当前模型已连通，但本次结构化拆解未能完整返回（长简历或开启深度思考会消耗较多输出额度）。可点下方「返回重选」重试或更换模型，也可先保存下方脱敏摘录。";

  return (
    <div data-testid="twin-intake-preview" style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      {preview.degraded ? (
        <div className="ib-ri-alert is-amber" data-testid="twin-intake-degraded-alert">
          <div className="ib-ri-alert-head">
            <span className="ib-ri-alert-title">{degradedTitle}</span>
            {degradedReason !== "EXTERNAL_MODEL_NOT_GRANTED" ? (
              inRouter ? (
                <Link className="ib-ri-btn" to="/settings?tab=models" onClick={onClose}>
                  {isEn ? "Model settings →" : "检查模型配置 →"}
                </Link>
              ) : (
                <a className="ib-ri-btn" href="/settings?tab=models">
                  {isEn ? "Model settings →" : "检查模型配置 →"}
                </a>
              )
            ) : null}
          </div>
          <p className="ib-ri-lead">{degradedLead}</p>
        </div>
      ) : (
        <div className="ib-ri-summary-bar">
          <span className="ib-ri-summary-counts cp-tabular">
            {isEn
              ? `Parsed: ${preview.education.length} edu · ${draftExperiences.length} exp · ${draftProjects.length} projects · ${preview.honors.length} honors`
              : `已识别：${preview.education.length} 学历 · ${draftExperiences.length} 经历 · ${draftProjects.length} 项目 · ${preview.honors.length} 荣誉`}
          </span>
          <span className="ib-ri-quiet-tag">
            {preview.redacted_contacts
              ? isEn ? "AI Structured · Redacted" : "AI 结构化拆解 · 已脱敏"
              : isEn ? "AI Structured" : "AI 结构化拆解"}
          </span>
        </div>
      )}

      {/* Candidate Core Snapshot */}
      <div className="ib-ri-card">
        <div className="ib-ri-diff-top">
          <strong style={{ fontSize: 14 }}>
            {[preview.candidate.name, preview.candidate.current_role, preview.candidate.current_company]
              .filter(Boolean)
              .join(" · ") || preview.source_filename}
          </strong>
          {preview.candidate.years_summary ? (
            <span className="ib-ri-file-size">{preview.candidate.years_summary}</span>
          ) : null}
        </div>
        {preview.education.length > 0 ? (
          <p className="ib-ri-lead" style={{ fontSize: 12.5 }}>
            {isEn ? "Education: " : "学历："}
            {preview.education
              .map((e) => [e.school, e.degree, e.major, e.gpa_or_notes].filter(Boolean).join(" "))
              .join(" · ")}
          </p>
        ) : null}
        {(preview.candidate.skills?.length ?? 0) > 0 ? (
          <p className="ib-ri-drop-meta" style={{ fontFamily: "var(--font-sans)", lineHeight: 1.5 }}>
            {isEn ? "Skills: " : "技能："}
            {(preview.candidate.skills ?? []).slice(0, 14).join(" · ")}
          </p>
        ) : null}
        {preview.candidate.target_role_suggestion ? (
          <label className="ib-ri-check-label" style={{ marginTop: 4 }}>
            <input
              type="checkbox"
              checked={applyTargetFocus}
              onChange={(e) => setApplyTargetFocus(e.target.checked)}
            />
            <span className="ib-ri-check-sub" style={{ marginTop: 0, color: "var(--text-secondary)" }}>
              {isEn
                ? `Also update target role to "${preview.candidate.target_role_suggestion}"`
                : `同步更新工作区目标方向为「${preview.candidate.target_role_suggestion}${
                    preview.candidate.target_level_suggestion
                      ? ` · ${preview.candidate.target_level_suggestion}`
                      : ""
                  }」`}
            </span>
          </label>
        ) : null}
      </div>

      {preview.degraded && preview.raw_excerpt ? (
        <div className="ib-ri-card">
          <strong style={{ fontSize: 12.5 }}>
            {isEn
              ? `Extracted sanitized text (${preview.extracted_chars} chars)`
              : `提取到的脱敏纯文本摘要（${preview.extracted_chars} 字 · 将保存为简历基础快照）`}
          </strong>
          <p className="ib-ri-lead" style={{ whiteSpace: "pre-wrap", fontSize: 12 }}>
            {preview.raw_excerpt.slice(0, 800)}
            {preview.raw_excerpt.length > 800 ? "…" : ""}
          </p>
        </div>
      ) : null}

      {/* Extracted Projects with Smart Deduplication */}
      {draftProjects.length > 0 ? (
        <section>
          <div className="ib-ri-sec-head">
            <h3 className="ib-ri-sec-title">
              {isEn
                ? `Extracted Projects (${activeProjectCount}/${draftProjects.length})`
                : `拆出的项目底牌（已选 ${activeProjectCount} / ${draftProjects.length}）`}
            </h3>
            <span className="ib-ri-sec-hint">
              {isEn ? "Auto-matched for deduplication" : "与现有项目自动比对去重"}
            </span>
          </div>
          <div className="ib-ri-diff-list" data-testid="twin-intake-project-list">
            {draftProjects.map((proj, idx) => {
              const isMerge = proj.action === "merge" && Boolean(proj.target_project_id);
              const selectVal =
                proj.action === "skip" || proj.selected === false
                  ? "skip"
                  : isMerge
                    ? `merge:${proj.target_project_id}`
                    : "create";
              return (
                <div key={`${proj.name}-${idx}`} className="ib-ri-diff-row">
                  <div className="ib-ri-diff-top">
                    <label className="ib-ri-diff-name">
                      <input
                        type="checkbox"
                        checked={proj.selected !== false && proj.action !== "skip"}
                        onChange={(e) => {
                          const checked = e.target.checked;
                          setDraftProjects((prev) =>
                            prev.map((it, i) =>
                              i === idx
                                ? {
                                    ...it,
                                    selected: checked,
                                    action: checked ? (it.target_project_id ? "merge" : "create") : "skip",
                                  }
                                : it,
                            ),
                          );
                        }}
                      />
                      <span>
                        {proj.name}
                        {proj.status_label ? ` · ${proj.status_label}` : ""}
                      </span>
                    </label>
                    <select
                      aria-label={`${proj.name} action`}
                      className={`ib-ri-action-select${isMerge ? " is-merge" : ""}`}
                      value={selectVal}
                      onChange={(e) => {
                        const v = e.target.value;
                        setDraftProjects((prev) =>
                          prev.map((it, i) => {
                            if (i !== idx) return it;
                            if (v === "skip") return { ...it, selected: false, action: "skip" };
                            if (v === "create") {
                              return { ...it, selected: true, action: "create", target_project_id: null };
                            }
                            const pid = Number(v.replace("merge:", ""));
                            return { ...it, selected: true, action: "merge", target_project_id: pid };
                          }),
                        );
                      }}
                    >
                      <option value="create">{isEn ? "Create new card" : "新建项目底牌"}</option>
                      {(preview.existing_projects ?? []).map((ep) => (
                        <option key={ep.id} value={`merge:${ep.id}`}>
                          {isEn ? `Merge into ${ep.name}` : `合并到「${ep.name}」`}
                        </option>
                      ))}
                      <option value="skip">{isEn ? "Skip" : "暂不入项目库"}</option>
                    </select>
                  </div>
                  <p className="ib-ri-diff-desc">{proj.outcomes || proj.summary}</p>
                </div>
              );
            })}
          </div>
        </section>
      ) : null}

      {/* Experience Timeline with Opt-in Project Promotion */}
      {draftExperiences.length > 0 ? (
        <section>
          <div className="ib-ri-sec-head">
            <h3 className="ib-ri-sec-title">
              {isEn ? "Work & Internship Timeline" : "工作与实习时间线（入简历快照与 RAG）"}
            </h3>
            <span className="ib-ri-sec-hint">
              {isEn ? "Opt-in promote to project" : "可按需勾选升级为项目"}
            </span>
          </div>
          <div className="ib-ri-diff-list" data-testid="twin-intake-experience-list">
            {draftExperiences.map((exp, idx) => {
              const linked = (exp.related_project_names ?? []).length > 0;
              return (
                <div key={`${exp.company}-${idx}`} className="ib-ri-exp-row">
                  <div className="ib-ri-exp-left">
                    <span className="ib-ri-exp-period">{exp.period || "—"}</span>
                    <span className="ib-ri-exp-role">
                      {[exp.company, exp.role, exp.employment_type].filter(Boolean).join(" · ")}
                    </span>
                  </div>
                  {linked ? (
                    <span className="ib-ri-sec-hint">
                      {isEn ? "Linked above" : "已关联上方项目"}
                    </span>
                  ) : (
                    <label className="ib-ri-promote-label">
                      <input
                        type="checkbox"
                        checked={Boolean(exp.promote_to_project)}
                        onChange={(e) => {
                          const checked = e.target.checked;
                          setDraftExperiences((prev) =>
                            prev.map((it, i) =>
                              i === idx ? { ...it, promote_to_project: checked } : it,
                            ),
                          );
                        }}
                      />
                      <span>{isEn ? "Promote to project" : "升级为项目"}</span>
                    </label>
                  )}
                </div>
              );
            })}
          </div>
        </section>
      ) : null}

      {/* Honors */}
      {preview.honors.length > 0 ? (
        <p className="ib-ri-drop-meta" style={{ fontFamily: "var(--font-sans)", lineHeight: 1.5 }}>
          {isEn ? "Honors: " : "荣誉与奖项："}
          {preview.honors
            .map((h) => [h.title, h.year ? `(${h.year})` : ""].filter(Boolean).join(" "))
            .join(" · ")}
        </p>
      ) : null}

      {/* Interviewer Gap Alerts */}
      {preview.weaknesses.length > 0 ? (
        <div className="ib-ri-alert is-seal">
          <span className="ib-ri-alert-title">
            {isEn
              ? `${preview.weaknesses.length} likely interviewer probe gaps`
              : `面试官首轮可能深挖的 ${preview.weaknesses.length} 处证据缺口`}
          </span>
          {preview.weaknesses.map((w, idx) => (
            <p key={idx} className="ib-res-line" style={{ fontSize: 12 }}>
              · {w}
            </p>
          ))}
        </div>
      ) : null}

      {errorMsg ? (
        <div className="ib-ri-alert is-seal" role="alert">
          <span className="ib-ri-alert-title">{errorMsg}</span>
        </div>
      ) : null}
    </div>
  );
}
