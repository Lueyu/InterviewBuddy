import { useEffect, useId, useMemo, useRef, useState } from "react";
import { Maximize2, Minimize2, X } from "lucide-react";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import { api, ApiError, workspaceStorageKey, type BankData, type QuestionDetail } from "../../api/client";
import { bankSourcePresentation } from "../../lib/bankSource";
import { canonicalFormat, formatLabel, questionCaption, useCopy } from "../exam/examState";
import { UnifiedProse } from "../kit/UnifiedProse";
import { useDialogFocusTrap } from "../kit/useDialogFocusTrap";
import { getPillarMeta, splitQuestionTaxonomy } from "./bankTaxonomy";
import InterviewNotes from "./InterviewNotes";
import { formatRubricMarkdown } from "./questionFormat";
import WrongBookPanel from "./WrongBookPanel";
import { useBankInventory } from "./useBankInventory";
import {
  ButtonLink,
  examLink,
  Icon,
  QueryState,
  reveal,
  usePanelOrigin,
  Reference,
  Row,
  Search,
  useAction,
  useRead,
} from "./ui";
import { MobileBottomSheet } from "../mobile/MobileBottomSheet";
import { useIsMobile } from "../mobile/useMobileViewport";

type Question = BankData["items"][number];

function systemTag(question: Question, tag: string) {
  return question.source_type === "GENERATED" &&
    (tag === "ai_live" || tag === question.qtype || tag === canonicalFormat(question.qtype));
}

function generatedTopicLabels(items: Question[]) {
  const groups = new Map<string, Set<string>>();
  const authored = new Set<string>();
  for (const item of items) {
    if (item.source_type !== "GENERATED") {
      authored.add(item.topic);
      continue;
    }
    const labels = groups.get(item.topic) ?? new Set<string>();
    if (item.skill) labels.add(item.skill);
    groups.set(item.topic, labels);
  }
  const result = new Map<string, string>();
  for (const [topic, labels] of groups) {
    if (!authored.has(topic)) {
      const caption = [...labels].slice(0, 2).join("、");
      result.set(topic, labels.size > 2 ? `${caption}等 ${labels.size} 个方向` : caption || topic.replace(/-/g, " · "));
    }
  }
  return result;
}

function practiceTopic(question: Question) {
  return question.source_type === "GENERATED" && question.skill ? question.skill : question.topic;
}
const pageSize = 40;

function readFavorites(key: string): string[] {
  try {
    const stored: unknown = JSON.parse(localStorage.getItem(key) ?? "[]");
    return Array.isArray(stored)
      ? stored.filter((value): value is string => typeof value === "string")
      : [];
  } catch {
    return [];
  }
}

function QuestionEditor({
  question,
  onSaved,
  onCancel,
}: {
  question: Question;
  onSaved: () => void;
  onCancel: () => void;
}) {
  const [title, setTitle] = useState(question.title);
  const [topic, setTopic] = useState(question.topic);
  const [difficulty, setDifficulty] = useState(question.difficulty);
  const [tags, setTags] = useState(question.tags?.filter((tag) => !systemTag(question, tag)).join("，") ?? "");
  const action = useAction();
  const changed =
    title.trim() !== question.title ||
    topic.trim() !== question.topic ||
    difficulty !== question.difficulty;
  return (
    <form
      className="ial-form ial-inset"
      ref={reveal}
      onSubmit={(event) => {
        event.preventDefault();
        if (!title.trim() || !topic.trim()) return;
        void action.run(async () => {
          await api.patch("/bank/questions/" + encodeURIComponent(question.short_code), {
            title: title.trim(),
            topic: topic.trim(),
            difficulty,
            tags: [
              ...new Set([
                ...(question.tags ?? []).filter((tag) => systemTag(question, tag)),
                ...tags.split(/[,，]/).map((value) => value.trim()).filter(Boolean),
              ]),
            ],
          });
          onSaved();
        });
      }}
    >
      <h3>编辑题目</h3>
      <label>
        题目
        <textarea
          aria-label="题目"
          required
          value={title}
          onChange={(event) => setTitle(event.target.value)}
          rows={3}
        />
      </label>
      <label>
        知识点
        <input required value={topic} onChange={(event) => setTopic(event.target.value)} />
      </label>
      <label>
        难度
        <select value={difficulty} onChange={(event) => setDifficulty(Number(event.target.value))}>
          {[1, 2, 3, 4, 5].map((value) => (
            <option key={value} value={value}>
              {value} / 5
            </option>
          ))}
        </select>
      </label>
      <label>
        标签（用逗号分隔）
        <input value={tags} onChange={(event) => setTags(event.target.value)} />
      </label>
      {changed && <small>更改题意、知识点或难度后，评分标准需要重新审核。</small>}
      <QueryState error={action.error} />
      <div className="ial-actions">
        <button
          className="ial-button ial-primary"
          disabled={action.busy || !title.trim() || !topic.trim()}
        >
          保存题目
        </button>
        <button type="button" className="ial-button" disabled={action.busy} onClick={onCancel}>
          取消
        </button>
      </div>
    </form>
  );
}

function QuestionReference({
  question,
  preloadedDetail,
}: {
  question: Question;
  preloadedDetail?: QuestionDetail | null;
}) {
  const fetched = useRead<QuestionDetail>(
    preloadedDetail ? "" : "/bank/" + encodeURIComponent(question.short_code),
  );
  const detail = preloadedDetail ?? fetched.data;
  const rubricMarkdown = formatRubricMarkdown(detail?.rubric);
  const tax = splitQuestionTaxonomy(
    detail?.topic ?? question.topic,
    detail?.tags ?? question.tags,
  );
  const lesson = detail?.related_lesson;
  const lessonHref = lesson
    ? lesson.study_session_id
      ? `/chat/${lesson.study_session_id}?study_note=${lesson.note_id}&tab=read`
      : `/chat?study_note=${lesson.note_id}&tab=read`
    : null;
  return (
    <div className="cp-question-ref">
      {!preloadedDetail && <QueryState {...fetched} retry={fetched.reload} />}
      {detail && (
        <>
          {(tax.pillars.length > 0 || tax.subTags.length > 0) && (
            <div className="cp-qref-tags">
              <div className="cp-q-meta-row" aria-label="题目标签">
                {tax.pillars.map((pillar) => (
                  <span key={pillar.key} className="cp-q-pillar-tag" data-tone={pillar.tone}>
                    <span className="cp-tone-swatch" aria-hidden="true" />
                    {pillar.shortLabel}
                  </span>
                ))}
                {tax.subTags.map((sub) => (
                  <span key={sub} className="cp-q-sub-tag">
                    {sub}
                  </span>
                ))}
              </div>
            </div>
          )}
          {lesson && lessonHref && (
            <Link className="cp-lesson-bridge" to={lessonHref} data-testid="question-interactive-lesson-link">
              <div className="cp-lesson-bridge-copy">
                <span className="cp-lesson-bridge-kicker">配套可交互实验讲义 · {lesson.lesson_code}</span>
                <strong>{lesson.title}</strong>
              </div>
              <span className="cp-lesson-bridge-cta">打开互动沙盒 →</span>
            </Link>
          )}
          {(detail.answer_html || detail.rubric) && (
            <p role="note" className="cp-qref-exposure-note">
              已读取参考或评分要点；该题族不再用于未辅助独立复测。此记录只表示材料已提供，不证明你已阅读。
            </p>
          )}
          {detail.options?.length ? (
            <ol>
              {detail.options.map((value, index) => (
                <li key={index}>{value}</li>
              ))}
            </ol>
          ) : null}
          {detail.answer_html ? (
            <Reference html={detail.answer_html} />
          ) : (
            <p>暂无参考讲解。</p>
          )}
          {rubricMarkdown ? (
            <div className="cp-question-rubric">
              <h4>评分要点</h4>
              <UnifiedProse text={rubricMarkdown} allowLinks={false} />
            </div>
          ) : null}
        </>
      )}
    </div>
  );
}

function QuestionReferenceModal({
  question,
  isMobile,
  onClose,
}: {
  question: Question;
  isMobile: boolean;
  onClose: () => void;
}) {
  const copy = useCopy();
  const titleId = useId();
  const dialogRef = useRef<HTMLDivElement>(null);
  const closeBtnRef = useRef<HTMLButtonElement>(null);
  const backdropDownRef = useRef(false);
  const skipRestoreRef = useRef(true);
  const [fullscreen, setFullscreen] = useState(false);
  const isFullscreen = fullscreen && !isMobile;

  useDialogFocusTrap({
    open: true,
    containerRef: dialogRef,
    initialFocusRef: closeBtnRef,
    onClose,
    skipRestoreRef,
  });

  useEffect(() => {
    if (typeof document === "undefined" || !document.body) return;
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = prevOverflow;
    };
  }, []);

  const formatText = question.qtype ? formatLabel(canonicalFormat(question.qtype), copy) : "";
  const companyText = bankSourcePresentation({
    ...question,
    company: question.company ?? "",
  }).company;
  const metaParts = [formatText, companyText].filter(Boolean);

  return (
    <div
      className={`cp-qref-backdrop${isFullscreen ? " cp-qref-backdrop--fullscreen" : ""}`}
      role="presentation"
      onMouseDown={(event) => {
        backdropDownRef.current = event.target === event.currentTarget;
      }}
      onClick={(event) => {
        if (backdropDownRef.current && event.target === event.currentTarget) {
          onClose();
        }
        backdropDownRef.current = false;
      }}
    >
      <div
        ref={dialogRef}
        className="cp-qref-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        data-testid="question-reference-modal"
        data-fullscreen={isFullscreen ? "true" : "false"}
        tabIndex={-1}
      >
        <div className="cp-qref-drag-handle" aria-hidden="true" />
        <header className="cp-qref-modal-head">
          <div className="cp-qref-modal-head-copy">
            <div className="cp-qref-modal-kicker">
              <span>参考讲解</span>
              <span className="cp-qref-level-pill" aria-label={`难度 ${question.difficulty} 级`}>
                L{question.difficulty}
              </span>
              {metaParts.length > 0 && (
                <span className="cp-qref-modal-meta">{metaParts.join(" · ")}</span>
              )}
            </div>
            <h2 id={titleId}>{questionCaption(question.title)}</h2>
          </div>
          <div className="cp-qref-modal-head-actions">
            {!isMobile && (
              <button
                type="button"
                className="ial-button cp-qref-fullscreen-btn"
                aria-pressed={isFullscreen}
                onClick={() => setFullscreen((value) => !value)}
              >
                {isFullscreen ? (
                  <Minimize2 size={15} aria-hidden="true" />
                ) : (
                  <Maximize2 size={15} aria-hidden="true" />
                )}
                <span>{isFullscreen ? "还原" : "全屏"}</span>
              </button>
            )}
            <button
              ref={closeBtnRef}
              type="button"
              className="ial-button cp-qref-close-btn"
              onClick={onClose}
            >
              <X size={15} aria-hidden="true" />
              <span>关闭讲解</span>
            </button>
          </div>
        </header>
        <div className="cp-qref-modal-body">
          <QuestionReference key={question.id} question={question} />
        </div>
        <footer className="cp-qref-modal-foot">
          <div className="ial-actions">
            <ButtonLink to={examLink(practiceTopic(question))} primary>
              练习这个知识点
            </ButtonLink>
            {!question.review_only && (
              <ButtonLink to={`/library/podcasts?questions=${question.id}`}>制作播客</ButtonLink>
            )}
          </div>
          <span className="cp-qref-esc-hint" aria-hidden="true">
            Esc 关闭
          </span>
        </footer>
      </div>
    </div>
  );
}

export type QuestionsHubTab = "bank" | "wrong" | "extract";

export default function Questions({ initialTab = "bank" }: { initialTab?: QuestionsHubTab } = {}) {
  const copy = useCopy();
  const isMobile = useIsMobile();
  const [mobileFilterOpen, setMobileFilterOpen] = useState(false);
  const location = useLocation();
  const [searchParams, setSearchParams] = useSearchParams();
  const urlTab = searchParams.get("tab");
  const resolvedTab: QuestionsHubTab =
    urlTab === "wrong" || urlTab === "extract" || urlTab === "bank" ? urlTab : initialTab;
  const [activeTab, setActiveTab] = useState<QuestionsHubTab>(resolvedTab);
  const [wrongCount, setWrongCount] = useState<number | null>(null);

  useEffect(() => {
    setActiveTab(resolvedTab);
  }, [resolvedTab]);

  function selectHubTab(next: QuestionsHubTab) {
    setActiveTab(next);
    const updated = new URLSearchParams(searchParams);
    if (next === initialTab) updated.delete("tab");
    else updated.set("tab", next);
    setSearchParams(updated, { replace: true });
  }

  const urlQuery = searchParams.get("q") ?? "";
  const urlCode = (searchParams.get("code") ?? "").trim();
  const [query, setQuery] = useState(urlQuery);
  const [deepLinkDetail, setDeepLinkDetail] = useState<QuestionDetail | null>(null);
  const [deepLinkLoading, setDeepLinkLoading] = useState(false);
  const [deepLinkNotFound, setDeepLinkNotFound] = useState(false);
  const [deepLinkError, setDeepLinkError] = useState<string | null>(null);
  const lastSyncRef = useRef({ key: location.key, urlQuery });
  const [topic, setTopic] = useState("");
  const [selectedTags, setSelectedTags] = useState<string[]>([]);
  const [showAllSubTags, setShowAllSubTags] = useState(false);
  const [difficulty, setDifficulty] = useState("");
  const [sort, setSort] = useState("default");
  const [scope, setScope] = useState("all");
  const [offset, setOffset] = useState(0);
  const [table, setTable] = useState(false);
  const [selection, setSelection] = useState<number[]>();
  const [tag, setTag] = useState("");
  const [batchNotice, setBatchNotice] = useState("");
  const batch = useAction();
  const { origin, restore } = usePanelOrigin();
  const [expanded, setExpanded] = useState<{ id: number; kind: "reference" | "edit" }>();
  const [favoriteError, setFavoriteError] = useState("");
  const key = workspaceStorageKey("interview-library-favorites");
  const [favorites, setFavorites] = useState(() => readFavorites(key));

  useEffect(() => {
    const prev = lastSyncRef.current;
    const keyChanged = location.key !== prev.key;
    const queryChanged = urlQuery !== prev.urlQuery;
    if (queryChanged || (keyChanged && urlQuery !== "")) {
      lastSyncRef.current = { key: location.key, urlQuery };
      setQuery(urlQuery);
      setOffset(0);
      setExpanded(undefined);
      setSelection(undefined);
    } else if (keyChanged) {
      lastSyncRef.current = { key: location.key, urlQuery };
    }
  }, [location.key, urlQuery]);
  const bankPath = useMemo(() => {
    const params = new URLSearchParams({
      q: query.trim(),
      topic,
      scope: scope === "mine" ? "mine" : "all",
    });
    for (const selectedTag of selectedTags) {
      params.append("tags", selectedTag);
    }
    return "/bank?" + params.toString();
  }, [query, topic, scope, selectedTags]);
  const source = useBankInventory(bankPath);
  const topicLabels = useMemo(() => generatedTopicLabels(source.data?.items ?? []), [source.data?.items]);
  const pillarFacets = useMemo(
    () => (source.data?.facets?.tags ?? []).filter((item) => item.kind === "pillar" || Boolean(getPillarMeta(item.name))),
    [source.data?.facets?.tags],
  );
  const subTagFacets = useMemo(
    () => (source.data?.facets?.tags ?? []).filter((item) => item.kind !== "pillar" && !getPillarMeta(item.name)),
    [source.data?.facets?.tags],
  );
  const visibleSubTags = useMemo(() => {
    const selectedSet = new Set(selectedTags);
    const ordered = [
      ...subTagFacets.filter((item) => selectedSet.has(item.name)),
      ...subTagFacets.filter((item) => !selectedSet.has(item.name)),
    ];
    return showAllSubTags ? ordered : ordered.slice(0, 10);
  }, [subTagFacets, selectedTags, showAllSubTags]);

  function toggleFilterTag(name: string) {
    setSelectedTags((prev) =>
      prev.includes(name) ? prev.filter((item) => item !== name) : [...prev, name],
    );
    setOffset(0);
    setExpanded(undefined);
    setSelection(undefined);
  }
  const rows = (source.data?.items ?? []).filter(
    (question) =>
      (!difficulty || question.difficulty === Number(difficulty)) &&
      (scope !== "favorites" || favorites.includes(question.short_code)),
  );
  const selectedForBatch =
    source.data?.items.filter((question) => selection?.includes(question.id)) ?? [];
  if (sort === "difficulty") rows.sort((a, b) => b.difficulty - a.difficulty);
  if (sort === "new") rows.sort((a, b) => b.id - a.id);
  const visible = rows.slice(offset, offset + pageSize);
  const selected = visible.find((question) => question.id === expanded?.id);
  const exactCount = !source.data || source.data.items.length === source.data.total;
  const filtered = !!difficulty || scope === "favorites";
  const count = source.data && (!filtered ? source.data.total : rows.length);
  const countScope = filtered && !exactCount ? "（已加载范围）" : "";

  useEffect(() => {
    if (!urlCode) {
      setDeepLinkDetail(null);
      setDeepLinkLoading(false);
      setDeepLinkNotFound(false);
      setDeepLinkError(null);
      return;
    }
    if (activeTab !== "bank") {
      setActiveTab("bank");
    }
    let cancelled = false;
    setDeepLinkLoading(true);
    setDeepLinkNotFound(false);
    setDeepLinkError(null);
    setDeepLinkDetail(null);
    api
      .get<QuestionDetail>(`/bank/${encodeURIComponent(urlCode)}`)
      .then((res) => {
        if (!cancelled) setDeepLinkDetail(res);
      })
      .catch((err) => {
        if (cancelled) return;
        if (err instanceof ApiError && err.status === 404) {
          setDeepLinkNotFound(true);
        } else {
          setDeepLinkError(err instanceof Error ? err.message : "题目加载失败。");
        }
      })
      .finally(() => {
        if (!cancelled) setDeepLinkLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [urlCode]);

  function clearDeepLinkCode() {
    setDeepLinkDetail(null);
    setDeepLinkNotFound(false);
    setDeepLinkError(null);
    if (searchParams.has("code")) {
      const next = new URLSearchParams(searchParams);
      next.delete("code");
      setSearchParams(next, { replace: true });
    }
  }

  function closeDetail() {
    setExpanded(undefined);
    restore();
  }

  function toggleFavorite(code: string) {
    const next = favorites.includes(code)
      ? favorites.filter((value) => value !== code)
      : [...favorites, code];
    try {
      localStorage.setItem(key, JSON.stringify(next));
      setFavorites(next);
      if (scope === "favorites") setOffset(0);
      setFavoriteError("");
    } catch {
      setFavoriteError("此浏览器无法保存收藏。");
    }
  }

  function saveBatch() {
    const newTag = tag.trim();
    if (!selectedForBatch.length || !newTag) return;
    void batch.run(async () => {
      const failed: number[] = [];
      let error = "";
      for (const question of selectedForBatch) {
        if (question.tags?.includes(newTag)) continue;
        try {
          await api.patch("/bank/questions/" + encodeURIComponent(question.short_code), {
            tags: [...(question.tags ?? []), newTag],
          });
        } catch (failure) {
          failed.push(question.id);
          if (!error) error = failure instanceof Error ? failure.message : "请求失败。";
        }
      }
      source.reload();
      setSelection(failed.length ? failed : undefined);
      setBatchNotice(`${selectedForBatch.length - failed.length} 道选中题目已包含此标签。`);
      if (failed.length) throw new Error(`${failed.length} 道题目更新未确认。 ${error}`);
      setTag("");
    });
  }
  function controls(question: Question) {
    const saved = favorites.includes(question.short_code);
    const id = question.id;
    const editable =
      scope === "mine" && !question.review_only && bankSourcePresentation(question).editable;
    return (
      <>
        {selection && editable && (
          <input
            type="checkbox"
            aria-label={"选择 " + questionCaption(question.title)}
            checked={selection.includes(id)}
            disabled={batch.busy}
            onChange={(event) =>
              setSelection(
                event.target.checked
                  ? [...selection, id]
                  : selection.filter((value) => value !== id),
              )
            }
          />
        )}
        <button
          className="ial-button ial-icon-button"
          title={saved ? "取消收藏" : "收藏"}
          aria-label={(saved ? "取消收藏 " : "收藏 ") + questionCaption(question.title)}
          aria-pressed={saved}
          onClick={() => toggleFavorite(question.short_code)}
        >
          <Icon name="bookmark" />
        </button>
        <button
          className="ial-button"
          aria-expanded={expanded?.id === id && expanded.kind === "reference"}
          onClick={(event) => {
            origin.current = event?.currentTarget;
            setExpanded(expanded?.id === id && expanded.kind === "reference" ? undefined : { id, kind: "reference" });
          }}
        >
          参考讲解
        </button>
        {editable && (
          <button className="ial-button" onClick={(event) => {
            origin.current = event?.currentTarget;
            setExpanded({ id, kind: "edit" });
          }}>
            编辑
          </button>
        )}
      </>
    );
  }

  return (
    <>
      <div className="cp-subhub-head" data-testid="questions-hub-header">
        <div className="cp-subhub-head-left">
          <h1>题库</h1>
          <div className="cp-materials-tabs" role="tablist" aria-label="题库子视图切换">
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "bank"}
              data-testid="questions-tab-bank"
              className={`cp-segment-tab${activeTab === "bank" ? " is-active" : ""}`}
              onClick={() => selectHubTab("bank")}
            >
              <span>我的题库</span>
              {typeof count === "number" ? <small className="cp-tabular">{count}</small> : null}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "wrong"}
              data-testid="questions-tab-wrong"
              className={`cp-segment-tab${activeTab === "wrong" ? " is-active" : ""}`}
              onClick={() => selectHubTab("wrong")}
            >
              <span>错题本</span>
              {wrongCount !== null && wrongCount > 0 ? (
                <small className="cp-tabular cp-tab-count-seal">{wrongCount}</small>
              ) : null}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "extract"}
              data-testid="questions-tab-extract"
              className={`cp-segment-tab${activeTab === "extract" ? " is-active" : ""}`}
              onClick={() => selectHubTab("extract")}
            >
              <span>面经拆题</span>
            </button>
          </div>
        </div>
        {activeTab !== "extract" ? (
          <div className="cp-subhub-head-right">
            <Link
              to="/library/history"
              className="cp-subhub-history-link"
              data-testid="questions-history-link"
            >
              查看全部测评历史 →
            </Link>
            {activeTab === "wrong" ? (
              <ButtonLink to="/exam?new=1" primary>
                {(wrongCount ?? 0) > 0 ? "发起错题复测" : "去发起专项测评"}
              </ButtonLink>
            ) : activeTab === "bank" ? (
              <ButtonLink to={examLink(topic)} primary>
                从题库抽题
              </ButtonLink>
            ) : null}
          </div>
        ) : null}
      </div>

      {activeTab === "wrong" ? (
        <WrongBookPanel
          onCountsLoaded={({ unresolved }) => {
            if (wrongCount !== unresolved) setWrongCount(unresolved);
          }}
        />
      ) : activeTab === "extract" ? (
        <InterviewNotes embedded />
      ) : (
      <>
      {urlCode && deepLinkLoading ? (
        <section
          className="ial-open cp-deeplink-question"
          data-testid="deeplink-question-loading"
          aria-busy="true"
        >
          <div className="cp-deeplink-meta">
            <span className="cp-deeplink-code">{urlCode}</span>
            <small>正在定位展开题目…</small>
          </div>
        </section>
      ) : null}
      {urlCode && deepLinkNotFound ? (
        <div
          className="cp-deeplink-not-found"
          data-testid="deeplink-question-not-found"
          role="status"
        >
          <div>
            <strong>未找到编号 {urlCode} 对应的题目</strong>
            <p>可能已被合并、归档或无访问权限，可按关键词搜索题库。</p>
          </div>
          <div className="ial-actions">
            <button
              type="button"
              className="ial-button"
              data-testid="deeplink-fallback-search-btn"
              onClick={() => {
                setQuery(urlCode);
                setOffset(0);
                const next = new URLSearchParams(searchParams);
                next.delete("code");
                next.set("q", urlCode);
                setSearchParams(next, { replace: true });
              }}
            >
              按关键词搜索
            </button>
            <button type="button" className="ial-button" onClick={clearDeepLinkCode}>
              关闭提示
            </button>
          </div>
        </div>
      ) : null}
      {urlCode && deepLinkError ? (
        <div className="cp-deeplink-not-found" role="alert">
          <div>
            <strong>题目加载失败</strong>
            <p>{deepLinkError}</p>
          </div>
          <button type="button" className="ial-button" onClick={clearDeepLinkCode}>
            关闭提示
          </button>
        </div>
      ) : null}
      {urlCode && deepLinkDetail ? (
        <section
          className="ial-open cp-deeplink-question"
          data-testid="deeplink-question-panel"
          ref={reveal}
          aria-label={questionCaption(deepLinkDetail.title)}
        >
          <div className="cp-deeplink-meta">
            <div className="cp-deeplink-meta-left">
              <span className="cp-deeplink-code">{deepLinkDetail.short_code}</span>
              <small>
                已从链接定位展开 · L{deepLinkDetail.difficulty}
                {deepLinkDetail.qtype
                  ? ` ${formatLabel(canonicalFormat(deepLinkDetail.qtype), copy)}`
                  : ""}
              </small>
            </div>
            <button
              type="button"
              className="ial-button"
              data-testid="deeplink-close-btn"
              onClick={clearDeepLinkCode}
            >
              关闭讲解
            </button>
          </div>
          <h3 className="cp-deeplink-title">{questionCaption(deepLinkDetail.title)}</h3>
          <QuestionReference
            key={`deeplink-${deepLinkDetail.id}`}
            question={{
              id: deepLinkDetail.id,
              short_code: deepLinkDetail.short_code,
              title: deepLinkDetail.title,
              qtype: deepLinkDetail.qtype,
              topic: deepLinkDetail.topic,
              skill: deepLinkDetail.skill ?? null,
              difficulty: deepLinkDetail.difficulty,
              company: deepLinkDetail.company ?? null,
              source_type: deepLinkDetail.source_type,
              tags: deepLinkDetail.tags,
            }}
            preloadedDetail={deepLinkDetail}
          />
          <div className="ial-actions">
            <ButtonLink
              to={examLink(
                deepLinkDetail.source_type === "GENERATED" && deepLinkDetail.skill
                  ? deepLinkDetail.skill
                  : deepLinkDetail.topic,
              )}
              primary
            >
              练习这个知识点
            </ButtonLink>
            {!deepLinkDetail.review_only && (
              <ButtonLink to={`/library/podcasts?questions=${deepLinkDetail.id}`}>
                制作播客
              </ButtonLink>
            )}
          </div>
        </section>
      ) : null}
      <section className="ial-panel ial-questions">
        <div className="ial-toolbar">
          <Search
            value={query}
            onChange={(value) => {
              setQuery(value);
              setOffset(0);
              setSelection(undefined);
            }}
            placeholder="搜索题目"
          />
          {isMobile ? (
            <>
              <div className="cp-m-q-scope-pills" role="group" aria-label="题目范围">
                {(
                  [
                    { id: "all", label: "全部" },
                    { id: "mine", label: "我的题目" },
                    { id: "favorites", label: "已收藏" },
                  ] as const
                ).map((s) => (
                  <button
                    key={s.id}
                    type="button"
                    className={`cp-m-preset-pill${scope === s.id ? " is-active" : ""}`}
                    aria-pressed={scope === s.id}
                    onClick={() => {
                      setScope(s.id);
                      setOffset(0);
                      setExpanded(undefined);
                      setSelection(undefined);
                    }}
                  >
                    {s.label}
                  </button>
                ))}
                <button
                  type="button"
                  className={`cp-m-preset-pill${topic || selectedTags.length > 0 || difficulty || sort !== "default" ? " is-active" : ""}`}
                  data-testid="mobile-questions-filter-trigger"
                  aria-expanded={mobileFilterOpen}
                  onClick={() => setMobileFilterOpen(true)}
                >
                  {`筛选${
                    [topic, difficulty, sort !== "default" ? sort : "", ...selectedTags].filter(Boolean).length > 0
                      ? ` · ${[topic, difficulty, sort !== "default" ? sort : "", ...selectedTags].filter(Boolean).length}`
                      : ""
                  } ▾`}
                </button>
              </div>
            </>
          ) : (
            <>
              <select
                aria-label="题目范围"
                value={scope}
                onChange={(event) => {
                  setScope(event.target.value);
                  setOffset(0);
                  setExpanded(undefined);
                  setSelection(undefined);
                }}
              >
                <option value="all">全部题目</option>
                <option value="mine">我的题目</option>
                <option value="favorites">此浏览器收藏</option>
              </select>
              <select
                aria-label="知识点"
                value={topic}
                onChange={(event) => {
                  setTopic(event.target.value);
                  setOffset(0);
                  setSelection(undefined);
                }}
              >
                <option value="">全部知识点</option>
                {[
                  ...new Set([
                    ...(topic ? [topic] : []),
                    ...(source.data?.facets?.topics ?? []).map((item) => item.name),
                  ]),
                ].map((value) => (
                  <option key={value} value={value}>{topicLabels.get(value) ?? value}</option>
                ))}
              </select>
              <select
                aria-label="难度"
                value={difficulty}
                onChange={(event) => {
                  setDifficulty(event.target.value);
                  setOffset(0);
                }}
              >
                <option value="">全部难度</option>
                {[1, 2, 3, 4, 5].map((value) => (
                  <option key={value} value={value}>
                    {value} / 5
                  </option>
                ))}
              </select>
              <select
                aria-label="排序"
                value={sort}
                onChange={(event) => {
                  setSort(event.target.value);
                  setOffset(0);
                }}
              >
                <option value="default">默认排序</option>
                <option value="new">最新加入</option>
                <option value="difficulty">难度从高到低</option>
              </select>
              <span className="ial-spacer" />
              <button className="ial-button" onClick={() => setTable((value) => !value)}>
                {table ? "列表视图" : "表格视图"}
              </button>
            </>
          )}
        </div>
        {pillarFacets.length > 0 && (
          <div className="cp-bank-taxonomy-bar" data-testid="bank-taxonomy-bar">
            <div className="cp-bank-pillar-rail" role="group" aria-label="按一级能力域筛选（可多选组合）">
              <button
                type="button"
                className={`cp-pillar-chip cp-pillar-chip--all${selectedTags.length === 0 ? " is-active" : ""}`}
                aria-pressed={selectedTags.length === 0}
                onClick={() => {
                  setSelectedTags([]);
                  setOffset(0);
                  setExpanded(undefined);
                }}
              >
                <span>全部能力域</span>
              </button>
              {pillarFacets.map((facet) => {
                const meta = getPillarMeta(facet.name);
                const active = selectedTags.includes(facet.name);
                return (
                  <button
                    key={facet.name}
                    type="button"
                    className={`cp-pillar-chip${active ? " is-active" : ""}`}
                    data-tone={meta?.tone ?? "eng"}
                    aria-pressed={active}
                    onClick={() => toggleFilterTag(facet.name)}
                  >
                    <span className="cp-tone-swatch" aria-hidden="true" />
                    <span>{meta?.shortLabel ?? facet.name}</span>
                    <small className="cp-tabular">{facet.count}</small>
                  </button>
                );
              })}
            </div>
            {!isMobile && visibleSubTags.length > 0 && (
              <div className="cp-bank-subtag-rail" role="group" aria-label="按专题子标签筛选">
                {visibleSubTags.map((facet) => {
                  const active = selectedTags.includes(facet.name);
                  return (
                    <button
                      key={facet.name}
                      type="button"
                      className={`cp-subtag-chip${active ? " is-active" : ""}`}
                      aria-pressed={active}
                      onClick={() => toggleFilterTag(facet.name)}
                    >
                      <span>{facet.name}</span>
                      <small className="cp-tabular">{facet.count}</small>
                    </button>
                  );
                })}
                {subTagFacets.length > 10 && (
                  <button
                    type="button"
                    className="cp-subtag-more"
                    onClick={() => setShowAllSubTags((prev) => !prev)}
                  >
                    {showAllSubTags ? "收起专题" : `全部专题 (${subTagFacets.length})`}
                  </button>
                )}
                {selectedTags.length > 0 && (
                  <button
                    type="button"
                    className="cp-subtag-clear"
                    onClick={() => {
                      setSelectedTags([]);
                      setOffset(0);
                    }}
                  >
                    清空标签筛选
                  </button>
                )}
              </div>
            )}
          </div>
        )}
        <QueryState
          {...source}
          retry={source.reload}
          empty={source.data && !visible.length ? "没有符合条件的题目。" : undefined}
        />
        {favoriteError && <p role="alert">{favoriteError}</p>}
        {table && visible.length > 0 ? (
          <div className="ial-table-wrap">
            <table className="ial-table">
              <thead>
                <tr>
                  <th>题目</th>
                  <th>知识点</th>
                  <th>难度</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {visible.map((question) => (
                  <tr key={question.id}>
                    <th scope="row">{questionCaption(question.title)}</th>
                    <td>{practiceTopic(question)}</td>
                    <td>{question.difficulty} / 5</td>
                    <td>
                      <div className="ial-actions">{controls(question)}</div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <ul className="ial-list">
            {visible.map((question, index) => (
              <Row
                icon="questions"
                key={question.id}
                title={
                  <>
                    {isMobile && (
                      <span className="ial-question-index" aria-hidden="true">
                        {String(offset + index + 1).padStart(2, "0")}
                      </span>
                    )}
                    {questionCaption(question.title)}
                  </>
                }
                subtitle={(() => {
                  const tax = splitQuestionTaxonomy(question.topic, question.tags);
                  const formatText = question.qtype
                    ? formatLabel(canonicalFormat(question.qtype), copy)
                    : "";
                  const companyText = bankSourcePresentation({
                    ...question,
                    company: question.company ?? "",
                  }).company;
                  if (tax.pillars.length > 0) {
                    const shownPillars = isMobile ? tax.pillars.slice(0, 2) : tax.pillars;
                    const shownSubs = isMobile ? tax.subTags.slice(0, 1) : tax.subTags.slice(0, 3);
                    return (
                      <span className="cp-q-meta-row">
                        {shownPillars.map((pillar) => (
                          <span key={pillar.key} className="cp-q-pillar-tag" data-tone={pillar.tone}>
                            <span className="cp-tone-swatch" aria-hidden="true" />
                            {pillar.shortLabel}
                          </span>
                        ))}
                        {shownSubs.map((sub) => (
                          <span key={sub} className="cp-q-sub-tag">
                            {sub}
                          </span>
                        ))}
                        {formatText && <span className="cp-q-meta-plain">{formatText}</span>}
                        {companyText && !isMobile && (
                          <span className="cp-q-meta-plain">{companyText}</span>
                        )}
                      </span>
                    );
                  }
                  const rawParts = [
                    practiceTopic(question),
                    formatText,
                    companyText,
                    ...(question.tags ?? []).filter((tag) => !systemTag(question, tag)),
                  ].filter(Boolean);
                  const seen = new Set<string>();
                  const deduped: string[] = [];
                  for (const part of rawParts) {
                    const key = part.trim().toLowerCase();
                    if (!key || seen.has(key)) continue;
                    seen.add(key);
                    deduped.push(part);
                  }
                  return (isMobile ? deduped.slice(0, 4) : deduped).join(" · ");
                })()}
                status={<span aria-label={`难度 ${question.difficulty} 级`}>L{question.difficulty}</span>}
                onActivate={(el) => {
                  origin.current = el ?? null;
                  setExpanded(
                    expanded?.id === question.id && expanded.kind === "reference"
                      ? undefined
                      : { id: question.id, kind: "reference" },
                  );
                }}
              >
                {controls(question)}
              </Row>
            ))}
          </ul>
        )}
        {selected && expanded?.kind === "edit" && (
          <QuestionEditor
            key={selected.id}
            question={selected}
            onSaved={() => {
              closeDetail();
              source.reload();
            }}
            onCancel={closeDetail}
          />
        )}
        <div className="ial-footer">
          {offset > 0 && (
            <button
              className="ial-button"
              onClick={() => setOffset((value) => Math.max(0, value - pageSize))}
            >
              上一页
            </button>
          )}
          {offset + pageSize < rows.length && (
            <button className="ial-button" onClick={() => setOffset((value) => value + pageSize)}>
              下一页
            </button>
          )}
          <ButtonLink to="/library/notes?import=1">导入题目</ButtonLink>
          {(query || topic || selectedTags.length > 0 || difficulty || scope !== "all" || sort !== "default") && (
            <button
              className="ial-button"
              onClick={() => {
                setQuery("");
                setTopic("");
                setSelectedTags([]);
                setDifficulty("");
                setScope("all");
                setSort("default");
                setOffset(0);
                setExpanded(undefined);
                setSelection(undefined);
                if (searchParams.has("q")) {
                  const next = new URLSearchParams(searchParams);
                  next.delete("q");
                  setSearchParams(next, { replace: true });
                }
              }}
            >
              清除筛选
            </button>
          )}
        </div>
        {scope === "mine" && (
          <div className="ial-toolbar">
            {!selection ? (
              <button
                className="ial-button"
                onClick={() => {
                  setSelection([]);
                  setBatchNotice("");
                }}
              >
                批量编辑标签
              </button>
            ) : (
              <form
                className="ial-toolbar"
                onSubmit={(event) => {
                  event.preventDefault();
                  saveBatch();
                }}
              >
                <label>
                  为已选的 {selectedForBatch.length} 道题添加标签{" "}
                  <input
                    value={tag}
                    maxLength={80}
                    required
                    onChange={(event) => setTag(event.target.value)}
                  />
                </label>
                <button
                  className="ial-button ial-primary"
                  disabled={batch.busy || !tag.trim() || !selectedForBatch.length}
                >
                  保存标签
                </button>
                <button
                  className="ial-button"
                  type="button"
                  disabled={batch.busy}
                  onClick={() => setSelection(undefined)}
                >
                  结束选择
                </button>
              </form>
            )}
          </div>
        )}
        <QueryState error={batch.error} />
        {batchNotice && <p role="status">{batchNotice}</p>}
        {!exactCount && <small>当前最多加载 5,000 道题。请缩小搜索范围以查看其余题目。</small>}
      </section>

      {selected && expanded?.kind === "reference" && (
        <QuestionReferenceModal
          key={selected.id}
          question={selected}
          isMobile={isMobile}
          onClose={closeDetail}
        />
      )}

      {isMobile && (
        <MobileBottomSheet
          open={mobileFilterOpen}
          onClose={() => setMobileFilterOpen(false)}
          title="多维筛选与排序"
          testId="mobile-questions-filter-sheet"
          footer={
            <div className="cp-m-filter-sheet-foot">
              <button
                type="button"
                className="ial-button"
                onClick={() => {
                  setTopic("");
                  setSelectedTags([]);
                  setDifficulty("");
                  setSort("default");
                  setOffset(0);
                }}
              >
                重置
              </button>
              <button
                type="button"
                className="ial-button ial-primary"
                onClick={() => setMobileFilterOpen(false)}
              >
                {count == null ? "查看结果" : `查看 ${count} 道匹配题目${countScope}`}
              </button>
            </div>
          }
        >
          <div className="cp-m-filter-group">
            <span className="cp-m-filter-group-label">知识点能力域</span>
            <div className="cp-m-filter-pills">
              <button
                type="button"
                aria-pressed={topic === ""}
                className={`cp-m-preset-pill${topic === "" ? " is-active" : ""}`}
                onClick={() => {
                  setTopic("");
                  setOffset(0);
                }}
              >
                全部知识点
              </button>
              {[
                ...new Set([
                  ...(topic ? [topic] : []),
                  ...(source.data?.facets?.topics ?? []).map((item) => item.name),
                ]),
              ].map((value) => (
                <button
                  key={value}
                  type="button"
                  aria-pressed={topic === value}
                  className={`cp-m-preset-pill${topic === value ? " is-active" : ""}`}
                  onClick={() => {
                    setTopic(value);
                    setOffset(0);
                  }}
                >
                  {topicLabels.get(value) ?? value}
                </button>
              ))}
            </div>
          </div>

          {subTagFacets.length > 0 && (
            <div className="cp-m-filter-group">
              <span className="cp-m-filter-group-label">专题子标签（可多选）</span>
              <div className="cp-m-filter-pills">
                {subTagFacets.slice(0, 24).map((facet) => {
                  const active = selectedTags.includes(facet.name);
                  return (
                    <button
                      key={facet.name}
                      type="button"
                      aria-pressed={active}
                      className={`cp-m-preset-pill${active ? " is-active" : ""}`}
                      onClick={() => toggleFilterTag(facet.name)}
                    >
                      {facet.name} · {facet.count}
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          <div className="cp-m-filter-group">
            <span className="cp-m-filter-group-label">难度分级</span>
            <div className="cp-m-filter-pills">
              <button
                type="button"
                aria-pressed={difficulty === ""}
                className={`cp-m-preset-pill${difficulty === "" ? " is-active" : ""}`}
                onClick={() => {
                  setDifficulty("");
                  setOffset(0);
                }}
              >
                不限难度
              </button>
              {[1, 2, 3, 4, 5].map((value) => (
                <button
                  key={value}
                  type="button"
                  aria-pressed={difficulty === String(value)}
                  className={`cp-m-preset-pill cp-tabular${difficulty === String(value) ? " is-active" : ""}`}
                  onClick={() => {
                    setDifficulty(String(value));
                    setOffset(0);
                  }}
                >
                  {`L${value}`}
                </button>
              ))}
            </div>
          </div>

          <div className="cp-m-filter-group">
            <span className="cp-m-filter-group-label">排序方式</span>
            <div className="cp-m-filter-pills">
              {(
                [
                  { id: "default", label: "默认排序" },
                  { id: "new", label: "最新加入" },
                  { id: "difficulty", label: "难度从高到低" },
                ] as const
              ).map((opt) => (
                <button
                  key={opt.id}
                  type="button"
                  aria-pressed={sort === opt.id}
                  className={`cp-m-preset-pill${sort === opt.id ? " is-active" : ""}`}
                  onClick={() => {
                    setSort(opt.id);
                    setOffset(0);
                  }}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>
        </MobileBottomSheet>
      )}
      </>
      )}
    </>
  );
}
