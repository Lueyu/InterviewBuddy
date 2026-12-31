import { useState, type FormEvent } from "react";
import {
  DOMAIN_OPTIONS,
  type RsiCreatePayload,
  type RsiTargetDomain,
} from "./rsiHelpers";

interface RsiExperimentCreateFormProps {
  onSubmit: (payload: RsiCreatePayload) => Promise<void>;
  onCancel: () => void;
}

export function RsiExperimentCreateForm({
  onSubmit,
  onCancel,
}: RsiExperimentCreateFormProps) {
  const [slug, setSlug] = useState("");
  const [tier, setTier] = useState<"tier1_config" | "tier2_release">("tier1_config");
  const [targetDomain, setTargetDomain] = useState<RsiTargetDomain>("rag");
  const [hypothesis, setHypothesis] = useState("");
  const [overrideText, setOverrideText] = useState("{}");
  const [releaseSha, setReleaseSha] = useState("");
  const [baselineSha, setBaselineSha] = useState("");
  const [prevBackupDir, setPrevBackupDir] = useState("");
  const [createError, setCreateError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);

  async function handleCreateSubmit(e: FormEvent) {
    e.preventDefault();
    setCreateError(null);
    const cleanSlug = slug
      .trim()
      .toLowerCase()
      .replace(/[^a-z0-9._-]+/g, "-")
      .replace(/^[._-]+/, "")
      .slice(0, 96);
    if (!/^[a-z0-9][a-z0-9._-]{2,95}$/.test(cleanSlug)) {
      setCreateError("实验标识 Slug 须以小写字母或数字开头，长度 3–96（仅含 a-z、0-9、._-）。");
      return;
    }
    if (hypothesis.trim().length < 5) {
      setCreateError("请填写至少 5 个字的实验假设与预期改善指标。");
      return;
    }
    let parsedOverride: Record<string, unknown> = {};
    if (overrideText.trim()) {
      try {
        const obj = JSON.parse(overrideText);
        if (!obj || typeof obj !== "object" || Array.isArray(obj)) {
          setCreateError("Override Payload 必须是 JSON 对象。");
          return;
        }
        parsedOverride = obj as Record<string, unknown>;
      } catch {
        setCreateError("Override Payload 不是合法的 JSON 格式。");
        return;
      }
    }
    setCreating(true);
    try {
      await onSubmit({
        slug: cleanSlug,
        tier,
        target_domain: targetDomain,
        hypothesis: hypothesis.trim(),
        override_payload: parsedOverride,
        ...(tier === "tier2_release"
          ? {
              release_sha: releaseSha.trim() || undefined,
              baseline_release_sha: baselineSha.trim() || undefined,
              prev_backup_dir: prevBackupDir.trim() || undefined,
            }
          : {}),
      });
      setSlug("");
      setHypothesis("");
      setOverrideText("{}");
      setReleaseSha("");
      setBaselineSha("");
      setPrevBackupDir("");
      onCancel();
    } catch (err) {
      setCreateError(err instanceof Error ? err.message : "创建实验失败");
    } finally {
      setCreating(false);
    }
  }

  return (
    <form
      className="cp-dev-rsi-create-form"
      data-testid="rsi-create-form"
      onSubmit={(e) => void handleCreateSubmit(e)}
    >
      <div className="cp-dev-rsi-form-grid">
        <label className="cp-dev-traj-field">
          <span>实验标识 (Slug)</span>
          <input
            type="text"
            className="cp-dev-input"
            data-testid="rsi-create-slug"
            placeholder="exp-voice-rubric-v2"
            value={slug}
            onChange={(e) => setSlug(e.target.value)}
            required
          />
        </label>
        <label className="cp-dev-traj-field">
          <span>实验层级</span>
          <select
            className="cp-dev-select"
            data-testid="rsi-create-tier"
            value={tier}
            onChange={(e) => setTier(e.target.value as "tier1_config" | "tier2_release")}
          >
            <option value="tier1_config">Tier 1 参数灰度（毫秒热回滚）</option>
            <option value="tier2_release">Tier 2 架构发布（24h Soak Watchdog）</option>
          </select>
        </label>
        <label className="cp-dev-traj-field">
          <span>目标进化域</span>
          <select
            className="cp-dev-select"
            data-testid="rsi-create-domain"
            value={targetDomain}
            onChange={(e) => setTargetDomain(e.target.value as RsiTargetDomain)}
          >
            {DOMAIN_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </label>
      </div>

      <label className="cp-dev-traj-field">
        <span>实验假设与验证指标</span>
        <input
          type="text"
          className="cp-dev-input"
          data-testid="rsi-create-hypothesis"
          placeholder="例如：微调 RAG 阈值以降低无依据幻觉并保持 P95 TTFT <= 1.2x"
          value={hypothesis}
          onChange={(e) => setHypothesis(e.target.value)}
          required
        />
      </label>

      {tier === "tier2_release" ? (
        <div className="cp-dev-rsi-form-grid">
          <label className="cp-dev-traj-field">
            <span>候选发布 SHA（可选，留空取当前版本）</span>
            <input
              type="text"
              className="cp-dev-input cp-dev-mono"
              data-testid="rsi-create-release-sha"
              placeholder="例如 330b04be"
              value={releaseSha}
              onChange={(e) => setReleaseSha(e.target.value)}
            />
          </label>
          <label className="cp-dev-traj-field">
            <span>基线对照 SHA（用于 24h Soak 对比）</span>
            <input
              type="text"
              className="cp-dev-input cp-dev-mono"
              data-testid="rsi-create-baseline-sha"
              placeholder="例如 1a2b3c4d"
              value={baselineSha}
              onChange={(e) => setBaselineSha(e.target.value)}
            />
          </label>
          <label className="cp-dev-traj-field">
            <span>上版备份目录（可选，自动回滚钩子）</span>
            <input
              type="text"
              className="cp-dev-input cp-dev-mono"
              data-testid="rsi-create-backup-dir"
              placeholder="例如 backup-20261231"
              value={prevBackupDir}
              onChange={(e) => setPrevBackupDir(e.target.value)}
            />
          </label>
        </div>
      ) : (
        <label className="cp-dev-traj-field">
          <span>Override Payload (JSON)</span>
          <textarea
            rows={2}
            className="cp-dev-traj-textarea cp-dev-mono"
            data-testid="rsi-create-override"
            value={overrideText}
            onChange={(e) => setOverrideText(e.target.value)}
          />
        </label>
      )}

      {createError && <div className="cp-dev-error-banner">{createError}</div>}

      <div className="cp-dev-action-row">
        <button
          type="submit"
          className="cp-dev-btn is-primary"
          disabled={creating}
          data-testid="rsi-create-submit"
        >
          {creating ? "创建中…" : "创建实验草稿 (DRAFT)"}
        </button>
        <button type="button" className="cp-dev-btn" onClick={onCancel}>
          取消
        </button>
      </div>
    </form>
  );
}
