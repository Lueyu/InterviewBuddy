import { useEffect, useState, type RefObject } from "react";
import { Link } from "react-router-dom";
import { FileArchive, FolderOpen, Image as ImageIcon, X } from "lucide-react";
import {
  authApi,
  fetchDomainPacksCatalog,
  resolveActivePack,
  type PackUiCapabilities,
} from "../../api/auth";
import { useLocale } from "../../i18n";
import { KnowledgeScopeSummaryBar } from "../library/KnowledgeScopeSummaryBar";
import { useIsMobile } from "../mobile/useMobileViewport";
import type { ModelOption } from "./model";
import type { ContextAttachment } from "./model";
import { api } from "../../api/client";

export interface AddContextPopoverProps {
  open: boolean;
  selectedModel: ModelOption | null;
  hasAuthorizedFolder?: boolean;
  authorizedFolderName?: string | null;
  repoScanEnabled?: boolean;
  pptxRedactionEnabled?: boolean;
  caseExhibitEnabled?: boolean;
  onPickDocFiles: () => void;
  onPickFolder: () => void;
  onPickImageFiles: () => void;
  onClose: () => void;
  disabled?: boolean;
  popoverRef?: RefObject<HTMLElement>;
  onAddContext?: (item: ContextAttachment) => void;
}

export function AddContextPopover({
  open,
  selectedModel,
  hasAuthorizedFolder = false,
  authorizedFolderName,
  repoScanEnabled,
  pptxRedactionEnabled,
  caseExhibitEnabled,
  onPickDocFiles,
  onPickFolder,
  onPickImageFiles,
  onClose,
  disabled = false,
  popoverRef,
  onAddContext,
}: AddContextPopoverProps) {
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);
  const isMobile = useIsMobile();
  const [resolvedCaps, setResolvedCaps] = useState<PackUiCapabilities | null>(null);
  const [projects, setProjects] = useState<Array<{ id: number; name: string }>>([]);
  const [projectQuery, setProjectQuery] = useState("");
  const [projectStatus, setProjectStatus] = useState<"loading" | "ready" | "error">("loading");
  const readOnly = false;
  const canAttach = Boolean(onAddContext);

  useEffect(() => {
    if (!open || !canAttach || readOnly) return;
    const controller = new AbortController();
    setProjectQuery("");
    setProjects([]);
    setProjectStatus("loading");
    void api
      .get<{ items: Array<{ id: number; name: string }> }>("/projects", controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return;
        setProjects(result.items ?? []);
        setProjectStatus("ready");
      })
      .catch(() => {
        if (!controller.signal.aborted) setProjectStatus("error");
      });
    return () => controller.abort();
  }, [open, canAttach, readOnly]);

  useEffect(() => {
    if (!open) return;
    if (
      repoScanEnabled !== undefined &&
      pptxRedactionEnabled !== undefined &&
      caseExhibitEnabled !== undefined
    ) {
      return;
    }
    let active = true;
    async function resolveCaps() {
      const [catalog, obState] = await Promise.all([
        fetchDomainPacksCatalog(),
        authApi.onboardingState().catch(() => null),
      ]);
      if (!active) return;
      const ws = obState?.workspace;
      const matched = resolveActivePack(catalog.packs, {
        packId: ws?.pack_id ?? null,
        activePackId: catalog.activePackId,
        industryKey: ws?.industry_key ?? null,
        showRepoConnector: ws?.show_repo_connector ?? null,
      });
      setResolvedCaps(matched.ui_capabilities);
    }
    void resolveCaps();
    return () => {
      active = false;
    };
  }, [open, repoScanEnabled, pptxRedactionEnabled, caseExhibitEnabled]);

  if (!open) return null;

  const isTouchMobileNoFs =
    isMobile &&
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(pointer: coarse)").matches &&
    !("showDirectoryPicker" in window);
  const effectiveRepoScan = repoScanEnabled ?? resolvedCaps?.repo_scan ?? true;
  const effectivePptxRedaction = pptxRedactionEnabled ?? resolvedCaps?.pptx_redaction ?? false;
  const effectiveCaseExhibit = caseExhibitEnabled ?? resolvedCaps?.case_exhibit ?? false;

  const visionSupported = Boolean(selectedModel?.capabilities?.vision);
  const rawModelName = (selectedModel?.label || selectedModel?.model || "").trim();
  const zhModelPrefix = rawModelName ? `当前模型 ${rawModelName}` : "当前模型";
  const enModelPrefix = rawModelName || "Current model";

  return (
    <section
      ref={popoverRef}
      className="ia-chat-palette ia-minimal-popover cp-add-context-popover"
      aria-label={label("添加本地文件与文件夹上下文", "Add local files & folder context")}
      data-testid="composer-add-context-popover"
    >
      <header className="ia-chat-card-head cp-popover-head">
        <div className="cp-popover-title-group">
          <h3>
            {effectiveRepoScan
              ? label("添加本地上下文", "Add Local Context")
              : label("添加案例资料与图片上下文", "Add Case Deck & Image Context")}
          </h3>
        </div>
        <button
          type="button"
          className="cp-popover-close-btn"
          onClick={onClose}
          aria-label={label("关闭添加上下文面板", "Close Add Context popover")}
        >
          <X size={14} aria-hidden="true" />
        </button>
      </header>

      <div
        className={`cp-ctx-capability-bar ${visionSupported ? "is-multimodal" : "is-text-only"}`}
        data-testid="add-context-multimodal-bar"
      >
        <span>
          {visionSupported
            ? label(
                `${zhModelPrefix} 支持多模态视觉理解（可上传图表/Exhibit 截图与文档）`,
                `${enModelPrefix} supports multimodal vision (charts, exhibits, docs ready)`,
              )
            : label(
                effectiveRepoScan
                  ? `${zhModelPrefix} 仅支持纯文本：支持文档，不支持图片理解`
                  : `${zhModelPrefix} 仅支持纯文本：PPTX/PDF 案例文档可用，Exhibit 图片视觉理解不可用`,
                effectiveRepoScan
                  ? `${enModelPrefix} is text-only: documents supported, no image vision`
                  : `${enModelPrefix} is text-only: PPTX/PDF decks work; exhibit image vision unavailable`,
              )}
        </span>
        {!visionSupported && (
          <Link
            to="/settings?tab=models"
            className="cp-ctx-settings-link"
            data-testid="add-context-models-link"
            onClick={onClose}
          >
            {label("切换模型 →", "Switch model →")}
          </Link>
        )}
      </div>

      <div className="cp-ctx-body">
        {onAddContext && (
          <div className="cp-ctx-section" data-testid="ctx-existing-projects">
            <strong>
              {repoScanEnabled
                ? label("已有项目", "Workspace projects")
                : label("已有商业案例", "Workspace cases")}
            </strong>
            {readOnly ? (
              <p>
                {repoScanEnabled
                  ? label(
                      "演示空间只读，请进入个人空间挂载项目。",
                      "Demo is read-only. Open your personal workspace to attach a project.",
                    )
                  : label(
                      "演示空间只读，请进入个人空间挂载案例。",
                      "Demo is read-only. Open your personal workspace to attach a case.",
                    )}
              </p>
            ) : (
              <>
                <input
                  aria-label={
                    repoScanEnabled
                      ? label("搜索已有项目", "Search workspace projects")
                      : label("搜索已有案例", "Search workspace cases")
                  }
                  placeholder={
                    repoScanEnabled
                      ? label("按项目名称搜索", "Search by project name")
                      : label("按案例名称搜索", "Search by case name")
                  }
                  value={projectQuery}
                  onChange={(event) => setProjectQuery(event.target.value)}
                />
                {projectStatus === "loading" && (
                  <p role="status">
                    {repoScanEnabled
                      ? label("正在加载项目…", "Loading projects…")
                      : label("正在加载案例…", "Loading cases…")}
                  </p>
                )}
                {projectStatus === "error" && (
                  <p role="alert">
                    {repoScanEnabled
                      ? label(
                          "项目加载失败，请关闭面板后重试。",
                          "Could not load projects. Close and reopen to retry.",
                        )
                      : label(
                          "案例加载失败，请关闭面板后重试。",
                          "Could not load cases. Close and reopen to retry.",
                        )}
                  </p>
                )}
                {projectStatus === "ready" && projects.length === 0 && (
                  <p>
                    {repoScanEnabled
                      ? label(
                          "还没有项目，先到资料库添加项目素材。",
                          "No projects yet. Add project material in your library first.",
                        )
                      : label(
                          "还没有商业案例，先到案例库添加经历材料。",
                          "No business cases yet. Add case material in your library first.",
                        )}{" "}
                    <Link to="/library/projects" onClick={onClose}>
                      {repoScanEnabled
                        ? label("打开项目库 →", "Open project library →")
                        : label("打开案例库 →", "Open case library →")}
                    </Link>
                  </p>
                )}
                {projectStatus === "ready" && projects.length > 0 && (
                  <div className="cp-ctx-local-grid" style={{ maxHeight: 160, overflowY: "auto" }}>
                    {projects
                      .filter((p) =>
                        p.name.toLocaleLowerCase().includes(projectQuery.toLocaleLowerCase()),
                      )
                      .map((project) => (
                        <button
                          key={project.id}
                          type="button"
                          className="cp-ctx-upload-btn"
                          data-testid={`ctx-project-${project.id}`}
                          disabled={disabled}
                          onClick={() =>
                            onAddContext({
                              id: `project-${project.id}`,
                              kind: "project",
                              ref_id: project.id,
                              label: project.name,
                            })
                          }
                        >
                          {project.name}
                        </button>
                      ))}
                    {!projects.some((p) =>
                      p.name.toLocaleLowerCase().includes(projectQuery.toLocaleLowerCase()),
                    ) && <p>{label("没有匹配的项目。", "No matching projects.")}</p>}
                  </div>
                )}
              </>
            )}
          </div>
        )}
        <div className="cp-ctx-section">
          <div className="cp-ctx-section-head">
            <strong>
              {effectiveRepoScan
                ? label("本地文件 · 文件夹授权 · 图片", "Local Files · Folder Access · Images")
                : label(
                    "案例文稿 · PPTX / PDF · Exhibit 截图",
                    "Case Decks · PPTX / PDF · Exhibit Screenshots",
                  )}
            </strong>
            <small>{label("仅会话只读访问", "Session-scoped read-only")}</small>
          </div>

          <div className="cp-ctx-local-grid">
            <button
              type="button"
              className="cp-ctx-upload-btn"
              data-testid="ctx-pick-docs"
              disabled={disabled}
              onClick={() => {
                onClose();
                onPickDocFiles();
              }}
            >
              <FileArchive size={16} aria-hidden="true" />
              <span>
                <strong>
                  {effectivePptxRedaction || effectiveCaseExhibit
                    ? label("选择案例文档 / PPTX", "Case Docs / PPTX")
                    : label("选择文档 / 压缩包", "Docs / Archive")}
                </strong>
                <small>
                  {effectivePptxRedaction || effectiveCaseExhibit
                    ? label(
                        "PPTX · PDF · DOCX · MD（选择后直接解析）",
                        "PPTX · PDF · DOCX · MD (Direct upload)",
                      )
                    : "PDF · DOCX · MD · TXT · ZIP"}
                </small>
              </span>
            </button>

            {effectiveRepoScan && !isTouchMobileNoFs && (
              <button
                type="button"
                className="cp-ctx-upload-btn"
                data-testid="ctx-pick-folder"
                disabled={disabled}
                onClick={() => {
                  onClose();
                  onPickFolder();
                }}
              >
                <FolderOpen size={16} aria-hidden="true" />
                <span>
                  <strong>
                    {hasAuthorizedFolder
                      ? label("更换授权文件夹", "Change Folder")
                      : label("选择本地文件夹", "Authorize Folder")}
                  </strong>
                  <small>
                    {hasAuthorizedFolder && authorizedFolderName
                      ? label(`已授权：${authorizedFolderName}`, `Active: ${authorizedFolderName}`)
                      : label("仅本机自托管，所选模型可读取片段", "Self-hosted only. Your model can read excerpts.")}
                  </small>
                </span>
              </button>
            )}

            <button
              type="button"
              className={`cp-ctx-upload-btn${visionSupported ? "" : " is-dim"}`}
              data-testid="add-context-image-btn"
              disabled={disabled || !visionSupported}
              onClick={() => {
                onClose();
                onPickImageFiles();
              }}
            >
              <ImageIcon size={16} aria-hidden="true" />
              <span>
                <strong>
                  {effectiveCaseExhibit
                    ? label("选择 Exhibit / 图表截图", "Exhibit / Chart Images")
                    : label("选择图片截图", "Images / Screenshots")}
                </strong>
                <small>
                  {visionSupported
                    ? label("PNG · JPG · WEBP", "PNG · JPG · WEBP")
                    : label("需多模态模型", "Requires vision model")}
                </small>
              </span>
            </button>
          </div>
        </div>

        <KnowledgeScopeSummaryBar variant="popover" onNavigate={onClose} />

        <p className="cp-ctx-nl-hint" data-testid="add-context-nl-hint">
          {effectiveRepoScan
            ? label(
                "提示：输入独立的 @ 或点击挂载按钮可选择已有项目；也可直接描述项目、粘贴网页链接或目标 JD。",
                "Tip: Type a standalone @ or use Attach to select a workspace project, or describe projects and paste web links or target JDs directly.",
              )
            : label(
                "提示：直接粘贴 Case 背景、财务 Exhibit 数字、网页链接或站内案例档案，直接用自然语言发在聊天框即可自动关联分析。",
                "Tip: Paste case briefs, exhibit metrics, web links, or workspace case records directly in chat — they resolve automatically.",
              )}
        </p>
      </div>
    </section>
  );
}

