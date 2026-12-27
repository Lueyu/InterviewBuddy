import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import { api, workspaceStorageKey, type BankData, type QuestionDetail } from "../../api/client";
import { bankSourcePresentation } from "../../lib/bankSource";
import { canonicalFormat, formatLabel, questionCaption, useCopy } from "../exam/examState";
import { UnifiedProse } from "../kit/UnifiedProse";
import InterviewNotes from "./InterviewNotes";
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

function formatRubricMarkdown(rubric: unknown): string {
  if (!rubric) return "";
  if (typeof rubric === "string") return rubric.trim();
  if (Array.isArray(rubric)) {
    return rubric
      .map((entry) => {
        if (typeof entry === "string") return `- ${entry.trim()}`;
        if (entry && typeof entry === "object") {
          const item = entry as Record<string, unknown>;
          const heading = String(item.title ?? item.criterion ?? item.name ?? "").trim();
          const detail = String(item.detail ?? item.description ?? item.expected ?? "").trim();
          const weight = item.weight ?? item.score ?? item.points;
          const weightSuffix = weight != null ? `（权重 ${weight}）` : "";
          if (heading && detail) return `- **${heading}**${weightSuffix}：${detail}`;
          if (heading) return `- **${heading}**${weightSuffix}`;
          if (detail) return `- ${detail}`;
        }
        return "";
      })
      .filter(Boolean)
      .join("\n");
  }
  if (typeof rubric === "object") {
    const obj = rubric as Record<string, unknown>;
    const parts: string[] = [];
    if (typeof obj.summary === "string" && obj.summary.trim()) {
      parts.push(obj.summary.trim());
    }
    const list = obj.points ?? obj.criteria ?? obj.items ?? obj.dimensions;
    if (Array.isArray(list)) {
      const rendered = formatRubricMarkdown(list);
      if (rendered) parts.push(rendered);
    }
    if (typeof obj.markdown === "string" && obj.markdown.trim()) {
      parts.push(obj.markdown.trim());
    }
    return parts.join("\n\n");
  }
  return "";
}

function QuestionReference({ question }: { question: Question }) {
  const answer = useRead<QuestionDetail>("/bank/" + encodeURIComponent(question.short_code));
  const rubricMarkdown = formatRubricMarkdown(answer.data?.rubric);
  return (
    <div className="ial-inset cp-question-ref">
      <QueryState {...answer} retry={answer.reload} />
      {answer.data && (
        <>
          <h3>参考讲解</h3>
          {(answer.data.answer_html || answer.data.rubric) && (
            <p role="note">已读取参考或评分要点；该题族不再用于未辅助独立复测。此记录只表示材料已提供，不证明你已阅读。</p>
          )}
          {answer.data.options?.length ? (
            <ol>
              {answer.data.options.map((value, index) => (
                <li key={index}>{value}</li>
              ))}
            </ol>
          ) : null}
          {answer.data.answer_html ? (
            <Reference html={answer.data.answer_html} />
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
  const [query, setQuery] = useState(urlQuery);
  const lastSyncRef = useRef({ key: location.key, urlQuery });
  const [topic, setTopic] = useState("");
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
  const source = useBankInventory(
    "/bank?" +
      new URLSearchParams({
        q: query.trim(),
        topic,
        scope: scope === "mine" ? "mine" : "all",
      }),
  );
  const topicLabels = useMemo(() => generatedTopicLabels(source.data?.items ?? []), [source.data?.items]);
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
                  className={`cp-m-preset-pill${topic || difficulty || sort !== "default" ? " is-active" : ""}`}
                  data-testid="mobile-questions-filter-trigger"
                  aria-expanded={mobileFilterOpen}
                  onClick={() => setMobileFilterOpen(true)}
                >
                  {`筛选${
                    [topic, difficulty, sort !== "default" ? sort : ""].filter(Boolean).length > 0
                      ? ` · ${[topic, difficulty, sort !== "default" ? sort : ""].filter(Boolean).length}`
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
                  const rawParts = [
                    practiceTopic(question),
                    question.qtype ? formatLabel(canonicalFormat(question.qtype), copy) : "",
                    bankSourcePresentation({ ...question, company: question.company ?? "" }).company,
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
        {selected && expanded?.kind === "reference" && (
          <section className="ial-open" ref={reveal} aria-label={questionCaption(selected.title)}>
            <div className="ial-toolbar">
              <h3>{questionCaption(selected.title)}</h3>
              <button className="ial-button" onClick={closeDetail}>
                关闭讲解
              </button>
            </div>
            <QuestionReference key={selected.id} question={selected} />
            <div className="ial-actions">
              <ButtonLink to={examLink(practiceTopic(selected))}>练习这个知识点</ButtonLink>
              {!selected.review_only && (
                <ButtonLink to={`/library/podcasts?questions=${selected.id}`}>制作播客</ButtonLink>
              )}
            </div>
          </section>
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
          {(query || topic || difficulty || scope !== "all" || sort !== "default") && (
            <button
              className="ial-button"
              onClick={() => {
                setQuery("");
                setTopic("");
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
