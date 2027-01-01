import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { masteryStatusLabel } from "../../api/curriculum";
import { usePackCapabilities } from "../packCapabilities";
import { CurriculumImportModal } from "./CurriculumImportModal";
import KnowledgeBaseWorkspace from "./KnowledgeBaseWorkspace";
import { KnowledgeScopeSummaryBar } from "./KnowledgeScopeSummaryBar";
import { MaterialsCurriculumPanel } from "./MaterialsCurriculumPanel";
import Podcasts from "./Podcasts";
import { Projects } from "./ProjectsPanel";
import ShortlistedJdsPanel from "./ShortlistedJdsPanel";
import { NoteEditor, type StudyNoteSummary } from "./StudyNotesPanel";
import {
  ButtonLink,
  chatLink,
  dateText,
  QueryState,
  Row,
  Search,
  type Items,
  usePanelOrigin,
  useRead,
} from "./ui";

export type MaterialsTab = "curriculum" | "docs" | "projects" | "jds" | "notes" | "podcasts";

function resolveMaterialsTabFromParams(
  params: URLSearchParams,
  initialTab: MaterialsTab,
): MaterialsTab {
  const raw = params.get("tab");
  if (
    raw === "curriculum" ||
    raw === "docs" ||
    raw === "projects" ||
    raw === "jds" ||
    raw === "notes" ||
    raw === "podcasts"
  ) {
    return raw;
  }
  if (params.has("episode") || params.has("questions")) return "podcasts";
  if (params.has("doc")) return "docs";
  if (params.has("note")) return "notes";
  return initialTab;
}

export function Materials({ initialTab = "notes" }: { initialTab?: MaterialsTab }) {
  const [params, setParams] = useSearchParams();
  const [tab, setTab] = useState<MaterialsTab>(() =>
    resolveMaterialsTabFromParams(params, initialTab),
  );
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState("recent");
  const [noteKindFilter, setNoteKindFilter] = useState<"all" | "curriculum" | "session_note">("all");
  const [importModalOpen, setImportModalOpen] = useState(false);
  const noteParam = params.get("note");
  const parsedNoteId =
    noteParam && /^\d+$/.test(noteParam) ? Number.parseInt(noteParam, 10) : undefined;
  const opened = parsedNoteId;
  const { origin, restore } = usePanelOrigin();

  const urlTabParam = params.get("tab");
  const urlHasDoc = params.has("doc");
  const urlRequestsPodcasts =
    urlTabParam === "podcasts" || params.has("episode") || params.has("questions");

  useEffect(() => {
    if (
      urlTabParam === "curriculum" ||
      urlTabParam === "docs" ||
      urlTabParam === "projects" ||
      urlTabParam === "jds" ||
      urlTabParam === "notes" ||
      urlTabParam === "podcasts"
    ) {
      setTab(urlTabParam);
    } else if (urlRequestsPodcasts) {
      setTab("podcasts");
    } else if (urlHasDoc) {
      setTab("docs");
    } else if (parsedNoteId !== undefined) {
      setTab("notes");
    } else {
      setTab(initialTab);
    }
  }, [urlTabParam, urlRequestsPodcasts, urlHasDoc, parsedNoteId, initialTab]);

  function setOpened(id?: number) {
    const updated = new URLSearchParams(params);
    if (id) updated.set("note", String(id));
    else updated.delete("note");
    setParams(updated, { replace: true });
  }

  const noteSearchParams = new URLSearchParams({ q: query.trim() });
  if (noteKindFilter !== "all") noteSearchParams.set("kind", noteKindFilter);
  const resource = useRead<Items<StudyNoteSummary>>(
    tab === "notes" ? "/study/notes?" + noteSearchParams.toString() : null,
  );
  const notes = [...(resource.data?.items ?? [])];
  if (sort === "name") notes.sort((a, b) => a.title.localeCompare(b.title, "zh-CN"));

  function selectTab(next: MaterialsTab) {
    setTab(next);
    const updated = new URLSearchParams(params);
    if (next !== "notes") updated.delete("note");
    if (next !== "docs") updated.delete("doc");
    updated.set("tab", next);
    setParams(updated, { replace: true });
  }

  const activeScopeAsset =
    tab === "docs"
      ? "docs"
      : tab === "projects"
        ? "projects"
        : tab === "jds"
          ? "jds"
          : tab === "notes"
            ? "notes"
            : undefined;
  const materialCaps = usePackCapabilities();
  const consultingMaterials = materialCaps.isConsulting;
  const tabsRef = useRef<HTMLDivElement | null>(null);
  const [tabFade, setTabFade] = useState<{ left: boolean; right: boolean }>({
    left: false,
    right: false,
  });

  const updateTabFade = useCallback(() => {
    const el = tabsRef.current;
    if (!el) return;
    const maxScroll = el.scrollWidth - el.clientWidth;
    const nextLeft = maxScroll > 2 && el.scrollLeft > 2;
    const nextRight = maxScroll > 2 && el.scrollLeft < maxScroll - 2;
    setTabFade((prev) =>
      prev.left === nextLeft && prev.right === nextRight
        ? prev
        : { left: nextLeft, right: nextRight },
    );
  }, []);

  useEffect(() => {
    let cancelled = false;
    updateTabFade();
    const el = tabsRef.current;
    if (!el) return;
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(updateTabFade) : null;
    ro?.observe(el);
    window.addEventListener("resize", updateTabFade);
    if (typeof document !== "undefined" && document.fonts?.ready) {
      void document.fonts.ready.then(() => {
        if (!cancelled) updateTabFade();
      });
    }
    return () => {
      cancelled = true;
      ro?.disconnect();
      window.removeEventListener("resize", updateTabFade);
    };
  }, [updateTabFade, consultingMaterials]);

  const tabStripClass = `cp-materials-tabs${tabFade.left ? " has-scroll-left" : ""}${tabFade.right ? " has-scroll-right" : ""}`;

  return (
    <>
      <div className="cp-subhub-head" data-testid="materials-hub-header">
        <div className="cp-subhub-head-left">
          <h1>{consultingMaterials ? "商业资料" : "资料库"}</h1>
          <div
            ref={tabsRef}
            onScroll={updateTabFade}
            className={tabStripClass}
            role="tablist"
            aria-label="资料库视图切换"
          >
            <button
              type="button"
              role="tab"
              aria-selected={tab === "curriculum"}
              data-testid="materials-tab-curriculum"
              className={`cp-segment-tab${tab === "curriculum" ? " is-active" : ""}`}
              onClick={() => selectTab("curriculum")}
            >
              {consultingMaterials ? "商业精讲" : "系统精讲"}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "docs"}
              data-testid="materials-tab-docs"
              className={`cp-segment-tab${tab === "docs" ? " is-active" : ""}`}
              onClick={() => selectTab("docs")}
            >
              {consultingMaterials ? "商业文档" : "参考文档"}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "projects"}
              data-testid="materials-tab-projects"
              className={`cp-segment-tab${tab === "projects" ? " is-active" : ""}`}
              onClick={() => selectTab("projects")}
            >
              {consultingMaterials ? "商业案例与项目" : "项目档案"}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "jds"}
              data-testid="materials-tab-jds"
              className={`cp-segment-tab${tab === "jds" ? " is-active" : ""}`}
              onClick={() => selectTab("jds")}
            >
              {consultingMaterials ? "岗位 JD" : "收藏 JD"}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "notes"}
              data-testid="materials-tab-notes"
              className={`cp-segment-tab${tab === "notes" ? " is-active" : ""}`}
              onClick={() => selectTab("notes")}
            >
              {consultingMaterials ? "复盘笔记" : "复习笔记"}
            </button>
          </div>
        </div>
      </div>

      {tab !== "curriculum" && (
        <KnowledgeScopeSummaryBar
          activeAsset={activeScopeAsset}
          onSelectAsset={(asset) => {
            if (asset === "docs" || asset === "projects" || asset === "jds" || asset === "notes") {
              selectTab(asset);
            }
          }}
        />
      )}

      {tab === "curriculum" ? (
        <MaterialsCurriculumPanel />
      ) : tab === "docs" ? (
        <KnowledgeBaseWorkspace />
      ) : tab === "projects" ? (
        <Projects embedded />
      ) : tab === "jds" ? (
        <ShortlistedJdsPanel />
      ) : tab === "podcasts" ? (
        <Podcasts />
      ) : (
        <section className="ial-panel cp-notes-panel">
          <div className="ial-toolbar cp-notes-toolbar">
            <div className="cp-notes-kind-pills" role="tablist" aria-label="笔记类型筛选">
              <button
                type="button"
                role="tab"
                aria-selected={noteKindFilter === "all"}
                data-testid="notes-filter-all"
                className={`cp-notes-kind-pill${noteKindFilter === "all" ? " is-active" : ""}`}
                onClick={() => setNoteKindFilter("all")}
              >
                全部
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={noteKindFilter === "curriculum"}
                data-testid="notes-filter-curriculum"
                className={`cp-notes-kind-pill${noteKindFilter === "curriculum" ? " is-active" : ""}`}
                onClick={() => setNoteKindFilter("curriculum")}
              >
                {consultingMaterials ? "商业精讲" : "系统精讲"}
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={noteKindFilter === "session_note"}
                data-testid="notes-filter-session"
                className={`cp-notes-kind-pill${noteKindFilter === "session_note" ? " is-active" : ""}`}
                onClick={() => setNoteKindFilter("session_note")}
              >
                个人笔记
              </button>
            </div>
            <Search value={query} onChange={setQuery} placeholder="搜索笔记或精讲" />
            <select
              aria-label="笔记排序"
              value={sort}
              onChange={(event) => setSort(event.target.value)}
            >
              <option value="recent">最近更新</option>
              <option value="name">按笔记名称</option>
            </select>
            <span className="ial-spacer" />
            <button
              type="button"
              className="ial-button ial-primary"
              data-testid="open-curriculum-import-btn"
              onClick={() => setImportModalOpen(true)}
            >
              + 导入精讲 (JSON / HTML)
            </button>
            <ButtonLink to={chatLink("review", query.trim())}>
              开始学习
            </ButtonLink>
          </div>
          <QueryState
            {...resource}
            retry={resource.reload}
            empty={resource.data && !notes.length ? "没有符合条件的学习笔记或课程精讲。" : undefined}
          />
          <ul className="ial-list">
            {notes.map((note) => {
              const isCurriculum = note.kind === "curriculum";
              const studyHref = note.last_study_session_id
                ? `/chat/${note.last_study_session_id}?study_note=${note.id}&tab=read`
                : `/chat?study_note=${note.id}&tab=read`;
              const subtitle = isCurriculum
                ? [
                    note.order_no != null ? `第 ${note.order_no} 讲` : (consultingMaterials ? "商业精讲" : "系统精讲"),
                    masteryStatusLabel(note.mastery_status, false),
                    note.has_personal_notes ? "含个人批注" : null,
                  ]
                    .filter(Boolean)
                    .join(" · ")
                : "复习笔记";
              return (
                <Row
                  icon="materials"
                  key={note.id}
                  title={note.title}
                  subtitle={subtitle}
                  status={dateText(note.updated_at)}
                  onActivate={(el) => {
                    origin.current = el ?? null;
                    setOpened(opened === note.id ? undefined : note.id);
                  }}
                >
                  {isCurriculum ? (
                    <Link
                      to={studyHref}
                      className="ial-button ial-primary"
                      data-testid={`open-curriculum-study-${note.id}`}
                    >
                      进入精读 →
                    </Link>
                  ) : null}
                  <button
                    className="ial-button"
                    aria-expanded={opened === note.id}
                    onClick={(event) => {
                      origin.current = event?.currentTarget;
                      setOpened(opened === note.id ? undefined : note.id);
                    }}
                  >
                    {opened === note.id ? "收起笔记" : "打开笔记"}
                  </button>
                </Row>
              );
            })}
          </ul>
          {opened !== undefined && (
            <NoteEditor
              id={opened}
              key={opened}
              onSaved={resource.reload}
              onClose={() => {
                setOpened(undefined);
                restore();
              }}
            />
          )}
          <CurriculumImportModal
            open={importModalOpen}
            onClose={() => setImportModalOpen(false)}
            onImported={() => {
              resource.reload();
              window.dispatchEvent(new Event("interview-context-changed"));
            }}
          />
        </section>
      )}
    </>
  );
}
