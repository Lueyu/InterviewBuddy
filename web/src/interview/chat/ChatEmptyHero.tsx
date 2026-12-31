import { ChatFountainPenDoodle, WarmBrushHighlight } from "../kit/ConsoleArtwork";
import {
  getBuiltinSkill,
  resolveSkillAlias,
  type BuiltinSkillSpec,
} from "./builtinSkills";
import type { HeroStageSummary } from "./chatWorkspaceHelpers";
import { SkillIcon } from "./SkillLauncherPopover";

export function ChatEmptyHero({
  heroStage,
  availableSkills,
  isMobileViewport,
  isConsulting,
  english,
  handleSelectSkill,
}: {
  heroStage: HeroStageSummary;
  availableSkills: BuiltinSkillSpec[];
  isMobileViewport: boolean;
  isConsulting: boolean;
  english: boolean;
  handleSelectSkill: (
    skill: BuiltinSkillSpec,
    initialPrompt?: string,
    defaultParams?: Record<string, string>,
  ) => void;
}) {
  const label = (zh: string, en: string) => (english ? en : zh);
  const isColdStart =
    heroStage.loaded &&
    !heroStage.hasProjects &&
    !heroStage.hasJd &&
    !heroStage.todayTask &&
    !heroStage.hasHistory &&
    heroStage.evidenceTotal === 0;
  const profileResolved = resolveSkillAlias("profile", availableSkills);
  const profileSkill = profileResolved.skill ?? getBuiltinSkill("grill", availableSkills);
  const planSkill = getBuiltinSkill("plan", availableSkills);
  const drillResolved = resolveSkillAlias("drill", availableSkills);
  const drillSkill = drillResolved.skill;

  return (
    <section
      className="ia-minimal-hero cp-v5-empty-hero ib-v32-airy-empty-hero"
      data-testid="minimal-chat-hero"
      data-hero-stage={!heroStage.loaded ? "loading" : isColdStart ? "cold_start" : "personalized"}
      aria-label={label("开始对话", "Start conversation")}
    >
      <ChatFountainPenDoodle compact={isMobileViewport} />
      <h1 className="ib-v32-empty-greeting">
        <span className="ib-v32-greeting-wrap">
          {!isMobileViewport && <WarmBrushHighlight />}
          <span>
            {isConsulting
              ? label(
                  isMobileViewport
                    ? "今天想练哪一道 Case？"
                    : "今天想练哪一道商业案例或 PEI 追问？",
                  isMobileViewport
                    ? "Which case shall we drill aloud?"
                    : "Which business case or PEI story shall we practice today?",
                )
              : label(
                  isMobileViewport ? "今天想练哪一段项目？" : "今天想练哪一段项目或追问？",
                  isMobileViewport
                    ? "Which project shall we drill aloud?"
                    : "What project or follow-up shall we practice today?",
                )}
          </span>
        </span>
      </h1>
      {isMobileViewport && (
        <p className="ib-v33-mob-empty-sub">
          {isConsulting
            ? label(
                "选一个商业问题，按假设先行与 MECE 拆解口述思路。",
                "Pick a business problem and structure your answer hypothesis-first.",
              )
            : label(
                "说说项目里最难的一次取舍，为什么这样选？",
                "Talk through a tough decision and why you made it.",
              )}
        </p>
      )}

      {isColdStart ? (
        <button
          type="button"
          className="cp-hero-cold-cta ib-v32-subtle-intake-link"
          data-testid="empty-hero-profile-cta"
          onClick={() => {
            if (profileSkill) {
              handleSelectSkill(profileSkill, undefined, profileResolved.defaultParams);
            }
          }}
        >
          <SkillIcon icon={isConsulting ? "book-open" : "folder-git"} size={14} />
          <span>
            {isConsulting
              ? label(
                  "粘贴简历或商业案例，30 秒建档 →",
                  "Paste a resume or case highlight to build your dossier →",
                )
              : label(
                  "粘贴简历或选一个目标岗位，30 秒建档 →",
                  "Paste a resume or pick a role to build your profile →",
                )}
          </span>
        </button>
      ) : (
        (heroStage.todayTask || heroStage.topGap) && (
          <button
            type="button"
            className="cp-hero-prep-capsule ib-v32-prep-capsule"
            data-testid="empty-hero-prep-capsule"
            onClick={() => {
              if (heroStage.todayTask && planSkill) {
                handleSelectSkill(
                  planSkill,
                  english
                    ? `Let's start today's prep task: ${heroStage.todayTask.title}`
                    : `开始今日备战任务：${heroStage.todayTask.title}`,
                );
              } else if (heroStage.topGap && drillSkill) {
                handleSelectSkill(
                  drillSkill,
                  english
                    ? `Run a targeted weakness drill on ${heroStage.topGap.name}`
                    : `针对我当前薄弱项「${heroStage.topGap.name}」进行专项突破`,
                  drillResolved.defaultParams,
                );
              }
            }}
          >
            <span className="cp-hero-capsule-dot" aria-hidden="true" />
            <span className="cp-hero-capsule-text">
              {heroStage.todayTask
                ? `${heroStage.todayTask.title}${heroStage.todayTask.est_minutes ? ` · ${heroStage.todayTask.est_minutes}m` : ""}`
                : heroStage.topGap
                  ? `${heroStage.topGap.name}${heroStage.topGap.level != null && heroStage.topGap.target_level != null ? ` (L${heroStage.topGap.level} → L${heroStage.topGap.target_level})` : ""}`
                  : ""}
            </span>
            <span className="cp-hero-capsule-arrow" aria-hidden="true">
              →
            </span>
          </button>
        )
      )}
    </section>
  );
}
