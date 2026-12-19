import type { MutableRefObject, RefObject } from "react";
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
import { useLocale, useT } from "../../i18n";
import { Icon as KitIcon } from "../kit/Icon";
import type { BuiltinSkillIconKey, BuiltinSkillSpec } from "./builtinSkills";
import type { Role, roles } from "./model";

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
  onClose: () => void;
  disabled?: boolean;
  popoverRef?: RefObject<HTMLElement>;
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
  onClose,
  disabled = false,
  popoverRef,
  optionRefs,
}: SkillLauncherPopoverProps) {
  const t = useT();
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);

  if (!open) return null;

  const totalCount = skills.length + matchingRoles.length;
  const safeIndex = totalCount > 0 ? Math.min(activeIndex, totalCount - 1) : 0;
  const selectedCount = selectedSkillIds?.size ?? 0;
  let cursor = 0;

  return (
    <section
      ref={popoverRef}
      className="ia-chat-palette ia-minimal-popover cp-skill-popover"
      aria-label={label("内置面试技能与斜杠命令", "Built-in interview skills & slash commands")}
      data-testid="composer-trigger-popover"
    >
      <header className="ia-chat-card-head cp-popover-head">
        <div className="cp-popover-title-group">
          <h3>{label("面试与备战技能", "Interview & Prep Skills")}</h3>
          <span className="cp-popover-count cp-tabular">
            {selectedCount > 0
              ? label(`已选 ${selectedCount} 项 · 可多选`, `${selectedCount} selected`)
              : query
                ? `${totalCount}`
                : label(`${skills.length} 项技能 · 支持多选`, `${skills.length} skills · multi-select`)}
          </span>
        </div>
        <div className="cp-popover-head-actions">
          {selectedCount > 0 && onClearAllSkills && (
            <button
              type="button"
              className="cp-popover-text-btn"
              data-testid="skill-popover-clear-all"
              onClick={onClearAllSkills}
            >
              {label("清空", "Clear")}
            </button>
          )}
          {selectedCount > 0 && (
            <button
              type="button"
              className="cp-popover-text-btn is-primary"
              data-testid="skill-popover-done"
              onClick={onClose}
            >
              {label("完成", "Done")}
            </button>
          )}
          <button
            type="button"
            className="cp-popover-close-btn"
            onClick={onClose}
            aria-label={t("interview.palette.close")}
          >
            <X size={14} aria-hidden="true" />
          </button>
        </div>
      </header>

      <div
        className="ia-chat-palette-options cp-skill-list-scroll"
        role="listbox"
        aria-multiselectable="true"
        aria-label={label("内置技能列表", "Built-in skill options")}
      >
        <div className="ia-minimal-tool-list cp-skill-bar-list">
          {skills.map((skill) => {
            const idx = cursor++;
            const isHighlighted = idx === safeIndex;
            const isSelected = Boolean(selectedSkillIds?.has(skill.id));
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
                className={`ia-minimal-tool-item cp-skill-bar-item${isHighlighted ? " is-active" : ""}${isSelected ? " is-selected" : ""}`}
                data-testid={`composer-tool-${skill.id}`}
                data-skill-id={skill.id}
                disabled={disabled}
                onMouseEnter={() => onActiveIndexChange(idx)}
                onClick={() => onSelectSkill(skill)}
              >
                <span className="ia-minimal-tool-icon" aria-hidden="true">
                  <SkillIcon icon={skill.icon} size={15} />
                </span>
                <span className="ia-minimal-tool-copy">
                  <strong>{label(skill.titleZh, skill.titleEn)}</strong>
                  <small>{label(skill.descriptionZh, skill.descriptionEn)}</small>
                </span>
                {isSelected && (
                  <span className="cp-skill-selected-check" aria-hidden="true">
                    <Check size={11} strokeWidth={2.4} />
                  </span>
                )}
                <code className="cp-skill-cmd-badge">{skill.command}</code>
              </button>
            );
          })}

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
                className={`ia-minimal-tool-item cp-skill-bar-item${isHighlighted ? " is-active" : ""}`}
                data-testid={`composer-role-${item.id}`}
                disabled={disabled}
                onMouseEnter={() => onActiveIndexChange(idx)}
                onClick={() => onSelectRole?.(item.id)}
              >
                <span className="ia-minimal-tool-icon" aria-hidden="true">
                  <KitIcon name="user" size={14} />
                </span>
                <span className="ia-minimal-tool-copy">
                  <strong>{t("interview.role." + item.id)}</strong>
                  <small>{t("interview.role." + item.id + ".detail")}</small>
                </span>
                <code className="cp-skill-cmd-badge">/{item.id}</code>
              </button>
            );
          })}

          {totalCount === 0 && (
            <p className="ia-minimal-tool-empty">{t("interview.roles.empty")}</p>
          )}
        </div>
      </div>
    </section>
  );
}

