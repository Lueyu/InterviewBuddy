import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  readMessageStream,
  type MessageStreamEvent,
} from "../../api/client";
import { createRequestId } from "../../lib/requestId";
import {
  BEDSIDE_AUDIO_BITS_PER_SECOND,
  BEDSIDE_RECORD_MAX_SECONDS,
  BEDSIDE_TTS_OPTIONS,
  playBedsideCue,
  ScreenWakeLockController,
  voiceCompanionApi,
  type VoiceCompanionFinishNoteResponse,
  type VoiceCompanionSessionResponse,
} from "./bedsideMedia";
import { useSentenceTts, type PlaybackProgressSnapshot } from "./useSentenceTts";
import {
  transcribeClip,
  VoiceMediaError,
  VoiceRecorder,
  voiceErrorMessage,
} from "./voiceMedia";

export type BedsidePhase =
  | "booting"
  | "demo_readonly"
  | "ready"
  | "listening"
  | "transcribing"
  | "thinking"
  | "speaking"
  | "paused"
  | "finishing"
  | "note_ready";

export interface BedsideTurnPreview {
  role: "user" | "assistant";
  text: string;
  messageId?: number;
}

interface PendingInterruptContext {
  interrupted_message_id?: number;
  spoken_up_to: string;
  spoken_sentence_index: number;
  total_sentences: number;
}

interface UseBedsideVoiceOptions {
  english?: boolean;
  isDemo?: boolean;
  initialProjectId?: number;
  initialSessionId?: number;
}

function stageCopy(stage: string | null | undefined, english: boolean): string {
  switch ((stage || "").toLowerCase()) {
    case "retrieving":
    case "preparing":
      return english
        ? "Checking your projects & target JD…"
        : "正在翻看你的项目档案与目标 JD…";
    case "routing":
    case "thinking":
      return english ? "Thinking through the trade-offs…" : "正在梳理核心思路…";
    case "streaming":
    case "generating":
      return english ? "Composing spoken explanation…" : "正在组织口语讲解…";
    default:
      return english ? "Thinking…" : "正在思考…";
  }
}

export function useBedsideVoiceSession({
  english = false,
  isDemo = false,
  initialProjectId,
  initialSessionId,
}: UseBedsideVoiceOptions) {
  const [phase, setPhase] = useState<BedsidePhase>(isDemo ? "demo_readonly" : "booting");
  const [sessionMeta, setSessionMeta] = useState<VoiceCompanionSessionResponse | null>(null);
  const [sessionId, setSessionId] = useState<number | null>(initialSessionId ?? null);
  const [recordSeconds, setRecordSeconds] = useState(0);
  const [stageText, setStageText] = useState("");
  const [lastUserText, setLastUserText] = useState("");
  const [liveReplyText, setLiveReplyText] = useState("");
  const [turnCount, setTurnCount] = useState(0);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [needsAudioSetup, setNeedsAudioSetup] = useState<"asr" | "tts" | null>(null);
  const [wakeLockActive, setWakeLockActive] = useState(false);
  const [noteResult, setNoteResult] = useState<VoiceCompanionFinishNoteResponse | null>(null);

  const tts = useSentenceTts(BEDSIDE_TTS_OPTIONS);
  const ttsRef = useRef(tts);
  ttsRef.current = tts;

  const recorderRef = useRef<VoiceRecorder | null>(null);
  if (!recorderRef.current) recorderRef.current = new VoiceRecorder();
  const wakeLockRef = useRef<ScreenWakeLockController | null>(null);
  if (!wakeLockRef.current) wakeLockRef.current = new ScreenWakeLockController();

  const phaseRef = useRef<BedsidePhase>(phase);
  phaseRef.current = phase;
  const sessionIdRef = useRef<number | null>(sessionId);
  sessionIdRef.current = sessionId;

  const activeAbortRef = useRef<AbortController | null>(null);
  const activeAssistantRef = useRef<{ id: number; attempt: number } | null>(null);
  const speakingAssistantIdRef = useRef<number | null>(null);
  const pendingInterruptRequestRef = useRef<Promise<void> | null>(null);
  const pendingInterruptRef = useRef<PendingInterruptContext | null>(null);
  const thinkingCueTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const finishRequestIdRef = useRef<string | null>(null);
  const mountedRef = useRef(true);

  const clearThinkingCueTimer = useCallback(() => {
    if (thinkingCueTimerRef.current) {
      clearTimeout(thinkingCueTimerRef.current);
      thinkingCueTimerRef.current = null;
    }
  }, []);

  const bootstrapSession = useCallback(
    async (opts: { resumeLatest?: boolean } = {}) => {
      if (isDemo) {
        setPhase("demo_readonly");
        return null;
      }
      setPhase("booting");
      setErrorMsg(null);
      setNoteResult(null);
      finishRequestIdRef.current = null;
      try {
        const res = await voiceCompanionApi.startOrResume({
          project_id: initialProjectId,
          resume_latest: opts.resumeLatest ?? true,
        });
        if (!mountedRef.current) return null;
        setSessionMeta(res);
        setSessionId(res.session_id);
        sessionIdRef.current = res.session_id;
        setLastUserText("");
        setLiveReplyText("");
        setStageText("");
        setTurnCount(0);
        speakingAssistantIdRef.current = null;
        pendingInterruptRef.current = null;
        setPhase("ready");
        return res;
      } catch (err) {
        if (!mountedRef.current) return null;
        const msg =
          err instanceof Error && err.message
            ? err.message
            : english
              ? "Unable to start bedside voice session."
              : "无法启动床头语音会话，请检查网络或登录后重试。";
        setErrorMsg(msg);
        setPhase("ready");
        return null;
      }
    },
    [english, initialProjectId, isDemo],
  );

  useEffect(() => {
    mountedRef.current = true;
    if (isDemo) {
      setPhase("demo_readonly");
      return () => {
        mountedRef.current = false;
      };
    }
    void wakeLockRef.current?.enable().then((ok) => {
      if (mountedRef.current) setWakeLockActive(ok);
    });
    if (initialSessionId && initialSessionId > 0) {
      setSessionId(initialSessionId);
      sessionIdRef.current = initialSessionId;
      setPhase("ready");
    } else {
      void bootstrapSession({ resumeLatest: true });
    }
    return () => {
      mountedRef.current = false;
      clearThinkingCueTimer();
      activeAbortRef.current?.abort();
      recorderRef.current?.cancel();
      ttsRef.current.bargeInStop();
      void wakeLockRef.current?.disable();
    };
  }, [bootstrapSession, clearThinkingCueTimer, initialSessionId, isDemo]);

  // Recording elapsed timer (up to 5 minutes)
  useEffect(() => {
    if (phase !== "listening") {
      setRecordSeconds(0);
      return;
    }
    const started = Date.now();
    const id = setInterval(() => {
      setRecordSeconds(Math.floor((Date.now() - started) / 1000));
    }, 500);
    return () => clearInterval(id);
  }, [phase]);

  // Sync TTS completion back to ready when streaming already finished
  useEffect(() => {
    if (phase === "speaking" && !tts.state.active && !activeAbortRef.current) {
      speakingAssistantIdRef.current = null;
      setPhase("ready");
      setStageText("");
    } else if (phase === "paused" && !tts.state.active && !tts.state.paused) {
      speakingAssistantIdRef.current = null;
      setPhase("ready");
      setStageText("");
    }
  }, [phase, tts.state.active, tts.state.paused]);

  const interruptServerGeneration = useCallback((): Promise<void> => {
    const sid = sessionIdRef.current;
    const active = activeAssistantRef.current;
    if (!sid || !active) return pendingInterruptRequestRef.current ?? Promise.resolve();
    activeAssistantRef.current = null;
    const req = Promise.race([
      api
        .post(
          `/study/sessions/${sid}/messages/${active.id}/interrupt?expected_attempt=${active.attempt}`,
          {},
        )
        .catch(() => {}),
      new Promise<void>((resolve) => setTimeout(resolve, 1500)),
    ]).finally(() => {
      if (pendingInterruptRequestRef.current === req) {
        pendingInterruptRequestRef.current = null;
      }
    });
    pendingInterruptRequestRef.current = req;
    return req;
  }, []);

  const sendSpokenTurn = useCallback(
    async (spokenText: string) => {
      const clean = spokenText.trim();
      if (!clean) {
        setPhase("ready");
        return;
      }
      let sid = sessionIdRef.current;
      if (!sid) {
        const created = await bootstrapSession({ resumeLatest: true });
        sid = created?.session_id ?? null;
      }
      if (!sid) {
        setPhase("ready");
        return;
      }

      clearThinkingCueTimer();
      activeAbortRef.current?.abort();
      const ctrl = new AbortController();
      activeAbortRef.current = ctrl;

      setErrorMsg(null);
      setNeedsAudioSetup(null);
      setLastUserText(clean);
      setLiveReplyText("");
      setStageText(stageCopy("retrieving", english));
      setPhase("thinking");

      const interruptCtx = pendingInterruptRef.current;
      pendingInterruptRef.current = null;

      // Gentle transition chime if deep project retrieval + thinking takes > 2.5s
      let heardFirstContent = false;
      thinkingCueTimerRef.current = setTimeout(() => {
        if (!heardFirstContent && !ctrl.signal.aborted && phaseRef.current === "thinking") {
          playBedsideCue("thinking");
          setStageText(
            english
              ? "Cross-checking your project architecture…"
              : "正在结合你的项目梳理思路…",
          );
        }
      }, 2500);

      try {
        await interruptServerGeneration();
        if (ctrl.signal.aborted || !mountedRef.current) return;
        const ticket = await api.post<{
          user_message_id: number;
          assistant_message_id: number;
          status: string;
          attempt: number;
        }>(
          `/study/sessions/${sid}/messages`,
          {
            request_id: `vc-${createRequestId()}`,
            content: clean,
            action: "explain",
            voice_context: {
              channel: "voice_companion",
              ...(interruptCtx
                ? {
                    interrupted_message_id: interruptCtx.interrupted_message_id,
                    spoken_up_to: interruptCtx.spoken_up_to.slice(0, 600),
                    spoken_sentence_index: interruptCtx.spoken_sentence_index,
                    total_sentences: interruptCtx.total_sentences,
                  }
                : {}),
            },
          },
          ctrl.signal,
        );

        if (ctrl.signal.aborted || !mountedRef.current) return;
        activeAssistantRef.current = {
          id: ticket.assistant_message_id,
          attempt: ticket.attempt || 1,
        };
        speakingAssistantIdRef.current = ticket.assistant_message_id;
        setTurnCount((n) => n + 1);
        ttsRef.current.bargeInStop();

        let latestContent = "";
        let streamFailed: string | null = null;
        await readMessageStream(
          `/study/sessions/${sid}/messages/${ticket.assistant_message_id}/stream`,
          ctrl.signal,
          (event: MessageStreamEvent) => {
            if (ctrl.signal.aborted || !mountedRef.current) return;
            if (event.stage && !heardFirstContent) {
              setStageText(stageCopy(event.stage, english));
            }
            if (event.content && event.content.length > latestContent.length) {
              if (!heardFirstContent) {
                heardFirstContent = true;
                clearThinkingCueTimer();
                setPhase("speaking");
              }
              latestContent = event.content;
              setLiveReplyText(latestContent);
              ttsRef.current.feedSnapshot(latestContent, {
                final: event.status !== "generating",
              });
            }
            if (event.status === "completed") {
              activeAssistantRef.current = null;
              if (event.content) {
                latestContent = event.content;
                setLiveReplyText(latestContent);
                ttsRef.current.feedSnapshot(latestContent, { final: true });
              }
            } else if (event.status === "failed") {
              activeAssistantRef.current = null;
              speakingAssistantIdRef.current = null;
              streamFailed =
                event.error ||
                (english ? "Reply generation failed." : "回复生成失败，请重试。");
            } else if (event.status === "interrupted") {
              activeAssistantRef.current = null;
              speakingAssistantIdRef.current = null;
            }
          },
        );

        clearThinkingCueTimer();
        if (activeAbortRef.current === ctrl) activeAbortRef.current = null;
        if (ctrl.signal.aborted || !mountedRef.current) return;

        if (streamFailed) {
          speakingAssistantIdRef.current = null;
          setErrorMsg(streamFailed);
          setPhase("ready");
          return;
        }
        if (latestContent) {
          ttsRef.current.feedSnapshot(latestContent, { final: true });
          if (ttsRef.current.getState().active) {
            setPhase("speaking");
          } else {
            speakingAssistantIdRef.current = null;
            setPhase("ready");
          }
        } else {
          speakingAssistantIdRef.current = null;
          setPhase("ready");
        }
      } catch (err) {
        clearThinkingCueTimer();
        if (activeAbortRef.current === ctrl) activeAbortRef.current = null;
        if (ctrl.signal.aborted || !mountedRef.current) return;
        speakingAssistantIdRef.current = null;
        const msg =
          err instanceof Error && err.message
            ? err.message
            : english
              ? "Failed to send voice turn."
              : "发送语音对话失败，请稍后重试。";
        setErrorMsg(msg);
        setPhase("ready");
      }
    },
    [bootstrapSession, clearThinkingCueTimer, english, interruptServerGeneration],
  );

  const sendTextTurn = useCallback(
    async (text: string) => {
      const clean = text.trim();
      if (!clean || isDemo) return;
      ttsRef.current.unlockAudio();
      clearThinkingCueTimer();
      recorderRef.current?.cancel();
      const cur = phaseRef.current;
      if (cur === "speaking" || cur === "paused") {
        const progress = ttsRef.current.bargeInStop();
        const interruptedMid = speakingAssistantIdRef.current ?? activeAssistantRef.current?.id;
        speakingAssistantIdRef.current = null;
        if (progress.spokenUpTo) {
          pendingInterruptRef.current = {
            interrupted_message_id: interruptedMid,
            spoken_up_to: progress.spokenUpTo,
            spoken_sentence_index: Math.max(0, progress.activeIndex),
            total_sentences: Math.max(1, progress.totalCount),
          };
        }
      } else {
        ttsRef.current.bargeInStop();
        speakingAssistantIdRef.current = null;
      }
      activeAbortRef.current?.abort();
      activeAbortRef.current = null;
      await interruptServerGeneration();
      await sendSpokenTurn(clean);
    },
    [clearThinkingCueTimer, interruptServerGeneration, isDemo, sendSpokenTurn],
  );

  const startListening = useCallback(async () => {
    if (isDemo) return;
    setErrorMsg(null);
    setNeedsAudioSetup(null);
    ttsRef.current.unlockAudio();
    playBedsideCue("start");
    setPhase("listening");

    const started = await recorderRef.current!.start(
      async (clip: File) => {
        if (!mountedRef.current) return;
        setPhase("transcribing");
        setStageText(english ? "Transcribing your voice…" : "正在识别你说的话…");
        const ctrl = new AbortController();
        activeAbortRef.current = ctrl;
        try {
          const result = await transcribeClip(clip, ctrl.signal, english);
          if (activeAbortRef.current === ctrl) activeAbortRef.current = null;
          if (ctrl.signal.aborted || !mountedRef.current) return;
          await sendSpokenTurn(result.text);
        } catch (err) {
          if (activeAbortRef.current === ctrl) activeAbortRef.current = null;
          if (ctrl.signal.aborted || !mountedRef.current) return;
          const code = (err as { code?: string })?.code;
          if (code === "ASR_UNCONFIGURED") setNeedsAudioSetup("asr");
          setErrorMsg(voiceErrorMessage(err, english));
          setPhase("ready");
        }
      },
      (err: VoiceMediaError) => {
        if (!mountedRef.current) return;
        setErrorMsg(voiceErrorMessage(err, english));
        setPhase("ready");
      },
      BEDSIDE_RECORD_MAX_SECONDS,
      {
        audioBitsPerSecond: BEDSIDE_AUDIO_BITS_PER_SECOND,
        hardMaxSeconds: BEDSIDE_RECORD_MAX_SECONDS,
      },
    );
    if (!started && mountedRef.current && phaseRef.current === "listening") {
      setPhase("ready");
    }
  }, [english, isDemo, sendSpokenTurn]);

  const handleStageTap = useCallback(() => {
    const cur = phaseRef.current;
    if (cur === "booting" || cur === "demo_readonly" || cur === "finishing") return;

    if (cur === "ready" || cur === "note_ready") {
      if (cur === "note_ready") {
        void bootstrapSession({ resumeLatest: false }).then((created) => {
          if (created) void startListening();
        });
        return;
      }
      void startListening();
      return;
    }

    if (cur === "listening") {
      playBedsideCue("stop");
      setPhase("transcribing");
      setStageText(english ? "Transcribing your voice…" : "正在识别你说的话…");
      recorderRef.current?.stop();
      return;
    }

    if (cur === "transcribing" || cur === "thinking") {
      clearThinkingCueTimer();
      activeAbortRef.current?.abort();
      activeAbortRef.current = null;
      speakingAssistantIdRef.current = null;
      void interruptServerGeneration();
      playBedsideCue("interrupt");
      setStageText("");
      setPhase("ready");
      return;
    }

    if (cur === "speaking" || cur === "paused") {
      const progress: PlaybackProgressSnapshot = ttsRef.current.bargeInStop();
      clearThinkingCueTimer();
      activeAbortRef.current?.abort();
      activeAbortRef.current = null;
      const interruptedMid = speakingAssistantIdRef.current ?? activeAssistantRef.current?.id;
      speakingAssistantIdRef.current = null;
      void interruptServerGeneration();
      if (progress.spokenUpTo) {
        pendingInterruptRef.current = {
          interrupted_message_id: interruptedMid,
          spoken_up_to: progress.spokenUpTo,
          spoken_sentence_index: Math.max(0, progress.activeIndex),
          total_sentences: Math.max(1, progress.totalCount),
        };
      }
      playBedsideCue("interrupt");
      void startListening();
    }
  }, [bootstrapSession, clearThinkingCueTimer, english, interruptServerGeneration, startListening]);

  const togglePause = useCallback(() => {
    if (phaseRef.current === "speaking") {
      ttsRef.current.pause();
      setPhase("paused");
    } else if (phaseRef.current === "paused") {
      ttsRef.current.resume();
      setPhase("speaking");
    }
  }, []);

  const replayPrevious = useCallback(() => {
    if (ttsRef.current.replayPrevious()) {
      setPhase("speaking");
    }
  }, []);

  const finishAndGenerateNote = useCallback(async () => {
    const sid = sessionIdRef.current;
    if (!sid || isDemo) return null;
    clearThinkingCueTimer();
    activeAbortRef.current?.abort();
    activeAbortRef.current = null;
    recorderRef.current?.cancel();
    ttsRef.current.bargeInStop();
    speakingAssistantIdRef.current = null;
    await interruptServerGeneration();

    setPhase("finishing");
    setErrorMsg(null);
    setStageText(
      english
        ? "Distilling our voice chat into clean study notes…"
        : "正在把刚才的语音对话整理成学习笔记…",
    );
    const reqId = (finishRequestIdRef.current ??= `vcnote-${createRequestId()}`);
    try {
      const result = await voiceCompanionApi.finishAndGenerateNote(sid, {
        request_id: reqId,
        end_session: true,
      });
      if (!mountedRef.current) return null;
      finishRequestIdRef.current = null;
      setNoteResult(result);
      setPhase("note_ready");
      return result;
    } catch (err) {
      if (!mountedRef.current) return null;
      const msg =
        err instanceof Error && err.message
          ? err.message
          : english
            ? "Could not generate study note right now. Try again."
            : "暂时无法生成学习笔记，请检查模型配置后重试。";
      setErrorMsg(msg);
      setPhase("ready");
      return null;
    }
  }, [clearThinkingCueTimer, english, interruptServerGeneration, isDemo]);

  const startFreshTopic = useCallback(() => {
    clearThinkingCueTimer();
    activeAbortRef.current?.abort();
    activeAbortRef.current = null;
    recorderRef.current?.cancel();
    ttsRef.current.bargeInStop();
    speakingAssistantIdRef.current = null;
    void interruptServerGeneration();
    void bootstrapSession({ resumeLatest: false });
  }, [bootstrapSession, clearThinkingCueTimer, interruptServerGeneration]);

  return {
    phase,
    sessionId,
    sessionMeta,
    recordSeconds,
    stageText,
    lastUserText,
    liveReplyText,
    turnCount,
    errorMsg,
    needsAudioSetup,
    wakeLockActive,
    noteResult,
    ttsState: tts.state,
    handleStageTap,
    sendTextTurn,
    togglePause,
    replayPrevious,
    finishAndGenerateNote,
    startFreshTopic,
    clearError: () => {
      setErrorMsg(null);
      setNeedsAudioSetup(null);
    },
  };
}
