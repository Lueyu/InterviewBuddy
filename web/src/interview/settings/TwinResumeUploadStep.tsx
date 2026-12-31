import { Link, useInRouterContext } from "react-router-dom";
import { Upload } from "lucide-react";
import type { IntakeMode } from "./TwinResumeIntakeDrawer";
import type { TwinProjectSummary } from "./twinTypes";

interface TwinResumeUploadStepProps {
  mode: IntakeMode;
  onModeChange: (next: IntakeMode) => void;
  pasteMode: boolean;
  onTogglePaste: () => void;
  selectedFile: File | null;
  pastedText: string;
  onPastedTextChange: (next: string) => void;
  allowExternalModel: boolean;
  onAllowExternalModelChange: (next: boolean) => void;
  redactContact: boolean;
  onRedactContactChange: (next: boolean) => void;
  targetProjectId: string;
  onTargetProjectIdChange: (next: string) => void;
  dragging: boolean;
  onDraggingChange: (next: boolean) => void;
  acceptForMode: string;
  existingProjects: TwinProjectSummary[];
  canRepoScan: boolean;
  isEn: boolean;
  notesDoneInfo: { id: number | null; text: string } | null;
  errorMsg: string | null;
  onPickFileClick: () => void;
  onFileDrop: (files: FileList | null) => void;
  onClose: () => void;
}

function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function TwinResumeUploadStep({
  mode,
  onModeChange,
  pasteMode,
  onTogglePaste,
  selectedFile,
  pastedText,
  onPastedTextChange,
  allowExternalModel,
  onAllowExternalModelChange,
  redactContact,
  onRedactContactChange,
  targetProjectId,
  onTargetProjectIdChange,
  dragging,
  onDraggingChange,
  acceptForMode,
  existingProjects,
  canRepoScan,
  isEn,
  notesDoneInfo,
  errorMsg,
  onPickFileClick,
  onFileDrop,
  onClose,
}: TwinResumeUploadStepProps) {
  const inRouter = useInRouterContext();
  return (
    <>
      <div className="ib-ri-seg" role="tablist" aria-label={isEn ? "Material type" : "资料类型"}>
        {(
          [
            { id: "resume" as const, zh: "简历建档", en: "Resume" },
            {
              id: "project" as const,
              zh: canRepoScan ? "单项目文档" : "商业案例",
              en: canRepoScan ? "Project Doc" : "Case Deck",
            },
            { id: "notes" as const, zh: "面经原稿", en: "Interview Notes" },
          ] as const
        ).map((tab) => (
          <button
            key={tab.id}
            type="button"
            role="tab"
            aria-selected={mode === tab.id}
            data-testid={`twin-intake-mode-${tab.id}`}
            className={`ib-ri-seg-btn${mode === tab.id ? " is-active" : ""}`}
            onClick={() => onModeChange(tab.id)}
          >
            {isEn ? tab.en : tab.zh}
          </button>
        ))}
      </div>

      <p className="ib-ri-lead">
        {mode === "resume"
          ? isEn
            ? "Decompose education, work timeline, and standalone projects, then review & deduplicate before saving."
            : "拆解学历、工作时间线与独立项目底牌，预览勾选并去重后再写入档案。"
          : mode === "project"
            ? canRepoScan
              ? isEn
                ? "Upload an architecture doc, PPTX, or README to enrich an existing project or create a new card."
                : "上传架构文档、PPTX 或项目说明，可补充到已有项目或新建单项目底牌。"
              : isEn
                ? "Upload a business case deck (PPTX/PDF/DOCX) to enrich your case portfolio."
                : "上传商业案例文稿（PPTX / PDF / DOCX），可补充到已有案例或新建案例底牌。"
            : isEn
              ? "Route interview notes or screenshots directly into the question extraction draft queue."
              : "直接进入题库面经拆题草稿流，识别出的题目经你审核后再写入个人题库。"}
      </p>

      {mode === "project" && existingProjects.length > 0 ? (
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10 }}>
          <label htmlFor="ib-ri-target-proj" style={{ fontSize: 13, fontWeight: 500 }}>
            {canRepoScan ? (isEn ? "Attach to project" : "挂载目标") : (isEn ? "Attach to case" : "挂载目标")}
          </label>
          <select
            id="ib-ri-target-proj"
            className="ib-ri-select"
            value={targetProjectId}
            onChange={(e) => onTargetProjectIdChange(e.target.value)}
          >
            <option value="">
              {canRepoScan
                ? isEn ? "Create as new project" : "新建独立项目底牌"
                : isEn ? "Create as new case" : "新建商业案例底牌"}
            </option>
            {existingProjects.map((p) => (
              <option key={p.id} value={String(p.id)}>
                {isEn ? `Enrich: ${p.name}` : `补充到已有：${p.name}`}
              </option>
            ))}
          </select>
        </div>
      ) : null}

      {!pasteMode ? (
        <>
          <div
            className={`ib-ri-drop${dragging ? " is-dragging" : ""}`}
            data-testid="twin-intake-dropzone"
            onClick={onPickFileClick}
            onDragOver={(e) => { e.preventDefault(); onDraggingChange(true); }}
            onDragLeave={() => onDraggingChange(false)}
            onDrop={(e) => { e.preventDefault(); onDraggingChange(false); onFileDrop(e.dataTransfer.files); }}
          >
            <Upload size={24} strokeWidth={1.5} aria-hidden="true" />
            <p className="ib-ri-drop-title">
              {mode === "resume"
                ? isEn ? "Drop resume PDF / DOCX / Markdown, or choose file" : "拖入简历 PDF / DOCX / Markdown，或点击选择文件"
                : mode === "project"
                  ? isEn ? "Drop project document or slide deck" : "拖入项目文档或 PPTX，或点击选择文件"
                  : isEn ? "Drop interview notes PDF / DOCX / image" : "拖入面经 PDF / DOCX / 截图，或点击选择文件"}
            </p>
            <p className="ib-ri-drop-meta">
              {mode === "resume"
                ? isEn ? "Multi-page layout & scanned PDF supported · ≤ 15 MB" : "支持多页中英排版与扫描件 · 单文件 ≤ 15 MB"
                : `${acceptForMode.replace(/,/g, " · ")} · ≤ 15 MB`}
            </p>
            <button
              type="button"
              className="ib-ri-btn"
              onClick={(e) => { e.stopPropagation(); onPickFileClick(); }}
            >
              {isEn ? "Choose local file" : "选择本地文件"}
            </button>
          </div>

          {selectedFile ? (
            <div className="ib-ri-file-row" data-testid="twin-intake-selected-file">
              <div className="ib-ri-file-info">
                <span className="ib-ri-file-name">{selectedFile.name}</span>
                <span className="ib-ri-file-size">{formatFileSize(selectedFile.size)}</span>
              </div>
              <button type="button" className="ib-res-link-btn is-accent" onClick={onPickFileClick}>
                {isEn ? "Replace" : "更换"}
              </button>
            </div>
          ) : null}
        </>
      ) : (
        <textarea
          className="ib-ri-textarea"
          data-testid="twin-intake-paste-textarea"
          placeholder={
            mode === "resume"
              ? isEn ? "Paste your full resume text (education, work experience, projects, metrics)…" : "粘贴简历正文（学历、工作/实习经历、项目与量化成果）…"
              : isEn ? "Paste interview questions or notes…" : "粘贴面经原稿或面试问题记录…"
          }
          value={pastedText}
          onChange={(e) => onPastedTextChange(e.target.value)}
        />
      )}

      {mode !== "project" ? (
        <div>
          <button
            type="button"
            className="ib-res-link-btn is-accent"
            data-testid="twin-intake-toggle-paste"
            onClick={onTogglePaste}
          >
            {pasteMode
              ? isEn ? "← Switch back to file upload" : "← 切回上传文件"
              : mode === "resume"
                ? isEn ? "No file? Paste resume text directly" : "没有文件？直接粘贴 Boss 直聘 / 简历纯文本"
                : isEn ? "Or paste interview notes text" : "或直接粘贴面经纯文本"}
          </button>
        </div>
      ) : null}

      {mode !== "notes" ? (
        <>
          <hr className="ib-ri-rule" />
          <div className="ib-ri-checks">
            <label className="ib-ri-check-label">
              <input
                type="checkbox"
                data-testid="twin-intake-allow-llm"
                checked={allowExternalModel}
                onChange={(e) => onAllowExternalModelChange(e.target.checked)}
              />
              <span>
                <span className="ib-ri-check-title">
                  {isEn ? "Use configured AI model for structured parsing (recommended)" : "使用已配置模型深度拆解（推荐）"}
                </span>
                <span className="ib-ri-check-sub">
                  {mode === "resume"
                    ? isEn ? "Extracts experiences, multi-project boundaries, metrics, and interview gaps; uncheck for offline excerpt." : "自动识别工作经历、多项目边界、量化指标与面试脆弱点；取消则走离线基础摘录。"
                    : isEn ? "Synthesizes architecture summary, trade-offs, and targeted interview probes." : "深度提炼核心架构亮点、工程取舍与针对性追问题。"}
                </span>
              </span>
            </label>

            {mode === "resume" ? (
              <label className="ib-ri-check-label">
                <input
                  type="checkbox"
                  data-testid="twin-intake-redact-contact"
                  checked={redactContact}
                  onChange={(e) => onRedactContactChange(e.target.checked)}
                />
                <span>
                  <span className="ib-ri-check-title">
                    {isEn ? "Hide phone numbers, email addresses & personal contact IDs" : "自动隐藏手机号、邮箱等个人联系方式"}
                  </span>
                  <span className="ib-ri-check-sub">
                    {isEn ? "Original files are parsed strictly in memory and wiped immediately — zero raw files stored." : "原文件仅在内存中解析后立即清零销毁，系统不留存原件。"}
                  </span>
                </span>
              </label>
            ) : null}
          </div>
        </>
      ) : null}

      {notesDoneInfo ? (
        <div className="ib-ri-alert is-info" data-testid="twin-intake-notes-done">
          <div className="ib-ri-alert-title">{notesDoneInfo.text}</div>
          <div>
            {inRouter ? (
              <Link className="ib-ri-btn ib-ri-btn--primary" to="/library/notes" onClick={onClose}>
                {isEn ? "Review interview drafts →" : "前往面经草稿审核 →"}
              </Link>
            ) : (
              <a className="ib-ri-btn ib-ri-btn--primary" href="/library/notes">
                {isEn ? "Review interview drafts →" : "前往面经草稿审核 →"}
              </a>
            )}
          </div>
        </div>
      ) : null}

      {errorMsg ? (
        <div className="ib-ri-alert is-seal" role="alert" data-testid="twin-intake-error">
          <span className="ib-ri-alert-title">{errorMsg}</span>
        </div>
      ) : null}
    </>
  );
}
