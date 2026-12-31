import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { api, normalizeError, type BackgroundTaskItem } from "../../api/client";
import { useTaskCenter } from "../tasks/TaskCenterContext";
import { findPresetById } from "../settings/modelPresets";
import { inferLocalModelCapabilities, makeLocalModelId, saveLocalAsr, saveLocalLlm } from "../settings/localByokVault";
import { isValidAsciiApiKey } from "../settings/cloudByokSync";
import { useLocale } from "../../i18n";
import { requireProjectReceipt, uploadProjectMaterial } from "../kit/safeMaterialUpload";
import { studyPreview } from "./studyPreview";
import { resolveRouteTitle } from "../routes";
import { isSafeInternalRoute } from "./clientEffects";
import { CurriculumAuthorTaskStatusBar } from "./CurriculumAuthorTaskStatusBar";
import type { CurriculumAuthorTaskSummary } from "../../api/curriculum";
import { IngestProgressCard, type IngestProgressCardPayload } from "./IngestProgressCard";
import type {
  ClientEffect,
  GithubRepoItem,
  PolicyDecisionCardPayload,
  ToolProposalBlock,
  ToolProposalFileDiff,
} from "./model";

export interface PolicyDecisionCardProps {
  card?: PolicyDecisionCardPayload | null;
  proposal?: ToolProposalBlock | null;
  disabled?: boolean;
  onClientEffects?: (effects: ClientEffect[]) => void;
  onMutated?: () => void;
  onUpdated?: (next: ToolProposalBlock) => void;
}

function resolveSecretTarget(card?: PolicyDecisionCardPayload | null): string {
  if (card?.secret_target) return card.secret_target;
  switch (card?.secret_field) {
    case "llm_api_key":
      return "llm_provider";
    case "asr_credentials":
      return "asr_provider";
    case "github_pat":
      return "github_pat";
    default:
      return "llm_provider";
  }
}

function resolveCardKind(
  card?: PolicyDecisionCardPayload | null,
  proposal?: ToolProposalBlock | null,
): string {
  if (proposal) {
    return proposal.confirm_phrase ? "confirm_phrase" : "diff_approve";
  }
  const explicit = card?.card_kind || card?.kind;
  if (explicit) return explicit;
  if (card?.confirm_phrase) return "confirm_phrase";
  if (card?.invocation_id) return "diff_approve";
  return "status_card";
}

function extractResultEntityId(result: Record<string, unknown> | null | undefined): number | string | null {
  if (!result) return null;
  for (const key of ["note_id", "memory_id", "question_id", "task_id", "project_id", "exam_id", "audit_id", "id"]) {
    const val = result[key];
    if (typeof val === "number" || (typeof val === "string" && val.trim())) return val;
  }
  return null;
}

const AUTHORED_RESOURCE_KINDS = new Set(["skill", "pack", "pack_overlay", "profile_doc"]);

function resolveFileDiff(
  card?: PolicyDecisionCardPayload | null,
  hitlState?: ToolProposalBlock | null,
): ToolProposalFileDiff | null {
  const resultObj = hitlState?.result ?? null;
  const direct =
    hitlState?.file_diff ??
    card?.file_diff ??
    (resultObj && typeof resultObj.file_diff === "object" ? (resultObj.file_diff as ToolProposalFileDiff) : null);
  if (direct && typeof direct.file_path === "string" && typeof direct.after === "string") {
    return direct;
  }
  const args = hitlState?.arguments;
  if (!args || typeof args !== "object") return null;
  const kind = typeof args.kind === "string" ? args.kind.trim() : "";
  if (!AUTHORED_RESOURCE_KINDS.has(kind)) return null;
  const op = typeof args.op === "string" ? args.op.trim() : "update";
  const params = args.params && typeof args.params === "object" ? (args.params as Record<string, unknown>) : {};
  const rawPath =
    hitlState?.file_path ||
    card?.file_path ||
    (typeof params.file_path === "string" ? params.file_path : null) ||
    (typeof params.path === "string" ? params.path : null) ||
    (kind === "skill" && typeof params.name === "string" ? `skills/${params.name.replace(/^\/+/, "")}.md` : null) ||
    (kind === "pack" && typeof params.pack_id === "string" ? `packs/${params.pack_id}/pack.json` : null);
  if (!rawPath) return null;
  const afterText =
    typeof params.content === "string"
      ? params.content
      : params.manifest && typeof params.manifest === "object"
        ? JSON.stringify(params.manifest, null, 2)
        : "";
  if (!afterText) return null;
  const matchingDiff = (hitlState?.diff_fields || card?.diff_fields || []).find((d) => d.label === rawPath);
  const beforeRaw = matchingDiff?.before;
  const beforeText =
    op === "create" || !beforeRaw || beforeRaw === "—" || beforeRaw === "（新建文件）" ? null : beforeRaw;
  return {
    file_path: rawPath,
    resource_kind: kind,
    op,
    before: beforeText,
    after: afterText,
  };
}

function clipPreviewText(text: string, expanded: boolean): { text: string; clipped: boolean } {
  if (expanded) return { text, clipped: false };
  const lines = text.split("\n");
  if (lines.length <= 28 && text.length <= 1800) {
    return { text, clipped: false };
  }
  const sliced = lines.slice(0, 28).join("\n").slice(0, 1800);
  return { text: `${sliced}\n…`, clipped: true };
}

export function PolicyDecisionCard({
  card,
  proposal,
  disabled = false,
  onClientEffects,
  onMutated,
  onUpdated,
}: PolicyDecisionCardProps) {
  const english = useLocale() === "en";
  const copy = (zh: string, en: string) => (english ? en : zh);
  const taskCenter = useTaskCenter();
  const initialProposal: ToolProposalBlock | null = proposal ?? (
    card?.invocation_id
      ? {
          invocation_id: card.invocation_id,
          tool_name: card.domain || "policy_action",
          side_effect_level: "PROPOSAL_WRITE",
          idempotency_key: String(card.invocation_id),
          status: "PENDING_APPROVAL",
          title: card.title || copy("待确认操作", "Approval Required"),
          summary: card.message || card.summary || "",
          diff_fields: card.diff_fields,
          risk_tier: card.risk_tier,
          confirm_phrase: card.confirm_phrase,
          audit_id: card.audit_id,
          client_effects: card.client_effects ?? undefined,
          revision: 1,
        }
      : null
  );

  const [hitlState, setHitlState] = useState<ToolProposalBlock | null>(initialProposal);
  const [confirmInput, setConfirmInput] = useState("");
  const [locallyUndone, setUndone] = useState(false);
  const undone = locallyUndone || card?.undone === true || proposal?.undone === true;
  const [undoAuditId, setUndoAuditId] = useState<number | null>(
    card?.audit_id ??
      proposal?.audit_id ??
      (typeof proposal?.result?.audit_id === "number" ? proposal.result.audit_id : null),
  );
  const [diffExpanded, setDiffExpanded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(card?.error ?? null);

  // Secret form state
  const secretTarget = resolveSecretTarget(card);
  const [preset, setPreset] = useState(card?.preset || "deepseek");
  const [baseUrl, setBaseUrl] = useState(card?.base_url || "");
  const [model, setModel] = useState(card?.model || "");
  const [asrProvider, setAsrProvider] = useState(card?.preset || "openai_whisper");
  const [secretValue, setSecretValue] = useState("");
  const [showSecret, setShowSecret] = useState(false);

  // GitHub connect state
  const [ghConnected, setGhConnected] = useState(Boolean(card?.connected));
  const [ghRepos, setGhRepos] = useState<GithubRepoItem[]>(card?.repos || []);
  const [ghTab, setGhTab] = useState<"oauth" | "pat">(
    card?.connected || card?.can_use_oauth ? "oauth" : "pat",
  );
  const [scanningRepo, setScanningRepo] = useState<string | null>(null);

  const kind = resolveCardKind(card, hitlState);
  if (kind === "ingest_progress" && card) {
    return (
      <IngestProgressCard
        card={card as unknown as IngestProgressCardPayload}
        disabled={disabled}
        onClientEffects={onClientEffects}
        onMutated={onMutated}
      />
    );
  }
  const study = studyPreview(hitlState, english);
  const fallback = card?.reason_code === "SETTINGS_READ" ? copy("设置查询", "Settings")
    : kind === "receipt" || kind === "audit_receipt" ? copy("变更记录", "Change history")
    : copy("操作详情", "Action details");
  const navLink = card?.ui_navigate ?? card?.link_to ?? null;
  const navigation = card?.reason_code === "NAVIGATE_READY" || card?.reason_code === "GUARDED_NAVIGATE";
  const destination = navigation && isSafeInternalRoute(navLink)
    ? resolveRouteTitle(navLink.split(/[?#]/)[0], english) : undefined;
  const title = study?.title || hitlState?.title || card?.title || destination || fallback;
  const summaryText = navigation ? "" : study ? study.summary : hitlState?.summary || card?.message || card?.summary || "";
  const navLabel = card?.link_label || (navLink === "/settings?tab=models"
    ? copy("模型设置", "Model settings") : copy("前往对应页面", "Open Page"));
  const isDeny = kind === "deny" || kind === "deny_with_link" || kind === "guarded_link";
  const riskTier = hitlState?.risk_tier || card?.risk_tier;
  const compactRead = !hitlState && !errorMsg && kind === "status_card" && riskTier === "T0" &&
    card?.reason_code === "SETTINGS_READ" && !card.title && !!summaryText;
  const settingReceipt = !hitlState && !errorMsg && kind === "receipt" && riskTier === "T1" && !!card?.setting_path;
  const undoneBadge = settingReceipt && undone;
  const canApprove = card?.can_approve !== false;

  const fileDiff = resolveFileDiff(card, hitlState);
  const filePathBadge =
    fileDiff?.file_path ||
    hitlState?.file_path ||
    card?.file_path ||
    (typeof hitlState?.result?.file_path === "string" ? hitlState.result.file_path : null);
  const rawDiffRows = study ? [] : hitlState?.diff_fields || card?.diff_fields || [];
  const diffRows = fileDiff ? rawDiffRows.filter((row) => row.label !== fileDiff.file_path) : rawDiffRows;
  const previewRows = study?.rows ?? (hitlState?.preview_fields ?? []).filter(
    (field) => typeof field.value === "string" && !diffRows.some((diff) => diff.label === field.label && diff.after === field.value),
  );
  const infoRows = [...(card?.items || []), ...(card?.details || [])];

  async function handleAuditUndo(targetAuditId: number | null) {
    if (!targetAuditId || busy || undone) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const res = await api.post<{ ok?: boolean; client_effects?: ClientEffect[] }>(
        `/config-actions/audit/${targetAuditId}/undo`,
        {},
      );
      if (res?.ok !== true) {
        setErrorMsg(copy("未确认撤销成功，请刷新后重试。", "Undo was not confirmed. Refresh and try again."));
        return;
      }
      setUndone(true);
      setStatusMsg(null);
      if (hitlState) onUpdated?.({ ...hitlState, undone: true, undo_supported: false });
      if (Array.isArray(res?.client_effects) && res.client_effects.length > 0) {
        onClientEffects?.(res.client_effects);
      }
      if (!res.client_effects?.some((effect) => effect.type === "refresh_context") && typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
        window.dispatchEvent(new Event("interview-context-changed"));
      }
      onMutated?.();
    } catch (err) {
      setErrorMsg(normalizeError(err).message || copy("撤销失败，请稍后重试。", "Undo failed."));
    } finally {
      setBusy(false);
    }
  }

  async function handleApprove() {
    if (!hitlState || busy || disabled) return;
    const phrase = hitlState.confirm_phrase?.trim();
    if (phrase && confirmInput.trim() !== phrase) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const body: Record<string, unknown> = { expected_revision: hitlState.revision };
      if (phrase) body.confirm_text = confirmInput.trim();
      const next = await api.post<ToolProposalBlock>(
        `/tool-invocations/${hitlState.invocation_id}/approve`,
        body,
        undefined,
        hitlState.tool_name,
      );
      setHitlState(next);
      if (next?.status === "PENDING_APPROVAL" && next.result && next.result.ok === false) {
        const resObj = next.result;
        const msg =
          (typeof resObj.message === "string" && resObj.message.trim()) ||
          (typeof resObj.error === "string" && resObj.error.trim()) ||
          copy("当前无法执行，请检查设备连接或配置后重试。", "Could not execute now. Check device connection and retry.");
        setErrorMsg(msg);
      }
      const nextEffects = next?.client_effects || hitlState.client_effects;
      if (Array.isArray(nextEffects) && nextEffects.length > 0) {
        onClientEffects?.(nextEffects);
      }
      const nextAudit = next?.audit_id ?? (next?.result?.audit_id as number | undefined) ?? null;
      if (typeof nextAudit === "number") setUndoAuditId(nextAudit);
      onUpdated?.(next);
      onMutated?.();
    } catch (err) {
      setErrorMsg(normalizeError(err).message || copy("批准执行失败。", "Approval failed."));
    } finally {
      setBusy(false);
    }
  }

  async function handleReject() {
    if (!hitlState || busy || disabled) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const next = await api.post<ToolProposalBlock>(
        `/tool-invocations/${hitlState.invocation_id}/reject`,
        { expected_revision: hitlState.revision, reason: "用户取消执行" },
      );
      setHitlState(next);
      onUpdated?.(next);
      onMutated?.();
    } catch (err) {
      setErrorMsg(normalizeError(err).message || copy("驳回操作失败。", "Rejection failed."));
    } finally {
      setBusy(false);
    }
  }

  async function handleSecretSubmit(e: FormEvent) {
    e.preventDefault();
    const cleaned = secretValue.trim();
    if (!cleaned || busy || disabled) return;
    setBusy(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      if (secretTarget === "github_pat") {
        await api.put("/settings/workspace-github", { token: cleaned });
        setGhConnected(true);
        setStatusMsg(copy("GitHub Token 已加密保存。", "GitHub Token encrypted & saved."));
        if (kind === "github_connect") {
          const listRes = await api.get<{ repos?: GithubRepoItem[] }>("/projects/github-repos");
          setGhRepos(listRes.repos || []);
          setGhTab("oauth");
        }
      } else if (secretTarget === "gitcode_pat") {
        await api.put("/settings/gitcode", { token: cleaned });
        setStatusMsg(copy("GitCode Token 已加密保存。", "GitCode Token saved."));
      } else if (secretTarget === "asr_provider") {
        if (!isValidAsciiApiKey(cleaned)) {
          setErrorMsg(copy("API Key 包含无效字符，请粘贴完整原始密钥。", "API key contains invalid characters."));
          return;
        }
        saveLocalAsr({
          provider: asrProvider,
          base_url: baseUrl.trim() || "https://api.siliconflow.cn/v1/audio/transcriptions",
          model: model.trim() || "Qwen/Qwen3-ASR-1.7B",
          api_key: cleaned,
        });
        setStatusMsg(copy("语音识别密钥已保存到本机浏览器（如云端尚未配置将自动同步）。", "ASR key saved locally (auto-syncs when cloud is unconfigured)."));
      } else {
        if (!isValidAsciiApiKey(cleaned)) {
          setErrorMsg(copy("API Key 包含无效字符，请粘贴完整原始密钥。", "API key contains invalid characters."));
          return;
        }
        const presetMeta = findPresetById(preset);
        const effUrl = baseUrl.trim() || presetMeta.baseUrl;
        const effModel = model.trim() || presetMeta.defaultModel || "deepseek-chat";
        saveLocalLlm({
          provider: presetMeta.provider,
          provider_id: presetMeta.id,
          label: `${presetMeta.name} · ${effModel}`,
          base_url: effUrl,
          model: effModel,
          model_id: makeLocalModelId(presetMeta.id, effModel),
          api_key: cleaned,
          capabilities: inferLocalModelCapabilities(effModel),
        });
        setStatusMsg(copy("模型密钥已保存到本机浏览器（如云端尚未配置将自动同步）。", "Model API key saved locally (auto-syncs when cloud is unconfigured)."));
      }
      setSecretValue("");
      if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
        window.dispatchEvent(new Event("interview-context-changed"));
      }
      onMutated?.();
    } catch (err) {
      setErrorMsg(normalizeError(err).message || copy("保存凭据失败。", "Failed to save secret."));
    } finally {
      setBusy(false);
    }
  }

  async function handleScanRepo(repoUrl: string) {
    if (busy || disabled) return;
    setScanningRepo(repoUrl);
    setErrorMsg(null);
    try {
      requireProjectReceipt(await api.post("/projects/scan-url", { url: repoUrl }));
      setStatusMsg(copy(`已导入仓库：${repoUrl}`, `Imported repository: ${repoUrl}`));
      if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
        window.dispatchEvent(new Event("interview-context-changed"));
      }
      onMutated?.();
    } catch (err) {
      setErrorMsg(normalizeError(err).message || copy("导入仓库失败。", "Repository import failed."));
    } finally {
      setScanningRepo(null);
    }
  }

  async function handleRefreshGithubRepos() {
    if (busy) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const res = await api.get<{ connected?: boolean; repos?: GithubRepoItem[] }>("/projects/github-repos");
      setGhConnected(Boolean(res.connected ?? true));
      setGhRepos(res.repos || []);
    } catch (err) {
      setErrorMsg(normalizeError(err).message || copy("刷新仓库列表失败。", "Refresh failed."));
    } finally {
      setBusy(false);
    }
  }

  async function submitDirectEphemeralUpload(file: File) {
    setBusy(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      await uploadProjectMaterial(file);
      setStatusMsg(
        copy("已解析并导入项目材料。", "Project material imported."),
      );
      if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
        window.dispatchEvent(new Event("interview-context-changed"));
      }
      onMutated?.();
    } catch (err) {
      setErrorMsg(normalizeError(err).message || copy("文件上传失败。", "Upload failed."));
    } finally {
      setBusy(false);
    }
  }

  async function handleUploadFiles(files: FileList | null) {
    if (!files || files.length === 0 || busy || disabled) return;
    const target = card?.upload_target || "knowledge_document";
    if (target === "ephemeral_project_upload") {
      await submitDirectEphemeralUpload(files[0]);
      return;
    }
    setBusy(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const form = new FormData();
      for (let i = 0; i < files.length; i += 1) {
        form.append("files", files[i]);
      }
      if (target === "interview_notes") {
        const created = await api.upload<Partial<BackgroundTaskItem> & { id?: string; kind?: string }>(
          "/tasks/import-interview-notes",
          form,
        );
        if (created?.id) {
          taskCenter.trackTask({ ...created, id: created.id, kind: created.kind || "import_interview_notes" });
        }
        setStatusMsg(copy("已导入面经文件。", "Interview notes imported."));
      } else {
        await api.upload("/knowledge/documents", form);
        setStatusMsg(
          copy(`已上传 ${files.length} 份文档至知识库并开始建索引。`, `Uploaded ${files.length} doc(s).`),
        );
      }
      if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
        window.dispatchEvent(new Event("interview-context-changed"));
      }
      onMutated?.();
    } catch (err) {
      setErrorMsg(normalizeError(err).message || copy("文件上传失败。", "Upload failed."));
    } finally {
      setBusy(false);
    }
  }

  const badgeText = (() => {
    if (isDeny) return copy("操作受限", "Restricted");
    if (kind === "secret_form") return copy("加密输入", "Secure input");
    if (kind === "github_connect") return "GitHub";
    if (kind === "upload_handoff") return copy("文件直传", "Upload");
    if (undoneBadge) return copy("已撤销", "Undone");
    if (!undone && hitlState?.status === "FAILED") return copy("执行失败", "Failed");
    if (undone || (hitlState && hitlState.status !== "PENDING_APPROVAL")) return copy("操作记录", "History");
    if (kind === "confirm_phrase" || riskTier === "T3") return copy("高风险 · 二次确认", "High risk · Confirm");
    if (kind === "diff_approve" || riskTier === "T2") return copy("待你确认", "Approval required");
    if (riskTier === "T0") return copy("只读", "Read only");
    if (kind === "receipt" || kind === "audit_receipt") return copy("已应用", "Applied");
    return copy("提示", "Info");
  })();

  const confirmPhrase = hitlState?.confirm_phrase?.trim() || "";
  const isPhraseMismatch = Boolean(confirmPhrase) && confirmInput.trim() !== confirmPhrase;
  const resultEntityId = extractResultEntityId(hitlState?.result ?? undefined);
  const failedDetail = (() => {
    if (hitlState?.status !== "FAILED") return null;
    const res = hitlState.result;
    for (const candidate of [res?.message, res?.error, res?.detail, hitlState.reject_reason, card?.error]) {
      if (typeof candidate === "string" && candidate.trim()) return candidate.trim();
    }
    return null;
  })();

  return (
    <section
      className={`cp-cfg-card cp-pdc-card cp-cfg-card--${kind} cp-pdc-card--${kind}`}
      data-policy-card-kind={kind}
      data-setting-record={compactRead ? "read" : settingReceipt ? "receipt" : undefined}
      data-risk-tier={riskTier}
      data-config-card-kind={kind}
      role={isDeny ? "alert" : "region"}
      aria-label={title}
    >
      <header className="cp-cfg-card__head">
        <div className="cp-cfg-card__title-wrap">
          <span className="cp-cfg-card__badge cp-pdc-badge" role={undoneBadge ? "status" : undefined}>{badgeText}</span>
          <h4 className="cp-cfg-card__title">{compactRead ? summaryText : title}</h4>
        </div>
        {isSafeInternalRoute(navLink) ? (
          <Link to={navLink} className="cp-cfg-card__link">
            {navLabel}
          </Link>
        ) : null}
      </header>

      {summaryText && !compactRead ? <p className="cp-cfg-card__summary">{summaryText}</p> : null}

      {infoRows.length > 0 ? (
        <dl className="cp-cfg-card__dl">
          {infoRows.map((it, idx) => (
            <div key={`${it.label}-${idx}`} className="cp-cfg-card__row">
              <dt>{it.label}</dt>
              <dd>{it.value}</dd>
            </div>
          ))}
        </dl>
      ) : null}

      {previewRows.length > 0 ? (
        <dl className={study ? "cp-cfg-card__dl cp-pdc-study" : "cp-cfg-card__dl"}>
          {previewRows.map((it, idx) => (
            <div key={`prev-${idx}`} className="cp-cfg-card__row">
              <dt>{it.label}</dt>
              <dd>{it.value}</dd>
            </div>
          ))}
        </dl>
      ) : null}

      {fileDiff || filePathBadge ? (
        <div className="cp-pdc-file-diff" aria-label={copy("声明式文件变更预览", "File diff preview")}>
          <div className="cp-pdc-file-diff__head">
            {filePathBadge ? <code className="cp-pdc-file-path-badge">{filePathBadge}</code> : null}
            {fileDiff?.resource_kind || fileDiff?.op ? (
              <span className="cp-pdc-file-diff__op">
                {[fileDiff.resource_kind, fileDiff.op].filter(Boolean).join(" · ")}
              </span>
            ) : null}
            {fileDiff?.before_version || fileDiff?.after_version ? (
              <span className="cp-pdc-file-diff__op">
                {fileDiff.before_version
                  ? `v${fileDiff.before_version} → v${fileDiff.after_version ?? fileDiff.before_version + 1}`
                  : `v${fileDiff.after_version ?? 1}`}
              </span>
            ) : null}
          </div>
          {fileDiff ? (() => {
            const beforeView = fileDiff.before ? clipPreviewText(fileDiff.before, diffExpanded) : null;
            const afterView = clipPreviewText(fileDiff.after, diffExpanded);
            const canToggle = Boolean(beforeView?.clipped || afterView.clipped || diffExpanded);
            return (
              <>
                <div className="cp-pdc-file-diff__panes">
                  <div className="cp-pdc-file-diff__pane cp-pdc-file-diff__pane--before">
                    <div className="cp-pdc-file-diff__pane-label">
                      {copy("变更前 (Before)", "Before")}
                    </div>
                    {beforeView ? (
                      <pre className="cp-pdc-file-diff__code cp-pdc-file-diff__code--before">
                        {beforeView.text}
                      </pre>
                    ) : (
                      <div className="cp-pdc-file-diff__empty">
                        {copy("（新建文件，此前不存在）", "(New file — did not exist)")}
                      </div>
                    )}
                  </div>
                  <div className="cp-pdc-file-diff__pane cp-pdc-file-diff__pane--after">
                    <div className="cp-pdc-file-diff__pane-label">
                      {copy("变更后 (After)", "After")}
                    </div>
                    <pre className="cp-pdc-file-diff__code cp-pdc-file-diff__code--after">
                      {afterView.text}
                    </pre>
                  </div>
                </div>
                {canToggle ? (
                  <button
                    type="button"
                    className="cp-cfg-card__ghost cp-pdc-file-diff__toggle"
                    onClick={() => setDiffExpanded((v) => !v)}
                  >
                    {diffExpanded ? copy("收起全文", "Collapse diff") : copy("展开全文", "Show full diff")}
                  </button>
                ) : null}
              </>
            );
          })() : null}
        </div>
      ) : null}

      {diffRows.length > 0 ? (
        <div className="cp-pdc-diff" aria-label={copy("变更前后对比", "Change diff")}>
          {diffRows.map((row, idx) => (
            <div key={`diff-${idx}`} className="cp-pdc-diff__row">
              <span className="cp-pdc-diff__label">{row.label}</span>
              {row.before === "" ? (
                <ins className="cp-pdc-diff__after cp-pdc-diff__new">{row.after}</ins>
              ) : (
                <span className="cp-pdc-diff__vals">
                  <del className="cp-pdc-diff__before">{row.before}</del>
                  <span aria-hidden="true">→</span>
                  <ins className="cp-pdc-diff__after">{row.after}</ins>
                </span>
              )}
            </div>
          ))}
        </div>
      ) : null}

      {undone && !undoneBadge ? <div className="cp-pdc-result" role="status">{copy("已撤销", "Undone")}</div> : null}
      {!undone && (kind === "receipt" || kind === "audit_receipt") && undoAuditId && card?.undo_supported !== false ? (
        <div className="cp-cfg-card__actions">
          <button
            type="button"
            className="cp-cfg-card__ghost"
            disabled={busy || disabled}
            aria-label={copy("撤销此次变更", "Undo change")}
            onClick={() => void handleAuditUndo(undoAuditId)}
          >
            {copy("撤销", "Undo")}
          </button>
        </div>
      ) : null}

      {!undone && hitlState ? (
        hitlState.status === "PENDING_APPROVAL" ? (
          canApprove ? (
            <div className="cp-pdc-approval">
              {confirmPhrase ? (
                <label className="cp-cfg-card__secret-field">
                  <span>
                    {copy(`请输入确认短语「${confirmPhrase}」以解锁执行`, `Type "${confirmPhrase}" to confirm`)}
                  </span>
                  <input
                    type="text"
                    value={confirmInput}
                    disabled={disabled || busy}
                    placeholder={confirmPhrase}
                    aria-label={copy("高危操作确认短语", "Confirmation phrase")}
                    onChange={(e) => setConfirmInput(e.target.value)}
                  />
                </label>
              ) : null}
              <div className="cp-hitl-actions">
                <button
                  type="button"
                  className="cp-hitl-btn cp-hitl-btn--reject"
                  disabled={disabled || busy}
                  onClick={() => void handleReject()}
                >
                  {copy("驳回", "Reject")}
                </button>
                <button
                  type="button"
                  className="cp-hitl-btn cp-hitl-btn--approve"
                  disabled={disabled || busy || isPhraseMismatch}
                  onClick={() => void handleApprove()}
                >
                  {copy("批准执行", "Approve")}
                </button>
              </div>
            </div>
          ) : (
            <p className="cp-pdc-channel-hint">
              {copy("当前通道仅支持预览，请在网页端完成审批。", "Preview only in this channel. Complete approval in the web app.")}
            </p>
          )
        ) : hitlState.status === "EXECUTED" || hitlState.status === "APPROVED" ? (
          (() => {
            const isCurriculumAuthorWorkflow =
              hitlState.tool_name === "run_workflow" &&
              hitlState.arguments?.workflow === "curriculum_author";
            const rawTask =
              isCurriculumAuthorWorkflow &&
              hitlState.result &&
              typeof hitlState.result.task === "object" &&
              hitlState.result.task !== null
                ? (hitlState.result.task as Partial<CurriculumAuthorTaskSummary>)
                : null;
            const authorTaskId =
              rawTask && typeof rawTask.task_id === "number" && rawTask.task_id > 0
                ? rawTask.task_id
                : null;
            const authorPackMd =
              isCurriculumAuthorWorkflow && typeof hitlState.result?.task_pack_markdown === "string"
                ? hitlState.result.task_pack_markdown
                : null;
            return (
              <>
                <div className="cp-pdc-result">
                  <span data-result-id={resultEntityId ?? undefined}>
                    {hitlState.result?.pending_execution === true
                      ? copy("已排队，等待电脑返回结果", "Queued, awaiting the device result")
                      : hitlState.result?.ok === false
                        ? copy("未确认执行成功，请检查设备记录", "Execution unconfirmed. Check the device.")
                        : authorTaskId
                          ? copy("已批准并启动生成", "Approved & dispatched")
                          : study && hitlState.result?.ok === true
                            ? copy("已保存", "Saved")
                            : copy("已批准执行", "Approved")}
                  </span>
                  {undoAuditId && hitlState.undo_supported !== false && hitlState.result?.undo_supported !== false && hitlState.result?.ok !== false && !hitlState.result?.pending_execution ? (
                    <button
                      type="button"
                      className="cp-cfg-card__ghost"
                      disabled={busy || disabled}
                      onClick={() => void handleAuditUndo(undoAuditId)}
                    >
                      {copy("撤销", "Undo")}
                    </button>
                  ) : null}
                </div>
                {authorTaskId ? (
                  <CurriculumAuthorTaskStatusBar
                    key={authorTaskId}
                    taskId={authorTaskId}
                    initialTask={rawTask}
                    initialTaskPackMarkdown={authorPackMd}
                    sessionId={hitlState.session_id}
                    english={english}
                  />
                ) : null}
              </>
            );
          })()
        ) : hitlState.status === "FAILED" ? (
          <div className="cp-pdc-result cp-pdc-result--rejected" role="alert" data-hitl-status="FAILED">
            <span>
              {failedDetail
                ? copy(`执行失败：${failedDetail}`, `Execution failed: ${failedDetail}`)
                : copy("执行失败，请检查日志或稍后重试。", "Execution failed. Please check details and retry.")}
            </span>
          </div>
        ) : (
          <div className="cp-pdc-result cp-pdc-result--rejected">
            <span>{copy("已驳回", "Rejected")}</span>
          </div>
        )
      ) : null}

      {kind === "secret_form" ? (
        <form className="cp-cfg-card__form" onSubmit={(e) => void handleSecretSubmit(e)}>
          {secretTarget === "llm_provider" ? (
            <div className="cp-cfg-card__grid">
              <label>
                <span>{copy("供应商", "Provider")}</span>
                <input type="text" value={preset} onChange={(e) => setPreset(e.target.value)} />
              </label>
              <label>
                <span>{copy("模型 ID", "Model")}</span>
                <input type="text" value={model} placeholder="deepseek-chat" onChange={(e) => setModel(e.target.value)} />
              </label>
              <label className="cp-cfg-card__full">
                <span>Base URL</span>
                <input type="url" value={baseUrl} placeholder="https://api.deepseek.com" onChange={(e) => setBaseUrl(e.target.value)} />
              </label>
            </div>
          ) : secretTarget === "asr_provider" ? (
            <div className="cp-cfg-card__grid">
              <label>
                <span>{copy("ASR 服务商", "ASR Provider")}</span>
                <input type="text" value={asrProvider} onChange={(e) => setAsrProvider(e.target.value)} />
              </label>
              <label>
                <span>{copy("模型", "Model")}</span>
                <input type="text" value={model} placeholder="whisper-1" onChange={(e) => setModel(e.target.value)} />
              </label>
            </div>
          ) : null}
          <label className="cp-cfg-card__secret-field">
            <span>{copy("密钥 / Token（掩码输入，不经过对话历史）", "Secret / Token (encrypted directly)")}</span>
            <div className="cp-cfg-card__secret-row">
              <input
                type={showSecret ? "text" : "password"}
                value={secretValue}
                disabled={disabled || busy}
                autoComplete="new-password"
                placeholder="sk-... / ghp_..."
                aria-label={copy("加密密钥输入", "Secret value")}
                onChange={(e) => setSecretValue(e.target.value)}
              />
              <button
                type="button"
                className="cp-cfg-card__ghost"
                onClick={() => setShowSecret((v) => !v)}
              >
                {showSecret ? copy("隐藏", "Hide") : copy("显示", "Show")}
              </button>
            </div>
          </label>
          <div className="cp-cfg-card__actions">
            <button type="submit" className="cp-hitl-btn cp-hitl-btn--approve" disabled={disabled || busy || !secretValue.trim()}>
              {copy("加密保存", "Save Securely")}
            </button>
          </div>
        </form>
      ) : null}

      {kind === "github_connect" ? (
        <div className="cp-cfg-card__github">
          <div className="cp-cfg-card__tabs">
            <button type="button" className={ghTab === "oauth" ? "is-active" : ""} onClick={() => setGhTab("oauth")}>
              {ghConnected ? copy("我的仓库列表", "My Repositories") : copy("OAuth 一键授权", "GitHub OAuth")}
            </button>
            <button type="button" className={ghTab === "pat" ? "is-active" : ""} onClick={() => setGhTab("pat")}>
              {copy("PAT Token", "PAT Token")}
            </button>
          </div>
          {ghTab === "oauth" ? (
            <div className="cp-cfg-card__oauth-pane">
              <div className="cp-cfg-card__actions">
                {!ghConnected && card?.oauth_start_url ? (
                  <a href={card.oauth_start_url} className="cp-cfg-card__link" target="_blank" rel="noreferrer">
                    {copy("前往 GitHub 授权", "Authorize GitHub")}
                  </a>
                ) : null}
                <button type="button" className="cp-cfg-card__ghost" disabled={busy} onClick={() => void handleRefreshGithubRepos()}>
                  {copy("刷新仓库列表", "Refresh Repos")}
                </button>
              </div>
              {ghRepos.length > 0 ? (
                <ul className="cp-pdc-repos">
                  {ghRepos.slice(0, 6).map((repo) => {
                    const repoUrl = repo.html_url || `https://github.com/${repo.full_name}`;
                    const repoDisabled = busy || scanningRepo !== null;
                    return (
                      <li
                        key={repo.full_name}
                        className={repoDisabled ? undefined : "is-clickable"}
                        onClick={() => {
                          if (!repoDisabled) void handleScanRepo(repoUrl);
                        }}
                      >
                        <span>{repo.full_name}</span>
                        <button
                          type="button"
                          className="cp-cfg-card__ghost"
                          disabled={repoDisabled}
                          onClick={(event) => {
                            event?.stopPropagation?.();
                            void handleScanRepo(repoUrl);
                          }}
                        >
                          {scanningRepo ? copy("导入中...", "Importing...") : copy("导入项目", "Import")}
                        </button>
                      </li>
                    );
                  })}
                </ul>
              ) : null}
            </div>
          ) : (
            <form className="cp-cfg-card__form" onSubmit={(e) => void handleSecretSubmit(e)}>
              <label className="cp-cfg-card__secret-field">
                <span>GitHub Personal Access Token</span>
                <input
                  type="password"
                  value={secretValue}
                  disabled={disabled || busy}
                  placeholder="ghp_..."
                  onChange={(e) => setSecretValue(e.target.value)}
                />
              </label>
              <button type="submit" className="cp-hitl-btn cp-hitl-btn--approve" disabled={disabled || busy || !secretValue.trim()}>
                {copy("保存并连接", "Save & Connect")}
              </button>
            </form>
          )}
        </div>
      ) : null}

      {kind === "upload_handoff" ? (
        <div className="cp-cfg-card__upload">
          <input
            type="file"
            multiple
            accept={card?.accept || ".md,.txt,.pdf,.docx,.zip"}
            disabled={disabled || busy}
            aria-label={copy("选择待上传文件", "Choose upload file")}
            onChange={(e) => void handleUploadFiles(e.target.files)}
          />
        </div>
      ) : null}

      {statusMsg ? <p className="cp-pdc-status">{statusMsg}</p> : null}
      {errorMsg ? <p className="cp-pdc-error" role="alert">{errorMsg}</p> : null}
    </section>
  );
}
