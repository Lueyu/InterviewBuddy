import { createRequestId } from "../../lib/requestId";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, workspaceStorageKey, type AsrHotwordCorrection } from "../../api/client";

export type Answer = { transcript: string; raw_transcript: string; corrections?: AsrHotwordCorrection[] };
type Pending = { path: string; body: Answer & { expected_version: number; turn_id: string } };
export type Check = { order_no: number; title: string; transcript: string; raw_transcript: string; assisted?: boolean };

export type VoiceDimensionScore = {
  key: string;
  label: string;
  score: number;
  evidence_quote?: string;
  analysis: string;
};

export type VoiceSkillAssessment = {
  skill_key: string;
  skill_name: string;
  observed_level: number;
  verdict: "STRONG" | "PARTIAL" | "WEAK" | string;
  strengths?: string[];
  gaps?: string[];
  evidence_quote?: string;
};

export type VoiceQuestionReview = {
  turn_index: number;
  question: string;
  user_answer_summary?: string;
  score_10: number;
  verdict: "PASS" | "PARTIAL" | "WEAK" | string;
  what_worked?: string[];
  missing_points?: string[];
  interviewer_insight?: string;
  improved_answer_90s?: string;
  evidence_anchors?: string[];
};

export type VoiceRagReference = {
  doc_id: number;
  title: string;
  snippet?: string;
  score?: number;
};

export type VoiceCoachingPlanItem = {
  priority: number;
  title: string;
  skill_key?: string;
  why: string;
  action_type: string;
  suggested_chat_prompt: string;
  linked_doc_titles?: string[];
};

export type VoiceAgentSync = {
  synced: boolean;
  synced_at?: string;
  reason?: string;
  memories_synced?: number;
  skills_evaluated?: number;
  rag_docs_linked?: number;
  projects_linked?: number;
  tasks_created?: number;
  habits_recorded?: number;
};

export type VoiceBattleReport = {
  exam_id?: number;
  session_id?: number;
  assessment_mode?: string;
  generation_mode?: "llm" | "degraded_no_llm" | string;
  degraded?: boolean;
  degraded_reason?: string | null;
  model_id?: string | null;
  tokens_used?: number | null;
  score?: number | null;
  overall_score?: number | null;
  readiness_level?: "ready" | "almost_ready" | "needs_work" | "foundational" | string | null;
  executive_summary?: string;
  valid_answer_count: number;
  dimension_scores?: VoiceDimensionScore[];
  skill_assessments?: VoiceSkillAssessment[];
  question_reviews?: VoiceQuestionReview[];
  jd_match?: {
    score_pct?: number | null;
    summary?: string;
    matched_points?: string[];
    gap_points?: string[];
  };
  calibration_results?: Check[];
  delivery_feedback?: { issue: string; quote?: string; fix: string }[];
  scripts_90s?: { turn_index?: number; question?: string; script?: string; evidence_anchors?: string[] }[];
  rag_references?: VoiceRagReference[];
  project_alignment?: { id?: number; name: string; weak_point?: string }[];
  coaching_plan?: VoiceCoachingPlanItem[];
  agent_sync?: VoiceAgentSync | null;
  cost_summary?: {
    total_cost_cny?: number | null;
    llm_cost_cny?: number | null;
    status?: string;
    reason?: string;
  };
};

export type VoiceGroundingSnapshot = {
  target_role?: string;
  target_level?: string;
  jd_title?: string;
  project_names?: string[];
  weak_skill_names?: string[];
  rag_doc_titles?: string[];
};

export type Practice = {
  ok: boolean;
  message?: string;
  read_only?: boolean;
  session_id: number;
  exam_id?: number;
  status: "active" | "paused" | "finishing" | "SUBMITTED" | "COMPLETED";
  state: {
    version: number; last_turn_id?: string; duration_minutes: number; base_duration_minutes: number;
    current_question_index: number; question_count: number; elapsed_seconds: number;
    hint?: string; hint_requested?: boolean; turns_count: number;
  };
  interviewer_text: string;
  generation_mode?: "llm" | "agenda" | "degraded_no_llm";
  degraded_reason?: string;
  grounding?: VoiceGroundingSnapshot | null;
  exhibit?: { title?: string; summary?: string; columns?: string[]; rows?: string[][]; lines?: { code: string }[]; unit?: string; points?: ({label: string; value: number; delta?: string} | [string, number])[] };
  calibration_questions?: Check[];
  battle_report?: VoiceBattleReport;
};
type Capabilities = { asr_configured: boolean; tts_configured: boolean };
type Saved = { draft: Answer; version: number; pending?: Pending };
const key = (id: number) => workspaceStorageKey("voice-draft:" + id);
export const emptyAnswer: Answer = { transcript: "", raw_transcript: "" };

function load(id: number): Saved | undefined {
  try {
    const raw = sessionStorage.getItem(key(id));
    if (!raw) return;
    const saved = JSON.parse(raw) as Saved;
    if (typeof saved?.draft?.transcript !== "string" || !Number.isInteger(saved.version)) return;
    if (typeof saved.draft.raw_transcript !== "string") return;
    if (saved.pending) {
      const { path, body } = saved.pending;
      if (path !== "/voice-mock/" + id + "/turn" && path !== "/voice-mock/" + id + "/stuck") return;
      if (typeof body?.turn_id !== "string" || body.expected_version !== saved.version ||
          typeof body.transcript !== "string" || typeof body.raw_transcript !== "string") return;
    }
    return saved;
  } catch { /* Some private browsing modes disable tab storage. */ }
}
function save(id: number, value?: Saved) {
  try {
    if (value) sessionStorage.setItem(key(id), JSON.stringify(value));
    else sessionStorage.removeItem(key(id));
    return true;
  } catch { return false; }
}

export function usePracticeSession(english: boolean) {
  const [demo, setDemo] = useState(false);
  const [room, setRoom] = useState<Practice>();
  const [caps, setCaps] = useState<Capabilities>();
  const [busy, setBusy] = useState(!demo);
  const [error, setError] = useState("");
  const [pending, setPending] = useState<Pending>();
  const [draft, setDraft] = useState<Answer>(emptyAnswer);
  const [stale, setStale] = useState(false);
  const [seconds, setSeconds] = useState(0);
  const [attempt, setAttempt] = useState(0);
  const [ready, setReady] = useState(false);
  const locked = useRef(false);
  const mounted = useRef(false);
  const synced = useRef(0);
  const interrupted = english ? "Connection interrupted. Check progress before retrying." : "连接中断，请核对进度或重试。";

  const sync = useCallback((next: Practice, restore: boolean) => {
    setReady(true);
    setDemo(Boolean(next.read_only));
    if (!next.session_id) return;
    const state = next.state;
    synced.current = Date.now();
    setSeconds(Math.floor(state?.elapsed_seconds ?? 0));
    setRoom(next);
    if (!restore) return;
    const cached = load(next.session_id);
    const accepted = cached?.pending && cached.pending.body.turn_id === state?.last_turn_id;
    if (accepted || next.status === "COMPLETED") save(next.session_id);
    const restoredHint = accepted && cached?.pending?.path.endsWith("/stuck") && cached.draft.transcript;
    const saved = restoredHint && cached ? { draft: cached.draft, version: state.version, pending: undefined }
      : accepted || next.status === "COMPLETED" ? undefined : cached;
    if (restoredHint) save(next.session_id, saved);
    const conflict = !!saved && saved.version !== state?.version;
    setStale(conflict);
    setDraft(saved?.draft ?? emptyAnswer);
    setPending(conflict ? undefined : saved?.pending);
  }, []);

  useEffect(() => {
    mounted.current = true;
    let live = true;
    const request = new AbortController();
    const timer = setTimeout(() => request.abort(), 15000);
    if (!demo) {
      void api.get<Practice>("/voice-mock/current", request.signal).then((next) => {
        if (!live) return;
        sync(next, true);
        if (!next.read_only) void api.get<Capabilities>("/audio/capabilities", request.signal).then(
          (c) => { if (live) setCaps(c); },
          () => { if (live) setCaps({ asr_configured: false, tts_configured: false }); },
        );
      }).catch(() => { if (live) setError(interrupted); }).finally(() => { if (live) setBusy(false); });
    }
    return () => { live = false; mounted.current = false; clearTimeout(timer); request.abort(); };
  }, [attempt, demo, interrupted, sync]);

  useEffect(() => {
    if (room?.status !== "active") return;
    const timer = setInterval(() => {
      setSeconds(Math.floor(room.state.elapsed_seconds + Math.max(0, Date.now() - synced.current) / 1000));
    }, 500);
    return () => clearInterval(timer);
  }, [room]);

  function edit(next: Answer) {
    setDraft(next);
    setStale(false);
    if (room && !save(room.session_id, next.transcript ? { version: room.state.version, draft: next } : undefined)) {
      setError(english ? "Keep this tab open to retain your draft." : "无法保存临时草稿，请勿刷新。");
    }
  }

  async function request(path: string, body: object, turn?: Pending) {
    if (locked.current || demo) return;
    locked.current = true;
    setBusy(true);
    setError("");
    const controller = new AbortController();
    const isReportCall = path.endsWith("/confirm-transcript") || path.endsWith("/regenerate-report");
    const timer = setTimeout(() => controller.abort(), isReportCall ? 90000 : 60000);
    try {
      const result = await api.post<Practice>(path, body, controller.signal);
      if (!mounted.current) return;
      if (!result.ok) {
        setError(result.message || interrupted);
        return;
      }
      if (turn) {
        setPending(undefined);
        if (path.endsWith("/turn")) edit(emptyAnswer);
        else if (draft.transcript) save(result.session_id, { version: result.state.version, draft });
        else save(result.session_id);
      }
      if (result.status === "COMPLETED") save(result.session_id);
      sync(result, false);
      return result;
    } catch (e) {
      if (!mounted.current) return;
      const status = (e as { status?: number }).status;
      if (status && status >= 400 && status < 500) {
        setPending(undefined);
        if (room && turn) {
          const {transcript, raw_transcript, corrections} = turn.body;
          edit(path.endsWith("/turn") ? {transcript, raw_transcript, corrections} : draft);
        }
        setError(e instanceof Error ? e.message : interrupted);
        if (room && status === 409) {
          try {
            const current = await api.get<Practice>("/voice-mock/" + room.session_id + "/status", controller.signal);
            if (mounted.current) sync(current, true);
          } catch { setError(interrupted); }
        }
      } else {
        setError(interrupted);
      }
    } finally {
      clearTimeout(timer);
      locked.current = false;
      if (mounted.current) setBusy(false);
    }
  }

  function send(answer: Answer, hint = false) {
    if (!room || locked.current || pending || stale || demo) return;
    const turn: Pending = {
      path: "/voice-mock/" + room.session_id + (hint ? "/stuck" : "/turn"),
      body: { ...answer, turn_id: createRequestId(), expected_version: room.state.version },
    };
    if (!hint) setDraft(answer);
    setPending(turn);
    save(room.session_id, { version: room.state.version, draft: hint ? draft : answer, pending: turn });
    return request(turn.path, turn.body, turn);
  }
  const retry = () => pending && request(pending.path, pending.body, pending);
  const control = (op: string, body: object = {}) => request(
    op === "start" ? "/voice-mock/start" : "/voice-mock/" + room?.session_id + "/" + op, body,
  );
  const reload = () => {
    setBusy(true);
    setError("");
    setAttempt(a => a + 1);
  };
  return { room, demo, ready, reload, caps, busy, draft, edit, send, retry, pending, control, error, setError, stale, seconds };
}
