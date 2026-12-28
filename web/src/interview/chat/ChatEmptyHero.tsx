import type { RefObject } from "react";
import { ChatFountainPenDoodle, WarmBrushHighlight } from "../kit/ConsoleArtwork";
import {
  getBuiltinSkill,
  resolveSkillAlias,
  type BuiltinSkillSpec,
} from "./builtinSkills";
import type { HeroStageSummary } from "./chatWorkspaceHelpers";
import { SkillIcon } from "./SkillLauncherPopover";

const CONSULTING_DESKTOP_STARTERS = [
  {
    id: "mece",
    skillId: "case",
    zh: "MECE 盈利能力案例模拟",
    en: "MECE Profitability Case",
    promptZh:
      "请作为管理咨询面试官，带我演练一道 MECE 盈利能力案例模拟题：一家连锁零售品牌近两季度利润率下滑 4%，请引导我结构化拆解。",
    promptEn:
      "Act as a consulting interviewer and lead a MECE profitability case on a retail chain whose margin dropped 4%.",
  },
  {
    id: "sizing",
    skillId: "case",
    zh: "Market Sizing 市场规模估算",
    en: "Market Sizing Estimation",
    promptZh:
      "请给我出一道贴近咨询面试难度的 Market Sizing 市场规模估算题，重点考察我的假设树拆解与心算核对。",
    promptEn:
      "Give me a realistic Market Sizing case and challenge my top-down assumptions and math.",
  },
  {
    id: "pei",
    skillId: "pei",
    zh: "PEI 领导力深度追问",
    en: "PEI Leadership Deep Dive",
    promptZh:
      "请作为 MBB 面试官，围绕我推动跨团队项目落地的经历开展 PEI 领导力深度追问，层层核查个人贡献。",
    promptEn: "Conduct a deep PEI behavioral probe on my cross-functional leadership story.",
  },
  {
    id: "pyramid",
    skillId: null,
    zh: "商业复盘与金字塔表达",
    en: "Business Synthesis & Pyramid",
    promptZh:
      "请给我一个商业决策场景，训练我的高管汇报与金字塔表达（结论先行 + 3 点论据 + 风险退路）。",
    promptEn:
      "Give me an executive synthesis scenario to practice Pyramid Principle delivery (conclusion first, 3 pillars, risks).",
  },
] as const;

export function ChatEmptyHero({
  heroStage,
  availableSkills,
  isMobileViewport,
  isConsulting,
  english,
  handleSelectSkill,
  put,
  composerTextareaRef,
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
  put: (value: string) => void;
  composerTextareaRef: RefObject<HTMLTextAreaElement | null>;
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
        <>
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
          {isConsulting && (
            <div className="ib-v33-mob-hero-pills" data-testid="consulting-starter-cards">
              <button
                type="button"
                data-testid="consulting-starter-mece"
                onClick={() => {
                  const caseSk = availableSkills.find((sk) => sk.id === "case");
                  const prompt = label(
                    "请作为咨询面试官，带我演练一道 MECE 盈利能力案例模拟题。",
                    "Act as a consulting interviewer and run a MECE profitability case with me.",
                  );
                  if (caseSk) handleSelectSkill(caseSk, prompt);
                  else put(prompt);
                  composerTextareaRef.current?.focus();
                }}
              >
                <span>{label("MECE 盈利案例", "MECE Case")}</span>
              </button>
              <button
                type="button"
                data-testid="consulting-starter-sizing"
                onClick={() => {
                  put(
                    label(
                      "请给我出一道 Market Sizing 市场规模估算题，并逐层追问我的假设口径与心算核对。",
                      "Give me a Market Sizing estimation case and challenge my assumptions and math.",
                    ),
                  );
                  composerTextareaRef.current?.focus();
                }}
              >
                <span>{label("Market Sizing", "Market Sizing")}</span>
              </button>
              <button
                type="button"
                data-testid="consulting-starter-pei"
                onClick={() => {
                  const peiSk = availableSkills.find((sk) => sk.id === "pei");
                  const prompt = label(
                    "请作为 MBB 面试官，围绕我的团队领导力经历进行 PEI 深度追问。",
                    "Run a deep PEI leadership probe on one of my team impact stories.",
                  );
                  if (peiSk) handleSelectSkill(peiSk, prompt);
                  else put(prompt);
                  composerTextareaRef.current?.focus();
                }}
              >
                <span>{label("PEI 领导力", "PEI Probe")}</span>
              </button>
            </div>
          )}
        </>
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

export function ChatConsultingDesktopStarters({
  availableSkills,
  english,
  handleSelectSkill,
  put,
  composerTextareaRef,
}: {
  availableSkills: BuiltinSkillSpec[];
  english: boolean;
  handleSelectSkill: (
    skill: BuiltinSkillSpec,
    initialPrompt?: string,
    defaultParams?: Record<string, string>,
  ) => void;
  put: (value: string) => void;
  composerTextareaRef: RefObject<HTMLTextAreaElement | null>;
}) {
  const label = (zh: string, en: string) => (english ? en : zh);
  return (
    <div className="cp-hero-below-stack">
      <div
        className="ib-v32-empty-pills ib-v32-below-composer-pills"
        data-testid="consulting-starter-cards"
      >
        {CONSULTING_DESKTOP_STARTERS.map((item) => (
          <button
            key={item.id}
            type="button"
            className="ib-v32-quick-pill"
            data-testid={`consulting-starter-${item.id}`}
            onClick={() => {
              const matchedSkill = item.skillId
                ? availableSkills.find((sk) => sk.id === item.skillId)
                : undefined;
              const prompt = label(item.promptZh, item.promptEn);
              if (matchedSkill) handleSelectSkill(matchedSkill, prompt);
              else put(prompt);
              composerTextareaRef.current?.focus();
            }}
          >
            <span>{label(item.zh, item.en)}</span>
          </button>
        ))}
      </div>
    </div>
  );
}
