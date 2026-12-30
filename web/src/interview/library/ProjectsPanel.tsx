import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { AlertTriangle } from "lucide-react";
import {
  normalizePackCatalogResponse,
  resolveActivePack,
  type PackUiCapabilities,
} from "../../api/auth";
import { api } from "../../api/client";
import { requireProjectReceipt, uploadProjectMaterial } from "../kit/safeMaterialUpload";
import { useIsMobile } from "../mobile/useMobileViewport";
import { usePackCapabilities } from "../packCapabilities";
import { ProjectDeepReportDrawer } from "./ProjectDeepReportDrawer";
import { ProjectIngestPanel } from "./ProjectIngestPanel";
import {
  extractStackPills,
  PASTE_SOURCE_PLATFORMS,
  projectSourceBadge,
  projectSourceUrl,
  projectSummary,
  type EnrichedProject,
  type ProjectScanResponse,
} from "./projectCollectionHelpers";
import {
  ButtonLink,
  chatLink,
  chatPromptLink,
  dateText,
  matches,
  PageTitle,
  QueryState,
  reveal,
  Row,
  Search,
  type Items,
  useAction,
  useRead,
} from "./ui";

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
      <ProjectIngestPanel
        repoScanEnabled={repoScanEnabled}
        pptxRedactionEnabled={pptxRedactionEnabled}
        ingestTab={ingestTab}
        setIngestTab={setIngestTab}
        scanUrl={scanUrl}
        setScanUrl={setScanUrl}
        pasteText={pasteText}
        setPasteText={setPasteText}
        pastePlatform={pastePlatform}
        setPastePlatform={setPastePlatform}
        pasteSplitMulti={pasteSplitMulti}
        setPasteSplitMulti={setPasteSplitMulti}
        dragging={dragging}
        setDragging={setDragging}
        busy={scanAction.busy}
        fileInputRef={fileInputRef}
        onUrlScan={handleUrlScan}
        onPasteImport={handlePasteImport}
        onEphemeralUpload={handleEphemeralUpload}
      />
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
