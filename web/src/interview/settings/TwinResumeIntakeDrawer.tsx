import { useEffect, useRef, useState } from "react";
import { X } from "lucide-react";
import { api, normalizeError } from "../../api/client";
import { uploadProjectMaterial } from "../kit/safeMaterialUpload";
import { TwinResumePreviewBody } from "./TwinResumePreviewBody";
import { TwinResumeUploadStep } from "./TwinResumeUploadStep";
import type {
  ResumeCommitResponse,
  ResumeExperienceItem,
  ResumeParsePreviewResponse,
  ResumeProjectDraftItem,
  TwinProjectSummary,
} from "./twinTypes";
import "./twin-resume-intake.css";

export type IntakeMode = "resume" | "project" | "notes";

interface TwinResumeIntakeDrawerProps {
  open: boolean;
  initialMode?: IntakeMode;
  isEn: boolean;
  isDemo: boolean;
  canRepoScan: boolean;
  existingProjects: TwinProjectSummary[];
  onClose: () => void;
  onResumeCommitted: (receipt: ResumeCommitResponse) => void | Promise<void>;
  onProjectImported: (message: string) => void | Promise<void>;
  onNotesImported: (batchId: number | null, message: string) => void | Promise<void>;
}

type DrawerStep = "upload" | "parsing" | "preview";

export function TwinResumeIntakeDrawer({
  open,
  initialMode = "resume",
  isEn,
  isDemo,
  canRepoScan,
  existingProjects,
  onClose,
  onResumeCommitted,
  onProjectImported,
  onNotesImported,
}: TwinResumeIntakeDrawerProps) {
  const [mode, setMode] = useState<IntakeMode>(initialMode);
  const [step, setStep] = useState<DrawerStep>("upload");
  const [pasteMode, setPasteMode] = useState(false);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [pastedText, setPastedText] = useState("");
  const [allowExternalModel, setAllowExternalModel] = useState(true);
  const [redactContact, setRedactContact] = useState(true);
  const [targetProjectId, setTargetProjectId] = useState<string>("");
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [elapsedSec, setElapsedSec] = useState(0);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [notesDoneInfo, setNotesDoneInfo] = useState<{ id: number | null; text: string } | null>(null);

  // Staging preview state
  const [preview, setPreview] = useState<ResumeParsePreviewResponse | null>(null);
  const [draftProjects, setDraftProjects] = useState<ResumeProjectDraftItem[]>([]);
  const [draftExperiences, setDraftExperiences] = useState<ResumeExperienceItem[]>([]);
  const [applyTargetFocus, setApplyTargetFocus] = useState(false);

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    if (open) {
      setMode(initialMode);
      setStep("upload");
      setErrorMsg(null);
      setNotesDoneInfo(null);
    } else {
      abortRef.current?.abort();
      abortRef.current = null;
    }
  }, [open, initialMode]);

  useEffect(() => {
    if (step !== "parsing") {
      setElapsedSec(0);
      return;
    }
    const started = Date.now();
    const timer = window.setInterval(() => {
      setElapsedSec(Math.round(((Date.now() - started) / 1000) * 10) / 10);
    }, 200);
    return () => window.clearInterval(timer);
  }, [step]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  const acceptForMode =
    mode === "resume"
      ? ".pdf,.docx,.md,.markdown,.txt"
      : mode === "project"
        ? canRepoScan
          ? ".pdf,.docx,.pptx,.md,.markdown,.txt,.zip"
          : ".pdf,.docx,.pptx,.md,.markdown,.txt"
        : ".pdf,.docx,.md,.markdown,.txt,.png,.jpg,.jpeg,.webp";

  const selectedProjectCount =
    draftProjects.filter((p) => p.selected !== false && p.action !== "skip").length +
    draftExperiences.filter((e) => e.promote_to_project).length;

  function resetToUpload() {
    abortRef.current?.abort();
    abortRef.current = null;
    setStep("upload");
    setPreview(null);
    setErrorMsg(null);
    setNotesDoneInfo(null);
  }

  function handleFilePick(files: FileList | null) {
    const f = files?.[0];
    if (!f) return;
    setSelectedFile(f);
    setPasteMode(false);
    setErrorMsg(null);
    setNotesDoneInfo(null);
  }

  async function handleStartSubmit() {
    if (busy || isDemo) return;
    setErrorMsg(null);
    setNotesDoneInfo(null);

    if (mode === "resume") {
      if (!selectedFile && pastedText.trim().length < 20) {
        setErrorMsg(
          isEn
            ? "Select a resume file or paste at least 20 characters of text."
            : "请先选择简历文件，或粘贴至少 20 字的简历正文。",
        );
        return;
      }
      const ctrl = new AbortController();
      abortRef.current = ctrl;
      setBusy(true);
      setStep("parsing");
      try {
        const form = new FormData();
        if (selectedFile && !pasteMode) {
          form.append("file", selectedFile);
        } else {
          form.append("pasted_text", pastedText.trim());
        }
        form.append("allow_external_model", allowExternalModel ? "true" : "false");
        form.append("redact_contact", redactContact ? "true" : "false");

        const res = await api.upload<ResumeParsePreviewResponse>(
          "/twin/resume/parse-preview",
          form,
          ctrl.signal,
        );
        setPreview(res);
        setDraftProjects(
          (res.projects ?? []).map((p) => ({
            ...p,
            selected: p.selected !== false,
            action: p.action || (p.target_project_id ? "merge" : "create"),
          })),
        );
        setDraftExperiences(
          (res.experiences ?? []).map((e) => ({
            ...e,
            promote_to_project: Boolean(e.promote_to_project),
          })),
        );
        setApplyTargetFocus(false);
        setStep("preview");
      } catch (err) {
        if ((err as { name?: string })?.name === "AbortError") {
          setStep("upload");
        } else {
          const detail = normalizeError(err).message || (isEn ? "Parse failed." : "简历拆解失败，请稍后重试。");
          setErrorMsg(detail);
          setStep("upload");
        }
      } finally {
        setBusy(false);
        abortRef.current = null;
      }
      return;
    }

    if (mode === "project") {
      if (!selectedFile) {
        setErrorMsg(isEn ? "Select a project document first." : "请先选择一个项目或案例文档。");
        return;
      }
      setBusy(true);
      try {
        const pid = targetProjectId ? Number(targetProjectId) : undefined;
        await uploadProjectMaterial(selectedFile, {
          sourcePlatform: "ephemeral_upload",
          allowExternalModel,
          projectId: Number.isFinite(pid) ? pid : undefined,
        });
        await onProjectImported(
          isEn
            ? `Imported "${selectedFile.name}" into your project dossier.`
            : `已解析并导入项目文档「${selectedFile.name}」。`,
        );
        onClose();
      } catch (err) {
        setErrorMsg(normalizeError(err).message || (isEn ? "Upload failed." : "项目文档导入失败。"));
      } finally {
        setBusy(false);
      }
      return;
    }

    // mode === "notes" -> route directly into existing /bank/imports/upload pipeline
    if (!selectedFile && pastedText.trim().length < 10) {
      setErrorMsg(
        isEn
          ? "Upload an interview-notes file/image or paste at least 10 characters."
          : "请上传面经文档/截图，或粘贴至少 10 字的面经正文。",
      );
      return;
    }
    setBusy(true);
    try {
      const form = new FormData();
      if (selectedFile && !pasteMode) form.append("files", selectedFile);
      form.set("pasted_text", pasteMode ? pastedText.trim() : "");
      const res = await api.upload<{ id?: number; short_code?: string }>("/bank/imports/upload", form);
      const batchId = typeof res?.id === "number" ? res.id : null;
      const msg = isEn
        ? "Interview notes queued for question extraction. Review drafts in Library."
        : "面经已进入拆题流水线，解析完成后可在题库面经审核草稿中确认入库。";
      setNotesDoneInfo({ id: batchId, text: msg });
      await onNotesImported(batchId, msg);
    } catch (err) {
      setErrorMsg(normalizeError(err).message || (isEn ? "Import failed." : "面经导入失败，请稍后重试。"));
    } finally {
      setBusy(false);
    }
  }

  async function handleCommitResume() {
    if (!preview || busy || isDemo) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const receipt = await api.post<ResumeCommitResponse>("/twin/resume/commit", {
        source_filename: preview.source_filename,
        source_kind: preview.source_kind,
        generation_mode: preview.generation_mode,
        model_id: preview.model_id ?? null,
        redacted_contacts: preview.redacted_contacts,
        redacted_count: preview.redacted_count,
        page_count: preview.page_count,
        apply_target_focus: applyTargetFocus,
        raw_excerpt: preview.raw_excerpt || "",
        candidate: preview.candidate,
        education: preview.education,
        experiences: draftExperiences,
        projects: draftProjects,
        honors: preview.honors,
        weaknesses: preview.weaknesses,
      });
      await onResumeCommitted(receipt);
      onClose();
    } catch (err) {
      setErrorMsg(normalizeError(err).message || (isEn ? "Commit failed." : "入档失败，未保存任何变更。"));
    } finally {
      setBusy(false);
    }
  }

  const drawerTitle =
    step === "parsing"
      ? isEn
        ? `Parsing "${selectedFile?.name || "resume"}"`
        : `正在拆解「${selectedFile?.name || "粘贴简历"}」`
      : step === "preview"
        ? preview?.degraded
          ? isEn
            ? "Offline Resume Excerpt Preview"
            : "离线基础摘录预览"
          : isEn
            ? "Review Parsed Resume"
            : "确认简历拆解结果"
        : isEn
          ? "Import Prep Material"
          : "导入备战资料";

  return (
    <div
      className="ib-ri-backdrop"
      role="presentation"
      data-testid="twin-intake-backdrop"
      onClick={(e) => {
        if (e.target === e.currentTarget && !busy) onClose();
      }}
    >
      <aside
        className="ib-ri-drawer ib-v5-opaque-drawer"
        role="dialog"
        aria-modal="true"
        aria-label={drawerTitle}
        data-testid="twin-intake-drawer"
      >
        <header className="ib-ri-head">
          <h2 className="ib-ri-title">{drawerTitle}</h2>
          <button
            type="button"
            className="ib-ri-btn--ghost"
            data-testid="twin-intake-close-btn"
            aria-label={isEn ? "Close" : "关闭"}
            onClick={onClose}
          >
            {step === "parsing" ? (isEn ? "Cancel" : "取消") : <X size={16} aria-hidden="true" />}
          </button>
        </header>

        <input
          ref={fileInputRef}
          type="file"
          hidden
          data-testid="twin-intake-file-input"
          accept={acceptForMode}
          onChange={(e) => {
            handleFilePick(e.target.files);
            e.target.value = "";
          }}
        />

        <div className="ib-ri-body">
          {isDemo ? (
            <div className="ib-ri-alert is-info" data-testid="twin-intake-demo-notice">
              <div className="ib-ri-alert-title">
                {isEn ? "Read-only Demo Workspace" : "当前为只读演示工作区"}
              </div>
              <p className="ib-ri-lead">
                {isEn
                  ? "This demo dossier includes sample projects for browsing. Sign in to upload and save your own resume, project docs, and interview notes."
                  : "演示档案已内置示例简历与项目底牌供浏览。登录后即可上传并保存你自己的简历、项目文档与面经。"}
              </p>
              <div style={{ display: "flex", gap: 10, flexWrap: "wrap", marginTop: 4 }}>
                <button
                  type="button"
                  className="ib-ri-btn ib-ri-btn--primary"
                  onClick={onClose}
                >
                  {isEn ? "Continue browsing demo" : "继续浏览示例档案"}
                </button>
              </div>
            </div>
          ) : step === "upload" ? (
            <TwinResumeUploadStep
              mode={mode}
              onModeChange={(next) => {
                setMode(next);
                setErrorMsg(null);
                setNotesDoneInfo(null);
                if (next === "project") setPasteMode(false);
              }}
              pasteMode={pasteMode}
              onTogglePaste={() => setPasteMode((v) => !v)}
              selectedFile={selectedFile}
              pastedText={pastedText}
              onPastedTextChange={setPastedText}
              allowExternalModel={allowExternalModel}
              onAllowExternalModelChange={setAllowExternalModel}
              redactContact={redactContact}
              onRedactContactChange={setRedactContact}
              targetProjectId={targetProjectId}
              onTargetProjectIdChange={setTargetProjectId}
              dragging={dragging}
              onDraggingChange={setDragging}
              acceptForMode={acceptForMode}
              existingProjects={existingProjects}
              canRepoScan={canRepoScan}
              isEn={isEn}
              notesDoneInfo={notesDoneInfo}
              errorMsg={errorMsg}
              onPickFileClick={() => fileInputRef.current?.click()}
              onFileDrop={handleFilePick}
              onClose={onClose}
            />
          ) : step === "parsing" ? (
            /* Step 2: Single Layout-Matched Skeleton (1:1 Step 3 geometry, zero stacked spinners) */
            <div data-testid="twin-intake-parsing-skeleton" style={{ display: "flex", flexDirection: "column", gap: 16 }}>
              <div className="ib-ri-prog-card">
                <div className="ib-ri-prog-head">
                  <span>
                    {elapsedSec < 1.8
                      ? isEn
                        ? "① Extracting document structure in memory…"
                        : "① 正在内存中提取文档排版结构…"
                      : isEn
                        ? "① Document extracted → ② AI decomposing timeline, projects & metrics…"
                        : "① 已提取文档文本 → ② AI 正在拆解履历、项目与指标…"}
                  </span>
                  <span className="cp-tabular" style={{ fontFamily: "var(--font-mono)", fontSize: 12 }}>
                    {elapsedSec.toFixed(1)}s
                  </span>
                </div>
                <div className="ib-ri-prog-track">
                  <div
                    className="ib-ri-prog-fill"
                    style={{ width: `${Math.min(88, Math.round(24 + elapsedSec * 9))}%` }}
                  />
                </div>
              </div>

              <div className="ib-ri-skel-box" aria-hidden="true">
                <div className="ib-ri-skel-bar" style={{ width: "52%", height: 16 }} />
                <div className="ib-ri-skel-bar" style={{ width: "78%", height: 12 }} />
                <div className="ib-ri-skel-bar" style={{ width: "86%", height: 12 }} />
              </div>

              <div className="ib-ri-skel-bar" style={{ width: 170, height: 16 }} aria-hidden="true" />
              {[0, 1, 2, 3].map((idx) => (
                <div key={idx} className="ib-ri-diff-row" aria-hidden="true">
                  <div className="ib-ri-diff-top">
                    <div className="ib-ri-skel-bar" style={{ width: `${42 + (idx % 2) * 14}%`, height: 14 }} />
                    <div className="ib-ri-skel-bar" style={{ width: 96, height: 22 }} />
                  </div>
                  <div className="ib-ri-skel-bar" style={{ width: `${88 - idx * 6}%`, height: 11 }} />
                </div>
              ))}
            </div>
          ) : preview ? (
            <TwinResumePreviewBody
              preview={preview}
              draftProjects={draftProjects}
              setDraftProjects={setDraftProjects}
              draftExperiences={draftExperiences}
              setDraftExperiences={setDraftExperiences}
              applyTargetFocus={applyTargetFocus}
              setApplyTargetFocus={setApplyTargetFocus}
              errorMsg={errorMsg}
              isEn={isEn}
              onClose={onClose}
            />
          ) : null}
        </div>

        {/* Sticky 100% Opaque Footer */}
        {!isDemo && step !== "parsing" ? (
          <footer className="ib-ri-foot">
            {step === "upload" ? (
              <>
                <button
                  type="button"
                  className="ib-ri-btn--ghost"
                  onClick={onClose}
                  disabled={busy}
                >
                  {isEn ? "Cancel" : "取消"}
                </button>
                <button
                  type="button"
                  className="ib-ri-btn ib-ri-btn--primary ib-ri-btn--cta"
                  data-testid="twin-intake-submit-btn"
                  disabled={busy}
                  onClick={() => void handleStartSubmit()}
                >
                  {busy
                    ? isEn ? "Working…" : "处理中…"
                    : mode === "resume"
                      ? isEn ? "Parse Resume" : "开始拆解简历"
                      : mode === "project"
                        ? isEn ? "Import Document" : "导入项目文档"
                        : isEn ? "Extract Questions" : "提交面经拆题"}
                </button>
              </>
            ) : (
              <>
                <button
                  type="button"
                  className="ib-ri-btn--ghost"
                  data-testid="twin-intake-reupload-btn"
                  onClick={resetToUpload}
                  disabled={busy}
                >
                  {preview?.degraded
                    ? isEn ? "Discard" : "放弃导入"
                    : isEn ? "Re-upload" : "重新上传"}
                </button>
                <button
                  type="button"
                  className="ib-ri-btn ib-ri-btn--primary ib-ri-btn--cta"
                  data-testid="twin-intake-commit-btn"
                  disabled={busy}
                  onClick={() => void handleCommitResume()}
                >
                  {busy
                    ? isEn ? "Saving…" : "正在入档…"
                    : preview?.degraded
                      ? isEn ? "Save offline snapshot" : "仅保存离线简历快照"
                      : selectedProjectCount > 0
                        ? isEn
                          ? `Commit Resume + ${selectedProjectCount} Projects`
                          : `确认入档（更新简历 + ${selectedProjectCount} 个项目）`
                        : isEn
                          ? "Commit Resume Snapshot"
                          : "确认更新简历档案"}
                </button>
              </>
            )}
          </footer>
        ) : null}
      </aside>
    </div>
  );
}
