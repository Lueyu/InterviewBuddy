import { Link, useSearchParams } from "react-router-dom";
import { useLocale } from "../../i18n";
import { prefetchRoute } from "../../query/prefetch";
import { resolveReturnToChatTarget } from "../kit/internalLinks";
import { usePackCapabilities } from "../packCapabilities";
import { Icon } from "./ui";

export type LibraryPillarId = "materials" | "questions" | "memory" | "podcasts";

const PILLARS: ReadonlyArray<{
  id: LibraryPillarId;
  to: string;
  labelZh: string;
  labelEn: string;
  consultingZh: string;
  consultingEn: string;
}> = [
  { id: "materials", to: "/library/materials?tab=docs", labelZh: "资料库", labelEn: "Materials", consultingZh: "商业资料", consultingEn: "Business Docs" },
  { id: "questions", to: "/library/questions", labelZh: "题库", labelEn: "Questions", consultingZh: "案例题库", consultingEn: "Case Bank" },
  { id: "memory", to: "/library/memory", labelZh: "记忆", labelEn: "Memory", consultingZh: "记忆", consultingEn: "Memory" },
  { id: "podcasts", to: "/library/podcasts", labelZh: "播客", labelEn: "Podcasts", consultingZh: "通勤播客", consultingEn: "Podcasts" },
];

export function resolveActivePillar(section?: string): LibraryPillarId {
  if (section === "projects" || section === "materials") return "materials";
  if (section === "questions" || section === "notes" || section === "history") return "questions";
  if (section === "memory") return "memory";
  if (section === "podcasts") return "podcasts";
  return "materials";
}

export default function LibraryPillarBar({ activePillar }: { activePillar: LibraryPillarId }) {
  const english = useLocale() === "en";
  const caps = usePackCapabilities();
  const consulting = caps.isConsulting;
  const [searchParams] = useSearchParams();
  const returnToChat = resolveReturnToChatTarget(searchParams.get("from"));

  return (
    <div className="cp-lib-pillar-bar" data-testid="library-pillar-bar">
      {returnToChat ? (
        <Link
          className="ial-back cp-lib-pillar-back is-return-chat"
          to={returnToChat}
          data-testid="library-return-to-chat"
        >
          <Icon name="chevron" />
          <span>{english ? "Back to Chat" : "返回原对话"}</span>
        </Link>
      ) : (
        <Link className="ial-back cp-lib-pillar-back" to="/library">
          <Icon name="chevron" />
          <span>
            {english ? "Back" : "返回"}
            <span className="cp-lib-pillar-back-suffix">
              {consulting
                ? english
                  ? " to Cases & Docs"
                  : "案例库与资料"
                : english
                  ? " to Library"
                  : "题库与资料"}
            </span>
          </span>
        </Link>
      )}
      <nav
        className="cp-lib-pillar-switcher"
        aria-label={english ? "Library pillar switcher" : "资料库大类快捷切换"}
      >
        {PILLARS.map((pillar) => {
          const active = pillar.id === activePillar;
          return (
            <Link
              key={pillar.id}
              to={pillar.to}
              aria-current={active ? "page" : undefined}
              data-testid={`library-pillar-switch-${pillar.id}`}
              className={`cp-lib-pillar-pill${active ? " is-active" : ""}`}
              onMouseEnter={() => prefetchRoute(pillar.to)}
              onFocus={() => prefetchRoute(pillar.to)}
            >
              {consulting
                ? english
                  ? pillar.consultingEn
                  : pillar.consultingZh
                : english
                  ? pillar.labelEn
                  : pillar.labelZh}
            </Link>
          );
        })}
      </nav>
    </div>
  );
}
