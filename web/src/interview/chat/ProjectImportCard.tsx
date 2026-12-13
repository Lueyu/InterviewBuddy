import { useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../../api/client";
import { PrivacyRedactionModal } from "../kit/PrivacyRedactionModal";
import {
  buildSafeEphemeralUploadForm,
  preparePendingSafeUpload,
  type PendingSafeUpload,
} from "../kit/safeMaterialUpload";
import type { ProjectImportItem, ProjectImportPayload } from "./model";

const PLATFORM_OPTIONS: Array<{ value: string; label: string }> = [
  { value: "pasted_text", label: "简历 / 自由文本" },
  { value: "linkedin", label: "LinkedIn" },
  { value: "zhipin", label: "Boss直聘" },
  { value: "liepin", label: "猎聘" },
  { value: "maimai", label: "脉脉" },
  { value: "lagou", label: "拉勾" },
  { value: "zhaopin", label: "智联招聘" },
  { value: "51job", label: "前程无忧" },
  { value: "nowcoder", label: "牛客" },
];

type ImportResponse = {
  imported?: boolean;
  project?: { id: number; name: string; repo_url?: string; meta?: { stack?: string[]; description?: string; platform_label?: string } };
  projects?: Array<{ id: number; name: string; repo_url?: string; meta?: { stack?: string[]; description?: string; platform_label?: string } }>;
  memories_updated?: Array<{ id: number }>;
};

export function ProjectImportCard({
  payload,
  onImported,
}: {
  payload: ProjectImportPayload;
  onImported?: () => void;
}) {
  const [localPayload, setLocalPayload] = useState<ProjectImportPayload>(payload);
  const [pasteText, setPasteText] = useState("");
  const [platform, setPlatform] = useState(
    PLATFORM_OPTIONS.some((o) => o.value === payload.source_platform)
      ? String(payload.source_platform)
      : "pasted_text",
  );
  const [busy, setBusy] = useState(false);
  const [deepScanBusyId, setDeepScanBusyId] = useState<number | null>(null);
  const [statusMsg, setStatusMsg] = useState("");
  const [errMsg, setErrMsg] = useState("");
  const fileRef = useRef<HTMLInputElement | null>(null);

  async function handleStartDeepScan(proj: ProjectImportItem) {
    setDeepScanBusyId(proj.id);
    setErrMsg("");
    try {
      const res = await api.post<{ run?: { id?: number } }>(`/projects/${proj.id}/ai-scan`, {
        acknowledge_source_transfer: true,
        mode: "full",
      });
      setLocalPayload((prev) => ({
        ...prev,
        consent_required: false,
        deep_scan_run_id: res?.run?.id ?? prev.deep_scan_run_id ?? 1,
      }));
      setStatusMsg(`已授权并排队「${proj.name}」的 9 阶段深度源码扫描。`);
      window.dispatchEvent(new Event("interview-context-changed"));
      onImported?.();
    } catch (err) {
      setErrMsg(err instanceof Error ? err.message : "启动深扫失败，请稍后重试。");
    } finally {
      setDeepScanBusyId(null);
    }
  }

  async function handleFallbackPasteSubmit() {
    const trimmed = pasteText.trim();
    if (trimmed.length < 20 || busy) return;
    setBusy(true);
    setErrMsg("");
    try {
      const res = await api.post<ImportResponse>("/projects/import-text", {
        text: trimmed,
        allow_external_model: false,
        source_platform: platform,
        source_url: localPayload.source_url || undefined,
        split_multiple: true,
      });
      if (res.imported !== true || ![res.project?.id, ...(res.projects || []).map((project) => project.id)].some((id) => typeof id === "number" && id > 0)) {
        throw new Error("未收到已保存项目的回执，原输入已保留，请重试。");
      }
      const list = (res.projects?.length ? res.projects : res.project ? [res.project] : []).map(
        (p): ProjectImportItem => ({
          id: p.id,
          name: p.name,
          provider: platform,
          platform_label:
            p.meta?.platform_label ||
            PLATFORM_OPTIONS.find((o) => o.value === platform)?.label ||
            "文本导入",
          stack: Array.isArray(p.meta?.stack) ? p.meta!.stack.slice(0, 8) : [],
          summary: String(p.meta?.description || "").slice(0, 260),
          repo_url: p.repo_url || "",
          can_deep_scan: false,
        }),
      );
      setLocalPayload({
        imported: true,
        fetch_status: "live",
        source_platform: platform,
        platform_label: PLATFORM_OPTIONS.find((o) => o.value === platform)?.label || "文本导入",
        projects: list,
        memories_count: res.memories_updated?.length ?? 0,
        consent_required: false,
      });
      setPasteText("");
      setStatusMsg(`已从粘贴文本导入 ${list.length} 个项目档案并同步长期记忆（仅服务器解析，不调用外部模型）。`);
      window.dispatchEvent(new Event("interview-context-changed"));
      onImported?.();
    } catch (err) {
      setErrMsg(err instanceof Error ? err.message : "文本导入失败，请确认内容不少于 20 字。");
    } finally {
      setBusy(false);
    }
  }

  const [pendingRedaction, setPendingRedaction] = useState<PendingSafeUpload | null>(null);

  async function submitConfirmedFallbackUpload(file: File, redactedText?: string) {
    setBusy(true);
    setErrMsg("");
    try {
      const form = buildSafeEphemeralUploadForm(file, {
        redactedText,
        sourcePlatform: platform,
      });
      const res = await api.upload<ImportResponse>("/projects/scan-ephemeral-upload", form);
      const list = (res.projects?.length ? res.projects : res.project ? [res.project] : []).map(
        (p): ProjectImportItem => ({
          id: p.id,
          name: p.name,
          provider: platform,
          platform_label: p.meta?.platform_label || "零落盘简历解析",
          stack: Array.isArray(p.meta?.stack) ? p.meta!.stack.slice(0, 8) : [],
          summary: String(p.meta?.description || "").slice(0, 260),
          repo_url: p.repo_url || "",
          can_deep_scan: false,
        }),
      );
      setLocalPayload({
        imported: true,
        fetch_status: "live",
        source_platform: platform,
        platform_label: "零落盘简历解析",
        projects: list,
        memories_count: res.memories_updated?.length ?? 0,
        consent_required: false,
      });
      setStatusMsg(
        redactedText !== undefined
          ? `已脱敏解析并导入 ${list.length} 个项目档案（未发送原文件名或替换规则）。`
          : `已按确认解析原件并导入 ${list.length} 个项目档案（仅服务器解析，不调用外部模型）。`,
      );
      window.dispatchEvent(new Event("interview-context-changed"));
      onImported?.();
    } catch (err) {
      setErrMsg(err instanceof Error ? err.message : "文件解析失败，请检查文件格式。");
    } finally {
      setBusy(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  }

  async function handleFallbackUpload(files: FileList | null) {
    const file = files?.[0];
    if (!file || busy) return;
    try {
      setPendingRedaction(await preparePendingSafeUpload(file));
    } catch {
      setPendingRedaction({ file, previewText: null, isBinaryDeck: true });
    }
  }

  const projects = localPayload.projects ?? [];

  return (
    <section
      className="cp-inline-project-import-card"
      data-testid="chat-project-import-card"
      style={{
        marginTop: 10,
        padding: "12px 14px",
        borderRadius: 12,
        border: "1px solid var(--cp-border, rgba(148,163,184,0.28))",
        background: "var(--cp-surface-subtle, rgba(148,163,184,0.06))",
        display: "flex",
        flexDirection: "column",
        gap: 10,
      }}
    >
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
        <strong style={{ fontSize: 13 }}>
          {localPayload.imported
            ? `已导入项目档案（${projects.length} 项）`
            : `${localPayload.platform_label || "外部站点"}链接受限 · 快速补充导入`}
        </strong>
        <span style={{ fontSize: 12, color: "var(--cp-text-muted)" }}>
          {localPayload.platform_label || localPayload.source_platform || "多源导入"}
          {localPayload.memories_count ? ` · 同步 ${localPayload.memories_count} 条记忆` : ""}
        </span>
      </div>

      {localPayload.fetch_warning ? (
        <p style={{ margin: 0, fontSize: 12, color: "var(--cp-warning-text, #b45309)" }}>
          {localPayload.fetch_warning}
          {localPayload.platform_guidance ? ` ${localPayload.platform_guidance}` : ""}
        </p>
      ) : null}

      {localPayload.imported && projects.length > 0 ? (
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          {projects.map((proj) => (
            <div
              key={proj.id}
              data-testid={`chat-imported-project-${proj.id}`}
              style={{
                padding: "8px 10px",
                borderRadius: 8,
                border: "1px solid var(--cp-border, rgba(148,163,184,0.22))",
                background: "var(--cp-surface, transparent)",
                display: "flex",
                flexDirection: "column",
                gap: 6,
              }}
            >
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                <strong style={{ fontSize: 13 }}>{proj.name}</strong>
                <span style={{ fontSize: 11, color: "var(--cp-text-muted)" }}>
                  {proj.platform_label || proj.provider}
                </span>
              </div>
              {proj.summary ? (
                <p style={{ margin: 0, fontSize: 12, color: "var(--cp-text-muted)" }}>{proj.summary}</p>
              ) : null}
              {proj.stack?.length ? (
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                  {proj.stack.slice(0, 8).map((tag) => (
                    <span
                      key={tag}
                      style={{
                        fontSize: 11,
                        padding: "2px 7px",
                        borderRadius: 999,
                        border: "1px solid var(--cp-border, rgba(148,163,184,0.3))",
                      }}
                    >
                      {tag}
                    </span>
                  ))}
                </div>
              ) : null}
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", marginTop: 2 }}>
                <Link to="/library/projects" style={{ fontSize: 12 }}>
                  在项目库查看 →
                </Link>
                {proj.can_deep_scan && localPayload.consent_required && !localPayload.deep_scan_run_id ? (
                  <button
                    type="button"
                    className="ial-button"
                    data-testid={`chat-import-deep-scan-${proj.id}`}
                    disabled={deepScanBusyId === proj.id}
                    onClick={() => void handleStartDeepScan(proj)}
                  >
                    {deepScanBusyId === proj.id ? "启动中…" : "授权并启动 9 阶段源码深扫"}
                  </button>
                ) : null}
              </div>
            </div>
          ))}
        </div>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
            <select
              aria-label="来源平台"
              value={platform}
              disabled={busy}
              onChange={(e) => setPlatform(e.target.value)}
            >
              {PLATFORM_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
            <input
              ref={fileRef}
              type="file"
              hidden
              accept=".pdf,.docx,.html,.htm,.md,.markdown,.txt,.json,.zip"
              onChange={(e) => void handleFallbackUpload(e.target.files)}
            />
            <button
              type="button"
              className="ial-button"
              disabled={busy}
              onClick={() => fileRef.current?.click()}
            >
              上传导出简历 PDF / DOCX / ZIP
            </button>
          </div>
          <textarea
            rows={4}
            data-testid="chat-import-fallback-textarea"
            placeholder="直接粘贴 LinkedIn / Boss直聘 / 猎聘 / 脉脉 / 简历中的项目经历文本（支持一次粘贴多段项目自动拆分，至少 20 字）"
            value={pasteText}
            disabled={busy}
            onChange={(e) => setPasteText(e.target.value)}
            style={{ width: "100%", padding: 8, borderRadius: 8, fontSize: 12 }}
          />
          <div>
            <button
              type="button"
              className="ial-button ial-primary"
              data-testid="chat-import-fallback-submit"
              disabled={busy || pasteText.trim().length < 20}
              onClick={() => void handleFallbackPasteSubmit()}
            >
              {busy ? "导入中…" : "立即解析并导入项目"}
            </button>
          </div>
        </div>
      )}

      {statusMsg ? (
        <p role="status" style={{ margin: 0, fontSize: 12 }}>
          {statusMsg}
        </p>
      ) : null}
      {errMsg ? (
        <p role="alert" style={{ margin: 0, fontSize: 12, color: "var(--cp-danger-text, #dc2626)" }}>
          {errMsg}
        </p>
      ) : null}
      <PrivacyRedactionModal
        open={Boolean(pendingRedaction)}
        fileName={pendingRedaction?.file.name ?? ""}
        previewText={pendingRedaction?.previewText ?? null}
        isBinaryDeck={Boolean(pendingRedaction?.isBinaryDeck)}
        binaryOriginalUpload
        onCancel={() => {
          setPendingRedaction(null);
          if (fileRef.current) fileRef.current.value = "";
        }}
        onConfirm={({ redactedText }) => {
          const targetFile = pendingRedaction?.file;
          setPendingRedaction(null);
          if (targetFile) {
            void submitConfirmedFallbackUpload(targetFile, redactedText);
          }
        }}
      />
    </section>
  );
}
