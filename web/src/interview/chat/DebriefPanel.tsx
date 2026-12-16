import { useLayoutEffect, useRef, useState } from "react";
import { ArrowLeftRight, Check, Mic, ShieldCheck, Sparkles, Square, ThumbsDown, ThumbsUp } from "lucide-react";
import { api } from "../../api/client";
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

interface DebriefResponse {
  ok?: boolean;
  message?: string;
  debrief_id?: number;
  turns?: DebriefTurn[];
  audit_items?: DebriefAuditItem[];
  generation_mode?: string | null;
  degraded?: boolean | null;
  degraded_reason?: string | null;
  tool_proposal?: ToolProposalBlock;
}

export function DebriefPanel({ sessionId, english = false, onCommitted }: DebriefPanelProps) {
  const label = (zh: string, en: string) => (english ? en : zh);
  const [voice, setVoice] = useState(false);
  const [rawTranscript, setRawTranscript] = useState("");
  const [quickNotes, setQuickNotes] = useState<QuickNoteDraft[]>([]);
  const [company, setCompany] = useState("");
  const [role, setRole] = useState("");
  const [roundLabel, setRoundLabel] = useState("");

  const [debriefId, setDebriefId] = useState<number | null>(null);
  const [turns, setTurns] = useState<DebriefTurn[]>([]);
  const [audit, setAudit] = useState<DebriefResponse | null>(null);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [proposal, setProposal] = useState<ToolProposalBlock | null>(null);
  const [pending, setPending] = useState("");
  const [error, setError] = useState("");
  const busy = Boolean(pending);
  const entry = !turns.length;
  const heading = useRef<HTMLHeadingElement>(null);
  const receipt = useRef<HTMLDivElement>(null);
  const alert = useRef<HTMLParagraphElement>(null);
  const stage = entry ? "entry" : audit ? "result" : "check";
  const previousStage = useRef(stage);
  const meta = { company: company.trim(), role: role.trim(), round_label: roundLabel.trim() };

  useLayoutEffect(() => {
    if (previousStage.current !== stage) {
      previousStage.current = stage;
      heading.current?.focus({ preventScroll: true });
      heading.current?.closest(".cp-debrief-panel")?.scrollTo({ top: 0 });
    }
  }, [stage]);
  useLayoutEffect(() => {
    if (error) alert.current?.focus();
    else if (proposal) receipt.current?.focus();
  }, [error, proposal]);

  const recorder = useVoiceRecorder({
    maxSeconds: 180,
    english,
    onTranscript: (text) => {
      if (!text.trim() || quickNotes.length >= 3) return;
      const duration_seconds = Math.min(180, Math.max(1, recorder.elapsedSeconds));
      setQuickNotes((prev) => [...prev, { text: text.trim(), duration_seconds }]);
    },
  });
  const recording = recorder.phase === "recording";
  const voiceActive = recorder.phase !== "idle" && recorder.phase !== "error";

  function resetResult() {
    setAudit(null);
    setSelectedIds([]);
    setProposal(null);
    setError("");
  }

  async function perform(action: string, body: Record<string, unknown>, apply: (result: DebriefResponse) => void) {
    if (busy) return;
    setPending(action);
    setError("");
    try {
      const path = action === "import" ? "/debrief/import" : `/debrief/${debriefId}/${action}`;
      const result = await api.post<DebriefResponse>(path, body);
      if (result?.ok === false) throw new Error(result.message);
      apply(result);
    } catch (err) {
      setError((err instanceof Error && err.message) || label("操作未完成，请重试。", "Could not finish. Try again."));
    } finally {
      setPending("");
    }
  }

  function showTurns(result: DebriefResponse) {
    if (!result.turns?.length || !result.debrief_id) throw new Error(label("没有解析出对话，请检查文本。", "No turns found. Check the text."));
    setDebriefId(result.debrief_id);
    setTurns(result.turns);
    resetResult();
  }

  function submit() {
    const content = voice ? { entry_type: "quick_notes", quick_notes: quickNotes }
      : { entry_type: "transcript", transcript: rawTranscript.trim() };
    return perform("import", { session_id: debriefId ?? sessionId ?? null, ...meta, ...content }, showTurns);
  }

  function runAudit() {
    resetResult();
    return perform("audit", {}, (result) => {
      if (!result.audit_items?.length) throw new Error(label("没有可复盘的问答，请检查原文。", "No questions found. Check the transcript."));
      setAudit(result);
      if (!result.degraded) setSelectedIds(result.audit_items.filter((it) => it.color).map((it) => it.id));
    });
  }

  function vote(id: string, rating: "accurate" | "inaccurate") {
    return perform("feedback", { item_id: id, rating }, (result) => {
      if (!result.ok) throw new Error(label("反馈尚未确认，请重试。", "Feedback not confirmed. Try again."));
      setAudit((prev) => prev && {
        ...prev, audit_items: prev.audit_items?.map((it) => it.id === id ? { ...it, feedback: rating } : it),
      });
    });
  }

  function requestCommit() {
    if (!selectedIds.length) return;
    return perform("commit", { selected_item_ids: selectedIds, ...meta }, (result) => {
      const card = result.tool_proposal ?? (result as ToolProposalBlock);
      if (!card?.invocation_id) throw new Error(label("尚未生成确认卡，请重试。", "No confirmation received. Try again."));
      setProposal(card);
    });
  }

  const colors = {
    green: label("回答扎实", "Solid answer"),
    yellow: label("有证据待补充", "Evidence to include"),
    red: label("需要补强", "Needs practice"),
  };
  const title = entry ? label("还原面试现场", "Recall the interview")
    : audit ? label("逐题复盘", "Review each answer") : label("核对问答", "Check the transcript");
  const reviewed = audit?.generation_mode === "llm" && !audit.degraded;
  const done = proposal?.status === "EXECUTED";

  return (
    <section className="cp-debrief-panel" data-testid="debrief-panel" aria-busy={busy}>
      <div className="cp-debrief-panel__title">
        <h2 ref={heading} tabIndex={-1}>{title}</h2>
        {reviewed && <span>{label("模型已复盘", "Model reviewed")}</span>}
        {audit?.degraded && <span>{label("尚未审计", "Not assessed")}</span>}
        {!entry && !audit && (
          <button type="button" disabled={busy} onClick={() => { resetResult(); setTurns([]); }}>
            {label("修改内容", "Edit")}
          </button>
        )}
      </div>
      {entry ? (
        <>
          <div className="cp-debrief-panel__tabs" role="group" aria-label={label("录入方式", "Input method")}>
            <button type="button" aria-pressed={!voice} className={!voice ? "is-active" : ""} disabled={busy || voiceActive}
              onClick={() => { setVoice(false); recorder.clearFeedback(); setError(""); }}>
              {label("粘贴转写", "Transcript")}
            </button>
            <button type="button" aria-pressed={voice} className={voice ? "is-active" : ""} disabled={busy}
              onClick={() => { setVoice(true); setError(""); }}>
              {label("语音速记", "Voice notes")}
            </button>
          </div>
          <div className="cp-debrief-panel__meta-row">
            <label>{label("公司", "Company")}<input type="text" maxLength={120} value={company} disabled={busy}
              placeholder={label("选填", "Optional")} onChange={(e) => setCompany(e.target.value)} /></label>
            <label>{label("岗位", "Role")}<input type="text" maxLength={120} value={role} disabled={busy}
              placeholder={label("选填", "Optional")} onChange={(e) => setRole(e.target.value)} /></label>
            <label>{label("轮次", "Round")}<input type="text" maxLength={80} value={roundLabel} disabled={busy}
              placeholder={label("选填", "Optional")} onChange={(e) => setRoundLabel(e.target.value)} /></label>
          </div>
          {voice ? (
            <>
              <button type="button" data-testid="debrief-quick-note-mic-btn"
                disabled={quickNotes.length >= 3 || busy || (voiceActive && !recording)}
                onClick={() => recording ? recorder.stopAndTranscribe() : void recorder.startRecording()}>
                {recording ? <Square size={14} aria-hidden="true" /> : <Mic size={16} aria-hidden="true" />}
                {recording ? label(`停止并转写 · ${recorder.elapsedSeconds} 秒`, `Stop · ${recorder.elapsedSeconds}s`)
                  : recorder.phase === "transcribing" ? label("正在转写…", "Transcribing…")
                    : voiceActive ? label("等待麦克风…", "Waiting for microphone…")
                      : label(`录制速记 · ${quickNotes.length}/3`, `Record · ${quickNotes.length}/3`)}
              </button>
              {recorder.error && <p role="alert">{recorder.error}</p>}
              {quickNotes.map((n, i) => <p key={i}>{i + 1}. {n.text}</p>)}
            </>
          ) : (
            <textarea rows={4} maxLength={60000} data-testid="debrief-transcript-input" disabled={busy}
              aria-label={label("面试转写", "Interview transcript")}
              placeholder={label("每次发言占一行，标注「面试官」和「我」", "One turn per line. Label speakers Interviewer and Candidate.")}
              value={rawTranscript} onChange={(e) => setRawTranscript(e.target.value)} />
          )}
          <div className="cp-debrief-panel__notice" data-testid="debrief-compliance-banner" role="note">
            <ShieldCheck size={15} aria-hidden="true" />
            <span>{voice
              ? label("每条最多 3 分钟。录音请遵守当地法律和面试方要求，复盘只保存转写。", "Up to 3 min each. Follow local laws and consent rules. Only text is saved in the review.")
              : label("请先移除敏感信息。录音须遵守当地法律和面试方要求。", "Remove sensitive details and follow local recording and consent rules.")}
            </span>
          </div>
          <button type="button" className="cp-debrief-main" data-testid={voice ? "debrief-import-quick-notes-btn" : "debrief-import-transcript-btn"}
            disabled={busy || voiceActive || (voice ? !quickNotes.length : !rawTranscript.trim())} onClick={submit}>
            {busy ? label("正在导入…", "Importing…") : label("导入并核对", "Import and check")}
          </button>
        </>
      ) : (
        <>
          {!audit && (
            <>
              {Object.values(meta).some(Boolean) && <p>{Object.values(meta).filter(Boolean).join(" · ")}</p>}
              <ol className="cp-debrief-panel__turns">
                {turns.map((t) => (
                  <li key={t.turn_index}>
                    <strong>{t.speaker === "interviewer" ? label("面试官", "Interviewer") : label("我", "Me")}</strong>
                    {t.text}
                  </li>
                ))}
              </ol>
            </>
          )}
          {audit && (
            <>
              <DegradedNoLlmBanner generationMode={audit.generation_mode} degraded={audit.degraded}
                degradedReason={audit.degraded_reason} testId="debrief-degraded-banner" />
              <div className="cp-debrief-panel__audit-list">
                {audit.audit_items?.map((item) => {
                  const editable = Boolean(item.color) && !audit.degraded;
                  return (
                    <article key={item.id} data-testid={`debrief-audit-item-${item.id}`} data-color={item.color}>
                      <label>
                        {editable && <input type="checkbox" disabled={busy} checked={selectedIds.includes(item.id)}
                          aria-label={label(`选择题目「${item.question}」`, `Select “${item.question}”`)}
                          onChange={(e) => {
                            const checked = e.target.checked;
                            setProposal(null);
                            setError("");
                            setSelectedIds((prev) => checked ? [...prev, item.id] : prev.filter((id) => id !== item.id));
                          }} />}
                        <strong>{item.question}</strong>
                      </label>
                      {item.answer && <p className="cp-debrief-panel__answer">{label("我的回答", "My answer")} · {item.answer}</p>}
                      {item.color && editable && <p><b>{colors[item.color]}</b> {item.reason}</p>}
                      {item.evidence_links?.map((link) => (
                        <p key={link.ref}>
                          {link.kind === "memory" ? label("历史记录", "Memory") : link.title || label("项目摘要", "Project")} · {link.excerpt}
                        </p>
                      ))}
                      {editable && item.script_90s && (
                        <p><strong>{label("答题建议（请核对个人贡献与指标）", "Suggested answer (check ownership and numbers)")}</strong> {item.script_90s}</p>
                      )}
                      {editable && (
                        <div className="cp-debrief-panel__votes">
                          <button type="button" data-testid={`debrief-feedback-accurate-${item.id}`}
                            disabled={busy} aria-pressed={item.feedback === "accurate"} onClick={() => vote(item.id, "accurate")}>
                            <ThumbsUp size={14} aria-hidden="true" />{label("准", "Accurate")}
                          </button>
                          <button type="button" data-testid={`debrief-feedback-inaccurate-${item.id}`}
                            disabled={busy} aria-pressed={item.feedback === "inaccurate"} onClick={() => vote(item.id, "inaccurate")}>
                            <ThumbsDown size={14} aria-hidden="true" />{label("不准", "Inaccurate")}
                          </button>
                        </div>
                      )}
                    </article>
                  );
                })}
              </div>
            </>
          )}
          {!proposal && (
            <div className="cp-debrief-panel__actions">
              {audit ? (
                <>
                  <button type="button" disabled={busy} onClick={resetResult}>{label("返回核对", "Review text")}</button>
                  <button type="button" data-testid="debrief-commit-btn" className="cp-debrief-main"
                    disabled={!selectedIds.length || busy} onClick={requestCommit}>
                    <Check size={15} aria-hidden="true" />
                    {label(`确认选题 · ${selectedIds.length}`, `Review · ${selectedIds.length}`)}
                  </button>
                </>
              ) : (
                <>
                  {!voice && (
                    <button type="button" data-testid="debrief-swap-speakers-btn" disabled={busy}
                      onClick={() => perform("swap-speakers", {}, showTurns)}>
                      <ArrowLeftRight size={16} aria-hidden="true" />{label("交换身份", "Swap roles")}
                    </button>
                  )}
                  <button type="button" className="cp-debrief-main" data-testid="debrief-run-audit-btn" disabled={busy}
                    onClick={runAudit}>
                    <Sparkles size={15} aria-hidden="true" />
                    {pending === "audit" ? label("正在复盘…", "Reviewing…") : label("开始复盘", "Run review")}
                  </button>
                </>
              )}
            </div>
          )}
          {proposal && (
            <div ref={receipt} tabIndex={-1} data-testid="debrief-policy-card">
              <PolicyDecisionCard key={proposal.invocation_id} proposal={proposal} onUpdated={setProposal} onMutated={onCommitted} />
              {done && <p role="status">{label("题目已保存，可在个人题库查看。", "Saved in your question bank.")}</p>}
              {proposal.status === "REJECTED" && (
                <button type="button" onClick={resetResult}>{label("返回核对", "Review text")}</button>
              )}
            </div>
          )}
        </>
      )}
      {error && <p ref={alert} tabIndex={-1} role="alert">{error}</p>}
    </section>
  );
}
