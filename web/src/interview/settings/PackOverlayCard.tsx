import { useRef, useState, type ChangeEvent } from "react";
import { Link } from "react-router-dom";
import { api, normalizeError } from "../../api/client";
import { useLocale } from "../../i18n";
import { useAppQuery, useOptionalQueryClient } from "../../query/client";
import {
  queryKeys,
  settingsPackOverlayQuery,
  type SettingsPackOverlayPayload,
} from "../../query/keys";
import { Icon } from "../kit/Icon";
import { SkeletonRows } from "../kit/MotionFeedback";
import { TactileButton } from "../kit/TactileControls";

export function PackOverlayCard() {
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);
  const queryClient = useOptionalQueryClient();
  const overlayQuery = useAppQuery(settingsPackOverlayQuery());

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [busy, setBusy] = useState<"import" | "reset" | null>(null);
  const [confirmReset, setConfirmReset] = useState(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const data = overlayQuery.data;
  const readonly = Boolean(data?.readonly);
  const hasOverlay = Boolean(data?.has_overlay);
  const modules = data?.modules ?? [];
  const visibleModules = modules.filter((m) => m.key !== "custom_relaxed_rubric");
  const customCount = visibleModules.length;

  function syncAfterMutation(next: SettingsPackOverlayPayload) {
    if (queryClient) {
      queryClient.setQueryData<SettingsPackOverlayPayload>(queryKeys.settingsPackOverlay(), next);
      void queryClient.invalidateQueries({ queryKey: queryKeys.settingsPackOverlay() });
      void queryClient.invalidateQueries({ queryKey: queryKeys.packsList() });
      void queryClient.invalidateQueries({ queryKey: queryKeys.twinProfile() });
    } else {
      void overlayQuery.refetch();
    }
    if (typeof window !== "undefined") {
      window.dispatchEvent(new Event("interview-context-changed"));
    }
  }

  function handleExportJson() {
    if (!data) return;
    setErrorMsg(null);
    const jsonText = data.export_json || JSON.stringify(data.overlay ?? {}, null, 2);
    const blob = new Blob([jsonText], { type: "application/json;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `pack-overlay-${data.pack_id}.json`;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    URL.revokeObjectURL(url);
    const packLabel = english ? data.name_en : data.name_zh;
    setStatusMsg(
      label(
        `已导出「${packLabel}」的自定义配置 JSON（可分享或导入）。`,
        `Exported custom settings JSON for ${packLabel}.`,
      ),
    );
  }

  async function handleImportFile(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file || busy || readonly || !data) return;
    if (file.size > 128 * 1024) {
      setErrorMsg(
        label("配置文件超过 128 KB 上限，请精简后再导入。", "Settings JSON exceeds the 128 KB size limit."),
      );
      return;
    }
    setBusy("import");
    setErrorMsg(null);
    setStatusMsg(null);
    setConfirmReset(false);
    try {
      const text = await file.text();
      const parsed = JSON.parse(text) as unknown;
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        throw new Error(label("JSON 顶层必须是对象格式。", "JSON root must be an object."));
      }
      const saved = await api.put<SettingsPackOverlayPayload>("/packs/overlay/active", {
        patch: parsed as Record<string, unknown>,
        replace: true,
        expected_version: data.version,
        summary: english
          ? `Imported domain pack settings (${file.name})`
          : `通过设置页导入职业能力包自定义配置（${file.name}）`,
      });
      syncAfterMutation(saved);
      setStatusMsg(
        label(
          `已导入并应用自定义配置（v${saved.version}）。`,
          `Imported and applied custom settings (v${saved.version}).`,
        ),
      );
    } catch (err) {
      setErrorMsg(
        normalizeError(err).message ||
          label("导入配置文件失败，请检查格式与字段内容。", "Failed to import settings JSON."),
      );
    } finally {
      setBusy(null);
    }
  }

  async function handleReset() {
    if (busy || readonly || !hasOverlay || !data) return;
    if (!confirmReset) {
      setConfirmReset(true);
      return;
    }
    setBusy("reset");
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const saved = await api.post<SettingsPackOverlayPayload>("/packs/overlay/reset", {
        sections: null,
        expected_version: data.version,
      });
      setConfirmReset(false);
      syncAfterMutation(saved);
      setStatusMsg(label("已恢复官方默认配置。", "Restored official default pack configuration."));
    } catch (err) {
      setErrorMsg(
        normalizeError(err).message ||
          label("恢复默认失败，请稍后重试。", "Failed to reset pack overlay."),
      );
    } finally {
      setBusy(null);
    }
  }

  const packDisplayName = data ? (english ? data.name_en : data.name_zh) : null;

  return (
    <section
      className="ia-settings-card ia-pack-overlay-card"
      data-section="pack-overlay"
      data-testid="settings-pack-overlay-card"
    >
      <header className="ia-settings-card-head">
        <span className="ia-settings-icon" aria-hidden="true">
          <Icon name="sliders" size={18} />
        </span>
        <div className="ia-settings-card-title">
          <div className="ia-settings-card-title-row">
            <h2>{label("职业能力包自定义", "Domain Pack Customization")}</h2>
            {data ? (
              <span
                className={`ia-web-search-badge ${hasOverlay ? "is-active" : "is-neutral"}`}
                data-testid="pack-overlay-status-badge"
              >
                {hasOverlay
                  ? label(`已自定义 ${customCount} 项 · v${data.version}`, `${customCount} custom · v${data.version}`)
                  : label("官方默认", "Official Default")}
              </span>
            ) : null}
            {data?.custom_relaxed_rubric ? (
              <span
                className="ia-web-search-badge is-warn"
                title={data.relaxed_rubric_reasons.join("；")}
                data-testid="pack-overlay-relaxed-badge"
              >
                {label("自定义宽松口径", "Relaxed Rubric")}
              </span>
            ) : null}
          </div>
          <p>
            {packDisplayName
              ? label(
                  `当前方向：${packDisplayName}。可微调教练风格、能力权重、评分维度、追问方式、语音流程、热词与精讲模板；不改变官方默认设置，升级后自动保留。`,
                  `Current track: ${packDisplayName}. Customize coaching style, weights, grading dimensions, follow-ups, voice flow, hotwords, and guide templates without altering official defaults.`,
                )
              : label(
                  "可微调教练风格、能力权重、评分维度、追问方式、语音流程、热词与精讲模板；不改变官方默认设置，升级后自动保留。",
                  "Customize coaching style, weights, grading dimensions, follow-ups, voice flow, hotwords, and guide templates without altering official defaults.",
                )}
          </p>
        </div>
      </header>

      {overlayQuery.isPending && !data ? (
        <SkeletonRows rows={2} />
      ) : overlayQuery.error && !data ? (
        <div className="ia-agent-alert" role="alert">
          {label("加载自定义配置失败，请稍后重试。", "Failed to load customization settings.")}
        </div>
      ) : (
        <>
          {visibleModules.length > 0 ? (
            <div className="ia-pack-overlay-pills" data-testid="pack-overlay-module-pills">
              {visibleModules.map((mod) => (
                <span
                  key={mod.key}
                  className={`ia-pack-overlay-pill${mod.tone === "warn" ? " is-warn" : ""}`}
                >
                  {english ? mod.label_en : mod.label_zh}
                </span>
              ))}
            </div>
          ) : null}

          {data?.custom_relaxed_rubric && data.relaxed_rubric_reasons.length > 0 ? (
            <p className="ia-pack-overlay-relaxed-note">
              {label("口径提示：", "Rubric notice: ")}
              {data.relaxed_rubric_reasons.join(english ? "; " : "；")}
            </p>
          ) : null}

          {errorMsg ? (
            <div className="ia-agent-alert" role="alert">
              {errorMsg}
            </div>
          ) : null}
          {statusMsg ? (
            <p className="ia-agent-status" role="status">
              {statusMsg}
            </p>
          ) : null}

          <input
            ref={fileInputRef}
            type="file"
            accept=".json,application/json"
            onChange={(e) => void handleImportFile(e)}
            style={{ display: "none" }}
            aria-hidden="true"
            tabIndex={-1}
          />

          <div className="ia-agent-footer">
            <p className="ia-agent-guard-note">
              {readonly
                ? label("演示工作区仅支持查看与导出配置。", "Demo workspace is view and export only.")
                : label(
                    "在对话中输入 /pack 用自然语言定制，确认预览后生效，可随时撤回。",
                    "Type /pack in chat to customize in plain language, preview before applying, and undo anytime.",
                  )}
            </p>
            <div className="ia-agent-footer-actions ia-pack-overlay-actions">
              <Link
                to="/chat?topic=%2Fpack"
                className="cp-btn cp-btn--primary cp-btn--md ia-pack-overlay-primary-cta"
                data-testid="pack-overlay-chat-cta"
              >
                {label("在对话中用 /pack 自定义 →", "Customize via /pack →")}
              </Link>
              <TactileButton
                type="button"
                variant="ghost"
                onClick={handleExportJson}
                disabled={!data || busy !== null}
                data-testid="pack-overlay-export-btn"
              >
                {label("导出 JSON", "Export JSON")}
              </TactileButton>
              {!readonly ? (
                <TactileButton
                  type="button"
                  variant="ghost"
                  onClick={() => fileInputRef.current?.click()}
                  disabled={!data || busy !== null}
                  data-testid="pack-overlay-import-btn"
                >
                  {busy === "import" ? label("导入中…", "Importing…") : label("导入 JSON", "Import JSON")}
                </TactileButton>
              ) : null}
              {!readonly && hasOverlay ? (
                <>
                  <TactileButton
                    type="button"
                    variant="ghost"
                    onClick={() => void handleReset()}
                    disabled={busy !== null}
                    data-testid="pack-overlay-reset-btn"
                  >
                    {busy === "reset"
                      ? label("重置中…", "Resetting…")
                      : confirmReset
                        ? label("确认恢复默认", "Confirm Reset")
                        : label("恢复默认", "Reset Default")}
                  </TactileButton>
                  {confirmReset && busy === null ? (
                    <TactileButton
                      type="button"
                      variant="ghost"
                      onClick={() => setConfirmReset(false)}
                      data-testid="pack-overlay-reset-cancel-btn"
                    >
                      {label("取消", "Cancel")}
                    </TactileButton>
                  ) : null}
                </>
              ) : null}
            </div>
          </div>
        </>
      )}
    </section>
  );
}
