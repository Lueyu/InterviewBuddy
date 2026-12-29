import { useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { Link } from "react-router-dom";
import {
  Check,
  ChevronDown,
  ChevronUp,
  ClipboardCheck,
  FileArchive,
  FolderOpen,
  Image as ImageIcon,
  Laptop,
  Search,
  Target,
  X,
} from "lucide-react";
import {
  authApi,
  fetchDomainPacksCatalog,
  resolveActivePack,
  type PackUiCapabilities,
} from "../../api/auth";
import { api } from "../../api/client";
import {
  deviceLatency,
  openEdgePairingDrawer,
  type PairedDeviceItem,
} from "../../api/devices";
import {
  knowledgeApi,
  subscribeKnowledgeScopeChanged,
} from "../../api/knowledge";
import { useLocale } from "../../i18n";
import { SkeletonRows } from "../kit/MotionFeedback";
import { useIsMobile } from "../mobile/useMobileViewport";
import {
  makeExamAttachment,
  makeExamQuestionAttachment,
  type ContextAttachment,
  type ModelOption,
} from "./model";
import { usePopoverPlacement } from "./usePopoverPlacement";
import "./composerPopovers.css";

export interface AddContextPopoverProps {
  open: boolean;
  selectedModel: ModelOption | null;
  hasAuthorizedFolder?: boolean;
  authorizedFolderName?: string | null;
  repoScanEnabled?: boolean;
  pptxRedactionEnabled?: boolean;
  caseExhibitEnabled?: boolean;
  liveDevices?: readonly PairedDeviceItem[];
  attachedContextIds?: ReadonlySet<string>;
  activeReportId?: number;
  boundExamTitle?: string;
  onPickDocFiles: () => void;
  onPickFolder: () => void;
  onPickImageFiles: () => void;
  onClose: () => void;
  disabled?: boolean;
  popoverRef?: RefObject<HTMLElement>;
  anchorRef?: RefObject<HTMLElement | null>;
  onAddContext?: (item: ContextAttachment) => void;
  onRemoveContext?: (id: string) => void;
}

function folderBasename(rawPath: string): string {
  const cleaned = rawPath.trim().replace(/[\\/]+$/, "");
  if (!cleaned) return rawPath.trim();
  const parts = cleaned.split(/[\\/]/).filter(Boolean);
  return parts[parts.length - 1] || cleaned;
}

interface ExamListItem {
  id: number;
  title: string;
  kind: string;
  status: string;
  question_count?: number;
  score?: number | null;
  completed_at?: string | null;
  created_at?: string | null;
}

interface ExamReportQuestionLite {
  order_no: number;
  title: string;
  verdict?: string | null;
  points?: number | null;
  max_points?: number | null;
  answer?: { verdict?: string | null; points?: number | null; max_points?: number | null } | null;
}

function formatShortDate(iso?: string | null): string {
  if (!iso) return "";
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso);
  return m ? `${m[2]}-${m[3]}` : "";
}

function cleanQuestionTitle(raw: string): string {
  return raw.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim();
}

export function AddContextPopover({
  open,
  selectedModel,
  hasAuthorizedFolder = false,
  authorizedFolderName,
  repoScanEnabled,
  pptxRedactionEnabled,
  caseExhibitEnabled,
  liveDevices = [],
  attachedContextIds,
  activeReportId,
  boundExamTitle,
  onPickDocFiles,
  onPickFolder,
  onPickImageFiles,
  onClose,
  disabled = false,
  popoverRef,
  anchorRef,
  onAddContext,
  onRemoveContext,
}: AddContextPopoverProps) {
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);
  const isMobile = useIsMobile();
  const { placement, maxHeight } = usePopoverPlacement(open, anchorRef);

  const [resolvedCaps, setResolvedCaps] = useState<PackUiCapabilities | null>(null);
  const [projects, setProjects] = useState<Array<{ id: number; name: string }>>([]);
  const [projectQuery, setProjectQuery] = useState("");
  const [projectStatus, setProjectStatus] = useState<"loading" | "ready" | "error">("loading");
  const [exams, setExams] = useState<ExamListItem[]>([]);
  const [examQuery, setExamQuery] = useState("");
  const [examStatus, setExamStatus] = useState<"loading" | "ready" | "error">("loading");
  const [examReloadNonce, setExamReloadNonce] = useState(0);
  const [expandedExamId, setExpandedExamId] = useState<number | null>(null);
  const [examQuestionsCache, setExamQuestionsCache] = useState<
    Record<
      number,
      { status: "loading" | "ready" | "error"; items: ExamReportQuestionLite[]; examStatus?: string }
    >
  >({});
  const expandAbortRef = useRef<AbortController | null>(null);
  const [kbTotalReady, setKbTotalReady] = useState<number | null>(null);
  const [customPathOpen, setCustomPathOpen] = useState(false);
  const [customPathDraft, setCustomPathDraft] = useState("");

  const canAttach = Boolean(onAddContext);

  useEffect(() => {
    if (!open || !canAttach) return;
    const controller = new AbortController();
    setProjectQuery("");
    setCustomPathOpen(false);
    setCustomPathDraft("");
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
  }, [open, canAttach]);

  useEffect(() => {
    if (!open || !canAttach) return;
    const controller = new AbortController();
    setExamQuery("");
    setExpandedExamId(null);
    setExamStatus("loading");
    void api
      .get<{ history?: ExamListItem[] }>("/exams", controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return;
        const rows = (result.history ?? []).filter(
          (item) =>
            item.kind !== "practice" &&
            ["COMPLETED", "SCORING", "PARTIAL"].includes(String(item.status || "").toUpperCase()),
        );
        setExams(rows);
        setExamQuestionsCache((prev) => {
          const next = { ...prev };
          for (const row of rows) {
            const curStatus = String(row.status || "").toUpperCase();
            if (curStatus !== "COMPLETED" || next[row.id]?.examStatus !== curStatus) {
              delete next[row.id];
            }
          }
          return next;
        });
        setExamStatus("ready");
      })
      .catch(() => {
        if (!controller.signal.aborted) setExamStatus("error");
      });
    return () => {
      controller.abort();
      expandAbortRef.current?.abort();
      expandAbortRef.current = null;
    };
  }, [open, canAttach, examReloadNonce]);

  function toggleExpandExam(examId: number) {
    if (expandedExamId === examId) {
      expandAbortRef.current?.abort();
      expandAbortRef.current = null;
      setExpandedExamId(null);
      return;
    }
    setExpandedExamId(examId);
    const examStatusStr = String(
      exams.find((item) => item.id === examId)?.status || "",
    ).toUpperCase();
    if (
      examStatusStr === "COMPLETED" &&
      examQuestionsCache[examId]?.status === "ready" &&
      examQuestionsCache[examId]?.examStatus === "COMPLETED"
    ) {
      return;
    }
    expandAbortRef.current?.abort();
    const controller = new AbortController();
    expandAbortRef.current = controller;
    setExamQuestionsCache((prev) => ({
      ...prev,
      [examId]: { status: "loading", items: [], examStatus: examStatusStr },
    }));
    void api
      .get<{ questions?: ExamReportQuestionLite[] }>(`/exams/${examId}/report`, controller.signal)
      .then((res) => {
        if (controller.signal.aborted) return;
        const list = (res.questions ?? []).map((q) => {
          const verdict = q.verdict ?? q.answer?.verdict ?? null;
          const points = q.points ?? q.answer?.points ?? null;
          const max_points = q.max_points ?? q.answer?.max_points ?? 5;
          return { ...q, verdict, points, max_points };
        });
        // Surface missed / partial questions first while preserving exam order within tiers
        const rank = (v?: string | null) => {
          const upper = String(v || "").toUpperCase();
          if (upper === "WRONG" || upper === "FAIL" || upper === "UNANSWERED") return 0;
          if (upper === "PARTIAL") return 1;
          return 2;
        };
        list.sort((a, b) => rank(a.verdict) - rank(b.verdict) || a.order_no - b.order_no);
        setExamQuestionsCache((prev) => ({
          ...prev,
          [examId]: { status: "ready", items: list, examStatus: examStatusStr },
        }));
      })
      .catch(() => {
        if (controller.signal.aborted) return;
        setExamQuestionsCache((prev) => ({
          ...prev,
          [examId]: { status: "error", items: [], examStatus: examStatusStr },
        }));
      });
  }

  useEffect(() => {
    if (!open) return;
    let active = true;
    const loadScope = () => {
      void knowledgeApi
        .getSummary()
        .then((res) => {
          if (!active || !res) return;
          if (typeof res.total_ready === "number") {
            setKbTotalReady(res.total_ready);
          } else if (res.counts_by_kind) {
            const c = res.counts_by_kind;
            setKbTotalReady(
              (c.uploaded_file ?? 0) +
                (c.library_note ?? 0) +
                (c.project_dossier ?? 0) +
                (c.jd_source ?? 0) +
                (c.library_question ?? 0) +
                (c.library_interview_set ?? 0),
            );
          }
        })
        .catch(() => {});
    };
    loadScope();
    const unsub = subscribeKnowledgeScopeChanged(loadScope);
    return () => {
      active = false;
      unsub();
    };
  }, [open]);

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

  const localFolderEntries = useMemo(() => {
    const seen = new Set<string>();
    const out: Array<{ path: string; name: string; deviceName: string; id: string }> = [];
    for (const dev of liveDevices) {
      for (const raw of dev.authorized_roots ?? []) {
        const cleaned = String(raw || "").trim();
        if (!cleaned) continue;
        const norm = cleaned.toLocaleLowerCase();
        if (seen.has(norm)) continue;
        seen.add(norm);
        out.push({
          path: cleaned,
          name: folderBasename(cleaned),
          deviceName: dev.name,
          id: `local-folder:${cleaned}`,
        });
      }
    }
    return out;
  }, [liveDevices]);

  const orderedExams = useMemo(() => {
    const q = examQuery.trim().toLocaleLowerCase();
    const list = exams.filter((ex) => {
      if (!q) return true;
      return (
        ex.title.toLocaleLowerCase().includes(q) ||
        ex.kind.toLocaleLowerCase().includes(q)
      );
    });
    if (!activeReportId) return list.slice(0, 12);
    return [...list].sort((a, b) => (a.id === activeReportId ? -1 : b.id === activeReportId ? 1 : 0)).slice(0, 12);
  }, [exams, examQuery, activeReportId]);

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
  const primaryDevice = liveDevices[0] ?? null;
  const deviceOnline = Boolean(primaryDevice);

  const filteredProjects = projects.filter((p) =>
    p.name.toLocaleLowerCase().includes(projectQuery.trim().toLocaleLowerCase()),
  );

  function toggleContextItem(item: ContextAttachment) {
    if (!onAddContext) return;
    if (attachedContextIds?.has(item.id) && onRemoveContext) {
      onRemoveContext(item.id);
    } else {
      onAddContext(item);
    }
  }

  function handleMountCustomPath() {
    const trimmed = customPathDraft.trim();
    if (!trimmed || !onAddContext) return;
    const devLabel = primaryDevice?.name || label("本机", "Local PC");
    onAddContext({
      id: `local-folder:${trimmed}`,
      kind: "local_folder",
      ref_id: trimmed,
      label: folderBasename(trimmed),
      subtitle: `${trimmed} · ${devLabel}`,
    });
    setCustomPathDraft("");
    setCustomPathOpen(false);
  }

  return (
    <>
      <div className="cp-pop-backdrop" aria-hidden="true" onClick={onClose} />
      <section
        ref={popoverRef}
        className="ia-chat-palette ia-minimal-popover cp-add-context-popover cp-pop-shell"
        data-placement={placement}
        style={{ ["--cp-pop-max-h" as string]: `${maxHeight}px` }}
        aria-label={label("挂载资料与上下文", "Attach materials & context")}
        data-testid="composer-add-context-popover"
      >
        <span className="cp-pop-handle" aria-hidden="true" />

        <header className="cp-pop-head">
          <div className="cp-pop-title-group">
            <h3>{label("挂载资料", "Attach Context")}</h3>
          </div>
          <div className="cp-pop-head-right">
            <span
              className={`cp-pop-cap-pill ${visionSupported ? "is-multimodal" : "is-text-only"}`}
              data-testid="add-context-multimodal-bar"
              title={
                visionSupported
                  ? label(
                      `${rawModelName || "当前模型"} 支持多模态视觉与文档理解`,
                      `${rawModelName || "Current model"} supports multimodal vision & documents`,
                    )
                  : label(
                      `${rawModelName || "当前模型"} 仅支持纯文本，不支持图片视觉理解`,
                      `${rawModelName || "Current model"} is text-only (no image vision)`,
                    )
              }
            >
              <span className="cp-pop-cap-dot" aria-hidden="true" />
              {visionSupported ? (
                <span>
                  {label("文档与图片就绪", "Docs & images ready")}
                </span>
              ) : (
                <>
                  <span>
                    {rawModelName
                      ? label(`${rawModelName} 仅文本`, `${rawModelName} text-only`)
                      : label("仅文本模型", "Text-only")}
                  </span>
                  <Link
                    to="/settings?tab=models"
                    className="cp-pop-cap-link"
                    data-testid="add-context-models-link"
                    onClick={onClose}
                  >
                    {label("切换 ↗", "Switch ↗")}
                  </Link>
                </>
              )}
            </span>
            <button
              type="button"
              className="cp-pop-close-btn"
              onClick={onClose}
              aria-label={label("关闭挂载资料面板", "Close Attach Context popover")}
            >
              <X size={14} aria-hidden="true" />
            </button>
          </div>
        </header>

        <div className="cp-pop-scroll">
          {/* Section 1: Side-by-Side Upload Files & Upload Images */}
          <div className="cp-pop-upload-pair">
            <button
              type="button"
              className="cp-pop-upload-tile"
              data-testid="ctx-pick-docs"
              disabled={disabled}
              onClick={() => {
                onClose();
                onPickDocFiles();
              }}
            >
              <span className="cp-pop-tile-icon is-accent" aria-hidden="true">
                <FileArchive size={16} />
              </span>
              <span className="cp-pop-tile-copy">
                <strong>
                  {effectivePptxRedaction || effectiveCaseExhibit
                    ? label("上传案例文档", "Upload Case Docs")
                    : label("上传文件", "Upload Files")}
                </strong>
                <small>
                  {effectivePptxRedaction || effectiveCaseExhibit
                    ? "PPTX · PDF · DOCX · MD"
                    : "PDF · DOCX · MD · ZIP"}
                </small>
              </span>
            </button>

            <button
              type="button"
              className={`cp-pop-upload-tile${visionSupported ? "" : " is-dim"}`}
              data-testid="add-context-image-btn"
              disabled={disabled || !visionSupported}
              onClick={() => {
                onClose();
                onPickImageFiles();
              }}
            >
              <span
                className={`cp-pop-tile-icon ${visionSupported ? "is-online" : "is-muted"}`}
                aria-hidden="true"
              >
                <ImageIcon size={16} />
              </span>
              <span className="cp-pop-tile-copy">
                <strong>
                  {effectiveCaseExhibit
                    ? label("上传图表截图", "Upload Exhibits")
                    : label("上传图片", "Upload Images")}
                </strong>
                <small>
                  {visionSupported
                    ? label("PNG · JPG · 截图粘贴", "PNG · JPG · Paste")
                    : label("需多模态视觉模型", "Requires vision model")}
                </small>
              </span>
            </button>
          </div>

          {/* Section 2: Local Computer Folders (Edge WSS Live vs Offline + Self-hosted Picker) */}
          {effectiveRepoScan && (
            <div className="cp-pop-section" data-testid="ctx-local-folders-section">
              <div className="cp-pop-sec-head">
                <span className="cp-pop-sec-label">
                  <Laptop size={13} aria-hidden="true" />
                  <span>{label("本地电脑文件夹", "Local Computer Folders")}</span>
                </span>
                {deviceOnline && primaryDevice ? (
                  <span className="cp-pop-device-pill" data-testid="ctx-live-device-badge">
                    <span className="cp-pop-cap-dot" aria-hidden="true" />
                    <span>
                      {primaryDevice.name}
                      {deviceLatency(primaryDevice)}
                    </span>
                  </span>
                ) : null}
                <div className="cp-pop-sec-actions">
                  {deviceOnline && canAttach ? (
                    <button
                      type="button"
                      className="cp-pop-inline-link"
                      data-testid="ctx-add-local-path-toggle"
                      onClick={() => setCustomPathOpen((v) => !v)}
                    >
                      {customPathOpen ? label("取消", "Cancel") : label("+ 关联目录", "+ Link folder")}
                    </button>
                  ) : null}
                  {!isTouchMobileNoFs ? (
                    <button
                      type="button"
                      className="cp-pop-inline-link"
                      data-testid="ctx-pick-folder"
                      disabled={disabled}
                      onClick={() => {
                        onClose();
                        onPickFolder();
                      }}
                    >
                      {hasAuthorizedFolder && authorizedFolderName
                        ? label(`已选：${authorizedFolderName}`, `Folder: ${authorizedFolderName}`)
                        : label("本机浏览", "Browse local")}
                    </button>
                  ) : null}
                </div>
              </div>

              {deviceOnline ? (
                <>
                  {localFolderEntries.length > 0 && (
                    <div className="cp-pop-item-list">
                      {localFolderEntries.map((entry) => {
                        const attached = Boolean(attachedContextIds?.has(entry.id));
                        return (
                          <button
                            key={entry.id}
                            type="button"
                            className={`cp-pop-row is-bordered${attached ? " is-online-selected" : ""}`}
                            data-testid={`ctx-local-folder-${entry.name}`}
                            disabled={disabled || !canAttach}
                            onClick={() =>
                              toggleContextItem({
                                id: entry.id,
                                kind: "local_folder",
                                ref_id: entry.path,
                                label: entry.name,
                                subtitle: `${entry.path} · ${entry.deviceName}`,
                              })
                            }
                          >
                            <span className="cp-pop-row-icon" aria-hidden="true">
                              <FolderOpen size={14} />
                            </span>
                            <span className="cp-pop-row-copy">
                              <strong>{entry.name}</strong>
                              <small>
                                {entry.path} · {label("本机只读", "Local read-only")}
                              </small>
                            </span>
                            {attached ? (
                              <span className="cp-pop-check" aria-hidden="true">
                                <Check size={14} strokeWidth={2.3} />
                              </span>
                            ) : null}
                          </button>
                        );
                      })}
                    </div>
                  )}

                  {(customPathOpen || localFolderEntries.length === 0) && canAttach && (
                    <div className="cp-pop-path-form" data-testid="ctx-custom-local-path-form">
                      <label className="cp-pop-search-wrap">
                        <FolderOpen size={13} aria-hidden="true" />
                        <input
                          type="text"
                          className="cp-pop-search-input"
                          value={customPathDraft}
                          onChange={(e) => setCustomPathDraft(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === "Enter") {
                              e.preventDefault();
                              handleMountCustomPath();
                            }
                          }}
                          placeholder={label(
                            "输入本机目录路径，如 D:\\my-project",
                            "Local folder path, e.g. ~/projects/app",
                          )}
                          aria-label={label("关联本机文件夹路径", "Link local folder path")}
                        />
                      </label>
                      <button
                        type="button"
                        className="cp-pop-connect-btn"
                        disabled={!customPathDraft.trim() || disabled}
                        onClick={handleMountCustomPath}
                      >
                        {label("挂载", "Attach")}
                      </button>
                    </div>
                  )}
                </>
              ) : (
                <div className="cp-pop-offline-card" data-testid="ctx-local-device-offline">
                  <div className="cp-pop-offline-copy">
                    <strong>{label("本地电脑未连接", "Local computer offline")}</strong>
                    <small>
                      {label(
                        "连接后可直接关联本机代码目录，源码不上传云端",
                        "Pair your computer to attach local folders without uploading source code",
                      )}
                    </small>
                  </div>
                  <div className="cp-pop-offline-actions">
                    <button
                      type="button"
                      className="cp-pop-connect-btn"
                      data-testid="ctx-connect-device-btn"
                      onClick={() => {
                        onClose();
                        openEdgePairingDrawer();
                      }}
                    >
                      {label("连接电脑 →", "Connect →")}
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}

          {/* Section 2.5: Exam & Diagnostic Reports (Turn-Scoped by Default + Inline Question Picker) */}
          {canAttach && (
            <div className="cp-pop-section" data-testid="ctx-exam-reports">
              <div className="cp-pop-sec-head">
                <span className="cp-pop-sec-label">
                  <ClipboardCheck size={13} aria-hidden="true" />
                  <span>{label("考试与诊断报告", "Exams & Reports")}</span>
                </span>
                <span className="cp-pop-sec-hint">
                  {examStatus === "ready" && exams.length > 0
                    ? label(`${exams.length} 场 · 单轮挂载`, `${exams.length} · Turn-scoped`)
                    : label("单轮挂载 · 可固定", "Turn-scoped · Pinnable")}
                </span>
              </div>

              {exams.length > 2 && (
                <label className="cp-pop-search-wrap">
                  <Search size={13} aria-hidden="true" />
                  <input
                    type="search"
                    className="cp-pop-search-input"
                    data-testid="ctx-exam-search"
                    aria-label={label("搜索考试与诊断报告", "Search exams and reports")}
                    placeholder={label("搜索考试标题…", "Search exam title…")}
                    value={examQuery}
                    onChange={(event) => setExamQuery(event.target.value)}
                  />
                </label>
              )}

              {examStatus === "loading" && (
                <SkeletonRows
                  rows={2}
                  compact
                  label={label("正在加载考试报告…", "Loading exam reports…")}
                />
              )}

              {examStatus === "error" && (
                <div className="cp-pop-exam-degraded" role="alert" data-testid="ctx-exam-error">
                  <p className="cp-pop-empty-note">
                    {label("考试列表暂时无法加载。", "Could not load recent exams.")}
                  </p>
                  <div className="cp-pop-exam-degraded-actions">
                    <button
                      type="button"
                      className="cp-pop-inline-link"
                      onClick={() => setExamReloadNonce((n) => n + 1)}
                    >
                      {label("重新加载考试列表", "Reload exams")}
                    </button>
                    {activeReportId ? (
                      <button
                        type="button"
                        className="cp-pop-inline-link"
                        onClick={() =>
                          toggleContextItem(
                            makeExamAttachment(activeReportId, boundExamTitle, null, english),
                          )
                        }
                      >
                        {label("挂载当前分栏报告", "Attach open report")}
                      </button>
                    ) : null}
                  </div>
                </div>
              )}

              {examStatus === "ready" && exams.length === 0 && (
                <p className="cp-pop-empty-note" data-testid="ctx-exam-empty">
                  {label("还没有已完成的考试或语音面报告。", "No completed exam or voice reports yet.")}{" "}
                  <Link to="/exam" onClick={onClose}>
                    {label("去严肃测评 →", "Open Exams →")}
                  </Link>
                </p>
              )}

              {examStatus === "ready" && exams.length > 0 && (
                <div className="cp-pop-item-list is-scrollable">
                  {orderedExams.map((exam) => {
                    const ctxId = `exam:${exam.id}`;
                    const attached = Boolean(attachedContextIds?.has(ctxId));
                    const expanded = expandedExamId === exam.id;
                    const qCache = examQuestionsCache[exam.id];
                    const isVoice = exam.kind === "voice_mock";
                    const scoreStr =
                      typeof exam.score === "number" && Number.isFinite(exam.score)
                        ? `${exam.score.toFixed(1)}%`
                        : label("已交卷", "Submitted");
                    const dateStr = formatShortDate(exam.completed_at || exam.created_at);
                    const metaParts = [
                      scoreStr,
                      isVoice
                        ? label("语音战报", "Voice report")
                        : exam.question_count
                          ? label(`${exam.question_count} 题`, `${exam.question_count} Qs`)
                          : "",
                      dateStr,
                      activeReportId === exam.id ? label("当前分栏", "Open pane") : "",
                    ].filter(Boolean);

                    return (
                      <div
                        key={exam.id}
                        className={`cp-pop-exam-card${attached ? " is-selected" : ""}${expanded ? " is-expanded" : ""}`}
                        data-testid={`ctx-exam-row-${exam.id}`}
                      >
                        <div className="cp-pop-exam-main">
                          <button
                            type="button"
                            className="cp-pop-exam-pick"
                            data-testid={`ctx-exam-pick-${exam.id}`}
                            disabled={disabled}
                            onClick={() =>
                              toggleContextItem(
                                makeExamAttachment(exam.id, exam.title, exam.score, english),
                              )
                            }
                          >
                            <span className="cp-pop-row-icon" aria-hidden="true">
                              <ClipboardCheck size={14} />
                            </span>
                            <span className="cp-pop-row-copy">
                              <strong>{exam.title}</strong>
                              <small>{metaParts.join(" · ")}</small>
                            </span>
                            {attached ? (
                              <span className="cp-pop-check" aria-hidden="true">
                                <Check size={14} strokeWidth={2.3} />
                              </span>
                            ) : null}
                          </button>
                          {!isVoice && (
                            <button
                              type="button"
                              className="cp-pop-exam-expand"
                              data-testid={`ctx-exam-expand-${exam.id}`}
                              aria-expanded={expanded}
                              disabled={disabled}
                              onClick={() => toggleExpandExam(exam.id)}
                            >
                              <span>
                                {expanded
                                  ? label("收起", "Hide")
                                  : label("选题目", "Questions")}
                              </span>
                              {expanded ? (
                                <ChevronUp size={12} aria-hidden="true" />
                              ) : (
                                <ChevronDown size={12} aria-hidden="true" />
                              )}
                            </button>
                          )}
                        </div>

                        {expanded && (
                          <div className="cp-pop-exam-sublist" data-testid={`ctx-exam-questions-${exam.id}`}>
                            {qCache?.status === "loading" && (
                              <SkeletonRows rows={2} compact label={label("加载题目…", "Loading questions…")} />
                            )}
                            {qCache?.status === "error" && (
                              <p className="cp-pop-empty-note">
                                {label("题目加载失败，可直接点击上方挂载整场报告。", "Could not load questions; you can still attach the full report above.")}
                              </p>
                            )}
                            {qCache?.status === "ready" && qCache.items.length === 0 && (
                              <p className="cp-pop-empty-note">
                                {label("该场报告暂无可单独挂载的题目。", "No individual questions available in this report.")}
                              </p>
                            )}
                            {qCache?.status === "ready" &&
                              qCache.items.map((q) => {
                                const qCtxId = `exam-q:${exam.id}:${q.order_no}`;
                                const qAttached = Boolean(attachedContextIds?.has(qCtxId));
                                const cleanTitle = cleanQuestionTitle(q.title || "");
                                const pts =
                                  typeof q.points === "number" && typeof q.max_points === "number"
                                    ? `${Number(q.points.toFixed(2))}/${q.max_points}`
                                    : "";
                                const isMissed = ["WRONG", "FAIL", "UNANSWERED"].includes(
                                  String(q.verdict || "").toUpperCase(),
                                );
                                return (
                                  <button
                                    key={q.order_no}
                                    type="button"
                                    className={`cp-pop-exam-subrow${qAttached ? " is-selected" : ""}`}
                                    data-testid={`ctx-exam-${exam.id}-q-${q.order_no}`}
                                    disabled={disabled}
                                    onClick={() =>
                                      toggleContextItem(
                                        makeExamQuestionAttachment(exam.id, q.order_no, {
                                          questionTitle: cleanTitle,
                                          examTitle: exam.title,
                                          english,
                                        }),
                                      )
                                    }
                                  >
                                    <Target size={12} aria-hidden="true" />
                                    <span className="cp-pop-exam-subcopy">
                                      {label(`第 ${q.order_no} 题`, `Q${q.order_no}`)}
                                      {cleanTitle ? ` · ${cleanTitle}` : ""}
                                    </span>
                                    {pts ? (
                                      <small className={`cp-pop-exam-subscore${isMissed ? " is-missed" : ""}`}>
                                        {pts}
                                      </small>
                                    ) : null}
                                    {qAttached ? (
                                      <Check size={13} strokeWidth={2.3} aria-hidden="true" />
                                    ) : null}
                                  </button>
                                );
                              })}
                          </div>
                        )}
                      </div>
                    );
                  })}
                  {orderedExams.length === 0 && (
                    <p className="cp-pop-empty-note">
                      {label("没有匹配的考试报告。", "No matching exam reports.")}
                    </p>
                  )}
                </div>
              )}
            </div>
          )}

          {/* Section 3: Existing Workspace Projects (Clean Search + Single-Column List) */}
          {canAttach && (
            <div className="cp-pop-section" data-testid="ctx-existing-projects">
              <div className="cp-pop-sec-head">
                <span className="cp-pop-sec-label">
                  {effectiveRepoScan
                    ? label("已有项目档案", "Workspace Projects")
                    : label("已有商业案例", "Workspace Cases")}
                </span>
                {projectStatus === "ready" ? (
                  <span className="cp-pop-sec-count">{projects.length}</span>
                ) : null}
              </div>

              <label className="cp-pop-search-wrap">
                <Search size={13} aria-hidden="true" />
                <input
                  type="search"
                  className="cp-pop-search-input"
                  aria-label={
                    effectiveRepoScan
                      ? label("搜索已有项目", "Search workspace projects")
                      : label("搜索已有案例", "Search workspace cases")
                  }
                  placeholder={
                    effectiveRepoScan
                      ? label("搜索项目名称…", "Search project name…")
                      : label("搜索案例名称…", "Search case name…")
                  }
                  value={projectQuery}
                  onChange={(event) => setProjectQuery(event.target.value)}
                />
              </label>

              {projectStatus === "loading" && (
                <SkeletonRows
                  rows={3}
                  compact
                  label={
                    effectiveRepoScan
                      ? label("正在加载项目…", "Loading projects…")
                      : label("正在加载案例…", "Loading cases…")
                  }
                />
              )}
              {projectStatus === "error" && (
                <p className="cp-pop-empty-note" role="alert">
                  {effectiveRepoScan
                    ? label("项目加载失败，请关闭后重试。", "Could not load projects.")
                    : label("案例加载失败，请关闭后重试。", "Could not load cases.")}
                </p>
              )}
              {projectStatus === "ready" && projects.length === 0 && (
                <p className="cp-pop-empty-note">
                  {effectiveRepoScan
                    ? label("还没有项目档案。", "No workspace projects yet.")
                    : label("还没有商业案例。", "No workspace cases yet.")}{" "}
                  <Link to="/library/projects" onClick={onClose}>
                    {effectiveRepoScan ? label("去资料库添加 →", "Open Library →") : label("打开案例库 →", "Open Cases →")}
                  </Link>
                </p>
              )}
              {projectStatus === "ready" && projects.length > 0 && (
                <div className="cp-pop-item-list is-scrollable">
                  {filteredProjects.map((project) => {
                    const ctxId = `project-${project.id}`;
                    const attached = Boolean(attachedContextIds?.has(ctxId));
                    return (
                      <button
                        key={project.id}
                        type="button"
                        className={`cp-pop-row${attached ? " is-selected" : ""}`}
                        data-testid={`ctx-project-${project.id}`}
                        disabled={disabled}
                        onClick={() =>
                          toggleContextItem({
                            id: ctxId,
                            kind: "project",
                            ref_id: project.id,
                            label: project.name,
                          })
                        }
                      >
                        <span className="cp-pop-row-icon" aria-hidden="true">
                          <FolderOpen size={13.5} />
                        </span>
                        <span className="cp-pop-row-copy">
                          <strong>{project.name}</strong>
                        </span>
                        {attached ? (
                          <span className="cp-pop-check" aria-hidden="true">
                            <Check size={14} strokeWidth={2.3} />
                          </span>
                        ) : null}
                      </button>
                    );
                  })}
                  {filteredProjects.length === 0 && (
                    <p className="cp-pop-empty-note">
                      {label("没有匹配的项目。", "No matching projects.")}
                    </p>
                  )}
                </div>
              )}
            </div>
          )}
        </div>

        {/* Quiet 1-Line Footer (Replaces bloated 5-tile KnowledgeScopeSummaryBar + NL prose hint) */}
        <footer className="cp-pop-foot" data-testid="chat-knowledge-scope-bar">
          <span className="cp-pop-foot-left">
            <span className="cp-pop-foot-dot" aria-hidden="true" />
            <span>
              {kbTotalReady !== null
                ? label(
                    `资料库 ${kbTotalReady} 份已自动查证`,
                    `${kbTotalReady} library items auto-searched`,
                  )
                : label("资料库已开启自动查证", "Library auto-search enabled")}
            </span>
          </span>
          <Link
            to="/library/materials?tab=docs"
            className="cp-pop-foot-link"
            data-testid="chat-scope-manage-link"
            onClick={onClose}
          >
            {label("管理资料库 →", "Manage Library →")}
          </Link>
        </footer>
      </section>
    </>
  );
}
