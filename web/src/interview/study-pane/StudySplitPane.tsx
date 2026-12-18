import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { normalizeError } from "../../api/client";
import {
  curriculumApi,
  masteryStatusLabel,
  type CurriculumLessonSummary,
  type CurriculumNoteDetail,
  type StudyCardItem,
} from "../../api/curriculum";
import { ErrorNotice, type ErrorLike } from "../kit/ErrorNotice";
import { Icon } from "../kit/Icon";
import { StudyCurriculumReader, type StudyPaneAskRequest } from "./StudyCurriculumReader";
import "./studyPane.css";

export type StudyPaneTab = "read" | "notes" | "srs";

interface StudySplitPaneProps {
  noteId: number | null;
  sectionId?: string | null;
  tab: StudyPaneTab;
  onTabChange: (tab: StudyPaneTab) => void;
  onSelectLesson: (lesson: CurriculumLessonSummary) => void;
  onActiveSectionChange?: (sectionId: string) => void;
  onStartFreshSession: () => void;
  onClose: () => void;
  onAsk: (req: StudyPaneAskRequest) => void;
  repoScanAllowed: boolean;
  liveDeviceOnline: boolean;
  cloudSourceAllowed: boolean;
  english?: boolean;
  onLoadedNoteMeta?: (note: CurriculumNoteDetail) => void;
}

export function StudySplitPane({
  noteId,
  sectionId,
  tab,
  onTabChange,
  onSelectLesson,
  onActiveSectionChange,
  onStartFreshSession,
  onClose,
  onAsk,
  repoScanAllowed,
  liveDeviceOnline,
  cloudSourceAllowed,
  english = false,
  onLoadedNoteMeta,
}: StudySplitPaneProps) {
  const copy = (zh: string, en: string) => (english ? en : zh);
  const [lessons, setLessons] = useState<CurriculumLessonSummary[]>([]);
  const [lessonsLoading, setLessonsLoading] = useState(true);
  const [note, setNote] = useState<CurriculumNoteDetail | null>(null);
  const [noteLoading, setNoteLoading] = useState(false);
  const [error, setError] = useState<ErrorLike>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const drawerRef = useRef<HTMLDivElement>(null);

  // Personal notes state
  const [personalDraft, setPersonalDraft] = useState("");
  const [savedPersonal, setSavedPersonal] = useState("");
  const [personalUpdatedAt, setPersonalUpdatedAt] = useState<string | null>(null);
  const [savingNotes, setSavingNotes] = useState(false);
  const [notesFeedback, setNotesFeedback] = useState<string | null>(null);

  // SRS cards state
  const [cards, setCards] = useState<StudyCardItem[]>([]);
  const [cardsLoading, setCardsLoading] = useState(false);
  const [revealedAnswers, setRevealedAnswers] = useState<Record<number, string>>({});
  const [reviewingCardId, setReviewingCardId] = useState<number | null>(null);

  const loadLessons = useCallback(async () => {
    setLessonsLoading(true);
    try {
      const res = await curriculumApi.listLessons();
      setLessons(res.items);
      return res.items;
    } catch (err) {
      setError(normalizeError(err));
      return [];
    } finally {
      setLessonsLoading(false);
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

  useEffect(() => {
    if (!effectiveNoteId) {
      setNote(null);
      return;
    }
    let cancelled = false;
    setNoteLoading(true);
    setError(null);
    curriculumApi
      .getNoteDetail(effectiveNoteId)
      .then((detail) => {
        if (cancelled) return;
        setNote(detail);
        setPersonalDraft(detail.personal_notes_md || "");
        setSavedPersonal(detail.personal_notes_md || "");
        setPersonalUpdatedAt(detail.personal_notes_updated_at ?? null);
        setNotesFeedback(null);
        onLoadedNoteMeta?.(detail);
      })
      .catch((err) => {
        if (!cancelled) setError(normalizeError(err));
      })
      .finally(() => {
        if (!cancelled) setNoteLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [effectiveNoteId, onLoadedNoteMeta]);

  const loadCardsForNote = useCallback(async (targetNoteId: number) => {
    setCardsLoading(true);
    try {
      const res = await curriculumApi.listStudyCards();
      setCards(res.items.filter((c) => c.note_id === targetNoteId));
    } catch (err) {
      setError(normalizeError(err));
    } finally {
      setCardsLoading(false);
    }
  }, []);

  useEffect(() => {
    if (tab === "srs" && effectiveNoteId) {
      void loadCardsForNote(effectiveNoteId);
    }
  }, [effectiveNoteId, loadCardsForNote, tab]);

  // Close lesson switcher dropdown on outside click
  useEffect(() => {
    if (!drawerOpen) return;
    const onDown = (ev: MouseEvent) => {
      if (drawerRef.current && !drawerRef.current.contains(ev.target as Node)) {
        setDrawerOpen(false);
      }
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [drawerOpen]);

  const currentIndex = useMemo(
    () => lessons.findIndex((l) => l.id === (note?.id ?? effectiveNoteId)),
    [effectiveNoteId, lessons, note?.id],
  );
  const personalDirty = personalDraft !== savedPersonal;

  const handleSavePersonalNotes = async () => {
    if (!note || savingNotes) return;
    setSavingNotes(true);
    setNotesFeedback(null);
    setError(null);
    try {
      const res = await curriculumApi.savePersonalNotes(note.id, personalDraft, personalUpdatedAt);
      setSavedPersonal(res.personal_notes_md);
      setPersonalDraft(res.personal_notes_md);
      setPersonalUpdatedAt(res.personal_notes_updated_at);
      setNotesFeedback(copy("已保存（升级精讲模板不会覆盖个人笔记）", "Saved (preserved across curriculum re-imports)"));
    } catch (err) {
      setError(normalizeError(err));
    } finally {
      setSavingNotes(false);
    }
  };

  const handleRevealCard = async (cardId: number) => {
    try {
      const res = await curriculumApi.revealStudyCard(cardId);
      setRevealedAnswers((prev) => ({ ...prev, [cardId]: res.answer }));
    } catch (err) {
      setError(normalizeError(err));
    }
  };

  const handleReviewCard = async (cardId: number, rating: "again" | "hard" | "good") => {
    setReviewingCardId(cardId);
    try {
      const reqId = `srs-${cardId}-${Date.now()}`;
      const updated = await curriculumApi.reviewStudyCard(cardId, rating, reqId);
      setCards((prev) => prev.map((c) => (c.id === cardId ? updated : c)));
      setRevealedAnswers((prev) => {
        const next = { ...prev };
        delete next[cardId];
        return next;
      });
    } catch (err) {
      setError(normalizeError(err));
    } finally {
      setReviewingCardId(null);
    }
  };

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
                  ? copy(
                      `${currentIndex + 1}/${lessons.length} · ${note.title}`,
                      `${currentIndex + 1}/${lessons.length} · ${note.title}`,
                    )
                  : note.title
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
                          onSelectLesson(item);
                        }}
                      >
                        <span className={`cp-study-dot is-${item.mastery_status.toLowerCase()}`} aria-hidden="true" />
                        <span className="cp-study-menu-item-main">
                          <strong>
                            {item.order_no != null ? `${item.order_no}. ` : `${idx + 1}. `}
                            {item.title}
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
            {copy("精读正文", "Lesson")}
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
            {personalDirty ? <span className="cp-study-dirty-dot" aria-hidden="true" /> : null}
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
            {note && note.due_cards_count > 0 ? (
              <span className="cp-study-count-badge cp-tabular">{note.due_cards_count}</span>
            ) : null}
          </button>
        </div>

        <div className="cp-study-head-tools">
          <button
            type="button"
            className="cp-study-icon-btn"
            data-testid="study-new-session-btn"
            title={copy("保持右侧教材打开，左侧新开空白对话", "Start a fresh chat while keeping this lesson open")}
            onClick={onStartFreshSession}
          >
            <Icon name="plus" size={14} />
            <span>{copy("新开对话", "New Chat")}</span>
          </button>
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
        <div className="cp-study-loading">{copy("正在展开精讲内容…", "Loading lesson…")}</div>
      ) : note ? (
        <div className="cp-study-pane-body">
          {tab === "read" ? (
            <StudyCurriculumReader
              note={note}
              activeSectionId={sectionId}
              onActiveSectionChange={onActiveSectionChange}
              repoScanAllowed={repoScanAllowed}
              liveDeviceOnline={liveDeviceOnline}
              cloudSourceAllowed={cloudSourceAllowed}
              onAsk={onAsk}
              english={english}
            />
          ) : tab === "notes" ? (
            <div className="cp-study-notes-panel" data-testid="study-personal-notes-panel">
              <div className="cp-study-notes-head">
                <div>
                  <h3>{copy("个人口述与批注（独立持久化层）", "Personal Notes (Isolated Layer)")}</h3>
                  <p>
                    {copy(
                      "记录你自己的面试口述稿、踩坑补充或项目类比。重新导入更新精讲模板时不会覆盖这里的内容。",
                      "Write your own spoken pitches or project analogies. Re-importing updated curriculum templates never overwrites this layer.",
                    )}
                  </p>
                </div>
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
            <div className="cp-study-srs-panel" data-testid="study-srs-panel">
              <div className="cp-study-srs-head">
                <div>
                  <h3>{copy("本讲间隔复习抽查卡片", "Lesson Spaced-Repetition Cards")}</h3>
                  <p>
                    {copy(
                      "先闭眼口述完整权衡与指标，再点击揭晓答案并如实评分。",
                      "Recite tradeoffs and metrics aloud before revealing the reference answer.",
                    )}
                  </p>
                </div>
                <span className="cp-study-srs-counter cp-tabular">
                  {copy(`共 ${cards.length} 张`, `${cards.length} cards`)}
                </span>
              </div>
              {cardsLoading ? (
                <p className="cp-study-loading">{copy("加载卡片中…", "Loading cards…")}</p>
              ) : cards.length === 0 ? (
                <p className="cp-study-srs-empty">
                  {copy("本讲暂未绑定抽查卡片，可在导入 JSON 的 cards 字段中附带种子卡片。", "No SRS seed cards attached to this lesson yet.")}
                </p>
              ) : (
                <div className="cp-study-srs-list">
                  {cards.map((card) => {
                    const revealed = revealedAnswers[card.id];
                    return (
                      <article key={card.id} className="cp-study-srs-card" data-testid={`study-srs-card-${card.id}`}>
                        <div className="cp-study-srs-card-meta">
                          <span className="cp-study-srs-kp">{card.knowledge_point}</span>
                          {card.next_review_at ? (
                            <span className="cp-study-srs-due cp-tabular">
                              {new Date(card.next_review_at) <= new Date()
                                ? copy("已到期", "Due now")
                                : new Date(card.next_review_at).toLocaleDateString()}
                            </span>
                          ) : null}
                        </div>
                        <p className="cp-study-srs-q">{card.question}</p>
                        {revealed !== undefined ? (
                          <div className="cp-study-srs-a">
                            <p>{revealed}</p>
                            <div className="cp-study-srs-ratings">
                              <button
                                type="button"
                                className="cp-study-rate-btn is-again"
                                disabled={reviewingCardId === card.id}
                                onClick={() => void handleReviewCard(card.id, "again")}
                              >
                                {copy("没答出 · 重来", "Again")}
                              </button>
                              <button
                                type="button"
                                className="cp-study-rate-btn is-hard"
                                disabled={reviewingCardId === card.id}
                                onClick={() => void handleReviewCard(card.id, "hard")}
                              >
                                {copy("磕绊 · 困难", "Hard")}
                              </button>
                              <button
                                type="button"
                                className="cp-study-rate-btn is-good"
                                disabled={reviewingCardId === card.id}
                                onClick={() => void handleReviewCard(card.id, "good")}
                              >
                                {copy("流畅讲透 · 通过", "Good")}
                              </button>
                            </div>
                          </div>
                        ) : (
                          <div className="cp-study-srs-actions">
                            <button
                              type="button"
                              className="cp-study-reveal-btn"
                              onClick={() => void handleRevealCard(card.id)}
                            >
                              {copy("揭晓答案", "Reveal Answer")}
                            </button>
                            <button
                              type="button"
                              className="cp-study-ask-card-btn"
                              onClick={() =>
                                onAsk({
                                  noteId: note.id,
                                  noteTitle: note.title,
                                  sectionId: sectionId ?? null,
                                  tocOutline: (note.sections ?? []).map((s) => ({ id: s.section_id, title: s.title })),
                                  quotedText: `【SRS 抽查题】${card.question}`,
                                  action: "ask_excerpt",
                                })
                              }
                            >
                              {copy("在左侧口述作答 →", "Answer in Chat →")}
                            </button>
                          </div>
                        )}
                      </article>
                    );
                  })}
                </div>
              )}
            </div>
          )}
        </div>
      ) : null}
    </aside>
  );
}
