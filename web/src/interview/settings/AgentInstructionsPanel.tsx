import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, normalizeError } from "../../api/client";
import { useLocale } from "../../i18n";
import { useAppQuery, useOptionalQueryClient } from "../../query/client";
import {
  queryKeys,
  settingsAgentMdQuery,
  settingsAuthoredSkillsQuery,
  type AuthoredSkillRecord,
  type SettingsAgentMdPayload,
} from "../../query/keys";
import { Icon } from "../kit/Icon";
import { SkeletonRows } from "../kit/MotionFeedback";
import { TactileButton } from "../kit/TactileControls";
import { PackOverlayCard } from "./PackOverlayCard";
import { WebSearchSettingsCard } from "./WebSearchSettingsCard";
import "./agent-instructions.css";

interface SaveAgentMdResponse extends SettingsAgentMdPayload {
  audit_id: number;
}

interface UndoAgentMdResponse extends SettingsAgentMdPayload {
  undo?: Record<string, unknown>;
}

export function AgentInstructionsPanel({ focusSection = null }: { focusSection?: "web_search" | null } = {}) {
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);
  const queryClient = useOptionalQueryClient();

  const agentMdQuery = useAppQuery(settingsAgentMdQuery());
  const skillsQuery = useAppQuery(settingsAuthoredSkillsQuery());

  const [draft, setDraft] = useState("");
  const [hydratedKey, setHydratedKey] = useState<string | null>(null);
  const [liveVersion, setLiveVersion] = useState<number>(0);
  const [liveExists, setLiveExists] = useState<boolean>(false);
  const [savingMd, setSavingMd] = useState(false);
  const [undoingMd, setUndoingMd] = useState(false);
  const [lastAuditId, setLastAuditId] = useState<number | null>(null);
  const [mdStatus, setMdStatus] = useState<string | null>(null);
  const [mdError, setMdError] = useState<string | null>(null);

  const [expandedSkill, setExpandedSkill] = useState<string | null>(null);
  const [skillDrafts, setSkillDrafts] = useState<Record<string, string>>({});
  const [skillBusy, setSkillBusy] = useState<string | null>(null);
  const [confirmDeleteSkill, setConfirmDeleteSkill] = useState<string | null>(null);
  const [skillStatus, setSkillStatus] = useState<string | null>(null);
  const [skillError, setSkillError] = useState<string | null>(null);

  const serverData = agentMdQuery.data;
  const maxChars = serverData?.max_chars ?? 1200;
  const readonly = Boolean(serverData?.readonly || skillsQuery.data?.readonly);
  const serverText = serverData
    ? serverData.exists
      ? serverData.content
      : serverData.default_template
    : "";

  useEffect(() => {
    if (!serverData) return;
    const key = `${serverData.version}:${serverData.content}`;
    if (hydratedKey !== key) {
      setHydratedKey(key);
      setLiveVersion(serverData.version);
      setLiveExists(serverData.exists);
      setDraft(serverData.exists ? serverData.content : serverData.default_template);
    }
  }, [serverData, hydratedKey]);

  const trimmedDraft = draft.replace(/\r\n/g, "\n").trim();
  const charCount = trimmedDraft.length;
  const isOverLimit = charCount > maxChars;
  const isNearLimit = !isOverLimit && charCount >= Math.floor(maxChars * 0.85);
  const isDirty = Boolean(serverData) && (trimmedDraft !== (serverData?.content ?? "").trim() || !serverData?.exists);

  function broadcastContextChanged() {
    if (queryClient) {
      void queryClient.invalidateQueries({ queryKey: queryKeys.settingsAgentMd() });
      void queryClient.invalidateQueries({ queryKey: queryKeys.settingsAuthoredSkills() });
      void queryClient.invalidateQueries({ queryKey: queryKeys.settingsPackOverlay() });
      void queryClient.invalidateQueries({ queryKey: queryKeys.twinProfile() });
    }
    if (typeof window !== "undefined") {
      window.dispatchEvent(new Event("interview-context-changed"));
    }
  }

  async function handleSaveAgentMd() {
    if (savingMd || readonly) return;
    if (!trimmedDraft) {
      setMdError(label("agent.md 内容不能为空。", "agent.md content cannot be empty."));
      return;
    }
    if (isOverLimit) {
      setMdError(
        label(
          `agent.md 超出 ${maxChars} 字上限（当前 ${charCount} 字），请精简或把多步骤流程移入 skills/*.md。`,
          `agent.md exceeds ${maxChars} characters (${charCount}). Trim it or move multi-step workflows to skills/*.md.`,
        ),
      );
      return;
    }
    setSavingMd(true);
    setMdError(null);
    setMdStatus(null);
    try {
      const saved = await api.put<SaveAgentMdResponse>("/settings/agent-md", {
        content: trimmedDraft,
        expected_version: liveExists ? liveVersion : 0,
        summary: english ? "Updated agent.md in Settings" : "通过设置页更新 agent.md",
      });
      setLastAuditId(saved.audit_id);
      setLiveVersion(saved.version);
      setLiveExists(true);
      setHydratedKey(`${saved.version}:${saved.content}`);
      setDraft(saved.content);
      if (queryClient) {
        queryClient.setQueryData<SettingsAgentMdPayload>(queryKeys.settingsAgentMd(), (prev) => ({
          ...(prev ?? {
            path: "agent.md",
            default_template: saved.content,
            readonly: false,
          }),
          ...saved,
          exists: true,
        }));
      }
      setMdStatus(
        label(
          `已保存 agent.md (v${saved.version})，新会话首轮自动加载。`,
          `Saved agent.md (v${saved.version}); loaded automatically on new sessions.`,
        ),
      );
      broadcastContextChanged();
    } catch (err) {
      setMdError(
        normalizeError(err).message ||
          label("保存 agent.md 失败，请检查内容后重试。", "Failed to save agent.md."),
      );
    } finally {
      setSavingMd(false);
    }
  }

  async function handleUndoAgentMd() {
    if (!lastAuditId || undoingMd || readonly) return;
    setUndoingMd(true);
    setMdError(null);
    setMdStatus(null);
    try {
      const res = await api.post<UndoAgentMdResponse>("/settings/agent-md/undo", {
        audit_id: lastAuditId,
      });
      setLastAuditId(null);
      const restored = res.exists ? res.content : res.default_template;
      setLiveVersion(res.version);
      setLiveExists(res.exists);
      setHydratedKey(`${res.version}:${res.content}`);
      setDraft(restored);
      if (queryClient) {
        queryClient.setQueryData<SettingsAgentMdPayload>(queryKeys.settingsAgentMd(), res);
      }
      setMdStatus(label("已撤销上次修改。", "Reverted the last change."));
      broadcastContextChanged();
    } catch (err) {
      setMdError(
        normalizeError(err).message || label("撤销修改失败。", "Failed to undo change."),
      );
    } finally {
      setUndoingMd(false);
    }
  }

  function handleResetTemplate() {
    if (!serverData?.default_template || readonly) return;
    setDraft(serverData.default_template);
    setMdError(null);
    setMdStatus(
      label("已载入默认模板，点击「保存 agent.md」生效。", "Default template loaded. Save to apply."),
    );
  }

  function toggleExpandSkill(skill: AuthoredSkillRecord) {
    setSkillError(null);
    setSkillStatus(null);
    setConfirmDeleteSkill(null);
    if (expandedSkill === skill.name) {
      setExpandedSkill(null);
      return;
    }
    setExpandedSkill(skill.name);
    setSkillDrafts((prev) => ({ ...prev, [skill.name]: skill.content }));
  }

  async function handleSaveSkill(skill: AuthoredSkillRecord) {
    if (skillBusy || readonly) return;
    const nextContent = (skillDrafts[skill.name] ?? skill.content).trim();
    if (!nextContent) {
      setSkillError(label("技能内容不能为空。", "Skill content cannot be empty."));
      return;
    }
    setSkillBusy(skill.name);
    setSkillError(null);
    setSkillStatus(null);
    try {
      const updated = await api.put<AuthoredSkillRecord>(
        `/settings/authored-skills/${encodeURIComponent(skill.name)}`,
        { content: nextContent, expected_version: skill.version },
      );
      setSkillDrafts((prev) => ({ ...prev, [skill.name]: updated.content }));
      setSkillStatus(
        label(
          `已更新 ${updated.command} (v${updated.version})。`,
          `Updated ${updated.command} (v${updated.version}).`,
        ),
      );
      broadcastContextChanged();
    } catch (err) {
      setSkillError(
        normalizeError(err).message || label("保存自定义技能失败。", "Failed to save custom skill."),
      );
    } finally {
      setSkillBusy(null);
    }
  }

  async function handleDeleteSkill(skill: AuthoredSkillRecord) {
    if (skillBusy || readonly) return;
    setSkillBusy(skill.name);
    setSkillError(null);
    setSkillStatus(null);
    try {
      await api.del(`/settings/authored-skills/${encodeURIComponent(skill.name)}`);
      setConfirmDeleteSkill(null);
      setExpandedSkill(null);
      setSkillStatus(label(`已删除 ${skill.command}。`, `Deleted ${skill.command}.`));
      broadcastContextChanged();
    } catch (err) {
      setSkillError(
        normalizeError(err).message || label("删除自定义技能失败。", "Failed to delete custom skill."),
      );
    } finally {
      setSkillBusy(null);
    }
  }

  const customSkills = skillsQuery.data?.items ?? [];
  const counterClass = `ia-agent-card-head-meta${isOverLimit ? " is-over" : isNearLimit ? " is-warn" : ""}`;

  return (
    <div className="ia-settings-panel-stack" data-testid="settings-agent-panel">
      {/* Card 0: External Web Search Switch */}
      <WebSearchSettingsCard focused={focusSection === "web_search"} />

      {/* Card 0.5: Domain Pack Sparse Overlay (/pack) */}
      <PackOverlayCard />

      {/* Card 1: agent.md Editor */}
      <section className="ia-settings-card" data-section="agent-md" data-testid="settings-agent-md-card">
        <header className="ia-settings-card-head">
          <span className="ia-settings-icon" aria-hidden="true">
            <Icon name="file" size={18} />
          </span>
          <div className="ia-settings-card-title">
            <div className="ia-settings-card-title-row">
              <h2>
                <span className="ia-agent-title-code">agent.md</span>{" "}
                {label("教练长期指令", "Coach Instructions")}
              </h2>
            </div>
            <p>
              {label(
                "新会话首轮自动加载；在对话中输入 /learn 也可自动提炼并经你确认后写入。",
                "Loaded at the start of every new chat; also updated via /learn Diff approval.",
              )}
            </p>
          </div>
          <div className="ia-settings-card-actions">
            <span className={counterClass} data-testid="agent-md-char-counter">
              {liveExists ? `v${liveVersion} · ` : ""}
              {charCount} / {maxChars} {label("字", "chars")}
            </span>
          </div>
        </header>

        {agentMdQuery.isPending && !serverData ? (
          <SkeletonRows rows={4} compact label={label("正在加载 agent.md…", "Loading agent.md…")} />
        ) : (
          <div className="ia-agent-editor-wrap">
            {mdError ? (
              <div className="ia-agent-alert" role="alert" data-testid="agent-md-error">
                {mdError}
              </div>
            ) : null}

            <textarea
              className="ia-agent-md-textarea"
              data-testid="settings-agent-md-textarea"
              aria-label={label("编辑 agent.md 教练指令", "Edit agent.md coach instructions")}
              aria-invalid={Boolean(mdError) || isOverLimit}
              value={draft}
              disabled={readonly || savingMd || undoingMd}
              onChange={(e) => {
                setDraft(e.target.value);
                if (mdError) setMdError(null);
              }}
              spellCheck={false}
            />

            {mdStatus ? (
              <p className="ia-agent-status" role="status" data-testid="agent-md-status">
                {mdStatus}
              </p>
            ) : null}

            <div className="ia-agent-footer">
              <p className="ia-agent-guard-note">
                {readonly
                  ? label(
                      "演示工作区为只读状态，登录个人账号后即可编辑 agent.md。",
                      "Demo workspace is read-only. Sign in to edit agent.md.",
                    )
                  : label(
                      "对外考场标尺受目标岗位基准保护，禁止写入放水或降低追问深度类条款。",
                      "Exam rubric section is protected by your target benchmark; lowering rigor is rejected.",
                    )}
              </p>
              {!readonly && (
                <div className="ia-agent-footer-actions">
                  {lastAuditId ? (
                    <TactileButton
                      variant="secondary"
                      size="sm"
                      data-testid="settings-agent-md-undo-btn"
                      disabled={undoingMd || savingMd}
                      onClick={() => void handleUndoAgentMd()}
                    >
                      {undoingMd ? label("撤销中…", "Undoing…") : label("撤销上次修改", "Undo")}
                    </TactileButton>
                  ) : (
                    <TactileButton
                      variant="ghost"
                      size="sm"
                      data-testid="settings-agent-md-reset-btn"
                      disabled={savingMd || draft.trim() === (serverData?.default_template ?? "").trim()}
                      onClick={handleResetTemplate}
                    >
                      {label("恢复默认模板", "Reset template")}
                    </TactileButton>
                  )}
                  <TactileButton
                    variant="primary"
                    size="sm"
                    data-testid="settings-agent-md-save-btn"
                    disabled={savingMd || undoingMd || isOverLimit || (!isDirty && serverText === draft)}
                    onClick={() => void handleSaveAgentMd()}
                  >
                    {savingMd ? label("保存中…", "Saving…") : label("保存 agent.md", "Save agent.md")}
                  </TactileButton>
                </div>
              )}
            </div>
          </div>
        )}
      </section>

      {/* Card 2: Workspace Custom Skills (skills/*.md) */}
      <section className="ia-settings-card" data-section="authored-skills" data-testid="settings-authored-skills-card">
        <header className="ia-settings-card-head">
          <span className="ia-settings-icon" aria-hidden="true">
            <Icon name="sparkles" size={18} />
          </span>
          <div className="ia-settings-card-title">
            <div className="ia-settings-card-title-row">
              <h2>{label("工作区自定义技能 (skills/*.md)", "Workspace Custom Skills (skills/*.md)")}</h2>
            </div>
            <p>
              {label(
                "通过 /learn 或 /writing-skills 沉淀的专属流程，键入 / 可直接调用。",
                "Reusable workflows distilled via /learn or /writing-skills; trigger anytime with /.",
              )}
            </p>
          </div>
          <div className="ia-settings-card-actions">
            <span className="ia-agent-card-head-meta">
              {label(`${customSkills.length} 项`, `${customSkills.length}`)}
            </span>
          </div>
        </header>

        {skillError ? (
          <div className="ia-agent-alert" role="alert" data-testid="authored-skills-error">
            {skillError}
          </div>
        ) : null}
        {skillStatus ? (
          <p className="ia-agent-status" role="status" data-testid="authored-skills-status">
            {skillStatus}
          </p>
        ) : null}

        {skillsQuery.isPending && !skillsQuery.data ? (
          <SkeletonRows rows={2} compact label={label("正在加载自定义技能…", "Loading custom skills…")} />
        ) : customSkills.length === 0 ? (
          <div className="ia-ws-skill-empty" data-testid="authored-skills-empty">
            <p>
              {label(
                "暂无工作区自定义技能。对话结束后输入 /learn 即可提炼沉淀专属套路，或用 /writing-skills 从零设计。",
                "No custom skills yet. Run /learn after any session to distill reusable workflows, or author one with /writing-skills.",
              )}
            </p>
            <Link to="/chat" className="ia-ws-skill-cta-link" data-testid="authored-skills-go-learn">
              {label("去对话运行 /learn →", "Run /learn in Chat →")}
            </Link>
          </div>
        ) : (
          <div className="ia-ws-skill-list" role="list" data-testid="authored-skills-list">
            {customSkills.map((sk) => {
              const isOpen = expandedSkill === sk.name;
              const isBusy = skillBusy === sk.name;
              return (
                <div key={sk.name} className="ia-ws-skill-item" role="listitem" data-testid={`authored-skill-row-${sk.name}`}>
                  <button
                    type="button"
                    className="ia-ws-skill-row-btn"
                    aria-expanded={isOpen}
                    onClick={() => toggleExpandSkill(sk)}
                  >
                    <span className="ia-ws-skill-cmd">{sk.command}</span>
                    <span className="ia-ws-skill-copy">
                      <strong>{sk.title}</strong>
                      <span>{sk.description}</span>
                    </span>
                    <span className="ia-ws-skill-meta">
                      <span className="ia-ws-skill-meta-path">
                        v{sk.version} · {sk.file_path}
                      </span>
                      <span>{isOpen ? label("收起 ▴", "Close ▴") : label("查看 ›", "View ›")}</span>
                    </span>
                  </button>

                  {isOpen && (
                    <div className="ia-ws-skill-drawer" data-testid={`authored-skill-drawer-${sk.name}`}>
                      <textarea
                        className="ia-ws-skill-textarea"
                        data-testid={`authored-skill-editor-${sk.name}`}
                        aria-label={label(`编辑技能 ${sk.command}`, `Edit skill ${sk.command}`)}
                        value={skillDrafts[sk.name] ?? sk.content}
                        disabled={readonly || isBusy}
                        onChange={(e) =>
                          setSkillDrafts((prev) => ({ ...prev, [sk.name]: e.target.value }))
                        }
                        spellCheck={false}
                      />
                      {!readonly && (
                        <div className="ia-ws-skill-drawer-actions">
                          <div>
                            {confirmDeleteSkill === sk.name ? (
                              <span className="ia-agent-footer-actions">
                                <TactileButton
                                  variant="secondary"
                                  size="sm"
                                  data-testid={`authored-skill-delete-confirm-${sk.name}`}
                                  disabled={isBusy}
                                  onClick={() => void handleDeleteSkill(sk)}
                                >
                                  {isBusy ? label("删除中…", "Deleting…") : label("确认删除技能", "Confirm Delete")}
                                </TactileButton>
                                <TactileButton
                                  variant="ghost"
                                  size="sm"
                                  disabled={isBusy}
                                  onClick={() => setConfirmDeleteSkill(null)}
                                >
                                  {label("取消", "Cancel")}
                                </TactileButton>
                              </span>
                            ) : (
                              <TactileButton
                                variant="ghost"
                                size="sm"
                                data-testid={`authored-skill-delete-${sk.name}`}
                                disabled={isBusy}
                                onClick={() => setConfirmDeleteSkill(sk.name)}
                              >
                                {label("删除技能", "Delete skill")}
                              </TactileButton>
                            )}
                          </div>
                          <TactileButton
                            variant="primary"
                            size="sm"
                            data-testid={`authored-skill-save-${sk.name}`}
                            disabled={isBusy}
                            onClick={() => void handleSaveSkill(sk)}
                          >
                            {isBusy ? label("保存中…", "Saving…") : label("保存技能修改", "Save skill")}
                          </TactileButton>
                        </div>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
