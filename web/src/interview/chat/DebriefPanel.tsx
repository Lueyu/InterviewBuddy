import { useState } from "react";
import { ArrowLeftRight, Check, Mic, ShieldCheck, Sparkles, Square, ThumbsDown, ThumbsUp } from "lucide-react";
import { api } from "../../api/client";
import { PrivacyRedactionModal } from "../kit/PrivacyRedactionModal";
import { DegradedNoLlmBanner } from "../kit/EditorialProvenance";
import { useVoiceRecorder } from "../voice/useVoiceRecorder";
import { PolicyDecisionCard } from "./PolicyDecisionCard";
import type { ToolProposalBlock } from "./model";

export interface DebriefTurn {
  turn_index: number;
  speaker: "interviewer" | "candidate";
  text: string;
  duration_seconds?: number;
}

export interface DebriefEvidenceLink {
  kind: string;
  id: number | string;
  ref: string;
  title: string;
  excerpt: string;
}

export interface DebriefAuditItem {
  id: string;
  color: "green" | "yellow" | "red" | null;
  status: string;
  question: string;
  answer: string;
  reason: string;
  evidence_links: DebriefEvidenceLink[];
  script_90s: string;
  feedback?: "accurate" | "inaccurate" | null;
}

export interface DebriefPanelProps {
  sessionId?: number;
  english?: boolean;
  onCommitted?: () => void;
}

interface QuickNoteDraft {
  text: string;
  duration_seconds: number;
}

export function DebriefPanel({ sessionId, english = false, onCommitted }: DebriefPanelProps) {
  const label = (zh: string, en: string) => (english ? en : zh);

  const [entryMode, setEntryMode] = useState<"transcript" | "quick_notes">("transcript");
  const [rawTranscript, setRawTranscript] = useState<string>("");
  const [quickNotes, setQuickNotes] = useState<QuickNoteDraft[]>([]);
  const [company, setCompany] = useState<string>("");
  const [role, setRole] = useState<string>("");
  const [roundLabel, setRoundLabel] = useState<string>("");
  const [redactionOpen, setRedactionOpen] = useState<boolean>(false);

  const [debriefId, setDebriefId] = useState<number | null>(null);
  const [turns, setTurns] = useState<DebriefTurn[]>([]);
  const [auditItems, setAuditItems] = useState<DebriefAuditItem[]>([]);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [commitProposal, setCommitProposal] = useState<ToolProposalBlock | null>(null);
  const [auditProvenance, setAuditProvenance] = useState<{
    generation_mode?: string | null;
    degraded?: boolean | null;
    degraded_reason?: string | null;
  }>({});
  const [busy, setBusy] = useState<boolean>(false);
  const [errorMsg, setErrorMsg] = useState<string>("");

  const recorder = useVoiceRecorder({
    maxSeconds: 180,
    english,
    onTranscript: (text) => {
      if (!text.trim() || quickNotes.length >= 3) return;
      setQuickNotes((prev) => [
        ...prev,
        { text: text.trim(), duration_seconds: Math.min(180, Math.max(5, recorder.elapsedSeconds || 30)) },
      ]);
    },
  });

  async function importRedactedTranscript(cleanText: string) {
    setBusy(true);
    setErrorMsg("");
    try {
      const res = (await api.post("/debrief/import", {
        session_id: sessionId ?? null,
        entry_type: "transcript",
        transcript: cleanText,
        company,
        role,
        round_label: roundLabel,
      })) as { ok?: boolean; error_code?: string; message?: string; debrief_id?: number; turns?: DebriefTurn[] };
      if (res.ok === false) {
        setErrorMsg(res.message || label("导入失败", "Import failed"));
        return;
      }
      if (res.debrief_id) setDebriefId(res.debrief_id);
      setTurns(res.turns ?? []);
      setAuditItems([]);
      setCommitProposal(null);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : label("导入失败，请稍后重试", "Import failed, please retry"));
    } finally {
      setBusy(false);
    }
  }

  async function importQuickNotes() {
    if (!quickNotes.length) return;
    setBusy(true);
    setErrorMsg("");
    try {
      const res = (await api.post("/debrief/import", {
        session_id: sessionId ?? null,
        entry_type: "quick_notes",
        quick_notes: quickNotes,
        company,
        role,
        round_label: roundLabel,
      })) as { ok?: boolean; error_code?: string; message?: string; debrief_id?: number; turns?: DebriefTurn[] };
      if (res.ok === false) {
        setErrorMsg(res.message || label("速记导入失败", "Quick-note import failed"));
        return;
      }
      if (res.debrief_id) setDebriefId(res.debrief_id);
      setTurns(res.turns ?? []);
      setAuditItems([]);
      setCommitProposal(null);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : label("速记导入失败，请稍后重试", "Quick-note import failed, please retry"));
    } finally {
      setBusy(false);
    }
  }

  async function handleSwapSpeakers() {
    if (!debriefId) return;
    setBusy(true);
    setErrorMsg("");
    try {
      const res = (await api.post(`/debrief/${debriefId}/swap-speakers`, {})) as { turns?: DebriefTurn[] };
      setTurns(res.turns ?? []);
      setAuditItems([]);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : label("切换角色失败，请重试", "Swap speakers failed, please retry"));
    } finally {
      setBusy(false);
    }
  }

  async function handleRunAudit() {
    if (!debriefId) return;
    setBusy(true);
    setErrorMsg("");
    try {
      const res = (await api.post(`/debrief/${debriefId}/audit`, {})) as {
        audit_items?: DebriefAuditItem[];
        generation_mode?: string | null;
        degraded?: boolean | null;
        degraded_reason?: string | null;
      };
      const list = res.audit_items ?? [];
      setAuditItems(list);
      setSelectedIds(list.filter((it) => it.color != null).map((it) => it.id));
      setAuditProvenance({
        generation_mode: res.generation_mode,
        degraded: res.degraded,
        degraded_reason: res.degraded_reason,
      });
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : label("三色审计失败，请检查模型配置后重试", "Audit failed, check model settings and retry"));
    } finally {
      setBusy(false);
    }
  }

  async function handleFeedback(itemId: string, rating: "accurate" | "inaccurate") {
    if (!debriefId) return;
    setErrorMsg("");
    try {
      await api.post(`/debrief/${debriefId}/feedback`, { item_id: itemId, rating });
      setAuditItems((prev) => prev.map((it) => (it.id === itemId ? { ...it, feedback: rating } : it)));
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : label("提交反馈失败，请重试", "Feedback submission failed"));
    }
  }

  async function handleCommitBatch() {
    if (!debriefId || !selectedIds.length) return;
    setBusy(true);
    setErrorMsg("");
    try {
      const res = (await api.post(`/debrief/${debriefId}/commit`, {
        selected_item_ids: selectedIds,
        company,
        role,
        round_label: roundLabel,
      })) as ToolProposalBlock & { tool_proposal?: ToolProposalBlock; ok?: boolean; message?: string };
      if (res.ok === false) { setErrorMsg(res.message || label("请先完成模型审计", "Run the model audit first")); return; }
      setCommitProposal(res.tool_proposal ?? res);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : label("生成入库提案失败，请重试", "Commit proposal failed, please retry"));
    } finally {
      setBusy(false);
    }
  }

  const colorBadge = (color: DebriefAuditItem["color"]) =>
    color == null ? label("尚未审计", "Not assessed") : color === "green"
      ? label("扎实掌握", "Solid")
      : color === "yellow"
        ? label("Missed Flex（有证据未讲）", "Missed Flex")
        : label("卡壳 / 风险点", "Blindspot / Risk");

  return (
    <section className="cp-debrief-panel" data-testid="debrief-panel">
      <div className="cp-debrief-panel__notice" data-testid="debrief-compliance-banner" role="note">
        <ShieldCheck size={16} aria-hidden="true" />
        <span>
          {label(
            "合规提示：录音须符合当地法律与面试方要求；本面板仅接受本地脱敏文本或 ≤3 分钟语音速记（零原始长音频留存）。",
            "Compliance: Audio capture must follow local laws and consent; zero raw long audio is stored on server.",
          )}
        </span>
      </div>

      <div className="cp-debrief-panel__meta-row">
        <input
          type="text"
          placeholder={label("目标公司（脱敏后标签）", "Company tag")}
          value={company}
          onChange={(e) => setCompany(e.target.value)}
        />
        <input
          type="text"
          placeholder={label("面试岗位", "Role")}
          value={role}
          onChange={(e) => setRole(e.target.value)}
        />
        <input
          type="text"
          placeholder={label("轮次（一面 / Case面）", "Round")}
          value={roundLabel}
          onChange={(e) => setRoundLabel(e.target.value)}
        />
      </div>

      <div className="cp-debrief-panel__tabs">
        <button
          type="button"
          className={entryMode === "transcript" ? "is-active" : ""}
          onClick={() => setEntryMode("transcript")}
        >
          {label("方式 1：粘贴外部转写（先本地脱敏）", "Option 1: Paste transcript")}
        </button>
        <button
          type="button"
          className={entryMode === "quick_notes" ? "is-active" : ""}
          onClick={() => setEntryMode("quick_notes")}
        >
          {label("方式 2：会后语音速记（≤3 分钟）", "Option 2: Voice quick-note (<=3m)")}
        </button>
      </div>

      {entryMode === "transcript" ? (
        <div className="cp-debrief-panel__entry">
          <textarea
            rows={5}
            data-testid="debrief-transcript-input"
            placeholder={label("粘贴面试逐字稿（点击下方先在本地浏览器替换客户/公司敏感词）", "Paste interview transcript...")}
            value={rawTranscript}
            onChange={(e) => setRawTranscript(e.target.value)}
          />
          <button
            type="button"
            data-testid="debrief-open-redaction-btn"
            disabled={!rawTranscript.trim() || busy}
            onClick={() => setRedactionOpen(true)}
          >
            <ShieldCheck size={14} aria-hidden="true" />
            <span>{label("本地脱敏并导入", "Redact locally & import")}</span>
          </button>
        </div>
      ) : (
        <div className="cp-debrief-panel__entry">
          <button
            type="button"
            data-testid="debrief-quick-note-mic-btn"
            disabled={quickNotes.length >= 3 || busy}
            onClick={() => (recorder.phase === "recording" ? recorder.stopAndTranscribe() : void recorder.startRecording())}
          >
            {recorder.phase === "recording" ? <Square size={14} /> : <Mic size={14} />}
            <span>
              {recorder.phase === "recording"
                ? label("停止并转写速记", "Stop quick-note")
                : label(`录制语音速记 (${quickNotes.length}/3 · ≤180s)`, `Record quick-note (${quickNotes.length}/3)`)}
            </span>
          </button>
          {quickNotes.map((n, idx) => (
            <p key={idx}>#{idx + 1} ({n.duration_seconds}s): {n.text}</p>
          ))}
          <button
            type="button"
            data-testid="debrief-import-quick-notes-btn"
            disabled={!quickNotes.length || busy}
            onClick={importQuickNotes}
          >
            <span>{label("导入语音速记", "Import quick-notes")}</span>
          </button>
        </div>
      )}

      {errorMsg && <p role="alert">{errorMsg}</p>}

      {debriefId != null && (
        <div className="cp-debrief-panel__workflow">
          <div className="cp-debrief-panel__actions">
            <button type="button" data-testid="debrief-swap-speakers-btn" disabled={busy} onClick={handleSwapSpeakers}>
              <ArrowLeftRight size={14} aria-hidden="true" />
              <span>{label("反转面试官/我身份", "Swap speakers")}</span>
            </button>
            <button type="button" data-testid="debrief-run-audit-btn" disabled={busy} onClick={handleRunAudit}>
              <Sparkles size={14} aria-hidden="true" />
              <span>{label("三色证据交叉审计", "Run 3-color audit")}</span>
            </button>
          </div>

          {turns.length > 0 && (
            <ul className="cp-debrief-panel__turns">
              {turns.map((t) => (
                <li key={t.turn_index}>
                  <strong>{t.speaker === "interviewer" ? label("面试官", "Interviewer") : label("我", "Candidate")}：</strong>
                  <span>{t.text}</span>
                </li>
              ))}
            </ul>
          )}

          {auditItems.length > 0 && (
            <div className="cp-debrief-panel__audit-list">
              <DegradedNoLlmBanner
                generationMode={auditProvenance.generation_mode}
                degraded={auditProvenance.degraded}
                degradedReason={auditProvenance.degraded_reason}
                testId="debrief-degraded-banner"
              />
              {auditItems.map((item) => (
                <article key={item.id} data-testid={`debrief-audit-item-${item.id}`} data-color={item.color}>
                  <header>
                    <input
                      type="checkbox"
                      disabled={item.color == null}
                      checked={selectedIds.includes(item.id)}
                      onChange={(e) =>
                        setSelectedIds((prev) =>
                          e.target.checked ? [...prev, item.id] : prev.filter((id) => id !== item.id),
                        )
                      }
                    />
                    <span>{colorBadge(item.color)}</span>
                    <strong>{item.question}</strong>
                  </header>
                  <p>{item.reason}</p>
                  {item.evidence_links.length > 0 && (
                    <ul>
                      {item.evidence_links.map((lnk, li) => (
                        <li key={li}>{lnk.kind === "memory" ? label("历史记录", "Recorded memory") : label("项目卡摘要", "Project card summary")} · {lnk.title}: {lnk.excerpt}</li>
                      ))}
                    </ul>
                  )}
                  {item.script_90s && <p><strong>{label("答题建议（需本人核对归因与指标）", "Suggested answer (verify ownership and metrics)")}: </strong>{item.script_90s}</p>}
                  <div>
                    <button
                      type="button"
                      data-testid={`debrief-feedback-accurate-${item.id}`}
                      onClick={() => handleFeedback(item.id, "accurate")}
                    >
                      <ThumbsUp size={13} aria-hidden="true" />
                      <span>{label("准", "Accurate")}</span>
                    </button>
                    <button
                      type="button"
                      data-testid={`debrief-feedback-inaccurate-${item.id}`}
                      onClick={() => handleFeedback(item.id, "inaccurate")}
                    >
                      <ThumbsDown size={13} aria-hidden="true" />
                      <span>{label("不准", "Inaccurate")}</span>
                    </button>
                  </div>
                </article>
              ))}

              <button
                type="button"
                data-testid="debrief-commit-btn"
                disabled={!selectedIds.length || busy}
                onClick={handleCommitBatch}
              >
                <Check size={14} aria-hidden="true" />
                <span>{label("批量入库真题与排入 RETEST", "Batch commit to bank & RETEST")}</span>
              </button>
            </div>
          )}

          {commitProposal && (
            <div data-testid="debrief-policy-card">
              <PolicyDecisionCard proposal={commitProposal} onMutated={onCommitted} />
            </div>
          )}
        </div>
      )}

      <PrivacyRedactionModal
        open={redactionOpen}
        fileName="interview-debrief.txt"
        previewText={rawTranscript}
        onCancel={() => setRedactionOpen(false)}
        onConfirm={({ redactedText }) => {
          setRedactionOpen(false);
          void importRedactedTranscript(redactedText ?? rawTranscript);
        }}
      />
    </section>
  );
}
