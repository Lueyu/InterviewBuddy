import { useCallback, useEffect, useId, useState } from "react";
import { Link } from "react-router-dom";
import { BookOpen, Briefcase, FileText, FolderKanban, PenLine } from "lucide-react";
import {
  knowledgeApi,
  subscribeKnowledgeScopeChanged,
  type KnowledgeSummaryCounts,
} from "../../api/knowledge";
import { useLocale } from "../../i18n";
import { usePackCapabilities } from "../packCapabilities";
import "./knowledge.css";

type KnowledgeScopeAssetKey = "docs" | "notes" | "projects" | "jds" | "questions";

export interface KnowledgeScopeSummaryBarProps {
  variant?: "library" | "popover";
  activeAsset?: KnowledgeScopeAssetKey;
  onSelectAsset?: (asset: KnowledgeScopeAssetKey) => void;
  onNavigate?: () => void;
}

interface ScopeAssetMeta {
  key: KnowledgeScopeAssetKey;
  kindKey: keyof KnowledgeSummaryCounts;
  labelZh: string;
  labelEn: string;
  consultingZh: string;
  consultingEn: string;
  unitZh: string;
  unitEn: string;
  to: string;
  toneClass: string;
  Icon: typeof FileText;
}

const SCOPE_ASSETS: ScopeAssetMeta[] = [
  {
    key: "docs",
    kindKey: "uploaded_file",
    labelZh: "参考文档",
    labelEn: "Reference Docs",
    consultingZh: "商业文档",
    consultingEn: "Business Docs",
    unitZh: "篇",
    unitEn: "docs",
    to: "/library/materials?tab=docs",
    toneClass: "is-accent",
    Icon: FileText,
  },
  {
    key: "notes",
    kindKey: "library_note",
    labelZh: "复习笔记",
    labelEn: "Study Notes",
    consultingZh: "复盘笔记",
    consultingEn: "Review Notes",
    unitZh: "篇",
    unitEn: "notes",
    to: "/library/materials?tab=notes",
    toneClass: "is-amber",
    Icon: PenLine,
  },
  {
    key: "projects",
    kindKey: "project_dossier",
    labelZh: "项目档案",
    labelEn: "Projects",
    consultingZh: "商业案例",
    consultingEn: "Business Cases",
    unitZh: "项",
    unitEn: "items",
    to: "/library/projects",
    toneClass: "is-mint",
    Icon: FolderKanban,
  },
  {
    key: "jds",
    kindKey: "jd_source",
    labelZh: "收藏 JD",
    labelEn: "Shortlisted JDs",
    consultingZh: "岗位 JD",
    consultingEn: "Target JDs",
    unitZh: "份",
    unitEn: "JDs",
    to: "/library/materials?tab=jds",
    toneClass: "is-accent",
    Icon: Briefcase,
  },
  {
    key: "questions",
    kindKey: "library_question",
    labelZh: "私题库",
    labelEn: "Question Bank",
    consultingZh: "案例题库",
    consultingEn: "Case Bank",
    unitZh: "题",
    unitEn: "items",
    to: "/library/questions",
    toneClass: "is-neutral",
    Icon: BookOpen,
  },
];

function isValidCounts(value: unknown): value is KnowledgeSummaryCounts {
  if (!value || typeof value !== "object") return false;
  const obj = value as Record<string, unknown>;
  return (
    typeof obj.uploaded_file === "number" &&
    typeof obj.library_note === "number" &&
    typeof obj.project_dossier === "number" &&
    typeof obj.jd_source === "number" &&
    typeof obj.library_question === "number"
  );
}

export function KnowledgeScopeSummaryBar({
  variant = "library",
  activeAsset,
  onSelectAsset,
  onNavigate,
}: KnowledgeScopeSummaryBarProps) {
  const english = useLocale() === "en";
  const text = (zh: string, en: string) => (english ? en : zh);
  const caps = usePackCapabilities();
  const consulting = caps.isConsulting;
  const scopeGridId = useId();

  const [counts, setCounts] = useState<KnowledgeSummaryCounts | null>(null);
  const [totalReady, setTotalReady] = useState<number | null>(null);
  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");
  const [mobileExpanded, setMobileExpanded] = useState(false);

  const loadSummary = useCallback(async (aliveRef?: { current: boolean }) => {
    try {
      const res = await knowledgeApi.getSummary();
      if (aliveRef && !aliveRef.current) return;
      if (!res || !isValidCounts(res.counts_by_kind)) {
        setCounts(null);
        setTotalReady(null);
        setStatus("error");
        return;
      }
      setCounts(res.counts_by_kind);
      setTotalReady(
        typeof res.total_ready === "number"
          ? res.total_ready
          : res.counts_by_kind.uploaded_file +
              res.counts_by_kind.library_note +
              res.counts_by_kind.project_dossier +
              res.counts_by_kind.jd_source +
              res.counts_by_kind.library_question +
              (res.counts_by_kind.library_interview_set ?? 0),
      );
      setStatus("ready");
    } catch {
      if (aliveRef && !aliveRef.current) return;
      setCounts(null);
      setTotalReady(null);
      setStatus("error");
    }
  }, []);

  useEffect(() => {
    const alive = { current: true };
    void loadSummary(alive);
    const unsubscribe = subscribeKnowledgeScopeChanged(() => {
      void loadSummary(alive);
    });
    return () => {
      alive.current = false;
      unsubscribe();
    };
  }, [loadSummary]);

  const interviewSetsCount = counts?.library_interview_set ?? 0;

  if (variant === "popover") {
    return (
      <div
        className="cp-kb-scope-popover"
        data-testid="chat-knowledge-scope-bar"
        aria-label={text("AI 自动查证范围", "AI Auto-Retrieval Scope")}
      >
        <div className="cp-kb-scope-pop-head">
          <div className="cp-kb-scope-pop-title">
            <span className="cp-kb-scope-dot" aria-hidden="true" />
            <strong>{text("AI 自动查证范围（无需手动 @）", "AI Auto-Search Scope (No @ Needed)")}</strong>
            {status === "ready" && totalReady !== null ? (
              <span className="cp-kb-scope-pop-total cp-tabular">
                {english ? `${totalReady} ready` : `共 ${totalReady} 份`}
              </span>
            ) : null}
          </div>
          <Link
            to="/library/materials?tab=docs"
            className="cp-kb-scope-manage-link"
            data-testid="chat-scope-manage-link"
            onClick={onNavigate}
          >
            {text("管理资料库 →", "Manage Library →")}
          </Link>
        </div>

        <div className="cp-kb-scope-pop-grid">
          {SCOPE_ASSETS.map(({ key, kindKey, labelZh, labelEn, consultingZh, consultingEn, to, Icon }) => {
            const countVal = counts ? counts[kindKey] : null;
            return (
              <Link
                key={key}
                to={to}
                className="cp-kb-scope-pop-chip"
                data-testid={`chat-scope-pill-${key}`}
                onClick={onNavigate}
              >
                <span className="cp-kb-scope-pop-chip-left">
                  <Icon size={13} aria-hidden="true" />
                  <span>{consulting ? text(consultingZh, consultingEn) : text(labelZh, labelEn)}</span>
                </span>
                <span className="cp-kb-scope-pop-chip-count cp-tabular">
                  {countVal !== null ? countVal : "—"}
                </span>
              </Link>
            );
          })}
        </div>
      </div>
    );
  }

  const totalBadgeLabel =
    status === "loading"
      ? text("正在同步范围…", "Syncing scope…")
      : status === "ready" && totalReady !== null
        ? interviewSetsCount > 0
          ? english
            ? `${totalReady} ready (incl. ${interviewSetsCount} sets)`
            : `共 ${totalReady} 份已就绪（含 ${interviewSetsCount} 份面经）`
          : english
            ? `${totalReady} ready`
            : `共 ${totalReady} 份已就绪`
        : text("范围统计暂不可用", "Scope summary unavailable");

  return (
    <section
      className={`ial-panel cp-kb-scope-bar${mobileExpanded ? " is-expanded" : ""}`}
      data-testid="knowledge-scope-summary-bar"
      aria-label={text("AI 对话可直接查证的私有资料", "Private materials searchable by AI")}
    >
      <div className="cp-kb-scope-head">
        <div className="cp-kb-scope-title-group">
          <span
            className={`cp-kb-scope-dot${status === "error" ? " is-muted" : ""}`}
            aria-hidden="true"
          />
          <strong className="cp-kb-scope-title">
            <span className="cp-kb-scope-title-desktop">
              {text("AI 对话可直接查证的私有资料", "Private Materials AI Can Cite Automatically")}
            </span>
            <span className="cp-kb-scope-title-mobile">
              {text("AI 自动检索", "AI Search")}
            </span>
          </strong>
          <span
            className={`cp-kb-scope-total-pill cp-tabular${status === "error" ? " is-muted" : ""}`}
            data-testid="knowledge-scope-total"
          >
            {totalBadgeLabel}
          </span>
          <span className="cp-kb-scope-hint">
            {text(
              "提问与模拟面试会自动检索，无需手动 @",
              "Searched automatically in chat & mocks without @ mentions",
            )}
          </span>
        </div>

        <div className="cp-kb-scope-head-actions">
          <button
            type="button"
            className="cp-kb-scope-mobile-toggle"
            data-testid="knowledge-scope-mobile-toggle"
            aria-expanded={mobileExpanded}
            aria-controls={scopeGridId}
            onClick={() => setMobileExpanded((prev) => !prev)}
          >
            {mobileExpanded ? text("收起明细", "Hide") : text("展开明细", "Details")}
          </button>
          {status === "error" && (
            <button
              type="button"
              className="ial-button cp-kb-scope-retry-btn"
              onClick={() => {
                setStatus("loading");
                void loadSummary();
              }}
            >
              {text("重试", "Retry")}
            </button>
          )}
          <Link to="/settings?tab=models" className="cp-kb-scope-manage-link">
            {text("搜索增强设置 →", "Retrieval Settings →")}
          </Link>
        </div>
      </div>

      <div id={scopeGridId} className="cp-kb-scope-grid">
        {SCOPE_ASSETS.map(({ key, kindKey, labelZh, labelEn, consultingZh, consultingEn, unitZh, unitEn, to, toneClass, Icon }) => {
          const isActive = activeAsset === key;
          const countVal = counts ? counts[kindKey] : null;
          const countDisplay =
            countVal !== null
              ? english
                ? `${countVal} ${unitEn}`
                : `${countVal} ${unitZh}`
              : "—";
          const canSelectInPlace =
            Boolean(onSelectAsset) && (key === "docs" || key === "notes" || key === "jds");

          const inner = (
            <>
              <span className={`cp-kb-scope-icon ${toneClass}`} aria-hidden="true">
                <Icon size={15} />
              </span>
              <span className="cp-kb-scope-tile-meta">
                <span className="cp-kb-scope-tile-label">
                  {consulting ? text(consultingZh, consultingEn) : text(labelZh, labelEn)}
                </span>
                <strong className="cp-kb-scope-tile-count cp-tabular">{countDisplay}</strong>
              </span>
            </>
          );

          if (canSelectInPlace) {
            return (
              <button
                key={key}
                type="button"
                className={`cp-kb-scope-tile${isActive ? " is-active" : ""}`}
                data-testid={`knowledge-scope-tile-${key}`}
                aria-current={isActive ? "page" : undefined}
                onClick={() => onSelectAsset?.(key)}
              >
                {inner}
              </button>
            );
          }

          return (
            <Link
              key={key}
              to={to}
              className={`cp-kb-scope-tile${isActive ? " is-active" : ""}`}
              data-testid={`knowledge-scope-tile-${key}`}
              aria-current={isActive ? "page" : undefined}
              onClick={onNavigate}
            >
              {inner}
            </Link>
          );
        })}
      </div>
    </section>
  );
}

