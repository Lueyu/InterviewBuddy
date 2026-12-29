import { useEffect, useState, type MutableRefObject, type RefObject } from "react";
import { Link } from "react-router-dom";
import {
  BookOpen,
  Briefcase,
  Calendar,
  Check,
  ClipboardCheck,
  Flame,
  FolderGit2,
  GraduationCap,
  Mic,
  Network,
  Sparkles,
  Stethoscope,
  Target,
  X,
} from "lucide-react";
import { curriculumApi } from "../../api/curriculum";
import { useLocale, useT } from "../../i18n";
import { Icon as KitIcon } from "../kit/Icon";
import type { BuiltinSkillIconKey, BuiltinSkillSpec } from "./builtinSkills";
import type { Role, roles } from "./model";
import { usePopoverPlacement } from "./usePopoverPlacement";
import "./composerPopovers.css";

export function SkillIcon({
  icon,
  size = 15,
  className,
}: {
  icon: BuiltinSkillIconKey;
  size?: number;
  className?: string;
}) {
  const common = { "aria-hidden": true as const, size, strokeWidth: 1.6, className };
  switch (icon) {
    case "mic":
      return <Mic {...common} />;
    case "flame":
      return <Flame {...common} />;
    case "clipboard-check":
      return <ClipboardCheck {...common} />;
    case "network":
      return <Network {...common} />;
    case "sparkles":
      return <Sparkles {...common} />;
    case "graduation-cap":
      return <GraduationCap {...common} />;
    case "stethoscope":
      return <Stethoscope {...common} />;
    case "target":
      return <Target {...common} />;
    case "calendar":
      return <Calendar {...common} />;
    case "folder-git":
      return <FolderGit2 {...common} />;
    case "briefcase":
      return <Briefcase {...common} />;
    case "book-open":
      return <BookOpen {...common} />;
    default:
      return <Sparkles {...common} />;
  }
}

export interface StudySummonRequest {
  tab?: "read" | "srs";
  srsFilter?: "due" | "weak" | "lesson";
}

export interface SkillLauncherPopoverProps {
  open: boolean;
  query: string;
  skills: readonly BuiltinSkillSpec[];
  selectedSkillIds?: ReadonlySet<string>;
  matchingRoles?: ReadonlyArray<(typeof roles)[number]>;
  activeIndex: number;
  onActiveIndexChange: (index: number) => void;
  onSelectSkill: (skill: BuiltinSkillSpec) => void;
  onClearAllSkills?: () => void;
  onSelectRole?: (role: Role) => void;
  onOpenStudyPane?: (opts?: StudySummonRequest) => void;
  showStudySummon?: boolean;
  onClose: () => void;
  disabled?: boolean;
  popoverRef?: RefObject<HTMLElement>;
  anchorRef?: RefObject<HTMLElement | null>;
  optionRefs?: MutableRefObject<Array<HTMLButtonElement | null>>;
}

export function SkillLauncherPopover({
  open,
  query,
  skills,
  selectedSkillIds,
  matchingRoles = [],
  activeIndex,
  onActiveIndexChange,
  onSelectSkill,
  onClearAllSkills,
  onSelectRole,
  onOpenStudyPane,
  showStudySummon = true,
  onClose,
  disabled = false,
  popoverRef,
  anchorRef,
  optionRefs,
}: SkillLauncherPopoverProps) {
  const t = useT();
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);
  const { placement, maxHeight } = usePopoverPlacement(open, anchorRef);

  const [studyMeta, setStudyMeta] = useState<{
    total: number;
    mastered: number;
    due: number;
  } | null>(null);

  const studyMatchesQuery =
    showStudySummon &&
    Boolean(onOpenStudyPane) &&
    (!query ||
      "study".startsWith(query) ||
      "curriculum".startsWith(query) ||
      "精讲".includes(query) ||
      "抽查".includes(query));

  useEffect(() => {
    if (!open || !studyMatchesQuery) return;
    let cancelled = false;
    void Promise.all([
      curriculumApi.listLessons().catch(() => null),
      typeof curriculumApi.getProgress === "function"
        ? curriculumApi.getProgress().catch(() => null)
        : Promise.resolve(null),
    ]).then(([listRes, progRes]) => {
      if (cancelled) return;
      const total = progRes?.summary?.total_lessons ?? listRes?.items?.length ?? 0;
      const mastered =
        progRes?.summary?.mastered_lessons ??
        (listRes?.items ?? []).filter((l) => l.mastery_status === "MASTERED").length;
      const due = progRes?.summary?.due_cards ?? listRes?.total_due_cards ?? 0;
      setStudyMeta({ total, mastered, due });
    });
    return () => {
      cancelled = true;
    };
  }, [open, studyMatchesQuery]);

  if (!open) return null;

  const totalCount = skills.length + matchingRoles.length + (studyMatchesQuery ? 1 : 0);
  const safeIndex = totalCount > 0 ? Math.min(activeIndex, totalCount - 1) : 0;
  const selectedCount = selectedSkillIds?.size ?? 0;
  let cursor = 0;

  const studySubtitle =
    studyMeta && studyMeta.total > 0
      ? studyMeta.due > 0
        ? label(
            `${studyMeta.mastered}/${studyMeta.total} 讲 · ${studyMeta.due} 张待抽查 · 零延迟滑出`,
            `${studyMeta.mastered}/${studyMeta.total} lessons · ${studyMeta.due} due · Instant pane`,
          )
        : label(
            `${studyMeta.mastered}/${studyMeta.total} 讲 · 即刻打开右侧精读分屏`,
            `${studyMeta.mastered}/${studyMeta.total} lessons · Instant split reader`,
          )
      : label("即刻打开右侧精读分屏与抽查卡片", "Open split curriculum reader & SRS cards");

  const primarySkills = skills.filter(
    (s) => s.category !== "authoring" && s.category !== "workspace",
  );
  const authoringSkills = skills.filter((s) => s.category === "authoring");
  const workspaceSkills = skills.filter((s) => s.category === "workspace");

  const renderSkillRow = (skill: BuiltinSkillSpec) => {
    const idx = cursor++;
    const isHighlighted = idx === safeIndex;
    const isSelected = Boolean(selectedSkillIds?.has(skill.id));
    const isWorkspace = skill.category === "workspace";
    return (
      <button
        ref={(el) => {
          if (optionRefs) optionRefs.current[idx] = el;
        }}
        key={skill.id}
        type="button"
        role="option"
        aria-selected={isHighlighted}
        data-selected={isSelected ? "true" : "false"}
        className={`cp-pop-row${isHighlighted ? " is-active" : ""}${isSelected ? " is-selected" : ""}${isWorkspace ? " is-workspace-skill" : ""}`}
        data-testid={`composer-tool-${skill.id}`}
        data-skill-id={skill.id}
        disabled={disabled}
        onMouseEnter={() => onActiveIndexChange(idx)}
        onClick={() => onSelectSkill(skill)}
      >
        <span className="cp-pop-row-icon" aria-hidden="true">
          <SkillIcon icon={skill.icon} size={15} />
        </span>
        <span className="cp-pop-row-copy">
          <strong>{label(skill.titleZh, skill.titleEn)}</strong>
          <small>
            {isWorkspace && (
              <span className="cp-pop-ws-mobile-cmd">{skill.command} · </span>
            )}
            {label(skill.descriptionZh, skill.descriptionEn)}
          </small>
        </span>
        {isSelected && (
          <span className="cp-pop-check" aria-hidden="true">
            <Check size={14} strokeWidth={2.3} />
          </span>
        )}
        {isWorkspace ? (
          <span className="cp-pop-ws-tag">{label("自定义", "Custom")}</span>
        ) : (
          <code className="cp-pop-cmd">{skill.command}</code>
        )}
      </button>
    );
  };

  return (
    <>
      <div className="cp-pop-backdrop" aria-hidden="true" onClick={onClose} />
      <section
        ref={popoverRef}
        className="ia-chat-palette ia-minimal-popover cp-skill-popover cp-pop-shell is-skill"
        data-placement={placement}
        style={{ ["--cp-pop-max-h" as string]: `${maxHeight}px` }}
        aria-label={label("内置面试技能与斜杠命令", "Built-in interview skills & slash commands")}
        data-testid="composer-trigger-popover"
      >
        <span className="cp-pop-handle" aria-hidden="true" />

        <header className="cp-pop-head">
          <div className="cp-pop-title-group">
            <h3>{label("面试技能", "Interview Skills")}</h3>
            <span className="cp-pop-subtitle cp-tabular">
              {selectedCount > 0
                ? label(`已选 ${selectedCount} 项`, `${selectedCount} selected`)
                : label("支持多选", "Multi-select")}
            </span>
          </div>
          <div className="cp-pop-head-right">
            {selectedCount > 0 && onClearAllSkills && (
              <button
                type="button"
                className="cp-pop-head-btn"
                data-testid="skill-popover-clear-all"
                onClick={onClearAllSkills}
              >
                {label("清空", "Clear")}
              </button>
            )}
            {selectedCount > 0 && (
              <button
                type="button"
                className="cp-pop-head-btn is-primary"
                data-testid="skill-popover-done"
                onClick={onClose}
              >
                {label("完成", "Done")}
              </button>
            )}
            <button
              type="button"
              className="cp-pop-close-btn"
              onClick={onClose}
              aria-label={t("interview.palette.close")}
            >
              <X size={14} aria-hidden="true" />
            </button>
          </div>
        </header>

        <div
          className="cp-pop-scroll"
          role="listbox"
          aria-multiselectable="true"
          aria-label={label("内置技能列表", "Built-in skill options")}
        >
          <div className="cp-pop-item-list">
            {primarySkills.map(renderSkillRow)}

            {authoringSkills.length > 0 && (
              <>
                {primarySkills.length > 0 && <div className="cp-pop-divider" />}
                <div className="cp-pop-section-head">
                  <span>{label("沉淀与定制", "Learn & Author")}</span>
                </div>
                {authoringSkills.map(renderSkillRow)}
              </>
            )}

            {workspaceSkills.length > 0 && (
              <>
                {(primarySkills.length > 0 || authoringSkills.length > 0) && (
                  <div className="cp-pop-divider" />
                )}
                <div className="cp-pop-section-head" data-testid="skill-popover-workspace-head">
                  <span>
                    {label(
                      `工作区自定义技能 · ${workspaceSkills.length}`,
                      `Workspace Custom Skills · ${workspaceSkills.length}`,
                    )}
                  </span>
                  <Link
                    to="/settings?tab=agent"
                    className="cp-pop-section-link"
                    data-testid="skill-popover-manage-link"
                    onClick={onClose}
                  >
                    {label("管理 ›", "Manage ›")}
                  </Link>
                </div>
                {workspaceSkills.map(renderSkillRow)}
              </>
            )}

            {matchingRoles.map((item) => {
              const idx = cursor++;
              const isHighlighted = idx === safeIndex;
              return (
                <button
                  ref={(el) => {
                    if (optionRefs) optionRefs.current[idx] = el;
                  }}
                  key={`role:${item.id}`}
                  type="button"
                  role="option"
                  aria-selected={isHighlighted}
                  className={`cp-pop-row${isHighlighted ? " is-active" : ""}`}
                  data-testid={`composer-role-${item.id}`}
                  disabled={disabled}
                  onMouseEnter={() => onActiveIndexChange(idx)}
                  onClick={() => onSelectRole?.(item.id)}
                >
                  <span className="cp-pop-row-icon" aria-hidden="true">
                    <KitIcon name="user" size={14} />
                  </span>
                  <span className="cp-pop-row-copy">
                    <strong>{t("interview.role." + item.id)}</strong>
                    <small>{t("interview.role." + item.id + ".detail")}</small>
                  </span>
                  <code className="cp-pop-cmd">/{item.id}</code>
                </button>
              );
            })}
          </div>

          {studyMatchesQuery && onOpenStudyPane && (() => {
            const idx = cursor++;
            const isHighlighted = idx === safeIndex;
            return (
              <>
                {skills.length + matchingRoles.length > 0 && <div className="cp-pop-divider" />}
                <div className="cp-pop-summon-head">
                  {label("工作台召唤 · 即刻打开右侧分屏", "Workspace Summon · Instant Split Pane")}
                </div>
                <div className="cp-pop-study-group">
                  <button
                    ref={(el) => {
                      if (optionRefs) optionRefs.current[idx] = el;
                    }}
                    type="button"
                    role="option"
                    aria-selected={isHighlighted}
                    className={`cp-pop-row is-bordered${isHighlighted ? " is-active" : ""}`}
                    data-testid="composer-tool-study"
                    disabled={disabled}
                    onMouseEnter={() => onActiveIndexChange(idx)}
                    onClick={() => {
                      onClose();
                      onOpenStudyPane({ tab: "read" });
                    }}
                  >
                    <span className="cp-pop-row-icon" style={{ color: "var(--text-online)" }} aria-hidden="true">
                      <BookOpen size={15} />
                    </span>
                    <span className="cp-pop-row-copy">
                      <strong>{label("系统精讲与到期抽查", "Curriculum & SRS Review")}</strong>
                      <small>{studySubtitle}</small>
                    </span>
                    <code className="cp-pop-cmd is-online">/study</code>
                  </button>
                  {studyMeta && studyMeta.due > 0 && (
                    <button
                      type="button"
                      className="cp-pop-study-due-pill cp-tabular"
                      data-testid="composer-tool-study-due"
                      disabled={disabled}
                      onClick={() => {
                        onClose();
                        onOpenStudyPane({ tab: "srs", srsFilter: "due" });
                      }}
                    >
                      {label(`抽查 ${studyMeta.due}`, `Due ${studyMeta.due}`)}
                    </button>
                  )}
                </div>
              </>
            );
          })()}

          {totalCount === 0 && (
            <p className="cp-pop-empty-note">{t("interview.roles.empty")}</p>
          )}
        </div>
      </section>
    </>
  );
}
