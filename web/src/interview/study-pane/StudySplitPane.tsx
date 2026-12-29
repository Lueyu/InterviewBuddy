import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { RefreshCw } from "lucide-react";
import { ApiError, normalizeError } from "../../api/client";
import {
  cleanCurriculumLessonTitle,
  curriculumApi,
  formatCurriculumOrderCode,
  masteryStatusLabel,
  type CurriculumLessonSummary,
  type CurriculumNoteDetail,
  type CurriculumProgressResponse,
  type StudyCardItem,
  type StudyMasteryState,
} from "../../api/curriculum";
import { useWorkspaceSession } from "../../components/WorkspaceLogin";
import type { JdBattlegroundCardData } from "../chat/JdBattlegroundCard";
import { ErrorNotice, type ErrorLike } from "../kit/ErrorNotice";
import { Icon } from "../kit/Icon";
import { SkeletonArticle } from "../kit/MotionFeedback";
import { UnifiedProse } from "../kit/UnifiedProse";
import { CurriculumAuthorModal } from "../library/CurriculumAuthorModal";
import { MasteryAntiPeekVeil } from "./MasteryAntiPeekVeil";
import { StudyMasteryLoopBar } from "./StudyMasteryLoopBar";
import { StudyCurriculumReader, type StudyPaneAskRequest } from "./StudyCurriculumReader";
import { StudySrsPanel, type SrsFilterScope } from "./StudySrsPanel";
import "./studyPane.css";

export type StudyPaneTab = "read" | "notes" | "srs";

export interface StudyNoteDraft {
  noteId?: number | null;
  markdown: string;
  model?: string | null;
  messageCount?: number;
}

interface StudySplitPaneProps {
  noteId: number | null;
  sectionId?: string | null;
  tab: StudyPaneTab;
  initialSrsFilter?: SrsFilterScope;
  initialPatchExamId?: number | null;
  onConsumedPatchExamParam?: () => void;
  masteryGate?: StudyMasteryState | null;
  gateBusy?: boolean;
  onTabChange: (tab: StudyPaneTab) => void;
  onSelectLesson: (lesson: CurriculumLessonSummary) => void;
  onActiveSectionChange?: (sectionId: string) => void;
  onClose: () => void;
  onAsk: (req: StudyPaneAskRequest) => void;
  onStartMock?: (durationMinutes: 15 | 30 | 45, block: JdBattlegroundCardData) => void;
  onRetest?: (topic: string) => void;
  onStartMasteryGate?: (noteId: number, cardId?: number | null) => Promise<void> | void;
  onPeekMasteryGate?: (cardId?: number | null) => Promise<void> | void;
  onAbortMasteryGate?: () => Promise<void> | void;
  onProgressChanged?: () => void;
  repoScanAllowed: boolean;
  liveDeviceOnline: boolean;
  cloudSourceAllowed: boolean;
  english?: boolean;
  onLoadedNoteMeta?: (note: CurriculumNoteDetail | null) => void;
  noteDraft?: StudyNoteDraft | null;
  synthesizingNote?: boolean;
  synthesizeNoteError?: ErrorLike;
  canSynthesizeFromChat?: boolean;
  onRequestSynthesizeNote?: () => void;
  onClearNoteDraft?: () => void;
}

export function StudySplitPane({
  noteId,
  sectionId,
  tab,
  initialSrsFilter = "lesson",
  initialPatchExamId = null,
  onConsumedPatchExamParam,
  masteryGate = null,
  gateBusy = false,
  onTabChange,
  onSelectLesson,
  onActiveSectionChange,
  onClose,
  onAsk,
  onStartMock,
  onRetest,
  onStartMasteryGate,
  onPeekMasteryGate,
  onAbortMasteryGate,
  onProgressChanged,
  repoScanAllowed,
  liveDeviceOnline,
  cloudSourceAllowed,
  english = false,
  onLoadedNoteMeta,
  noteDraft = null,
  synthesizingNote = false,
  synthesizeNoteError = null,
  canSynthesizeFromChat = false,
  onRequestSynthesizeNote,
  onClearNoteDraft,
}: StudySplitPaneProps) {
  const copy = (zh: string, en: string) => (english ? en : zh);
  const { demoReadonly } = useWorkspaceSession();
  const [lessons, setLessons] = useState<CurriculumLessonSummary[]>([]);
  const [lessonsLoading, setLessonsLoading] = useState(true);
  const [note, setNote] = useState<CurriculumNoteDetail | null>(null);
  const [noteLoading, setNoteLoading] = useState(false);
  const [error, setError] = useState<ErrorLike>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [authorOpen, setAuthorOpen] = useState(false);
  const [authorInitialInstructions, setAuthorInitialInstructions] = useState("");
  const [authorPatchHint, setAuthorPatchHint] = useState<string | null>(null);
  const [loadingPatchPlan, setLoadingPatchPlan] = useState(false);
  const patchPlanReqSeqRef = useRef(0);
  const consumedPatchRef = useRef<string | null>(null);
  const [refreshNonce, setRefreshNonce] = useState(0);
  const drawerRef = useRef<HTMLDivElement>(null);

  // Personal notes state
  const [personalDraft, setPersonalDraft] = useState("");
  const [savedPersonal, setSavedPersonal] = useState("");
  const [personalUpdatedAt, setPersonalUpdatedAt] = useState<string | null>(null);
  const [savingNotes, setSavingNotes] = useState(false);
  const [notesFeedback, setNotesFeedback] = useState<string | null>(null);
  const [pendingLessonSwitch, setPendingLessonSwitch] = useState<CurriculumLessonSummary | null>(null);

  // SRS cards & progress state
  const [lessonCards, setLessonCards] = useState<StudyCardItem[]>([]);
  const [allDueCards, setAllDueCards] = useState<StudyCardItem[]>([]);
  const [progress, setProgress] = useState<CurriculumProgressResponse | null>(null);
  const [cardsLoading, setCardsLoading] = useState(false);
  const [revealedAnswers, setRevealedAnswers] = useState<Record<number, string>>({});
  const [reviewingCardId, setReviewingCardId] = useState<number | null>(null);

  const lessonsReqSeqRef = useRef(0);
  const loadLessons = useCallback(async () => {
    const seq = ++lessonsReqSeqRef.current;
    setLessonsLoading(true);
    try {
      const res = await curriculumApi.listLessons();
      if (lessonsReqSeqRef.current !== seq) return [];
      setLessons(res.items);
      return res.items;
    } catch (err) {
      if (lessonsReqSeqRef.current === seq) setError(normalizeError(err));
      return [];
    } finally {
      if (lessonsReqSeqRef.current === seq) setLessonsLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadLessons();
  }, [loadLessons]);

  const effectiveNoteId = useMemo(() => {
    if (noteId && noteId > 0) return noteId;
    if (lessons.length === 0) return null;
    const inProgress = lessons.find((l) => l.mastery_status === "IN_PROGRESS");
    return (inProgress ?? lessons[0]).id;
  }, [lessons, noteId]);

  const activeNoteIdRef = useRef<number | null>(effectiveNoteId);
  activeNoteIdRef.current = effectiveNoteId;
  const tabRef = useRef<StudyPaneTab>(tab);
  tabRef.current = tab;
  const personalDirtyRef = useRef(false);
  personalDirtyRef.current = personalDraft !== savedPersonal;
  const lastLoadedNoteIdRef = useRef<number | null>(null);

  useEffect(() => {
    patchPlanReqSeqRef.current += 1;
    setAuthorOpen(false);
    setAuthorInitialInstructions("");
    setAuthorPatchHint(null);
    setLoadingPatchPlan(false);
  }, [effectiveNoteId]);

  useEffect(() => {
    setPendingLessonSwitch(null);
    if (!effectiveNoteId) {
      lastLoadedNoteIdRef.current = null;
      setNote(null);
      onLoadedNoteMeta?.(null);
      return;
    }
    let cancelled = false;
    const isSameNoteRefresh = lastLoadedNoteIdRef.current === effectiveNoteId;
    if (!isSameNoteRefresh) {
      setNote(null);
      onLoadedNoteMeta?.(null);
      setNoteLoading(true);
    }
    setError(null);
    curriculumApi
      .getNoteDetail(effectiveNoteId)
      .then((detail) => {
        if (cancelled) return;
        lastLoadedNoteIdRef.current = detail.id;
        setNote(detail);
        if (!isSameNoteRefresh || !personalDirtyRef.current) {
          setPersonalDraft(detail.personal_notes_md || "");
        }
        setSavedPersonal(detail.personal_notes_md || "");
        setPersonalUpdatedAt(detail.personal_notes_updated_at ?? null);
        if (!isSameNoteRefresh) setNotesFeedback(null);
        onLoadedNoteMeta?.(detail);
      })
      .catch((err) => {
        if (!cancelled) {
          if (!isSameNoteRefresh) {
            setNote(null);
            onLoadedNoteMeta?.(null);
          }
          setError(normalizeError(err));
        }
      })
      .finally(() => {
        if (!cancelled) setNoteLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [effectiveNoteId, onLoadedNoteMeta, refreshNonce]);

  const loadSrsData = useCallback(async (targetNoteId: number) => {
    setCardsLoading(true);
    try {
      const [lessonRes, dueRes, progRes] = await Promise.all([
        curriculumApi.listStudyCards("ACTIVE", targetNoteId),
        curriculumApi.listStudyCards("DUE"),
        curriculumApi.getProgress().catch(() => null),
      ]);
      const titleByNote = new Map<number, string>();
      if (progRes && Array.isArray(progRes.lessons)) {
        for (const l of progRes.lessons) titleByNote.set(l.note_id, l.title);
      }
      setLessonCards(lessonRes.items);
      const nextDueCount = lessonRes.items.filter((c) => c.is_due).length;
      setNote((cur) => (cur && cur.id === targetNoteId ? { ...cur, due_cards_count: nextDueCount } : cur));
      setAllDueCards(
        dueRes.items.map((c) => ({ ...c, note_title: c.note_title ?? titleByNote.get(c.note_id) ?? null })),
      );
      if (progRes) setProgress(progRes);
    } catch (err) {
      setError(normalizeError(err));
    } finally {
      setCardsLoading(false);
    }
  }, []);

  useEffect(() => {
    if (tab === "srs" && effectiveNoteId) {
      void loadSrsData(effectiveNoteId);
    }
  }, [effectiveNoteId, loadSrsData, masteryGate?.revision, tab]);

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.addEventListener !== "function") return;
    const onCurriculumUpdated = (ev: Event) => {
      const detail = (
        ev as CustomEvent<{ noteId?: number | null; note_id?: number | null; phase?: string | null }>
      ).detail;
      const targetNoteId = detail?.noteId ?? detail?.note_id ?? null;
      const phase = (detail?.phase || "").toLowerCase();
      void loadLessons();
      if (phase === "queued") return;
      if (targetNoteId != null && targetNoteId === activeNoteIdRef.current) {
        setRefreshNonce((n) => n + 1);
        if (tabRef.current === "srs") {
          void loadSrsData(targetNoteId);
        }
      }
    };
    window.addEventListener("cp-curriculum-updated", onCurriculumUpdated);
    return () => {
      window.removeEventListener("cp-curriculum-updated", onCurriculumUpdated);
    };
  }, [loadLessons, loadSrsData]);

  const onProgressChangedRef = useRef(onProgressChanged);
  onProgressChangedRef.current = onProgressChanged;
  const lastCompletedGateKeyRef = useRef<string | null>(
    masteryGate?.status === "completed" ? `${masteryGate.run_id}:${masteryGate.revision}` : null,
  );

  // Reload lessons once when a live mastery gate transitions to a new completed revision
  useEffect(() => {
    if (masteryGate?.status !== "completed") return;
    const key = `${masteryGate.run_id}:${masteryGate.revision}`;
    if (lastCompletedGateKeyRef.current === key) return;
    lastCompletedGateKeyRef.current = key;
    void loadLessons();
    onProgressChangedRef.current?.();
  }, [loadLessons, masteryGate?.revision, masteryGate?.run_id, masteryGate?.status]);

  // Close lesson switcher dropdown on outside click/tap or Escape
  useEffect(() => {
    if (!drawerOpen) return;
    const onDown = (ev: PointerEvent) => {
      if (drawerRef.current && !drawerRef.current.contains(ev.target as Node)) {
        setDrawerOpen(false);
      }
    };
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") setDrawerOpen(false);
    };
    document.addEventListener("pointerdown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [drawerOpen]);

  const currentIndex = useMemo(
    () => lessons.findIndex((l) => l.id === (note?.id ?? effectiveNoteId)),
    [effectiveNoteId, lessons, note?.id],
  );
  const personalDirty = personalDraft !== savedPersonal;

  useEffect(() => {
    if (!personalDirty) {
      setPendingLessonSwitch(null);
    }
  }, [personalDirty]);

  const visibleNoteDraft =
    noteDraft && note && (noteDraft.noteId == null || noteDraft.noteId === note.id)
      ? noteDraft
      : null;

  const isReaderLockedByGate = Boolean(
    note && masteryGate?.active && masteryGate.note_id === note.id && !masteryGate.peeked,
  );
  const isGatePeekedHere = Boolean(
    note && masteryGate?.active && masteryGate.note_id === note.id && masteryGate.peeked,
  );

  const handleSavePersonalNotes = async (): Promise<boolean> => {
    if (!note || savingNotes) return false;
    const savingNoteId = note.id;
    setSavingNotes(true);
    setNotesFeedback(null);
    setError(null);
    try {
      const res = await curriculumApi.savePersonalNotes(savingNoteId, personalDraft, personalUpdatedAt);
      if (activeNoteIdRef.current !== savingNoteId) {
        return false;
      }
      setSavedPersonal(res.personal_notes_md);
      setPersonalDraft(res.personal_notes_md);
      setPersonalUpdatedAt(res.personal_notes_updated_at);
      setNotesFeedback(copy("已保存（升级精讲模板不会覆盖个人笔记）", "Saved (preserved across curriculum re-imports)"));
      return true;
    } catch (err) {
      if (activeNoteIdRef.current === savingNoteId) {
        setError(normalizeError(err));
      }
      return false;
    } finally {
      setSavingNotes(false);
    }
  };

  const requestLessonSwitch = (target: CurriculumLessonSummary) => {
    if (target.id === (note?.id ?? effectiveNoteId)) return;
    if (personalDirty) {
      setPendingLessonSwitch(target);
      return;
    }
    setPendingLessonSwitch(null);
    onSelectLesson(target);
  };

  const handleRevealCard = async (cardId: number) => {
    try {
      const res = await curriculumApi.revealStudyCard(cardId);
      setRevealedAnswers((prev) => ({ ...prev, [cardId]: res.answer }));
      if (masteryGate?.active && note && masteryGate.note_id === note.id && !masteryGate.peeked) {
        await onPeekMasteryGate?.(cardId);
      }
    } catch (err) {
      setError(normalizeError(err));
    }
  };

  const handleReviewCard = async (cardId: number, rating: "again" | "hard" | "good") => {
    setReviewingCardId(cardId);
    try {
      const reqId = `srs-${cardId}-${Date.now()}`;
      const updated = await curriculumApi.reviewStudyCard(cardId, rating, reqId);
      const inCurrentLesson = lessonCards.some((c) => c.id === cardId);
      if (inCurrentLesson) {
        const nextList = lessonCards.map((c) => (c.id === cardId ? updated : c));
        const nextDue = nextList.filter((c) => c.is_due).length;
        setLessonCards(nextList);
        setNote((cur) => (cur && cur.id === updated.note_id ? { ...cur, due_cards_count: nextDue } : cur));
      } else {
        setLessonCards((prev) => prev.map((c) => (c.id === cardId ? updated : c)));
      }
      setAllDueCards((prev) =>
        updated.is_due
          ? prev.map((c) => (c.id === cardId ? { ...c, ...updated } : c))
          : prev.filter((c) => c.id !== cardId),
      );
      setRevealedAnswers((prev) => {
        const next = { ...prev };
        delete next[cardId];
        return next;
      });
      if (effectiveNoteId) {
        void loadSrsData(effectiveNoteId);
      }
      void loadLessons();
      onProgressChanged?.();
    } catch (err) {
      setError(normalizeError(err));
    } finally {
      setReviewingCardId(null);
    }
  };

  const handleSelectCardLesson = (targetNoteId: number) => {
    const found = lessons.find((l) => l.id === targetNoteId);
    if (found) requestLessonSwitch(found);
  };

  const openPatchModalFromExam = useCallback(
    async (targetExamId?: number | null) => {
      if (!note || demoReadonly || loadingPatchPlan) return;
      const targetNoteId = note.id;
      const reqSeq = ++patchPlanReqSeqRef.current;
      const isStale = () =>
        activeNoteIdRef.current !== targetNoteId || patchPlanReqSeqRef.current !== reqSeq;

      setLoadingPatchPlan(true);
      setError(null);
      try {
        const plan = await curriculumApi.getNotePatchPlan(targetNoteId, targetExamId);
        if (isStale()) return;
        setAuthorInitialInstructions(plan.user_instructions);
        const phaseTxt =
          plan.exam_phase === "pre"
            ? copy("学前基线测", "pre-test")
            : plan.exam_phase === "post"
              ? copy("陌生域迁移后测", "transfer post-test")
              : copy("最近闭卷考核", "latest exam");
        setAuthorPatchHint(
          copy(
            `已载入${phaseTxt}（${plan.gap_count} 处失分${plan.zero_rubric_holes > 0 ? `，含 ${plan.zero_rubric_holes} 处 0 分漏块` : ""}）补洞指令。核对引擎与指令后点击启动，绝不后台自动扣费。`,
            `Loaded ${plan.gap_count} missed point(s) from ${phaseTxt}. Review the runner and instructions before starting.`,
          ),
        );
        setAuthorOpen(true);
      } catch (err) {
        if (isStale()) return;
        const gaps = note.mastery_loop?.latest_gaps ?? [];
        const lines = gaps
          .slice(0, 5)
          .map(
            (g, i) =>
              `${i + 1}. Q${g.order_no} ${g.question_title.slice(0, 80)} — ${[...g.zero_criteria, ...g.missed_points].slice(0, 3).join(" / ") || g.advice}`,
          );
        const isClientRejection = err instanceof ApiError && err.status >= 400 && err.status < 500;
        if (targetExamId != null || isClientRejection || lines.length === 0) {
          setError(normalizeError(err));
          return;
        }
        setAuthorInitialInstructions(
          `${copy("按最近闭卷考试暴露的失分项增量补洞（保留未漂移章节与原卡片 key）：", "Patch the lesson incrementally for these recent exam gaps (preserve unaffected sections & card keys):")}\n${lines.join("\n")}`,
        );
        setAuthorPatchHint(
          copy(
            "已从最近考试失分项预填补洞指令，确认后点击启动。",
            "Pre-filled patch instructions from your latest exam gaps. Confirm to start.",
          ),
        );
        setAuthorOpen(true);
      } finally {
        if (patchPlanReqSeqRef.current === reqSeq) {
          setLoadingPatchPlan(false);
        }
      }
    },
    [copy, demoReadonly, loadingPatchPlan, note],
  );

  useEffect(() => {
    if (
      !initialPatchExamId ||
      !note ||
      note.id !== effectiveNoteId ||
      note.kind !== "curriculum" ||
      demoReadonly
    ) {
      return;
    }
    const key = `${note.id}:${initialPatchExamId}`;
    if (consumedPatchRef.current === key) return;
    consumedPatchRef.current = key;
    onConsumedPatchExamParam?.();
    void openPatchModalFromExam(initialPatchExamId);
  }, [
    demoReadonly,
    effectiveNoteId,
    initialPatchExamId,
    note,
    onConsumedPatchExamParam,
    openPatchModalFromExam,
  ]);

  const dueBadgeCount = useMemo(() => {
    if (tab === "srs" && lessonCards.length > 0) {
      return lessonCards.filter((c) => c.is_due).length;
    }
    return note?.due_cards_count ?? 0;
  }, [lessonCards, note?.due_cards_count, tab]);

  return (
    <aside
      className="cp-study-pane"
      data-testid="study-split-pane"
      aria-label={copy("课程精读画布", "Curriculum Study Canvas")}
    >
      <header className="cp-study-pane-head">
        <div className="cp-study-switcher-wrap" ref={drawerRef}>
          <button
            type="button"
            className="cp-study-switcher-btn"
            data-testid="study-lesson-switcher-btn"
            aria-expanded={drawerOpen}
            onClick={() => setDrawerOpen((v) => !v)}
          >
            <Icon name="book" size={14} />
            <span className="cp-study-switcher-label">
              {note
                ? lessons.length > 0 && currentIndex >= 0
                  ? `${currentIndex + 1}/${lessons.length} · ${cleanCurriculumLessonTitle(note.title) || note.title}`
                  : cleanCurriculumLessonTitle(note.title) || note.title
                : lessonsLoading
                  ? copy("加载课程目录…", "Loading curriculum…")
                  : copy("尚未导入课程精讲", "No curriculum yet")}
            </span>
            <Icon name="chevron" size={14} />
          </button>

          {drawerOpen ? (
            <div className="cp-study-switcher-menu" data-testid="study-lesson-menu" role="menu">
              <div className="cp-study-switcher-menu-head">
                <strong>{copy("精讲课程目录", "Curriculum Lessons")}</strong>
                <Link
                  to="/library/materials?tab=notes"
                  className="cp-study-menu-import-link"
                  onClick={() => setDrawerOpen(false)}
                >
                  {copy("+ 导入精讲", "+ Import")}
                </Link>
              </div>
              {lessons.length === 0 ? (
                <p className="cp-study-menu-empty">
                  {copy("资料库中暂无系统精讲，可导入 JSON 课程包。", "No curriculum lessons yet. Import a JSON pack in Library.")}
                </p>
              ) : (
                <div className="cp-study-menu-list">
                  {lessons.map((item, idx) => {
                    const active = item.id === (note?.id ?? effectiveNoteId);
                    return (
                      <button
                        key={item.id}
                        type="button"
                        role="menuitem"
                        className={`cp-study-menu-item${active ? " is-active" : ""}`}
                        onClick={() => {
                          setDrawerOpen(false);
                          requestLessonSwitch(item);
                        }}
                      >
                        <span className={`cp-study-dot is-${item.mastery_status.toLowerCase()}`} aria-hidden="true" />
                        <span className="cp-study-menu-item-main">
                          <strong>
                            {formatCurriculumOrderCode(item.order_no, idx + 1)} · {cleanCurriculumLessonTitle(item.title) || item.title}
                          </strong>
                          <small>
                            {masteryStatusLabel(item.mastery_status, english)}
                            {item.due_cards_count > 0
                              ? ` · ${copy(`到期 ${item.due_cards_count} 张`, `${item.due_cards_count} due`)}`
                              : ""}
                          </small>
                        </span>
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          ) : null}
        </div>

        <div className="cp-study-tabs" role="tablist" aria-label={copy("精读视图切换", "Study pane tabs")}>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "read"}
            data-testid="study-tab-read"
            className={`cp-study-tab${tab === "read" ? " is-active" : ""}`}
            onClick={() => onTabChange("read")}
          >
            {isReaderLockedByGate ? copy("精读正文 · 锁", "Lesson · Locked") : copy("精读正文", "Lesson")}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "notes"}
            data-testid="study-tab-notes"
            className={`cp-study-tab${tab === "notes" ? " is-active" : ""}`}
            onClick={() => onTabChange("notes")}
          >
            {copy("个人笔记", "My Notes")}
            {personalDirty || visibleNoteDraft ? (
              <span
                className={`cp-study-dirty-dot${visibleNoteDraft ? " is-draft" : ""}`}
                aria-hidden="true"
              />
            ) : null}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "srs"}
            data-testid="study-tab-srs"
            className={`cp-study-tab${tab === "srs" ? " is-active" : ""}`}
            onClick={() => onTabChange("srs")}
          >
            {copy("SRS 抽查", "SRS Cards")}
            {dueBadgeCount > 0 ? (
              <span className="cp-study-count-badge cp-tabular">{dueBadgeCount}</span>
            ) : null}
          </button>
        </div>

        <div className="cp-study-head-tools">
          {note && note.kind === "curriculum" ? (
            <button
              type="button"
              className="cp-study-author-btn"
              data-testid="study-author-update-btn"
              disabled={demoReadonly || isReaderLockedByGate}
              title={
                demoReadonly
                  ? copy("只读体验模式，登录后可更新", "Read-only demo mode")
                  : note.content_format === "html_explorable"
                    ? copy("按最新资料或源码增量更新本讲可交互 HTML", "Incrementally update this explorable HTML lesson")
                    : copy("按最新源码与画像增量更新本讲", "Incrementally update this lesson")
              }
              onClick={() => {
                patchPlanReqSeqRef.current += 1;
                setLoadingPatchPlan(false);
                setAuthorInitialInstructions("");
                setAuthorPatchHint(null);
                setAuthorOpen(true);
              }}
            >
              <RefreshCw size={12} aria-hidden="true" />
              <span>{copy("更新本讲", "Update")}</span>
            </button>
          ) : null}
          <button
            type="button"
            className="cp-study-close-btn"
            data-testid="study-close-btn"
            aria-label={copy("关闭精读分屏", "Close study pane")}
            onClick={onClose}
          >
            <Icon name="close" size={15} />
          </button>
        </div>
      </header>

      <ErrorNotice error={error} />

      {pendingLessonSwitch ? (
        <div className="cp-study-unsaved-bar" data-testid="study-unsaved-switch-bar" role="alert">
          <span>
            {copy(
              `个人笔记有未保存修改，切换至「${cleanCurriculumLessonTitle(pendingLessonSwitch.title) || pendingLessonSwitch.title}」前是否先保存？`,
              `You have unsaved personal notes before switching to "${cleanCurriculumLessonTitle(pendingLessonSwitch.title) || pendingLessonSwitch.title}".`,
            )}
          </span>
          <div className="cp-study-unsaved-actions">
            <button
              type="button"
              className="cp-study-draft-btn is-primary"
              data-testid="study-unsaved-save-switch-btn"
              disabled={savingNotes}
              onClick={() => {
                const target = pendingLessonSwitch;
                const originNoteId = note?.id ?? effectiveNoteId;
                void handleSavePersonalNotes().then((ok) => {
                  if (ok && target && activeNoteIdRef.current === originNoteId) {
                    setPendingLessonSwitch(null);
                    onSelectLesson(target);
                  }
                });
              }}
            >
              {savingNotes ? copy("保存中…", "Saving…") : copy("保存并切换", "Save & Switch")}
            </button>
            <button
              type="button"
              className="cp-study-draft-btn"
              data-testid="study-unsaved-discard-switch-btn"
              disabled={savingNotes}
              onClick={() => {
                const target = pendingLessonSwitch;
                setPendingLessonSwitch(null);
                setPersonalDraft(savedPersonal);
                if (target) onSelectLesson(target);
              }}
            >
              {copy("丢弃并切换", "Discard & Switch")}
            </button>
            <button
              type="button"
              className="cp-study-draft-btn is-ghost"
              disabled={savingNotes}
              onClick={() => setPendingLessonSwitch(null)}
            >
              {copy("留在本讲", "Stay")}
            </button>
          </div>
        </div>
      ) : null}

      {!lessonsLoading && lessons.length === 0 && !note ? (
        <div className="cp-study-empty" data-testid="study-pane-empty">
          <div className="cp-study-empty-icon">
            <Icon name="book" size={26} />
          </div>
          <h2>{copy("还没有导入精讲教材", "No curriculum lessons imported yet")}</h2>
          <p>
            {copy(
              "在「资料库 → 笔记与精讲」上传课程 JSON，或用 CLI 运行 interviewbuddy curriculum import，即可在此边聊边精读、划词联动本机源码。",
              "Import a curriculum JSON pack in Library or run interviewbuddy curriculum import to read side-by-side with live source walkthroughs.",
            )}
          </p>
          <Link to="/library/materials?tab=notes" className="cp-study-empty-cta">
            {copy("前往资料库导入精讲 →", "Go to Library to Import →")}
          </Link>
        </div>
      ) : noteLoading && !note ? (
        <div className="cp-study-loading">
          <SkeletonArticle label={copy("正在展开精讲内容…", "Loading lesson…")} />
        </div>
      ) : note ? (
        <div className="cp-study-pane-body">
          {note.kind === "curriculum" && note.mastery_loop ? (
            <StudyMasteryLoopBar
              note={note}
              english={english}
              locked={isReaderLockedByGate}
              demoReadonly={demoReadonly}
              onTutorGaps={() => {
                const gaps = note.mastery_loop?.latest_gaps ?? [];
                const topMissing = gaps
                  .flatMap((g) => [...g.zero_criteria, ...g.missed_points])
                  .filter(Boolean)
                  .slice(0, 4);
                const cleanTitle = cleanCurriculumLessonTitle(note.title) || note.title;
                const promptText = english
                  ? `Let's run gap-targeted derivation on "${cleanTitle}" focusing strictly on my latest missed points${topMissing.length ? ` (${topMissing.join("; ")})` : ""}. Start with the biggest gap using one crisp question at a time and drill the 4-block interview skeleton.`
                  : `请围绕《${cleanTitle}》最近考试暴露的失分点${topMissing.length ? `（${topMissing.join("、")}）` : ""}，按缺口靶向推演带我逐个击穿：跳过已会部分，先用直觉类比再一次抛 1 个关键选型钩子，并帮我练熟 4 块答题骨架。`;
                onAsk({
                  noteId: note.id,
                  noteTitle: cleanTitle,
                  sectionId: sectionId ?? null,
                  tocOutline: (note.sections || []).slice(0, 20).map((s) => ({
                    id: s.section_id,
                    title: s.title,
                  })),
                  quotedText: promptText,
                  action: "ask_excerpt",
                });
              }}
              onPatchFromExam={() => void openPatchModalFromExam()}
            />
          ) : null}
          {tab === "read" ? (
            <div className={`cp-study-reader-guard-wrap${isReaderLockedByGate ? " is-locked" : ""}`}>
              {isGatePeekedHere ? (
                <div className="cp-study-peeked-banner" data-testid="study-peeked-banner" role="status">
                  {copy(
                    `已记录中途偷看讲义 · 本轮 3 问通关得分将封顶 ${masteryGate?.missing_dimension_score_cap ?? 60} 分判重来`,
                    `Peek recorded — this mastery gate is capped at ${masteryGate?.missing_dimension_score_cap ?? 60} (Again)`,
                  )}
                </div>
              ) : null}
              <StudyCurriculumReader
                key={`${note.id}:${note.version_id}`}
                note={note}
                activeSectionId={sectionId}
                onActiveSectionChange={onActiveSectionChange}
                repoScanAllowed={repoScanAllowed}
                liveDeviceOnline={liveDeviceOnline}
                cloudSourceAllowed={cloudSourceAllowed}
                onAsk={onAsk}
                onStartMock={onStartMock}
                onRetest={onRetest}
                english={english}
              />
              {isReaderLockedByGate && masteryGate ? (
                <MasteryAntiPeekVeil
                  currentRound={masteryGate.current_round}
                  totalQuestions={masteryGate.questions_per_gate}
                  scoreCap={masteryGate.missing_dimension_score_cap}
                  busy={gateBusy}
                  english={english}
                  onReturnToSrs={() => onTabChange("srs")}
                  onConfirmPeek={() => void onPeekMasteryGate?.(null)}
                />
              ) : null}
            </div>
          ) : tab === "notes" ? (
            <div className="cp-study-notes-panel" data-testid="study-personal-notes-panel">
              <div className="cp-study-notes-head">
                <div>
                  <h3>{copy("个人笔记", "Personal Notes")}</h3>
                  <p>
                    {copy(
                      "支持 Markdown · 重导精讲模板不会覆盖你的个人笔记",
                      "Markdown supported · Re-importing updated curriculum templates never overwrites this layer",
                    )}
                  </p>
                </div>
                <div className="cp-study-notes-head-actions">
                  {onRequestSynthesizeNote && (
                    <button
                      type="button"
                      className="cp-study-icon-btn"
                      data-testid="study-notes-synthesize-btn"
                      aria-label={
                        synthesizingNote
                          ? copy("提炼中…", "Synthesizing…")
                          : visibleNoteDraft
                            ? copy("重新提炼对话笔记", "Re-synthesize notes from chat")
                            : copy("从对话提炼笔记", "Synthesize notes from chat")
                      }
                      title={
                        synthesizingNote
                          ? copy("提炼中…", "Synthesizing…")
                          : visibleNoteDraft
                            ? copy("重新提炼对话笔记", "Re-synthesize notes from chat")
                            : copy("从对话提炼笔记", "Synthesize notes from chat")
                      }
                      disabled={synthesizingNote || !canSynthesizeFromChat}
                      onClick={onRequestSynthesizeNote}
                    >
                      <Icon name="sparkles" size={13} />
                      <span>
                        {synthesizingNote
                          ? copy("提炼中…", "Synthesizing…")
                          : visibleNoteDraft
                            ? copy("重新提炼", "Re-synthesize")
                            : copy("从对话提炼", "From Chat")}
                      </span>
                    </button>
                  )}
                  <button
                    type="button"
                    className="cp-study-save-btn"
                    data-testid="study-save-personal-notes-btn"
                    disabled={savingNotes || !personalDirty}
                    onClick={() => void handleSavePersonalNotes()}
                  >
                    {savingNotes ? copy("保存中…", "Saving…") : copy("保存笔记", "Save Notes")}
                  </button>
                </div>
              </div>
              <ErrorNotice error={synthesizeNoteError} />
              {visibleNoteDraft && (
                <section
                  className="cp-study-draft-card"
                  data-testid="study-note-draft-card"
                  aria-label={copy("AI 笔记草稿核对", "AI Note Draft Review")}
                >
                  <div className="cp-study-draft-head">
                    <div className="cp-study-draft-title">
                      <Icon name="sparkles" size={14} />
                      <strong>
                        {copy(
                          "已从当前对话提炼学习笔记草稿 · 请核对后写入",
                          "Draft synthesized from this chat · Review before saving",
                        )}
                      </strong>
                    </div>
                    <div className="cp-study-draft-actions">
                      <button
                        type="button"
                        className="cp-study-draft-btn is-primary"
                        data-testid="study-note-draft-append-btn"
                        onClick={() => {
                          const existing = personalDraft.trim();
                          const nextVal = existing
                            ? `${existing}\n\n${visibleNoteDraft.markdown.trim()}`
                            : visibleNoteDraft.markdown.trim();
                          setPersonalDraft(nextVal);
                          onClearNoteDraft?.();
                          setNotesFeedback(
                            copy(
                              "已追加到草稿（尚未保存，可按 Ctrl/Cmd+S 保存）。",
                              "Appended to draft (unsaved; press Ctrl/Cmd+S to save).",
                            ),
                          );
                        }}
                      >
                        {copy("追加到末尾", "Append")}
                      </button>
                      <button
                        type="button"
                        className="cp-study-draft-btn"
                        data-testid="study-note-draft-replace-btn"
                        onClick={() => {
                          setPersonalDraft(visibleNoteDraft.markdown.trim());
                          onClearNoteDraft?.();
                          setNotesFeedback(
                            copy(
                              "已替换草稿内容（尚未保存，可按 Ctrl/Cmd+S 保存）。",
                              "Replaced draft content (unsaved; press Ctrl/Cmd+S to save).",
                            ),
                          );
                        }}
                      >
                        {copy("替换全文", "Replace")}
                      </button>
                      <button
                        type="button"
                        className="cp-study-draft-btn is-ghost"
                        data-testid="study-note-draft-discard-btn"
                        onClick={() => onClearNoteDraft?.()}
                      >
                        {copy("放弃", "Discard")}
                      </button>
                    </div>
                  </div>
                  <div className="cp-study-draft-preview" data-testid="study-note-draft-preview">
                    <UnifiedProse text={visibleNoteDraft.markdown} />
                  </div>
                </section>
              )}
              {notesFeedback ? (
                <p className="cp-study-notes-feedback" role="status">
                  {notesFeedback}
                </p>
              ) : null}
              <textarea
                className="cp-study-notes-editor"
                data-testid="study-personal-notes-textarea"
                value={personalDraft}
                onChange={(ev) => {
                  setPersonalDraft(ev.target.value);
                  if (notesFeedback) setNotesFeedback(null);
                }}
                onKeyDown={(ev) => {
                  if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === "s") {
                    ev.preventDefault();
                    if (personalDirty) void handleSavePersonalNotes();
                  }
                }}
                placeholder={copy(
                  "写下你用自己话讲清本讲的 3 句话，或者项目里对应的压测数字…（支持 Markdown，Ctrl/Cmd+S 保存）",
                  "Draft your 3-sentence spoken pitch or benchmark metrics… (Markdown supported, Ctrl/Cmd+S to save)",
                )}
              />
            </div>
          ) : (
            <StudySrsPanel
              key={`${note.id}:${initialSrsFilter}`}
              note={note}
              lessonCards={lessonCards}
              allDueCards={allDueCards}
              progress={progress}
              cardsLoading={cardsLoading}
              revealedAnswers={revealedAnswers}
              reviewingCardId={reviewingCardId}
              masteryGate={masteryGate}
              gateBusy={gateBusy}
              initialFilter={initialSrsFilter}
              english={english}
              onRevealCard={(id) => void handleRevealCard(id)}
              onReviewCard={(id, rating) => void handleReviewCard(id, rating)}
              onStartMasteryGate={(nid, cid) => void onStartMasteryGate?.(nid, cid)}
              onAbortMasteryGate={() => void onAbortMasteryGate?.()}
              onJumpToLessonRead={() => onTabChange("read")}
              onSelectCardLesson={handleSelectCardLesson}
            />
          )}
        </div>
      ) : null}

      <CurriculumAuthorModal
        open={authorOpen}
        initialMode="update"
        initialLesson={note}
        initialInstructions={authorInitialInstructions}
        patchSummaryHint={authorPatchHint}
        lessons={lessons}
        onClose={() => {
          setAuthorOpen(false);
          setAuthorInitialInstructions("");
          setAuthorPatchHint(null);
        }}
        onCompleted={() => {
          void loadLessons();
          setRefreshNonce((n) => n + 1);
          if (effectiveNoteId && tab === "srs") {
            void loadSrsData(effectiveNoteId);
          }
          onProgressChangedRef.current?.();
          window.dispatchEvent(new Event("interview-context-changed"));
        }}
        onOpenLesson={() => {
          setRefreshNonce((n) => n + 1);
          onTabChange("read");
        }}
      />
    </aside>
  );
}
