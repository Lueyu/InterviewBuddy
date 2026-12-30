import { Link } from "react-router-dom";
import { Icon } from "../kit/Icon";

interface StudyPaneEmptyStateProps {
  variant: "empty" | "not_found";
  english?: boolean;
  onClose?: () => void;
}

export function StudyPaneEmptyState({
  variant,
  english = false,
  onClose,
}: StudyPaneEmptyStateProps) {
  const copy = (zh: string, en: string) => (english ? en : zh);
  if (variant === "not_found") {
    return (
      <div className="cp-study-empty" data-testid="study-pane-not-found" role="alert">
        <div className="cp-study-empty-icon is-error" aria-hidden="true">
          <Icon name="alert" size={26} />
        </div>
        <h2>{copy("未找到这份精讲笔记", "Study note not found")}</h2>
        <p>
          {copy(
            "它可能已被删除，或不属于当前工作区。你可以前往资料库查看可用教材，或返回对话。",
            "It may have been deleted or belong to another workspace. Check available lessons in Library or return to chat.",
          )}
        </p>
        <div className="cp-study-empty-actions">
          <Link to="/library/materials?tab=notes" className="cp-study-empty-cta">
            {copy("前往资料库 →", "Go to Library →")}
          </Link>
          {onClose ? (
            <button
              type="button"
              className="cp-study-empty-secondary"
              data-testid="study-not-found-back-btn"
              onClick={onClose}
            >
              {copy("返回", "Back")}
            </button>
          ) : null}
        </div>
      </div>
    );
  }
  return (
    <div className="cp-study-empty" data-testid="study-pane-empty">
      <div className="cp-study-empty-icon" aria-hidden="true">
        <Icon name="book" size={26} />
      </div>
      <h2>{copy("还没有导入精讲教材", "No curriculum lessons imported yet")}</h2>
      <p>
        {copy(
          "在「资料库 → 笔记与精讲」上传课程 JSON，或用 CLI 运行 interviewbuddy curriculum import，即可在此边聊边精读、划词联动本机源码。",
          "Import a curriculum JSON pack in Library or run interviewbuddy curriculum import to read side-by-side with live source walkthroughs.",
        )}
      </p>
      <Link to="/library/materials?tab=notes" className="cp-study-empty-cta">
        {copy("前往资料库导入精讲 →", "Go to Library to Import →")}
      </Link>
    </div>
  );
}
