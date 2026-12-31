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
    setStatusMsg(
      label(
        `已导出 ${data.pack_id} 稀疏补丁 JSON（可分享导入）。`,
        `Exported ${data.pack_id} sparse overlay JSON.`,
      ),
    );
  }

  async function handleImportFile(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file || busy || readonly || !data) return;
    if (file.size > 128 * 1024) {
      setErrorMsg(
        label("补丁 JSON 文件超过 128 KB 上限，请精简后再导入。", "Overlay JSON exceeds the 128 KB size limit."),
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
        throw new Error(label("JSON 根结构必须为对象。", "Overlay JSON must be an object."));
      }
      const saved = await api.put<SettingsPackOverlayPayload>("/packs/overlay/active", {
        patch: parsed as Record<string, unknown>,
        replace: true,
        expected_version: data.version,
        summary: english
          ? `Imported /pack overlay JSON (${file.name})`
          : `通过设置页导入 /pack 补丁（${file.name}）`,
      });
      syncAfterMutation(saved);
      setStatusMsg(
        label(
          `已导入并应用自定义补丁 (v${saved.version})。`,
          `Imported and applied overlay (v${saved.version}).`,
        ),
      );
    } catch (err) {
      setErrorMsg(
        normalizeError(err).message ||
          label("导入补丁 JSON 失败，请检查格式与安全边界。", "Failed to import overlay JSON."),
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

  const packDisplayName = data ? (english ? data.name_en : data.name_zh) : label("当前职业包", "Active Pack");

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
            {label(
              `当前绑定：${packDisplayName}。官方底座只读，你的流派提示词、权重、Rubric、追问树、语音蓝图、热词与精讲模板均以稀疏补丁叠加，无痛继承官方升级。`,
              `Bound pack: ${packDisplayName}. Official base stays read-only while your sparse overlay merges cleanly on top of upgrades.`,
            )}
          </p>
        </div>
      </header>

      {overlayQuery.isPending && !data ? (
        <SkeletonRows rows={2} />
      ) : overlayQuery.error && !data ? (
        <div className="ia-agent-alert" role="alert">
          {label("加载职业包自定义补丁失败。", "Failed to load pack overlay status.")}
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
                ? label("演示工作区仅支持查看与导出补丁。", "Demo workspace is read-only (export allowed).")
                : label(
                    "推荐在对话中直接输入 /pack 用自然语言定制，经 T2 Diff 确认后即时生效并可随时撤销。",
                    "Type /pack in chat to customize in natural language with T2 Diff approval and Undo.",
                  )}
            </p>
            <div className="ia-agent-footer-actions ia-pack-overlay-actions">
              <Link
                to="/chat?topic=%2Fpack"
                className="cp-btn cp-btn--primary ia-pack-overlay-primary-cta"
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
