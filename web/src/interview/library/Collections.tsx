import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { AlertTriangle } from "lucide-react";
import {
  normalizePackCatalogResponse,
  resolveActivePack,
  type PackUiCapabilities,
} from "../../api/auth";
import { api, type ExamHistoryPage, type ExamsData } from "../../api/client";
import { masteryStatusLabel, type MasteryStatus } from "../../api/curriculum";
import { CurriculumImportModal } from "./CurriculumImportModal";
import { MaterialsCurriculumPanel } from "./MaterialsCurriculumPanel";

type ProjectProfile = Partial<
  Record<
    "background" | "role" | "responsibilities" | "stack" | "decisions" | "challenges" | "outcomes" | "boundaries",
    string
  >
>;
interface ProjectRecord {
  id: number;
  name: string;
  kind?: string;
  profile?: ProjectProfile;
  meta?: { kind?: string; profile?: ProjectProfile };
  repo_url?: string;
}
import { requireProjectReceipt, uploadProjectMaterial } from "../kit/safeMaterialUpload";
import { UnifiedProse } from "../kit/UnifiedProse";
import { useIsMobile } from "../mobile/useMobileViewport";
import { usePackCapabilities } from "../packCapabilities";
import KnowledgeBaseWorkspace from "./KnowledgeBaseWorkspace";
import { KnowledgeScopeSummaryBar } from "./KnowledgeScopeSummaryBar";
import Podcasts from "./Podcasts";
import ShortlistedJdsPanel from "./ShortlistedJdsPanel";
import {
  localizeScanSummary,
  ProjectDeepReportDrawer,
  type ProjectAutopilotStatus,
} from "./ProjectDeepReportDrawer";
import {
  ButtonLink,
  chatLink,
  chatPromptLink,
  dateText,
  matches,
  PageTitle,
  QueryState,
  reveal,
  usePanelOrigin,
  Row,
  Search,
  type Items,
  useAction,
  useRead,
} from "./ui";

type ProjectDossierMeta = {
  kind?: string;
  description?: string;
  profile?: ProjectProfile;
  stack?: string[];
  key_highlights?: string[];
  interview_probes?: string[];
  source_url?: string | null;
  source_kind?: string | null;
  source_filename?: string | null;
  latest_card_phase?: "fast" | "deep";
  platform_label?: string | null;
  fetch_status?: string | null;
  fetch_warning?: string | null;
  platform_guidance?: string | null;
  needs_manual_supplement?: boolean;
  raw_file_persisted?: boolean;
  deep_synthesized?: boolean;
  generation_mode?: string | null;
  profile_updated_at?: string | null;
};

type EnrichedProject = Omit<ProjectRecord, "meta"> & {
  description?: string | null;
  last_scanned_at?: string | null;
  meta?: ProjectDossierMeta | null;
  autopilot?: ProjectAutopilotStatus | null;
};

type ProjectScanResponse = {
  imported?: boolean;
  project?: EnrichedProject | null;
  projects?: EnrichedProject[];
  dossier?: {
    name?: string;
    summary?: string;
    stack?: string[];
    key_highlights?: string[];
    interview_probes?: string[];
    provider?: string;
    platform_label?: string;
  };
  memories_updated?: Array<{ id: number; content: string; mtype: string }>;
  raw_file_persisted?: boolean;
  autopilot?: ProjectAutopilotStatus | null;
  fetch_status?: string;
  fetch_warning?: string;
  platform_guidance?: string;
  fallback_actions?: string[];
};

const PASTE_SOURCE_PLATFORMS: Array<{ value: string; label: string }> = [
  { value: "pasted_text", label: "简历 / 自由文本" },
  { value: "linkedin", label: "LinkedIn" },
  { value: "zhipin", label: "Boss直聘" },
  { value: "liepin", label: "猎聘" },
  { value: "maimai", label: "脉脉" },
  { value: "lagou", label: "拉勾" },
  { value: "zhaopin", label: "智联招聘" },
  { value: "51job", label: "前程无忧" },
  { value: "nowcoder", label: "牛客" },
  { value: "portfolio", label: "个人作品集 / 博客" },
];

const KIND_BADGE_LABELS: Record<string, string> = {
  github: "GitHub 链接",
  gitcode: "GitCode 链接",
  gitee: "Gitee 码云",
  gitlab: "GitLab 链接",
  bitbucket: "Bitbucket 链接",
  linkedin: "LinkedIn 经历",
  zhipin: "Boss直聘简历",
  liepin: "猎聘简历",
  maimai: "脉脉档案",
  lagou: "拉勾简历",
  zhaopin: "智联招聘",
  "51job": "前程无忧",
  nowcoder: "牛客",
  juejin: "掘金",
  csdn: "CSDN",
  zhihu: "知乎",
  yuque: "语雀",
  notion: "Notion",
  feishu: "飞书文档",
  pasted_text: "文本导入",
  resume: "简历解析",
  ephemeral_upload: "文件导入",
  local_card: "本机项目卡",
};

function extractStackPills(project: EnrichedProject): string[] {
  const fromMeta = Array.isArray(project.meta?.stack) ? project.meta!.stack : [];
  const profile = project.profile ?? project.meta?.profile;
  const fromProfile = (profile?.stack ?? "")
    .split(/[,，、;\n]+/)
    .map((s) => s.trim())
    .filter(Boolean);
  return [...new Set([...fromMeta, ...fromProfile])].slice(0, 12);
}

function projectSummary(project: EnrichedProject): string {
  const profile = project.profile ?? project.meta?.profile;
  const summary =
    profile?.background?.trim() ||
    project.description?.trim() ||
    project.meta?.description?.trim() ||
    profile?.outcomes?.trim() ||
    profile?.responsibilities?.trim() ||
    "";
  return localizeScanSummary(summary);
}

function projectSourceUrl(project: EnrichedProject): string {
  return (project.repo_url || project.meta?.source_url || "").trim();
}

function projectSourceBadge(project: EnrichedProject): string {
  const kind = (project.meta?.kind || project.kind || "").toLowerCase();
  if (project.meta?.platform_label) return project.meta.platform_label;
  if (kind && KIND_BADGE_LABELS[kind]) return KIND_BADGE_LABELS[kind];
  const url = projectSourceUrl(project);
  if (url) {
    if (/github\.com/i.test(url)) return "GitHub 链接";
    if (/gitee\.com/i.test(url)) return "Gitee 码云";
    if (/gitlab\.com/i.test(url)) return "GitLab 链接";
    if (/gitcode\.com/i.test(url)) return "GitCode 链接";
    if (/linkedin\.com/i.test(url)) return "LinkedIn 经历";
    if (/zhipin\.com/i.test(url)) return "Boss直聘简历";
    if (/liepin\.com/i.test(url)) return "猎聘简历";
    if (/maimai\.cn/i.test(url)) return "脉脉档案";
    if (/lagou\.com/i.test(url)) return "拉勾简历";
    if (/zhaopin\.com/i.test(url)) return "智联招聘";
    if (/51job\.com/i.test(url)) return "前程无忧";
    if (/nowcoder\.com/i.test(url)) return "牛客";
    return "在线链接";
  }
  if (project.meta?.raw_file_persisted === false || kind === "ephemeral_upload") {
    return "文件导入";
  }
  return "项目档案";
}

export function Projects({
  packCapabilities,
  embedded = false,
}: {
  packCapabilities?: Partial<PackUiCapabilities>;
  embedded?: boolean;
} = {}) {
  const ctxCaps = usePackCapabilities();
  const isMobile = useIsMobile();
  const [ingestExpanded, setIngestExpanded] = useState(false);
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState("recent");
  const [ingestTab, setIngestTab] = useState<"url" | "paste">(() =>
    (packCapabilities?.repo_scan ?? ctxCaps.canRepoScan) === false ? "paste" : "url",
  );
  const [resolvedPackCaps, setResolvedPackCaps] = useState<PackUiCapabilities | null>(null);
  const [scanUrl, setScanUrl] = useState("");
  const [pastePlatform, setPastePlatform] = useState("pasted_text");
  const [pasteText, setPasteText] = useState("");
  const [pasteSplitMulti, setPasteSplitMulti] = useState(true);
  const [dragging, setDragging] = useState(false);
  const [scanStatus, setScanStatus] = useState("");
  const [scanWarning, setScanWarning] = useState("");
  const [editingId, setEditingId] = useState<number | null>(null);
  const [editSummary, setEditSummary] = useState("");
  const [editStack, setEditStack] = useState("");
  const [resyncingId, setResyncingId] = useState<number | null>(null);
  const [removing, setRemoving] = useState<EnrichedProject>();
  const [reportDrawerProject, setReportDrawerProject] = useState<EnrichedProject | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const scanAction = useAction();
  const cardAction = useAction();
  const resource = useRead<Items<EnrichedProject>>("/projects");
  const feedbackRef = useRef<HTMLDivElement | null>(null);
  const deviceRequired = [scanAction.errorDetail, cardAction.errorDetail].some(
    (err) => err?.code === "DEVICE_REQUIRED" || err?.code === "DEVICE_OFFLINE",
  );

  useEffect(() => {
    if (scanAction.busy || cardAction.busy) return;
    if (scanAction.error || cardAction.error || scanWarning || scanStatus) {
      feedbackRef.current?.scrollIntoView({ block: "nearest" });
    }
  }, [scanAction.busy, cardAction.busy, scanAction.error, cardAction.error, scanWarning, scanStatus]);

  useEffect(() => {
    let active = true;
    async function loadPackCapabilities() {
      const [packsRaw, obRaw] = await Promise.all([
        api.get("/packs").catch(() => null),
        api.get("/onboarding/state").catch(() => null),
      ]);
      if (!active) return;
      const catalog = normalizePackCatalogResponse(packsRaw);
      const wsInfo =
        obRaw && typeof obRaw === "object" && obRaw.workspace && typeof obRaw.workspace === "object"
          ? (obRaw.workspace as Record<string, unknown>)
          : {};
      const matched = resolveActivePack(catalog.packs, {
        packId: typeof wsInfo.pack_id === "string" ? wsInfo.pack_id : null,
        activePackId: catalog.activePackId,
        industryKey: typeof wsInfo.industry_key === "string" ? wsInfo.industry_key : null,
        showRepoConnector:
          typeof wsInfo.show_repo_connector === "boolean" ? wsInfo.show_repo_connector : null,
      });
      setResolvedPackCaps(matched.ui_capabilities);
      if (matched.ui_capabilities.repo_scan === false) {
        setIngestTab("paste");
      }
    }
    void loadPackCapabilities();
    const onPackChanged = () => {
      void loadPackCapabilities();
    };
    window.addEventListener("interview-pack-changed", onPackChanged);
    window.addEventListener("interview-context-changed", onPackChanged);
    return () => {
      active = false;
      window.removeEventListener("interview-pack-changed", onPackChanged);
      window.removeEventListener("interview-context-changed", onPackChanged);
    };
  }, []);

  const repoScanEnabled =
    packCapabilities?.repo_scan ?? resolvedPackCaps?.repo_scan ?? ctxCaps.canRepoScan;
  const pptxRedactionEnabled =
    packCapabilities?.pptx_redaction ?? resolvedPackCaps?.pptx_redaction ?? ctxCaps.rawCapabilities.pptx_redaction;
  const caseExhibitEnabled =
    packCapabilities?.case_exhibit ?? resolvedPackCaps?.case_exhibit ?? ctxCaps.canCaseExhibit;

  const projects = (resource.data?.items ?? []).filter((item) =>
    matches(
      query,
      item.name,
      projectSummary(item),
      extractStackPills(item).join(" "),
      projectSourceUrl(item),
    ),
  );
  projects.sort((a, b) => (sort === "name" ? a.name.localeCompare(b.name, "zh-CN") : b.id - a.id));

  function handleUrlScan(event: React.FormEvent) {
    event.preventDefault();
    const trimmed = scanUrl.trim();
    if (!trimmed) return;
    setScanWarning("");
    setScanStatus("正在导入链接…");
    void scanAction.run(async () => {
      try {
        const res = await api.post<ProjectScanResponse>("/projects/scan-url", {
          url: trimmed,
          acknowledge_source_transfer: false,
        });
        if (res.imported === false) {
          const detectedProvider = res.dossier?.provider || "";
          if (PASTE_SOURCE_PLATFORMS.some((p) => p.value === detectedProvider)) {
            setPastePlatform(detectedProvider);
          }
          setIngestTab("paste");
          setScanStatus("");
          setScanWarning(
            [res.fetch_warning, res.platform_guidance].filter(Boolean).join(" ") ||
              "该站点受登录墙或反爬限制，已自动切换为粘贴经历文本模式，可直接复制项目段落或拖入导出 PDF 简历。",
          );
          return;
        }
        requireProjectReceipt(res);
        const memCount = res.memories_updated?.length ?? 0;
        setScanUrl("");
        if (res.fetch_warning) {
          setScanWarning([res.fetch_warning, res.platform_guidance].filter(Boolean).join(" "));
        }
        setScanStatus(
          res.fetch_status === "live_edge"
            ? `已通过在线设备导入「${res.project?.name || "项目"}」。`
            : `已导入「${res.project?.name || "项目"}」${memCount ? `，同步 ${memCount} 条长期记忆` : ""}。`,
        );
        resource.reload();
      } catch (err) {
        setScanStatus("");
        throw err;
      }
    });
  }

  function handlePasteImport() {
    const trimmed = pasteText.trim();
    if (trimmed.length < 20 || scanAction.busy) return;
    setScanWarning("");
    setScanStatus("正在由服务器解析粘贴的经历（不调用外部模型）…");
    void scanAction.run(async () => {
      try {
        const res = await api.post<ProjectScanResponse>("/projects/import-text", {
          text: trimmed,
          allow_external_model: false,
          source_platform: pastePlatform,
          split_multiple: pasteSplitMulti,
        });
        requireProjectReceipt(res);
        const count = res.projects?.length || (res.project ? 1 : 0);
        const memCount = res.memories_updated?.length ?? 0;
        const label =
          PASTE_SOURCE_PLATFORMS.find((p) => p.value === pastePlatform)?.label || "粘贴文本";
        setPasteText("");
        setScanStatus(
          `已从「${label}」导入 ${count} 个项目档案${memCount ? `，同步 ${memCount} 条长期记忆` : ""}。`,
        );
        resource.reload();
      } catch (err) {
        setScanStatus("");
        throw err;
      }
    });
  }

  function performEphemeralUpload(file: File) {
    setScanWarning("");
    setScanStatus("正在检查并导入文件…");
    void scanAction.run(async () => {
      try {
        const res = await uploadProjectMaterial<ProjectScanResponse>(file);
        const memCount = res.memories_updated?.length ?? 0;
        const count = res.projects?.length || (res.project ? 1 : 0);
        setScanStatus(
          count > 1
            ? `已自动拆出 ${count} 个项目档案并同步 ${memCount} 条项目记忆。`
            : `已解析「${res.project?.name || "项目档案"}」并同步 ${memCount} 条项目记忆。`,
        );
        resource.reload();
      } catch (err) {
        setScanStatus("");
        throw err;
      } finally {
        if (fileInputRef.current) fileInputRef.current.value = "";
      }
    });
  }

  function handleEphemeralUpload(fileList: FileList | null) {
    const file = fileList?.[0];
    if (!file || scanAction.busy) return;
    if (fileList && fileList.length > 1) {
      setScanStatus("");
      setScanWarning("每次只能导入一个项目文件，本次文件未上传。");
      return;
    }
    performEphemeralUpload(file);
  }

  function handleResync(project: EnrichedProject) {
    setResyncingId(project.id);
    setScanStatus("");
    void cardAction.run(async () => {
      try {
        const res = await api.post<ProjectScanResponse>(`/projects/${project.id}/resync`, {
          acknowledge_source_transfer: false,
        });
        if (res?.project?.id !== project.id || !["live", "live_edge"].includes(res.fetch_status ?? "")) {
          throw new Error("未收到该项目的同步回执，请刷新后重试。");
        }
        const memCount = res.memories_updated?.length ?? 0;
        setScanStatus(`已同步「${project.name}」最新链接信息${memCount ? `，刷新 ${memCount} 条项目记忆` : ""}。`);
        resource.reload();
      } finally {
        setResyncingId(null);
      }
    });
  }

  function handleSaveInlineEdit(project: EnrichedProject) {
    void cardAction.run(async () => {
      await api.patch(`/projects/${project.id}/profile`, {
        profile: {
          background: editSummary.trim(),
          stack: editStack.trim(),
        },
      });
      setEditingId(null);
      setScanStatus(`已保存「${project.name}」摘要微调。`);
      resource.reload();
    });
  }

  const showMobileIngestToggle = isMobile && (resource.data?.items?.length ?? 0) > 0;
  const showIngestPanel = !showMobileIngestToggle || ingestExpanded;
  const mobileIngestToggleBtn = showMobileIngestToggle ? (
    <button
      type="button"
      className="ial-button ial-primary"
      data-testid="project-toggle-ingest-btn"
      aria-expanded={ingestExpanded}
      onClick={() => setIngestExpanded((open) => !open)}
    >
      {ingestExpanded
        ? "收起导入"
        : repoScanEnabled
          ? "+ 添加项目 / 简历"
          : "+ 添加商业案例"}
    </button>
  ) : null;

  return (
    <>
      {embedded ? (
        <div className="cp-embedded-section-head">
          <p className="ial-muted">
            {repoScanEnabled
              ? "粘贴项目链接、经历文本或上传简历，提取脱敏项目档案供对话与模考查证。"
              : "粘贴已脱敏的咨询经历，或上传 PPTX、PDF 提取案例与个人经历。"}
          </p>
          <div className="cp-embedded-head-actions">
            {mobileIngestToggleBtn}
            {repoScanEnabled && <ButtonLink to="/settings?tab=devices">设备设置</ButtonLink>}
          </div>
        </div>
      ) : (
        <PageTitle
          title={repoScanEnabled ? "经历与项目库" : "商业案例与经历库"}
          intro={
            repoScanEnabled
              ? "粘贴项目链接、经历文本或上传简历。"
              : "粘贴已脱敏的咨询经历，或上传 PPTX、PDF 提取案例与个人经历。"
          }
        >
          {mobileIngestToggleBtn}
          {repoScanEnabled && <ButtonLink to="/settings?tab=devices">设备设置</ButtonLink>}
        </PageTitle>
      )}

      {showIngestPanel && (
      <section className="ial-panel cp-proj-ingest-panel" aria-label="导入经历和项目">
        <div className="cp-proj-ingest-grid">
          {repoScanEnabled && ingestTab === "url" ? (
            <form className="cp-proj-url-box" onSubmit={handleUrlScan}>
              <div className="cp-proj-box-head">
                <h3>在线链接</h3>
                <button
                  type="button"
                  className="ial-button"
                  data-testid="project-switch-paste-tab"
                  onClick={() => setIngestTab("paste")}
                >
                  改用粘贴经历
                </button>
              </div>
              <p className="cp-proj-box-desc">
                GitHub、Gitee 等仓库由配对的在线设备读取。简历或作品集若需登录，请粘贴经历或上传 PDF。
              </p>
              <div className="cp-proj-url-row">
                <input
                  type="url"
                  aria-label="项目或在线简历链接"
                  data-testid="project-url-input"
                  placeholder="粘贴仓库、作品集或简历链接"
                  value={scanUrl}
                  disabled={scanAction.busy}
                  onChange={(event) => setScanUrl(event.target.value)}
                />
                <button
                  type="submit"
                  className="ial-button ial-primary"
                  data-testid="project-url-submit"
                  disabled={scanAction.busy || !scanUrl.trim()}
                >
                  {scanAction.busy ? "扫描中…" : "扫描链接"}
                </button>
              </div>
            </form>
          ) : (
            <div className="cp-proj-url-box" data-testid="project-paste-box">
              <div className="cp-proj-box-head">
                <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                  <h3>{repoScanEnabled ? "粘贴项目经历" : "粘贴咨询经历"}</h3>
                  {repoScanEnabled && (
                    <button
                      type="button"
                      className="ial-button"
                      data-testid="project-switch-url-tab"
                      onClick={() => setIngestTab("url")}
                      >
                      返回链接扫描
                    </button>
                  )}
                </div>
                <select
                  aria-label="经历来源平台"
                  data-testid="project-paste-platform"
                  value={pastePlatform}
                  disabled={scanAction.busy}
                  onChange={(event) => setPastePlatform(event.target.value)}
                >
                  {PASTE_SOURCE_PLATFORMS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </div>
              <p className="cp-proj-box-desc">
                {repoScanEnabled
                  ? "从招聘网站或简历复制项目经历，提取技术栈和量化成果。"
                  : "请先隐去客户实名，再提取问题、假设和量化成果。"}
              </p>
              <textarea
                rows={4}
                aria-label="项目或简历经历文本"
                data-testid="project-paste-textarea"
                placeholder={
                  repoScanEnabled
                    ? "粘贴 1 至 6 段项目经历，至少 20 字"
                    : "粘贴 1 至 6 段咨询或战略分析经历，至少 20 字"
                }
                value={pasteText}
                disabled={scanAction.busy}
                onChange={(event) => setPasteText(event.target.value)}
                className="cp-proj-paste-text"
              />
              <div className="cp-proj-paste-actions">
                <label>
                  <input
                    type="checkbox"
                    checked={pasteSplitMulti}
                    disabled={scanAction.busy}
                    onChange={(event) => setPasteSplitMulti(event.target.checked)}
                  />
                  <span>{repoScanEnabled ? "自动拆分项目" : "自动拆分案例"}</span>
                </label>
                <button
                  type="button"
                  className="ial-button ial-primary"
                  data-testid="project-paste-submit"
                  disabled={scanAction.busy || pasteText.trim().length < 20}
                  onClick={handlePasteImport}
                >
                  {scanAction.busy
                    ? "解析中…"
                    : repoScanEnabled
                      ? "解析并导入项目"
                      : "解析并导入案例"}
                </button>
              </div>
            </div>
          )}

          <div
            className={`cp-proj-dropzone${dragging ? " is-dragging" : ""}`}
            data-testid="project-ephemeral-dropzone"
            role="button"
            tabIndex={scanAction.busy ? -1 : 0}
            aria-disabled={scanAction.busy}
            onKeyDown={(event) => {
              if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                if (!scanAction.busy) fileInputRef.current?.click();
              }
            }}
            onClick={() => { if (!scanAction.busy) fileInputRef.current?.click(); }}
            onDragOver={(event) => {
              event.preventDefault();
              setDragging(true);
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={(event) => {
              event.preventDefault();
              setDragging(false);
              handleEphemeralUpload(event.dataTransfer.files);
            }}
          >
            <input
              ref={fileInputRef}
              type="file"
              hidden
              data-testid="project-ephemeral-file"
              aria-label={repoScanEnabled ? "选择本地简历或项目压缩包" : "选择本地简历或商业案例文档"}
              accept={
                repoScanEnabled
                  ? ".pptx,.pdf,.docx,.html,.htm,.md,.markdown,.txt,.json,.zip"
                  : ".pptx,.pdf,.docx,.html,.htm,.md,.markdown,.txt"
              }
              onChange={(event) => handleEphemeralUpload(event.target.files)}
            />
            <div className="cp-proj-drop-title">
              {scanAction.busy
                ? "导入中…"
                : pptxRedactionEnabled
                  ? "点击或拖入案例 PPTX、PDF 或简历"
                  : "选择或拖入简历、项目材料"}
            </div>
            <p className="cp-proj-drop-formats">
              {pptxRedactionEnabled
                ? "支持 PPTX（含演讲者备注）· PDF · DOCX · Markdown · TXT · 选择后直接解析"
                : "支持 PPTX、PDF、DOCX、HTML、JSON、Markdown、TXT。项目 ZIP 仅限本机自托管。"}
            </p>
            <div className="cp-privacy-badge" data-testid="ephemeral-privacy-badge">
              保存提取的项目档案与记忆，不长期保存原文件。
            </div>
          </div>
        </div>
      </section>
      )}

      <div ref={feedbackRef} className="cp-proj-feedback">
        <QueryState error={scanAction.error} errorDetail={scanAction.errorDetail} />
        <QueryState error={cardAction.error} errorDetail={cardAction.errorDetail} />
        {scanWarning && (
          <p className="cp-status-toast is-warning" role="alert" data-testid="project-scan-warning">
            {scanWarning}
          </p>
        )}
        {scanStatus && (
          <p className="cp-status-toast" role="status">
            {scanStatus}
          </p>
        )}
        {deviceRequired && (
          <p className="cp-proj-recovery">
            请在<Link to="/settings?tab=devices">设备设置</Link>中配对或一键唤醒本机（或在终端运行 <code>interviewbuddy up</code>）后重试。
          </p>
        )}
      </div>

      <section className="ial-panel">
        <div className="ial-toolbar">
          <Search
            value={query}
            onChange={setQuery}
            placeholder={repoScanEnabled ? "搜项目或技术栈" : "搜案例或商业主题"}
            label={repoScanEnabled ? "搜索项目名、技术栈或摘要" : "搜索案例名称或商业主题"}
          />
          <select
            aria-label={repoScanEnabled ? "项目排序" : "案例排序"}
            value={sort}
            onChange={(event) => setSort(event.target.value)}
          >
            <option value="recent">最新解析</option>
            <option value="name">{repoScanEnabled ? "按项目名" : "按案例名"}</option>
          </select>
          <span className="ial-spacer" />
          <small className="cp-tabular">
            {resource.data ? `共 ${resource.data.items.length} 项经历` : ""}
          </small>
        </div>

        <QueryState
          {...resource}
          retry={resource.reload}
          empty={
            resource.data && !projects.length
              ? query
                ? repoScanEnabled
                  ? "没有符合条件的项目经历。"
                  : "没有符合条件的商业案例经历。"
                : repoScanEnabled
                  ? "还没有项目档案。可以先粘贴一段项目经历，或上传简历。"
                  : "还没有商业案例档案。可以先粘贴一段咨询经历，或上传案例 PPTX / 简历。"
              : undefined
          }
        />

        {projects.length > 0 && (
          <div className="cp-proj-card-grid">
            {projects.map((project) => {
              const phase = project.meta?.latest_card_phase;
              const history = project.autopilot?.latest_valid_report || project.autopilot?.latest_run;
              const summary = projectSummary(project);
              const stacks = extractStackPills(project);
              const url = projectSourceUrl(project);
              const highlights = (project.meta?.key_highlights ?? []).filter((item) => item && !summary.includes(item));
              const probes = project.meta?.interview_probes ?? [];
              const isEditing = editingId === project.id;

              return (
                <article
                  key={project.id}
                  className="cp-proj-card"
                  data-testid={`project-card-${project.id}`}
                >
                  <header className="cp-proj-card-head">
                    <div className="cp-proj-card-title-row">
                      <h3>{project.name}</h3>
                      <span className="cp-proj-source-pill">{projectSourceBadge(project)}</span>
                    </div>
                    {project.last_scanned_at ? (
                      <small className="cp-tabular">
                        更新于 {dateText(project.last_scanned_at)}
                      </small>
                    ) : null}
                  </header>

                  {isEditing ? (
                    <form
                      className="cp-proj-inline-form"
                      onSubmit={(event) => {
                        event.preventDefault();
                        handleSaveInlineEdit(project);
                      }}
                    >
                      <label>
                        {repoScanEnabled ? "项目摘要与本人核心贡献" : "案例摘要与本人核心贡献"}
                        <textarea
                          aria-label={`编辑 ${project.name} 摘要`}
                          rows={3}
                          maxLength={5000}
                          value={editSummary}
                          onChange={(event) => setEditSummary(event.target.value)}
                        />
                      </label>
                      <label>
                        {repoScanEnabled ? "技术栈标签（逗号分隔）" : "商业方法与行业标签（逗号分隔）"}
                        <input
                          aria-label={repoScanEnabled ? `编辑 ${project.name} 技术栈` : `编辑 ${project.name} 行业标签`}
                          value={editStack}
                          onChange={(event) => setEditStack(event.target.value)}
                        />
                      </label>
                      <div className="ial-actions">
                        <button
                          type="submit"
                          className="ial-button ial-primary"
                          disabled={cardAction.busy}
                        >
                          保存微调
                        </button>
                        <button
                          type="button"
                          className="ial-button"
                          disabled={cardAction.busy}
                          onClick={() => setEditingId(null)}
                        >
                          取消
                        </button>
                      </div>
                    </form>
                  ) : (
                    <>
                      {project.meta?.needs_manual_supplement && project.meta?.fetch_warning ? (
                        <p className="cp-proj-fetch-warning">
                          <AlertTriangle size={14} aria-hidden="true" />
                          <span>
                            {project.meta.fetch_warning}
                            {project.meta.platform_guidance ? ` ${project.meta.platform_guidance}` : ""}
                          </span>
                        </p>
                      ) : null}

                      <p className="cp-proj-summary">
                        {summary || "暂无摘要，可编辑补充个人贡献。"}
                      </p>

                      {stacks.length > 0 && (
                        <div className="cp-pill-row" aria-label={repoScanEnabled ? "技术栈" : "商业标签"}>
                          {stacks.map((tag) => (
                            <span key={tag} className="cp-stack-pill">
                              {tag}
                            </span>
                          ))}
                        </div>
                      )}

                      {highlights.length > 0 && (
                        <ul className="cp-proj-highlights">
                          {highlights.slice(0, 3).map((item, idx) => (
                            <li key={idx}>{item}</li>
                          ))}
                        </ul>
                      )}

                      {probes.length > 0 && (
                        <p className="cp-proj-probe-hint">
                          <strong>
                            {project.meta?.deep_synthesized ? "高频追问：" : "常见追问："}
                          </strong>
                          {probes[0]}
                        </p>
                      )}

                      {repoScanEnabled && (phase || url && project.autopilot?.user_status) && (
                        <p className="ial-muted cp-proj-receipt">
                          {phase === "deep" ? "已同步本机分析结果。" : project.autopilot?.user_status}
                        </p>
                      )}

                      <div className="cp-proj-card-actions">
                        <ButtonLink
                          to={chatPromptLink(`/grill ${project.name}`, { projectId: project.id })}
                          primary
                        >
                          在聊天中深挖
                        </ButtonLink>
                        {caseExhibitEnabled && (
                          <ButtonLink
                            to={chatPromptLink(`/case ${project.name}`, { projectId: project.id })}
                          >
                            案例推演
                          </ButtonLink>
                        )}
                        {repoScanEnabled &&
                          (history || phase) && (
                            <button
                              type="button"
                              className="ial-button"
                              data-testid={`project-deep-report-${project.id}`}
                              onClick={() => setReportDrawerProject(project)}
                            >
                              {phase === "fast" ? "查看项目卡" : phase ? "查看本机分析" : "查看历史报告"}
                            </button>
                          )}
                        {repoScanEnabled && url && (
                          <button
                            type="button"
                            className="ial-button"
                            data-testid={`project-resync-${project.id}`}
                            disabled={cardAction.busy}
                            onClick={() => handleResync(project)}
                          >
                            {resyncingId === project.id ? "同步中…" : "同步链接"}
                          </button>
                        )}
                        <button
                          type="button"
                          className="ial-button"
                          disabled={cardAction.busy}
                          onClick={() => {
                            setEditingId(project.id);
                            setEditSummary(summary);
                            setEditStack(stacks.join(", "));
                            setRemoving(undefined);
                          }}
                        >
                          编辑摘要
                        </button>
                        <button
                          type="button"
                          className="ial-button"
                          disabled={cardAction.busy}
                          onClick={() => {
                            setRemoving(project);
                            setEditingId(null);
                          }}
                        >
                          归档
                        </button>
                      </div>
                    </>
                  )}
                </article>
              );
            })}
          </div>
        )}

        {reportDrawerProject && (
          <ProjectDeepReportDrawer
            projectId={reportDrawerProject.id}
            projectName={reportDrawerProject.name}
            onClose={() => setReportDrawerProject(null)}
          />
        )}

        {removing && (
          <div className="ial-inset cp-proj-archive-confirm" ref={reveal}>
            <p>
              {repoScanEnabled
                ? `将「${removing.name}」从经历与项目库归档？关联的项目记忆将停用，正在运行的分析将取消。`
                : `将「${removing.name}」从商业案例库归档？关联的案例记忆将停用。`}
            </p>
            {projectSummary(removing) && <p className="cp-proj-summary">{projectSummary(removing).slice(0, 160)}</p>}
            <div className="ial-actions">
              <button
                type="button"
                className="ial-button"
                disabled={cardAction.busy}
                onClick={() => setRemoving(undefined)}
              >
                取消
              </button>
              <button
                type="button"
                className="ial-button ial-primary"
                disabled={cardAction.busy}
                onClick={() =>
                  void cardAction.run(async () => {
                    await api.del(`/projects/${removing.id}`);
                    setRemoving(undefined);
                    resource.reload();
                  })
                }
              >
                {repoScanEnabled ? "归档项目" : "归档案例"}
              </button>
            </div>
          </div>
        )}
      </section>
    </>
  );
}

type Attempt = ExamsData["history"][number] & { created_at?: string };
const examStatus: Record<string, string> = {
  CREATED: "待开始",
  ACTIVE: "进行中",
  SUBMITTED: "已交卷",
  TRANSCRIPT_CONFIRMED: "已确认答卷",
  SCORING: "评分中",
  COMPLETED: "已完成",
  ABORTED: "已结束",
  EXPIRED: "已到期",
  SCORING_FAILED: "评分失败",
  SCORING_RETRY_WAIT: "等待重试",
  NEEDS_REVIEW: "待复核",
  FROZEN: "已交卷",
};
const resumable = new Set(["CREATED", "ACTIVE"]);
const reportable = new Set([
  "COMPLETED",
  "SCORING",
  "FROZEN",
  "SCORING_FAILED",
  "SCORING_RETRY_WAIT",
  "NEEDS_REVIEW",
]);

export function History() {
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("");
  const [sort, setSort] = useState("recent");
  const [additional, setAdditional] = useState<ExamHistoryPage[]>([]);
  const source = useRead<ExamHistoryPage>("/exams/history");
  const action = useAction();
  const last = additional[additional.length - 1] ?? source.data;
  const rows: Attempt[] = [
    ...new Map(
      [source.data, ...additional]
        .flatMap((page) => page?.history ?? [])
        .map((row) => [row.id, row]),
    ).values(),
  ].filter((row) => (!status || row.status === status) && matches(query, row.title));
  if (sort === "score") rows.sort((a, b) => (b.score ?? -1) - (a.score ?? -1));

  return (
    <>
      <PageTitle
        title="评测历史"
        intro={source.data ? `${source.data.total_count} 次正式考试与模拟记录` : undefined}
      />
      <section className="ial-panel">
        <div className="ial-toolbar">
          <Search value={query} onChange={setQuery} placeholder="搜索已加载记录" />
          <select
            aria-label="考试状态"
            value={status}
            onChange={(event) => setStatus(event.target.value)}
          >
            <option value="">全部状态</option>
            {Object.entries(examStatus).map(([key, label]) => (
              <option key={key} value={key}>
                {label}
              </option>
            ))}
          </select>
          <select
            aria-label="考试排序"
            value={sort}
            onChange={(event) => setSort(event.target.value)}
          >
            <option value="recent">从新到旧</option>
            <option value="score">已加载记录按得分</option>
          </select>
          <span className="ial-spacer" />
          <ButtonLink to="/exam" primary>
            去组卷考核
          </ButtonLink>
        </div>
        <QueryState
          {...source}
          retry={source.reload}
          empty={
            source.data && !rows.length
              ? last?.next_cursor
                ? "已加载的记录中没有匹配结果。"
                : "暂无符合条件的考试记录。"
              : undefined
          }
        />
        <ol className="ial-list">
          {rows.map((row) => {
            const isReportable = reportable.has(row.status);
            const isResumable = !isReportable && resumable.has(row.status);
            const rowHref = isReportable
              ? `/exam/${row.id}/report`
              : isResumable
                ? `/exam/${row.id}`
                : undefined;
            const rowActionLabel = isReportable
              ? "查看报告"
              : isResumable
                ? row.status === "CREATED"
                  ? "开始考试"
                  : "继续考试"
                : undefined;
            return (
              <Row
                icon="history"
                key={row.id}
                title={row.title}
                subtitle={[
                  dateText(row.completed_at ?? row.started_at ?? row.created_at),
                  examStatus[row.status] ?? row.status,
                ]
                  .filter(Boolean)
                  .join(" · ")}
                status={
                  row.status === "COMPLETED" && row.score != null ? row.score + " 分" : "暂无分数"
                }
                href={rowHref}
                hrefActionLabel={rowActionLabel}
              />
            );
          })}
        </ol>
        <QueryState error={action.error} />
        {last?.next_cursor && (
          <div className="ial-footer">
            <button
              className="ial-button"
              disabled={action.busy}
              onClick={() =>
                void action.run(async () => {
                  const page = await api.get<ExamHistoryPage>(
                    `/exams/history?before_id=${last.next_cursor}`,
                  );
                  setAdditional((value) => [...value, page]);
                })
              }
            >
              加载更多
            </button>
          </div>
        )}
      </section>
    </>
  );
}

export type StudyNoteSummary = {
  id: number;
  title: string;
  updated_at: string;
  kind?: "session_note" | "curriculum" | string;
  order_no?: number | null;
  mastery_status?: MasteryStatus;
  last_study_session_id?: number | null;
  source_repo?: string | null;
  has_personal_notes?: boolean;
};
type StudyNote = StudyNoteSummary & {
  version_id: number;
  body: string;
  sources?: { message_id?: number; quote?: string }[];
  versions?: { id: number; conflict?: boolean }[];
};
type NoteDraft = { title: string; body: string; version: number };

function noteSources(note?: StudyNote) {
  const numbers = new Map<number, number>();
  for (const { message_id } of note?.sources ?? []) {
    if (message_id && !numbers.has(message_id)) numbers.set(message_id, numbers.size + 1);
  }
  const body = note?.body.replace(/\[(?:消息|Message) (\d+)\]/g, (token, id) => {
    const n = numbers.get(Number(id));
    return n ? `[来源 ${n}]` : token;
  });
  return { body: body ?? "", numbers };
}

function NoteEditor({
  id,
  onSaved,
  onClose,
}: {
  id: number;
  onSaved: () => void;
  onClose: () => void;
}) {
  const path = "/study/notes/" + id;
  const resource = useRead<StudyNote>(path);
  const [draft, setDraft] = useState<NoteDraft>();
  const [versionId, setVersionId] = useState<number>();
  const revision = useRead<StudyNote>(versionId ? `${path}/versions/${versionId}` : null);
  const [notice, setNotice] = useState("");
  const action = useAction();
  const note = resource.data;
  const viewing = versionId ? revision.data : note;
  const { body, numbers } = noteSources(viewing);
  const panel = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!note?.id || !panel.current) return;
    const frame = requestAnimationFrame(() => panel.current?.scrollIntoView({ block: "start" }));
    return () => cancelAnimationFrame(frame);
  }, [note?.id]);

  return (
    <section className="ial-open cp-note-editor" ref={panel} aria-label="笔记详情">
      <div className="ial-toolbar">
        <h3>{note?.title ?? "笔记详情"}</h3>
        <span className="ial-spacer" />
        <button className="ial-button" onClick={onClose} disabled={action.busy}>
          关闭笔记
        </button>
      </div>
      <QueryState {...resource} retry={resource.reload} />
      {note && (
        <>
          {(note.versions?.length ?? 0) > 1 && (
            <label className="ial-version">
              查看版本
              <select
                value={versionId ?? ""}
                onChange={(event) => setVersionId(Number(event.target.value) || undefined)}
              >
                <option value="">当前版本</option>
                {note.versions?.map((version, index, all) =>
                  version.id === note.version_id ? null : (
                    <option key={version.id} value={version.id}>
                      版本 {all.length - index}
                      {version.conflict ? "（冲突副本）" : ""}
                    </option>
                  ),
                )}
              </select>
            </label>
          )}
          {versionId && <QueryState {...revision} retry={revision.reload} />}
          {viewing && (
            <div className="ial-inset cp-study-note-prose">
              <UnifiedProse text={body} allowLinks={false} />
              {!!viewing.sources?.length && (
                <details>
                  <summary>原始摘录</summary>
                  {viewing.sources.map((source, index) => (
                    <blockquote key={index}>
                      {source.message_id && numbers.has(source.message_id) && (
                        <strong>来源 {numbers.get(source.message_id)} · </strong>
                      )}
                      {source.quote}
                    </blockquote>
                  ))}
                </details>
              )}
            </div>
          )}
          {draft ? (
            <form
              className="ial-form ial-inset"
              ref={reveal}
              onSubmit={(event) => {
                event.preventDefault();
                if (!draft.title.trim() || !draft.body.trim() || draft.version !== note.version_id)
                  return;
                void action.run(async () => {
                  try {
                    await api.patch(path, {
                      expected_version_id: draft.version,
                      title: draft.title,
                      body: draft.body === body ? note.body : draft.body,
                    });
                  } catch (error) {
                    resource.reload();
                    throw error;
                  }
                  setDraft(undefined);
                  resource.reload();
                  onSaved();
                  setNotice("笔记已保存。");
                });
              }}
            >
              <label>
                标题
                <input
                  required
                  maxLength={160}
                  value={draft.title}
                  onChange={(event) => setDraft({ ...draft, title: event.target.value })}
                />
              </label>
              <label>
                笔记正文
                <textarea
                  aria-label="笔记正文"
                  required
                  maxLength={80000}
                  rows={10}
                  value={draft.body}
                  onChange={(event) => setDraft({ ...draft, body: event.target.value })}
                />
              </label>
              {draft.version !== note.version_id && (
                <p role="alert">已有新版本。请对照上方正文，确认后可沿用草稿保存到最新版本。</p>
              )}
              <div className="ial-actions">
                <button
                  className="ial-button ial-primary"
                  disabled={
                    action.busy ||
                    !draft.title.trim() ||
                    !draft.body.trim() ||
                    draft.version !== note.version_id
                  }
                >
                  保存笔记
                </button>
                {draft.version !== note.version_id && (
                  <button
                    className="ial-button"
                    type="button"
                    onClick={() => setDraft({ ...draft, version: note.version_id })}
                  >
                    沿用草稿
                  </button>
                )}
                <button
                  className="ial-button"
                  type="button"
                  disabled={action.busy}
                  onClick={() => setDraft(undefined)}
                >
                  取消编辑
                </button>
              </div>
            </form>
          ) : (
            !versionId && (
              <div className="ial-actions">
                <button
                  className="ial-button"
                  onClick={() => {
                    setNotice("");
                    setDraft({ title: note.title, body, version: note.version_id });
                  }}
                >
                  编辑笔记
                </button>
                <ButtonLink to={chatLink("review", note.title)}>在聊天中复习</ButtonLink>
              </div>
            )
          )}
        </>
      )}
      <QueryState error={action.error} />
      {notice && <p role="status">{notice}</p>}
    </section>
  );
}

export type MaterialsTab = "curriculum" | "docs" | "projects" | "jds" | "notes" | "podcasts";

function resolveMaterialsTabFromParams(
  params: URLSearchParams,
  initialTab: MaterialsTab,
): MaterialsTab {
  const raw = params.get("tab");
  if (
    raw === "curriculum" ||
    raw === "docs" ||
    raw === "projects" ||
    raw === "jds" ||
    raw === "notes" ||
    raw === "podcasts"
  ) {
    return raw;
  }
  if (params.has("episode") || params.has("questions")) return "podcasts";
  if (params.has("doc")) return "docs";
  if (params.has("note")) return "notes";
  return initialTab;
}

export function Materials({ initialTab = "notes" }: { initialTab?: MaterialsTab }) {
  const [params, setParams] = useSearchParams();
  const [tab, setTab] = useState<MaterialsTab>(() =>
    resolveMaterialsTabFromParams(params, initialTab),
  );
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState("recent");
  const [noteKindFilter, setNoteKindFilter] = useState<"all" | "curriculum" | "session_note">("all");
  const [importModalOpen, setImportModalOpen] = useState(false);
  const noteParam = params.get("note");
  const parsedNoteId =
    noteParam && /^\d+$/.test(noteParam) ? Number.parseInt(noteParam, 10) : undefined;
  const opened = parsedNoteId;
  const { origin, restore } = usePanelOrigin();

  const urlTabParam = params.get("tab");
  const urlHasDoc = params.has("doc");
  const urlRequestsPodcasts =
    urlTabParam === "podcasts" || params.has("episode") || params.has("questions");

  useEffect(() => {
    if (
      urlTabParam === "curriculum" ||
      urlTabParam === "docs" ||
      urlTabParam === "projects" ||
      urlTabParam === "jds" ||
      urlTabParam === "notes" ||
      urlTabParam === "podcasts"
    ) {
      setTab(urlTabParam);
    } else if (urlRequestsPodcasts) {
      setTab("podcasts");
    } else if (urlHasDoc) {
      setTab("docs");
    } else if (parsedNoteId !== undefined) {
      setTab("notes");
    } else {
      setTab(initialTab);
    }
  }, [urlTabParam, urlRequestsPodcasts, urlHasDoc, parsedNoteId, initialTab]);

  function setOpened(id?: number) {
    const updated = new URLSearchParams(params);
    if (id) updated.set("note", String(id));
    else updated.delete("note");
    setParams(updated, { replace: true });
  }

  const noteSearchParams = new URLSearchParams({ q: query.trim() });
  if (noteKindFilter !== "all") noteSearchParams.set("kind", noteKindFilter);
  const resource = useRead<Items<StudyNoteSummary>>(
    tab === "notes" ? "/study/notes?" + noteSearchParams.toString() : null,
  );
  const notes = [...(resource.data?.items ?? [])];
  if (sort === "name") notes.sort((a, b) => a.title.localeCompare(b.title, "zh-CN"));

  function selectTab(next: MaterialsTab) {
    setTab(next);
    const updated = new URLSearchParams(params);
    if (next !== "notes") updated.delete("note");
    if (next !== "docs") updated.delete("doc");
    updated.set("tab", next);
    setParams(updated, { replace: true });
  }

  const activeScopeAsset =
    tab === "docs"
      ? "docs"
      : tab === "projects"
        ? "projects"
        : tab === "jds"
          ? "jds"
          : tab === "notes"
            ? "notes"
            : undefined;
  const materialCaps = usePackCapabilities();
  const consultingMaterials = materialCaps.isConsulting;

  return (
    <>
      <div className="cp-subhub-head" data-testid="materials-hub-header">
        <div className="cp-subhub-head-left">
          <h1>{consultingMaterials ? "商业资料" : "资料库"}</h1>
          <div className="cp-materials-tabs" role="tablist" aria-label="资料库视图切换">
            {!consultingMaterials && (
              <button
                type="button"
                role="tab"
                aria-selected={tab === "curriculum"}
                data-testid="materials-tab-curriculum"
                className={`cp-segment-tab${tab === "curriculum" ? " is-active" : ""}`}
                onClick={() => selectTab("curriculum")}
              >
                系统精讲
              </button>
            )}
            <button
              type="button"
              role="tab"
              aria-selected={tab === "docs"}
              data-testid="materials-tab-docs"
              className={`cp-segment-tab${tab === "docs" ? " is-active" : ""}`}
              onClick={() => selectTab("docs")}
            >
              {consultingMaterials ? "商业文档" : "参考文档"}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "projects"}
              data-testid="materials-tab-projects"
              className={`cp-segment-tab${tab === "projects" ? " is-active" : ""}`}
              onClick={() => selectTab("projects")}
            >
              {consultingMaterials ? "商业案例与项目" : "项目档案"}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "jds"}
              data-testid="materials-tab-jds"
              className={`cp-segment-tab${tab === "jds" ? " is-active" : ""}`}
              onClick={() => selectTab("jds")}
            >
              {consultingMaterials ? "岗位 JD" : "收藏 JD"}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "notes"}
              data-testid="materials-tab-notes"
              className={`cp-segment-tab${tab === "notes" ? " is-active" : ""}`}
              onClick={() => selectTab("notes")}
            >
              {consultingMaterials ? "复盘笔记" : "复习笔记"}
            </button>
          </div>
        </div>
      </div>

      {tab !== "curriculum" && (
        <KnowledgeScopeSummaryBar
          activeAsset={activeScopeAsset}
          onSelectAsset={(asset) => {
            if (asset === "docs" || asset === "projects" || asset === "jds" || asset === "notes") {
              selectTab(asset);
            }
          }}
        />
      )}

      {tab === "curriculum" && !consultingMaterials ? (
        <MaterialsCurriculumPanel />
      ) : tab === "docs" ? (
        <KnowledgeBaseWorkspace />
      ) : tab === "projects" ? (
        <Projects embedded />
      ) : tab === "jds" ? (
        <ShortlistedJdsPanel />
      ) : tab === "podcasts" ? (
        <Podcasts />
      ) : (
        <section className="ial-panel cp-notes-panel">
          <div className="ial-toolbar cp-notes-toolbar">
            <div className="cp-notes-kind-pills" role="tablist" aria-label="笔记类型筛选">
              <button
                type="button"
                role="tab"
                aria-selected={noteKindFilter === "all"}
                data-testid="notes-filter-all"
                className={`cp-notes-kind-pill${noteKindFilter === "all" ? " is-active" : ""}`}
                onClick={() => setNoteKindFilter("all")}
              >
                全部
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={noteKindFilter === "curriculum"}
                data-testid="notes-filter-curriculum"
                className={`cp-notes-kind-pill${noteKindFilter === "curriculum" ? " is-active" : ""}`}
                onClick={() => setNoteKindFilter("curriculum")}
              >
                系统精讲
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={noteKindFilter === "session_note"}
                data-testid="notes-filter-session"
                className={`cp-notes-kind-pill${noteKindFilter === "session_note" ? " is-active" : ""}`}
                onClick={() => setNoteKindFilter("session_note")}
              >
                个人笔记
              </button>
            </div>
            <Search value={query} onChange={setQuery} placeholder="搜索笔记或精讲" />
            <select
              aria-label="笔记排序"
              value={sort}
              onChange={(event) => setSort(event.target.value)}
            >
              <option value="recent">最近更新</option>
              <option value="name">按笔记名称</option>
            </select>
            <span className="ial-spacer" />
            <button
              type="button"
              className="ial-button ial-primary"
              data-testid="open-curriculum-import-btn"
              onClick={() => setImportModalOpen(true)}
            >
              + 导入精讲 (JSON / HTML)
            </button>
            <ButtonLink to={chatLink("review", query.trim())}>
              开始学习
            </ButtonLink>
          </div>
          <QueryState
            {...resource}
            retry={resource.reload}
            empty={resource.data && !notes.length ? "没有符合条件的学习笔记或课程精讲。" : undefined}
          />
          <ul className="ial-list">
            {notes.map((note) => {
              const isCurriculum = note.kind === "curriculum";
              const studyHref = note.last_study_session_id
                ? `/chat/${note.last_study_session_id}?study_note=${note.id}&tab=read`
                : `/chat?study_note=${note.id}&tab=read`;
              const subtitle = isCurriculum
                ? [
                    note.order_no != null ? `第 ${note.order_no} 讲` : "系统精讲",
                    masteryStatusLabel(note.mastery_status, false),
                    note.has_personal_notes ? "含个人批注" : null,
                  ]
                    .filter(Boolean)
                    .join(" · ")
                : "复习笔记";
              return (
                <Row
                  icon="materials"
                  key={note.id}
                  title={note.title}
                  subtitle={subtitle}
                  status={dateText(note.updated_at)}
                  onActivate={(el) => {
                    origin.current = el ?? null;
                    setOpened(opened === note.id ? undefined : note.id);
                  }}
                >
                  {isCurriculum ? (
                    <Link
                      to={studyHref}
                      className="ial-button ial-primary"
                      data-testid={`open-curriculum-study-${note.id}`}
                    >
                      进入精读 →
                    </Link>
                  ) : null}
                  <button
                    className="ial-button"
                    aria-expanded={opened === note.id}
                    onClick={(event) => {
                      origin.current = event?.currentTarget;
                      setOpened(opened === note.id ? undefined : note.id);
                    }}
                  >
                    {opened === note.id ? "收起笔记" : "打开笔记"}
                  </button>
                </Row>
              );
            })}
          </ul>
          {opened !== undefined && (
            <NoteEditor
              id={opened}
              key={opened}
              onSaved={resource.reload}
              onClose={() => {
                setOpened(undefined);
                restore();
              }}
            />
          )}
          <CurriculumImportModal
            open={importModalOpen}
            onClose={() => setImportModalOpen(false)}
            onImported={() => {
              resource.reload();
              window.dispatchEvent(new Event("interview-context-changed"));
            }}
          />
        </section>
      )}
    </>
  );
}
