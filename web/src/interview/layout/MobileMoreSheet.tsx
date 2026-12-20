import { Link } from "react-router-dom";
import { openEdgePairingDrawer } from "../../api/devices";
import { setLocale } from "../../i18n";
import { Icon } from "../kit/Icon";
import { MobileBottomSheet } from "../mobile/MobileBottomSheet";
import { MobileFullscreenAction } from "../mobile/MobileFullscreenAction";
import { useTaskCenter } from "../tasks/TaskCenterContext";

interface MobileMoreSheetProps {
  open: boolean;
  onClose: () => void;
  onOpenSearch: () => void;
  onNavigate: (to: string) => void;
  onOpenFeedback: () => void;
  displayName: string;
  isOwner: boolean;
  canRepoScan?: boolean;
  dark: boolean;
  english: boolean;
  setPreference: (pref: "light" | "dark" | "system") => void;
  label: (zh: string, en: string) => string;
}

export function MobileMoreSheet({
  open,
  onClose,
  onOpenSearch,
  onNavigate,
  onOpenFeedback,
  displayName,
  isOwner,
  canRepoScan = true,
  dark,
  english,
  setPreference,
  label,
}: MobileMoreSheetProps) {
  const { activeCount, unreadErrorCount, openDrawer: openTaskCenter } = useTaskCenter();
  return (
    <MobileBottomSheet
      open={open}
      onClose={onClose}
      title={label("快捷工具", "Quick Tools")}
      testId="mobile-topbar-more-sheet"
      closeLabel={label("关闭快捷工具", "Close quick tools")}
    >
      <div className="cp-m-more-sheet-body">
        <div className="cp-m-more-list cp-m-more-hairline-list">
          <button
            type="button"
            className="cp-m-more-row"
            data-testid="mobile-more-search"
            onClick={() => {
              onClose();
              onOpenSearch();
            }}
          >
            <span className="cp-m-more-row-left">
              <Icon name="search" size={17} />
              <span>{label("全局搜索与跳转", "Search & jump")}</span>
            </span>
            <Icon name="chevron-right" size={15} />
          </button>

          <MobileFullscreenAction onClose={onClose} />

          <button
            type="button"
            className="cp-m-more-row"
            data-testid="mobile-more-tasks"
            onClick={() => {
              onClose();
              openTaskCenter(
                unreadErrorCount > 0 && activeCount === 0
                  ? "errors"
                  : activeCount > 0
                    ? "active"
                    : "all",
              );
            }}
          >
            <span className="cp-m-more-row-left">
              <Icon name="layers" size={17} />
              <span>{label("任务与消息中心", "Task & message center")}</span>
            </span>
            <span className="cp-m-more-row-right">
              {activeCount > 0 ? (
                <span className="cp-m-more-tag">{label(`${activeCount} 进行中`, `${activeCount} active`)}</span>
              ) : unreadErrorCount > 0 ? (
                <span className="cp-m-more-tag">{label(`${unreadErrorCount} 报错`, `${unreadErrorCount} err`)}</span>
              ) : null}
              <Icon name="chevron-right" size={15} />
            </span>
          </button>

          <button
            type="button"
            className="cp-m-more-row"
            data-testid="mobile-more-tts"
            onClick={() => {
              onClose();
              onNavigate("/settings?tab=models&focus=tts");
            }}
          >
            <span className="cp-m-more-row-left">
              <Icon name="audio" size={17} />
              <span>{label("语音与播客音色", "Voice & podcast audio")}</span>
            </span>
            <span className="cp-m-more-row-right">
              <span className="cp-m-more-tag">{label("配置", "Setup")}</span>
              <Icon name="chevron-right" size={15} />
            </span>
          </button>

          <button
            type="button"
            className="cp-m-more-row"
            data-testid="mobile-more-settings"
            onClick={() => {
              onClose();
              onNavigate("/settings");
            }}
          >
            <span className="cp-m-more-row-left">
              <Icon name="settings" size={17} />
              <span>{label("账号与全部设置", "Settings & account")}</span>
            </span>
            <span className="cp-m-more-row-right">
              <span className="cp-m-more-tag">{displayName}</span>
              <Icon name="chevron-right" size={15} />
            </span>
          </button>

          {canRepoScan && (
            <button
              type="button"
              className="cp-m-more-row"
              data-testid="mobile-more-edge"
              onClick={() => {
                onClose();
                openEdgePairingDrawer();
              }}
            >
              <span className="cp-m-more-row-left">
                <Icon name="terminal" size={17} />
                <span>{label("电脑端代码协同（可选）", "Desktop code sync (optional)")}</span>
              </span>
              <span className="cp-m-more-row-right">
                <Icon name="chevron-right" size={15} />
              </span>
            </button>
          )}

          <button
            type="button"
            className="cp-m-more-row"
            data-testid="mobile-more-feedback"
            onClick={() => {
              onClose();
              onOpenFeedback();
            }}
          >
            <span className="cp-m-more-row-left">
              <Icon name="chat" size={17} />
              <span>{label("意见反馈", "Send feedback")}</span>
            </span>
            <Icon name="chevron-right" size={15} />
          </button>

          {isOwner && (
            <Link
              to="/dev/telemetry"
              className="cp-m-more-row"
              data-testid="mobile-more-dev"
              onClick={onClose}
            >
              <span className="cp-m-more-row-left">
                <Icon name="layers" size={17} />
                <span>{label("开发者控制台", "Dev Telemetry")}</span>
              </span>
              <Icon name="chevron-right" size={15} />
            </Link>
          )}
        </div>

        <div className="cp-m-more-pref-grid">
          <div className="cp-m-more-pref-chip">
            <span>{label("外观", "Theme")}</span>
            <div className="cp-m-more-pref-seg" role="group" aria-label={label("外观主题", "Theme")}>
              <button
                type="button"
                data-testid="mobile-more-theme"
                className={!dark ? "is-active" : ""}
                aria-pressed={!dark}
                onClick={() => setPreference("light")}
              >
                {label("宣纸", "Paper")}
              </button>
              <button
                type="button"
                data-testid="mobile-more-theme-dark"
                className={dark ? "is-active" : ""}
                aria-pressed={dark}
                onClick={() => setPreference("dark")}
              >
                {label("松烟", "Soot")}
              </button>
            </div>
          </div>
          <div className="cp-m-more-pref-chip">
            <span>{label("语言", "Lang")}</span>
            <div className="cp-m-more-pref-seg" role="group" aria-label={label("界面语言", "Language")}>
              <button
                type="button"
                className={!english ? "is-active" : ""}
                aria-pressed={!english}
                onClick={() => setLocale("zh-CN")}
              >
                中文
              </button>
              <button
                type="button"
                className={english ? "is-active" : ""}
                aria-pressed={english}
                onClick={() => setLocale("en")}
              >
                EN
              </button>
            </div>
          </div>
        </div>
      </div>
    </MobileBottomSheet>
  );
}
