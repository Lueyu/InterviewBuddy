import { useState } from "react";
import { Link, useInRouterContext } from "react-router-dom";
import { api, normalizeError } from "../../api/client";
import {
  formatShortMonthDay,
  type ResumeCommitResponse,
  type TwinProjectSummary,
  type TwinResumeDossier,
} from "./twinTypes";
import type { IntakeMode } from "./TwinResumeIntakeDrawer";
import "./twin-resume-intake.css";

interface TwinResumeDossierSectionProps {
  resume: TwinResumeDossier | null | undefined;
  projects: TwinProjectSummary[];
  selectedProjectId: number | null;
  onSelectProject: (projectId: number) => void;
  ignitionReceipt: ResumeCommitResponse | null;
  onDismissReceipt: () => void;
  onOpenIntake: (mode: IntakeMode) => void;
  onResumeDeleted: () => void | Promise<void>;
  canRepoScan: boolean;
  isDemo: boolean;
  isEn: boolean;
}

export function TwinResumeDossierSection({
  resume,
  projects,
  selectedProjectId,
  onSelectProject,
  ignitionReceipt,
  onDismissReceipt,
  onOpenIntake,
  onResumeDeleted,
  canRepoScan,
  isDemo,
  isEn,
}: TwinResumeDossierSectionProps) {
  const inRouter = useInRouterContext();
  const [timelineExpanded, setTimelineExpanded] = useState(false);
  const [confirmClear, setConfirmClear] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [deleteErr, setDeleteErr] = useState<string | null>(null);

  const grillUrl =
    "/chat?" +
    new URLSearchParams({
      prompt: isEn
        ? "Grill me based on my newly imported resume, focusing on the highest-risk missing metrics and trade-offs across my projects."
        : "请结合我刚入档的个人简历与项目底牌，针对简历中最容易被追问的证据缺口和架构取舍，逐一对我进行模拟面试拷打。",
    }).toString();

  async function handleDeleteResume() {
    if (deleting || isDemo) return;
    setDeleting(true);
    setDeleteErr(null);
    try {
      await api.del("/twin/resume");
      setConfirmClear(false);
      setTimelineExpanded(false);
      await onResumeDeleted();
    } catch (err) {
      setDeleteErr(normalizeError(err).message || (isEn ? "Delete failed." : "清除简历快照失败。"));
    } finally {
      setDeleting(false);
    }
  }

  return (
    <>
      {/* Post-Commit Ignition Receipt (Zero Dead-End, on-demand actions) */}
      {ignitionReceipt ? (
        <section className="ib-res-ignition" role="status" data-testid="twin-resume-ignition">
          <div>
            <p className="ib-res-ignition-title">
              {isEn
                ? `Saved "${ignitionReceipt.resume.source_filename || "Resume"}": ${ignitionReceipt.merged_projects.length} merged, ${ignitionReceipt.created_projects.length} new projects synced to RAG`
                : `已入档「${ignitionReceipt.resume.source_filename || "个人简历"}」：${
                    ignitionReceipt.merged_projects.length > 0
                      ? `合并 ${ignitionReceipt.merged_projects.length} 个，`
                      : ""
                  }新建 ${ignitionReceipt.created_projects.length} 个项目底牌并同步 RAG`}
            </p>
            <p className="ib-res-ignition-sub">
              {isEn
                ? "Chat can now recall any internship, project, or honor directly — or trigger a next step below."
                : "现在可在伴学对话中直接追问任意实习与项目细节，或按需触发以下动作。"}
            </p>
          </div>
          <div className="ib-res-ignition-acts">
            {inRouter ? (
              <Link className="ib-res-btn ib-res-btn--primary" to={grillUrl} data-testid="twin-ignition-grill-btn">
                {isEn ? "Grill my resume →" : "带简历去对话拷打 →"}
              </Link>
            ) : (
              <a className="ib-res-btn ib-res-btn--primary" href={grillUrl} data-testid="twin-ignition-grill-btn">
                {isEn ? "Grill my resume →" : "带简历去对话拷打 →"}
              </a>
            )}
            {canRepoScan ? (
              inRouter ? (
                <Link className="ib-res-btn" to="/library/projects">
                  {isEn ? "Link local repo" : "关联本机代码仓"}
                </Link>
              ) : (
                <a className="ib-res-btn" href="/library/projects">
                  {isEn ? "Link local repo" : "关联本机代码仓"}
                </a>
              )
            ) : null}
            <button
              type="button"
              className="ib-res-link-btn ib-res-ignition-close"
              aria-label={isEn ? "Dismiss" : "收起提示"}
              onClick={onDismissReceipt}
            >
              ✕
            </button>
          </div>
        </section>
      ) : null}

      {/* First-Class Resume Snapshot Card OR Calm Editorial Empty State */}
      {resume ? (
        <section className="ib-res-card" data-testid="twin-resume-card">
          <div className="ib-res-card-head">
            <div>
              <h2 className="ib-res-card-title">
                {resume.candidate?.name
                  ? isEn
                    ? `${resume.candidate.name} · Resume Dossier`
                    : `${resume.candidate.name} · 个人简历档案`
                  : resume.name || (isEn ? "Resume Dossier" : "个人简历档案")}
              </h2>
              <p className="ib-res-card-meta cp-tabular">
                {[
                  resume.updated_at
                    ? `${isEn ? "Updated" : "更新于"} ${formatShortMonthDay(resume.updated_at)}`
                    : "",
                  `${resume.education.length} ${isEn ? "edu" : "段学历"}`,
                  `${resume.experiences.length} ${isEn ? "exp" : "段经历"}`,
                  `${resume.projects.length} ${isEn ? "projects" : "个项目"}`,
                  resume.honors.length > 0 ? `${resume.honors.length} ${isEn ? "honors" : "项荣誉"}` : "",
                  resume.redacted_contacts ? (isEn ? "Redacted" : "联系方式已脱敏") : "",
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </p>
            </div>
            <div className="ib-res-card-actions">
              <button
                type="button"
                className="ib-res-btn"
                data-testid="twin-resume-toggle-timeline"
                onClick={() => setTimelineExpanded((v) => !v)}
              >
                {timelineExpanded
                  ? isEn ? "Collapse ▴" : "收起履历 ▴"
                  : isEn ? "Full timeline ▾" : "展开完整履历 ▾"}
              </button>
              {!isDemo ? (
                <button
                  type="button"
                  className="ib-res-btn"
                  data-testid="twin-resume-update-btn"
                  onClick={() => onOpenIntake("resume")}
                >
                  {isEn ? "Update resume" : "更新简历"}
                </button>
              ) : null}
            </div>
          </div>

          <hr className="ib-ri-rule" />

          <div className="ib-res-grid">
            <div className="ib-res-col">
              <span className="ib-res-col-kicker">{isEn ? "Career Summary" : "履历脉络"}</span>
              {resume.experiences.slice(0, 2).map((exp, i) => (
                <p key={i} className={`ib-res-line${i > 0 ? " is-muted" : ""}`}>
                  {[exp.period, exp.company, exp.role].filter(Boolean).join(" · ")}
                </p>
              ))}
              {resume.education.slice(0, 1).map((edu, i) => (
                <p key={`edu-${i}`} className="ib-res-line is-muted">
                  {[edu.school, edu.degree, edu.major, edu.gpa_or_notes].filter(Boolean).join(" · ")}
                </p>
              ))}
              {resume.experiences.length === 0 && resume.candidate?.summary ? (
                <p className="ib-res-line is-muted">{resume.candidate.summary}</p>
              ) : null}
            </div>

            <div className="ib-res-col">
              <span className="ib-res-col-kicker is-seal">
                {isEn ? "Interview Gaps to Patch" : "待补强面试缺口"}
              </span>
              {resume.weaknesses.length > 0 ? (
                resume.weaknesses.slice(0, 3).map((w, i) => (
                  <p key={i} className="ib-res-line">
                    · {w}
                  </p>
                ))
              ) : (
                <p className="ib-res-line is-muted">
                  {isEn
                    ? "Start a mock grill chat to surface blind spots from your resume."
                    : "可在伴学对话中发起简历压力深挖，补齐边界与指标细节。"}
                </p>
              )}
              <div style={{ marginTop: 4 }}>
                {inRouter ? (
                  <Link className="ib-res-link-btn is-accent" to={grillUrl}>
                    {isEn ? "Grill this resume in chat →" : "带简历去对话拷打 →"}
                  </Link>
                ) : (
                  <a className="ib-res-link-btn is-accent" href={grillUrl}>
                    {isEn ? "Grill this resume in chat →" : "带简历去对话拷打 →"}
                  </a>
                )}
              </div>
            </div>
          </div>

          {timelineExpanded ? (
            <div className="ib-res-timeline" data-testid="twin-resume-expanded-timeline">
              {resume.experiences.length > 0 ? (
                <div className="ib-res-col">
                  <span className="ib-res-col-kicker">
                    {isEn ? `Work & Internships (${resume.experiences.length})` : `工作与实习（${resume.experiences.length} 段）`}
                  </span>
                  {resume.experiences.map((exp, idx) => (
                    <div key={idx} style={{ padding: "4px 0" }}>
                      <p className="ib-res-line" style={{ fontWeight: 500 }}>
                        {[exp.period, exp.company, exp.role, exp.employment_type].filter(Boolean).join(" · ")}
                      </p>
                      {exp.summary ? <p className="ib-res-line is-muted">{exp.summary}</p> : null}
                    </div>
                  ))}
                </div>
              ) : null}

              {resume.education.length > 0 ? (
                <div className="ib-res-col">
                  <span className="ib-res-col-kicker">{isEn ? "Education" : "教育背景"}</span>
                  {resume.education.map((edu, idx) => (
                    <p key={idx} className="ib-res-line">
                      {[edu.period, edu.school, edu.degree, edu.major, edu.gpa_or_notes].filter(Boolean).join(" · ")}
                    </p>
                  ))}
                </div>
              ) : null}

              {(resume.candidate?.skills?.length ?? 0) > 0 ? (
                <div className="ib-res-col">
                  <span className="ib-res-col-kicker">{isEn ? "Core Skills" : "核心技能栈"}</span>
                  <p className="ib-res-line is-muted">{(resume.candidate.skills ?? []).join(" · ")}</p>
                </div>
              ) : null}

              {resume.honors.length > 0 ? (
                <div className="ib-res-col">
                  <span className="ib-res-col-kicker">{isEn ? "Honors & Awards" : "荣誉与奖项"}</span>
                  <p className="ib-res-line is-muted">
                    {resume.honors
                      .map((h) => [h.title, h.year ? `(${h.year})` : ""].filter(Boolean).join(" "))
                      .join(" · ")}
                  </p>
                </div>
              ) : null}

              {deleteErr ? (
                <p className="ib-res-line" style={{ color: "var(--text-seal)" }}>
                  {deleteErr}
                </p>
              ) : null}

              {!isDemo ? (
                <div className="ib-res-timeline-foot">
                  <button
                    type="button"
                    className="ib-res-link-btn is-accent"
                    onClick={() => onOpenIntake("resume")}
                  >
                    {isEn ? "Upload newer version" : "重新上传更新简历"}
                  </button>
                  {confirmClear ? (
                    <div style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
                      <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                        {isEn ? "Clear snapshot only (keeps projects)?" : "仅清除简历快照（保留项目库）？"}
                      </span>
                      <button
                        type="button"
                        className="ib-res-link-btn is-danger"
                        disabled={deleting}
                        onClick={() => void handleDeleteResume()}
                      >
                        {deleting ? (isEn ? "Clearing…" : "清除中…") : isEn ? "Clear snapshot" : "确认清除"}
                      </button>
                      <button
                        type="button"
                        className="ib-res-link-btn"
                        onClick={() => setConfirmClear(false)}
                      >
                        {isEn ? "Cancel" : "取消"}
                      </button>
                    </div>
                  ) : (
                    <button
                      type="button"
                      className="ib-res-link-btn"
                      data-testid="twin-resume-clear-btn"
                      onClick={() => setConfirmClear(true)}
                    >
                      {isEn ? "Clear resume snapshot" : "清除简历快照"}
                    </button>
                  )}
                </div>
              ) : null}
            </div>
          ) : null}
        </section>
      ) : (
        <section className="ib-res-empty" data-testid="twin-direct-upload-card">
          <svg width="48" height="48" viewBox="0 0 48 48" fill="none" aria-hidden="true">
            <rect x="10" y="6" width="28" height="36" rx="4" stroke="currentColor" strokeOpacity="0.45" strokeWidth="1.5" />
            <path d="M16 15H32M16 22H28M16 29H24" stroke="currentColor" strokeOpacity="0.45" strokeWidth="1.4" strokeLinecap="round" />
            <circle cx="34" cy="34" r="6" fill="var(--bg-surface, #fffefa)" stroke="var(--text-seal, #a8382b)" strokeWidth="1.4" />
            <path d="M34 31V37M31 34H37" stroke="var(--text-seal, #a8382b)" strokeWidth="1.4" strokeLinecap="round" />
          </svg>
          <h2 className="ib-res-empty-title">
            {isEn ? "No resume dossier yet" : "还没有简历档案"}
          </h2>
          <p className="ib-res-empty-desc">
            {canRepoScan
              ? isEn
                ? "Upload a PDF, DOCX, or Markdown resume to automatically unpack your education, career timeline, standalone projects, and interview gaps for review."
                : "上传 PDF / DOCX / Markdown 简历后，AI 会自动拆出你的学历、工作时间线、独立项目底牌与面试脆弱点，预览确认后写入档案。"
              : isEn
                ? "Upload a PDF, DOCX, or Markdown resume to unpack your background, business cases, and PEI coaching context."
                : "上传 PDF / DOCX / Markdown 简历后，AI 会自动拆出你的履历时间线、商业案例底牌与面试追问缺口，预览确认后入档。"}
          </p>
          <div className="ib-res-empty-acts">
            <button
              type="button"
              className="ib-res-btn ib-res-btn--primary"
              data-testid="twin-direct-upload-btn"
              onClick={() => onOpenIntake("resume")}
            >
              {isEn ? "Import Resume" : "导入简历建档"}
            </button>
            <button
              type="button"
              className="ib-res-btn"
              onClick={() => onOpenIntake("notes")}
            >
              {isEn ? "Or Import Interview Notes" : "或导入面经原稿"}
            </button>
          </div>
          <p className="ib-res-empty-note">
            {isEn
              ? "Parsed strictly in memory and wiped immediately — zero raw files stored."
              : "原文件仅在内存中解析后立即销毁，不留存原件"}
          </p>
        </section>
      )}

      {/* Swiss Hairline Project Dossier List (Full-Row Clickable) */}
      {projects.length > 0 ? (
        <section className="ib-res-proj-sec" data-testid="twin-projects-swiss-list">
          <div className="ib-v5-domains-head">
            <h3 className="ib-v5-section-serif">
              {canRepoScan
                ? isEn
                  ? `Project Cards (${projects.length} · click to switch narratives below)`
                  : `项目底牌（${projects.length} 个 · 点击切换下方口述稿与 30 问防线）`
                : isEn
                  ? `Case Cards (${projects.length} · click to switch narratives below)`
                  : `案例底牌（${projects.length} 个 · 点击切换下方口述稿）`}
            </h3>
            {inRouter ? (
              <Link className="ib-res-link-btn" to="/library/projects">
                {canRepoScan
                  ? isEn ? "All projects →" : "全部项目库 →"
                  : isEn ? "All cases →" : "全部案例库 →"}
              </Link>
            ) : (
              <a className="ib-res-link-btn" href="/library/projects">
                {canRepoScan
                  ? isEn ? "All projects →" : "全部项目库 →"
                  : isEn ? "All cases →" : "全部案例库 →"}
              </a>
            )}
          </div>

          <div className="ib-res-proj-list">
            {projects.map((p, idx) => {
              const selected = p.id === selectedProjectId;
              const statusText = p.source_ready
                ? isEn
                  ? selected ? "Code linked · Selected" : "Code linked"
                  : selected ? "本地代码已联动 · 已选中" : "本地代码已联动"
                : p.missing_metrics
                  ? isEn ? "From resume · Missing metrics" : "来自简历 · 缺量化指标"
                  : p.has_narratives
                    ? isEn ? "Narratives ready" : "口述稿已就绪"
                    : p.resume_linked
                      ? isEn ? "From resume · Generate script" : "来自简历 · 待生成口述稿"
                      : isEn ? "Saved project" : "已收录";
              const statusCls = p.source_ready
                ? " is-online"
                : p.missing_metrics
                  ? " is-alert"
                  : "";
              return (
                <button
                  key={p.id}
                  type="button"
                  className={`ib-res-proj-row${selected ? " is-selected" : ""}`}
                  data-testid={`twin-project-row-${p.id}`}
                  aria-pressed={selected}
                  onClick={() => onSelectProject(p.id)}
                >
                  <div className="ib-res-proj-left">
                    <span className="ib-res-proj-idx cp-tabular">
                      {String(idx + 1).padStart(2, "0")}
                    </span>
                    <div className="ib-res-proj-info">
                      <span className="ib-res-proj-name">{p.name}</span>
                      {p.outcomes || p.summary ? (
                        <span className="ib-res-proj-sub">{p.outcomes || p.summary}</span>
                      ) : null}
                    </div>
                  </div>
                  <span className={`ib-res-proj-status${statusCls}`}>{statusText}</span>
                </button>
              );
            })}
          </div>
        </section>
      ) : null}
    </>
  );
}
