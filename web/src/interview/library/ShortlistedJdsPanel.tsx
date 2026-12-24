import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { Archive, Briefcase, Plus, RotateCcw, Search as SearchIcon } from "lucide-react";
import {
  knowledgeApi,
  notifyKnowledgeScopeChanged,
  type BenchmarkJdItem,
  type BenchmarkJdSkillHit,
  type JdCollectionState,
} from "../../api/knowledge";
import { useLocale } from "../../i18n";
import { chatLink, reveal } from "./ui";
import "./knowledge.css";

const LEVEL_LABELS_ZH: Record<string, string> = {
  junior: "校招 / 初级",
  junior_0_2: "校招 / 0-2 年",
  mid: "中级",
  mid_2_4: "中级 2-4 年",
  senior: "高级",
  senior_3_5: "社招 3-5 年",
  staff: "资深",
  staff_5_plus: "资深 5 年+",
  lead: "技术负责人",
};

const LEVEL_LABELS_EN: Record<string, string> = {
  junior: "Junior",
  junior_0_2: "0-2 yrs",
  mid: "Mid-level",
  mid_2_4: "2-4 yrs",
  senior: "Senior",
  senior_3_5: "Senior (3-5 yrs)",
  staff: "Staff",
  staff_5_plus: "Staff (5+ yrs)",
  lead: "Tech Lead",
};

export function skillHitLabel(sk: BenchmarkJdSkillHit | null | undefined): string {
  if (!sk) return "";
  if (typeof sk === "string") return sk.trim();
  return (sk.skill_name || sk.skill_key || "").trim();
}

function formatLevelBadge(raw: string | null | undefined, english: boolean): string | null {
  const clean = (raw || "").trim();
  if (!clean) return null;
  const key = clean.toLowerCase();
  const table = english ? LEVEL_LABELS_EN : LEVEL_LABELS_ZH;
  if (table[key]) return table[key];
  if (/^[a-z0-9]+_[a-z0-9_]+$/i.test(clean)) {
    return clean.replace(/_/g, " ");
  }
  return clean;
}

function formatDate(raw: string | null | undefined): string {
  if (!raw) return "";
  return String(raw).slice(0, 10);
}

function buildDisplayTitle(jd: BenchmarkJdItem): string {
  const title = (jd.title || jd.role || "目标岗位 JD").trim();
  const company = (jd.company || "").trim();
  if (!company) return title;
  if (title.toLowerCase().includes(company.toLowerCase())) return title;
  return `${company} · ${title}`;
}

export default function ShortlistedJdsPanel() {
  const english = useLocale() === "en";
  const text = (zh: string, en: string) => (english ? en : zh);

  const [items, setItems] = useState<BenchmarkJdItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [filterState, setFilterState] = useState<JdCollectionState>("SHORTLISTED");
  const [query, setQuery] = useState("");
  const [pendingId, setPendingId] = useState<number | null>(null);

  // Collapsible inline JD paste-import form
  const [importOpen, setImportOpen] = useState(false);
  const [companyInput, setCompanyInput] = useState("");
  const [roleInput, setRoleInput] = useState("");
  const [levelInput, setLevelInput] = useState("");
  const [rawTextInput, setRawTextInput] = useState("");
  const [importing, setImporting] = useState(false);
  const delayedRefreshRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const scheduleDelayedScopeRefresh = useCallback(() => {
    notifyKnowledgeScopeChanged();
    if (delayedRefreshRef.current !== null) {
      clearTimeout(delayedRefreshRef.current);
    }
    delayedRefreshRef.current = setTimeout(() => {
      delayedRefreshRef.current = null;
      notifyKnowledgeScopeChanged();
    }, 1800);
  }, []);

  useEffect(() => {
    return () => {
      if (delayedRefreshRef.current !== null) {
        clearTimeout(delayedRefreshRef.current);
      }
    };
  }, []);

  const loadJds = useCallback(async (aliveRef?: { current: boolean }) => {
    setLoadError(null);
    try {
      const res = await knowledgeApi.listJds();
      if (aliveRef && !aliveRef.current) return;
      setItems(Array.isArray(res?.items) ? res.items : []);
    } catch (e) {
      if (aliveRef && !aliveRef.current) return;
      setLoadError(e instanceof Error ? e.message : String(e));
    } finally {
      if (!aliveRef || aliveRef.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    const alive = { current: true };
    void loadJds(alive);
    return () => {
      alive.current = false;
    };
  }, [loadJds]);

  const shortlistedItems = useMemo(
    () => items.filter((item) => item.collection_state !== "ARCHIVED"),
    [items],
  );
  const archivedItems = useMemo(
    () => items.filter((item) => item.collection_state === "ARCHIVED"),
    [items],
  );

  const activePool = filterState === "SHORTLISTED" ? shortlistedItems : archivedItems;
  const filteredItems = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return activePool;
    return activePool.filter((item) => {
      const haystack = [
        item.company || "",
        item.title || "",
        item.role || "",
        item.level || "",
        ...(item.skill_hits || []).map(skillHitLabel).filter(Boolean),
      ]
        .join(" ")
        .toLowerCase();
      return haystack.includes(q);
    });
  }, [activePool, query]);

  async function handleToggleCollectionState(jd: BenchmarkJdItem, nextState: JdCollectionState) {
    if (pendingId !== null) return;
    const prevItems = items;
    setPendingId(jd.id);
    setActionError(null);
    setNotice(null);
    setItems((curr) =>
      curr.map((row) => (row.id === jd.id ? { ...row, collection_state: nextState } : row)),
    );
    try {
      const res = await knowledgeApi.updateJdCollectionState(jd.id, nextState);
      const confirmedState: JdCollectionState =
        res?.collection_state === "ARCHIVED" ? "ARCHIVED" : "SHORTLISTED";
      setItems((curr) =>
        curr.map((row) =>
          row.id === jd.id ? { ...row, collection_state: confirmedState } : row,
        ),
      );
      setNotice(
        confirmedState === "ARCHIVED"
          ? text(
              `已归档「${buildDisplayTitle(jd)}」，不再参与 AI 自动检索。`,
              `Archived "${buildDisplayTitle(jd)}" and excluded it from AI retrieval.`,
            )
          : text(
              `已恢复「${buildDisplayTitle(jd)}」为心仪收藏，正在后台同步进 AI 检索范围。`,
              `Restored "${buildDisplayTitle(jd)}" to shortlisted JDs and syncing for AI retrieval.`,
            ),
      );
      scheduleDelayedScopeRefresh();
    } catch (e) {
      setItems(prevItems);
      setActionError(e instanceof Error ? e.message : String(e));
    } finally {
      setPendingId(null);
    }
  }

  async function handleImportSubmit(event: FormEvent) {
    event.preventDefault();
    if (importing) return;
    const cleanText = rawTextInput.trim();
    if (cleanText.length < 30) {
      setActionError(
        text("岗位 JD 正文至少需要 30 个字，便于解析核心技能要求。", "Please paste at least 30 characters of the JD."),
      );
      return;
    }
    setImporting(true);
    setActionError(null);
    setNotice(null);
    try {
      const roleVal = roleInput.trim() || undefined;
      const companyVal = companyInput.trim() || undefined;
      const levelVal = levelInput.trim() || undefined;
      const res = await knowledgeApi.importJd({
        text: cleanText,
        company: companyVal,
        role: roleVal,
        title: roleVal,
        level: levelVal,
        apply: true,
      });
      if (!res || !res.id) {
        throw new Error(text("未收到 JD 解析回执，请刷新后核对。", "No JD import receipt returned."));
      }
      setCompanyInput("");
      setRoleInput("");
      setLevelInput("");
      setRawTextInput("");
      setImportOpen(false);
      setFilterState("SHORTLISTED");
      await loadJds();
      setNotice(
        text(
          `已解析并收藏「${res.title || roleVal || "新岗位 JD"}」，正在后台同步进 AI 检索范围。`,
          `Imported "${res.title || roleVal || "New JD"}" into shortlisted JDs and syncing to AI search.`,
        ),
      );
      scheduleDelayedScopeRefresh();
    } catch (e) {
      setActionError(e instanceof Error ? e.message : String(e));
    } finally {
      setImporting(false);
    }
  }

  function renderJdCard(jd: BenchmarkJdItem) {
    const isArchived = jd.collection_state === "ARCHIVED";
    const displayTitle = buildDisplayTitle(jd);
    const levelLabel = formatLevelBadge(jd.level, english);
    const dateLabel = formatDate(jd.created_at);
    const skills = Array.isArray(jd.skill_hits)
      ? jd.skill_hits.map(skillHitLabel).filter(Boolean)
      : [];
    const shownSkills = skills.slice(0, 6);
    const hiddenSkillCount = Math.max(0, skills.length - shownSkills.length);
    const isBusy = pendingId === jd.id;

    const metaParts: string[] = [];
    if (dateLabel) {
      metaParts.push(english ? `Imported ${dateLabel}` : `导入于 ${dateLabel}`);
    }
    if (skills.length > 0) {
      metaParts.push(
        english ? `${skills.length} matched skills` : `命中 ${skills.length} 项核心能力`,
      );
    }
    metaParts.push(
      isArchived
        ? text("已移出 AI 自动查证", "Excluded from AI retrieval")
        : text("已纳入 AI 检索参考", "Included in AI retrieval"),
    );

    const practicePrompt = english
      ? `Based on my shortlisted JD "${displayTitle}", compare it with my project archive and run 3 targeted interview follow-up questions.`
      : `结合我收藏的目标岗位 JD《${displayTitle}》与我的项目档案，找出核心差距并给我出 3 道针对性深挖追问。`;

    return (
      <article
        key={jd.id}
        className={`cp-jd-card${isArchived ? " is-archived" : ""}`}
        data-testid={`jd-card-${jd.id}`}
      >
        <div className="cp-jd-card-left">
          <span className={`cp-jd-icon-tile${isArchived ? " is-archived" : ""}`} aria-hidden="true">
            <Briefcase size={16} />
          </span>
          <div className="cp-jd-card-body">
            <div className="cp-jd-title-row">
              <strong className="cp-jd-title">{displayTitle}</strong>
              {levelLabel ? <span className="cp-jd-level-pill cp-tabular">{levelLabel}</span> : null}
              <span
                className={`cp-jd-status-pill ${isArchived ? "is-archived" : "is-shortlisted"}`}
                data-testid={`jd-status-${jd.id}`}
              >
                <span className="cp-jd-status-dot" aria-hidden="true" />
                {isArchived
                  ? text("已归档 · 不参与检索", "Archived · Excluded")
                  : text("心仪收藏 · 参与 AI 检索", "Shortlisted · Searchable")}
              </span>
            </div>

            {shownSkills.length > 0 ? (
              <div className="cp-jd-skills" aria-label={text("核心技能标签", "Matched skills")}>
                {shownSkills.map((sk, idx) => (
                  <span key={`${sk}-${idx}`} className="cp-jd-skill-tag">
                    {sk}
                  </span>
                ))}
                {hiddenSkillCount > 0 ? (
                  <span className="cp-jd-skill-tag is-more">+{hiddenSkillCount}</span>
                ) : null}
              </div>
            ) : null}

            <p className="cp-jd-meta">{metaParts.join(" · ")}</p>
          </div>
        </div>

        <div className="cp-jd-card-actions">
          {!isArchived ? (
            <>
              <Link
                to={chatLink("review", practicePrompt)}
                className="ial-button cp-jd-practice-link"
              >
                {text("围绕此 JD 练习 →", "Practice for JD →")}
              </Link>
              <button
                type="button"
                className="ial-button"
                data-testid={`jd-archive-btn-${jd.id}`}
                disabled={pendingId !== null}
                onClick={() => void handleToggleCollectionState(jd, "ARCHIVED")}
              >
                <Archive size={13} aria-hidden="true" />
                {isBusy ? text("处理中…", "Saving…") : text("归档", "Archive")}
              </button>
            </>
          ) : (
            <button
              type="button"
              className="ial-button cp-jd-restore-btn"
              data-testid={`jd-restore-btn-${jd.id}`}
              disabled={pendingId !== null}
              onClick={() => void handleToggleCollectionState(jd, "SHORTLISTED")}
            >
              <RotateCcw size={13} aria-hidden="true" />
              {isBusy
                ? text("恢复中…", "Restoring…")
                : text("恢复为心仪收藏", "Restore to Shortlist")}
            </button>
          )}
        </div>
      </article>
    );
  }

  return (
    <section
      className="ial-panel cp-jd-panel"
      data-testid="shortlisted-jds-panel"
      aria-label={text("收藏的目标岗位 JD", "Shortlisted Job Descriptions")}
    >
      <div className="cp-kb-head-row cp-jd-head-row">
        <div>
          <h2 className="cp-kb-heading">{text("收藏的目标岗位 JD", "Shortlisted Target JDs")}</h2>
          <p className="cp-kb-subtitle">
            {text(
              "心仪收藏会自动纳入 AI 备考与面试追问检索；不再考虑的岗位可一键归档移出。",
              "Shortlisted JDs are searched automatically during AI prep; archive roles you no longer target.",
            )}
          </p>
        </div>

        <div className="cp-jd-toolbar">
          <div
            className="cp-jd-filter-tabs"
            role="tablist"
            aria-label={text("按岗位状态筛选", "Filter JDs by state")}
          >
            <button
              type="button"
              role="tab"
              aria-selected={filterState === "SHORTLISTED"}
              data-testid="jd-filter-shortlisted"
              className={`cp-segment-tab${filterState === "SHORTLISTED" ? " is-active" : ""}`}
              onClick={() => setFilterState("SHORTLISTED")}
            >
              <span>{text("心仪收藏", "Shortlisted")}</span>
              <span className="cp-jd-tab-count cp-tabular">{shortlistedItems.length}</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={filterState === "ARCHIVED"}
              data-testid="jd-filter-archived"
              className={`cp-segment-tab${filterState === "ARCHIVED" ? " is-active" : ""}`}
              onClick={() => setFilterState("ARCHIVED")}
            >
              <span>{text("已归档", "Archived")}</span>
              <span className="cp-jd-tab-count cp-tabular">{archivedItems.length}</span>
            </button>
          </div>

          <label className="cp-jd-search-wrap">
            <SearchIcon size={13} aria-hidden="true" className="cp-jd-search-icon" />
            <input
              type="search"
              className="cp-kb-search-input cp-jd-search-input"
              aria-label={text("搜索收藏的岗位 JD", "Search target JDs")}
              placeholder={text("搜索公司、岗位或技能…", "Search company, role or skill…")}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
          </label>

          <button
            type="button"
            className="ial-button ial-primary"
            data-testid="jd-toggle-import-btn"
            aria-expanded={importOpen}
            onClick={() => {
              setActionError(null);
              setImportOpen((open) => !open);
            }}
          >
            <Plus size={14} aria-hidden="true" />
            {importOpen ? text("收起导入", "Close Form") : text("导入岗位 JD", "Import JD")}
          </button>
        </div>
      </div>

      {importOpen ? (
        <form
          className="cp-jd-import-drawer"
          data-testid="jd-import-form"
          onSubmit={(e) => void handleImportSubmit(e)}
        >
          <div className="cp-jd-import-head">
            <div>
              <strong>{text("粘贴新岗位 JD", "Paste a New Job Description")}</strong>
              <small>
                {text(
                  "自动解析核心技能标签并加入「心仪收藏」，后台同步进 AI 检索范围。",
                  "Extracts core skills automatically and adds it to your shortlisted AI search scope.",
                )}
              </small>
            </div>
            <button
              type="button"
              className="cp-jd-collapse-link"
              onClick={() => setImportOpen(false)}
            >
              {text("收起", "Collapse")}
            </button>
          </div>

          <div className="cp-jd-import-grid">
            <input
              type="text"
              className="cp-jd-input"
              aria-label={text("公司名称（选填）", "Company (optional)")}
              placeholder={text("公司名称（选填，如 字节跳动）", "Company (optional)")}
              value={companyInput}
              onChange={(e) => setCompanyInput(e.target.value)}
            />
            <input
              type="text"
              className="cp-jd-input"
              aria-label={text("岗位名称（选填）", "Role title (optional)")}
              placeholder={text("岗位名称（选填，如 AI Agent 工程师）", "Role title (optional)")}
              value={roleInput}
              onChange={(e) => setRoleInput(e.target.value)}
            />
            <input
              type="text"
              className="cp-jd-input"
              aria-label={text("职级或年限（选填）", "Level (optional)")}
              placeholder={text("职级/年限（选填，如 社招 3-5 年）", "Level / experience (optional)")}
              value={levelInput}
              onChange={(e) => setLevelInput(e.target.value)}
            />
          </div>

          <div className="cp-jd-import-foot">
            <textarea
              className="cp-jd-textarea"
              rows={3}
              aria-label={text("岗位 JD 正文", "Job description text")}
              placeholder={text(
                "在此粘贴岗位职责与任职要求正文（至少 30 字）…",
                "Paste role responsibilities and requirements (at least 30 characters)…",
              )}
              value={rawTextInput}
              onChange={(e) => setRawTextInput(e.target.value)}
            />
            <button
              type="submit"
              className="ial-button ial-primary cp-jd-submit-btn"
              data-testid="jd-import-submit-btn"
              disabled={importing}
            >
              {importing
                ? text("正在解析收藏…", "Importing…")
                : text("解析并收藏", "Parse & Shortlist")}
            </button>
          </div>
        </form>
      ) : null}

      {(loadError || actionError) ? (
        <div role="alert" className="cp-kb-error" ref={reveal}>
          <span>{actionError || loadError}</span>
          {loadError ? (
            <button
              type="button"
              className="ial-button"
              onClick={() => {
                setLoading(true);
                void loadJds();
              }}
            >
              {text("重试", "Retry")}
            </button>
          ) : null}
        </div>
      ) : null}

      {notice ? (
        <p role="status" className="cp-jd-notice" data-testid="jd-action-notice">
          {notice}
        </p>
      ) : null}

      {loading ? (
        <p role="status" className="cp-jd-empty-hint">
          {text("正在加载收藏的岗位 JD…", "Loading shortlisted JDs…")}
        </p>
      ) : filteredItems.length === 0 ? (
        <div className="cp-jd-empty" data-testid="jd-empty-state">
          {query.trim() ? (
            <p className="cp-jd-empty-hint">
              {text("没有匹配当前关键词的岗位 JD，请尝试其他搜索词。", "No matching JDs found.")}
            </p>
          ) : filterState === "SHORTLISTED" ? (
            <>
              <p className="cp-jd-empty-hint">
                {text(
                  "还没有心仪收藏的岗位 JD。粘贴 1–3 个目标岗位后，AI 对话与模拟面试会自动结合岗位要求给出针对性追问。",
                  "No shortlisted JDs yet. Paste 1–3 target JDs so AI chat and mock interviews tailor follow-ups to your target roles.",
                )}
              </p>
              {!importOpen ? (
                <button
                  type="button"
                  className="ial-button cp-jd-empty-import-btn"
                  onClick={() => setImportOpen(true)}
                >
                  <Plus size={14} aria-hidden="true" />
                  {text("粘贴导入第一份岗位 JD", "Import First JD")}
                </button>
              ) : null}
            </>
          ) : (
            <p className="cp-jd-empty-hint">
              {text(
                "暂无已归档岗位。不再考虑的 JD 可从「心仪收藏」中一键归档，移出 AI 检索范围。",
                "No archived JDs yet. Archive roles from Shortlisted to exclude them from AI retrieval.",
              )}
            </p>
          )}
        </div>
      ) : (
        <div className="cp-jd-list" data-testid="jd-card-list">
          {filteredItems.map(renderJdCard)}
        </div>
      )}

      {!loading &&
      filterState === "SHORTLISTED" &&
      !query.trim() &&
      archivedItems.length > 0 ? (
        <details className="cp-jd-archived-section" data-testid="jd-archived-tray">
          <summary className="cp-jd-archived-summary">
            <strong>
              {english
                ? `Archived roles (${archivedItems.length})`
                : `已归档岗位（${archivedItems.length}）`}
            </strong>
            <span>
              {text(
                "· 归档后立即移出 AI 检索范围，可随时一键恢复",
                "· Excluded from AI retrieval, restore any time",
              )}
            </span>
          </summary>
          <div className="cp-jd-list cp-jd-archived-list">
            {archivedItems.map(renderJdCard)}
          </div>
        </details>
      ) : null}
    </section>
  );
}
