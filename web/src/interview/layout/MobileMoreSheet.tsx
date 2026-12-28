import { Link } from "react-router-dom";
import { openEdgePairingDrawer } from "../../api/devices";
import { setLocale } from "../../i18n";
import { Icon } from "../kit/Icon";
import { MobileBottomSheet } from "../mobile/MobileBottomSheet";
import { MobileFullscreenAction } from "../mobile/MobileFullscreenAction";
import { useTaskCenter } from "../tasks/TaskCenterContext";
import type { ActiveSessionBarState } from "./ActiveSessionBarContext";

interface MobileMoreSheetProps {
  open: boolean;
  onClose: () => void;
  onOpenSearch: () => void;
  onNavigate: (to: string) => void;
  onOpenFeedback: () => void;
  activeSession?: ActiveSessionBarState | null;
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
  activeSession,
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
        {activeSession && (
          <div className="cp-m-more-session-group" data-testid="mobile-more-session-section">
            <div className="cp-m-more-section-label">{label("当前会话", "Current Session")}</div>
            <div className="cp-m-more-list cp-m-more-hairline-list">
              <button
                type="button"
                className="cp-m-more-row"
                data-testid="mobile-more-session-note"
                disabled={
                  activeSession.note.busy ||
                  (activeSession.note.status !== "synced" && !activeSession.note.canOrganize)
                }
                onClick={() => {
                  onClose();
                  activeSession.note.onPrimaryAction();
                }}
              >
                <span className="cp-m-more-row-left">
                  <Icon
                    name={
                      activeSession.note.status === "synced"
                        ? "check"
                        : activeSession.note.status === "failed"
                          ? "alert"
                          : "file"
                    }
                    size={17}
                  />
                  <span>
                    {activeSession.note.status === "synced"
                      ? label("查看已整理学习笔记", "Open compiled study notes")
                      : activeSession.note.status === "needs_update"
                        ? label(
                            `更新整场学习笔记 (+${activeSession.note.newTurnCount} 轮)`,
                            `Update session notes (+${activeSession.note.newTurnCount})`,
                          )
                        : activeSession.note.status === "running"
                          ? activeSession.note.label
                          : activeSession.note.status === "failed"
                            ? label("重试整理学习笔记", "Retry compiling notes")
                            : label("一键整理整场学习笔记", "Compile full session notes")}
                  </span>
                </span>
                <Icon name="chevron-right" size={15} />
              </button>

              {activeSession.note.error && (
                <div className="cp-m-more-note-alert is-error" role="alert" data-testid="mobile-more-session-note-error">
                  <Icon name="alert" size={14} />
                  <span>{activeSession.note.error}</span>
                </div>
              )}

              {activeSession.note.conflict && activeSession.note.noteId && (
                <button
                  type="button"
                  className="cp-m-more-row cp-m-more-note-alert is-conflict"
                  data-testid="mobile-more-session-note-conflict"
                  onClick={() => {
                    onClose();
                    onNavigate(activeSession.note.viewNoteUrl);
                  }}
                >
                  <span className="cp-m-more-row-left">
                    <Icon name="history" size={16} />
                    <span>
                      {label(
                        "检测到并发手改，已保留冲突草稿（查看版本）",
                        "Concurrent edit saved as draft (view versions)",
                      )}
                    </span>
                  </span>
                  <Icon name="chevron-right" size={15} />
                </button>
              )}

              {activeSession.note.noteId && activeSession.note.status !== "synced" && (
                <button
                  type="button"
                  className="cp-m-more-row"
                  data-testid="mobile-more-session-open-note"
                  onClick={() => {
                    onClose();
                    onNavigate(activeSession.note.viewNoteUrl);
                  }}
                >
                  <span className="cp-m-more-row-left">
                    <Icon name="file" size={17} />
                    <span>{label("查看已整理笔记", "Open compiled notes")}</span>
                  </span>
                  <Icon name="chevron-right" size={15} />
                </button>
              )}

              {activeSession.note.noteId && (
                <button
                  type="button"
                  className="cp-m-more-row"
                  data-testid="mobile-more-session-force-full-note"
                  disabled={activeSession.note.busy || !activeSession.note.canOrganize}
                  onClick={() => {
                    onClose();
                    activeSession.note.onForceFull();
                  }}
                >
                  <span className="cp-m-more-row-left">
                    <Icon name="sparkles" size={17} />
                    <span>{label("全量重新整理笔记", "Recompile full session notes")}</span>
                  </span>
                  <Icon name="chevron-right" size={15} />
                </button>
              )}

              {activeSession.onStudy && (
                <button
                  type="button"
                  className="cp-m-more-row"
                  data-testid="mobile-more-session-study"
                  onClick={() => {
                    onClose();
                    activeSession.onStudy?.();
                  }}
                >
                  <span className="cp-m-more-row-left">
                    <Icon name="book" size={17} />
                    <span>{label("精读分屏", "Study split pane")}</span>
                  </span>
                  <Icon name="chevron-right" size={15} />
                </button>
              )}

              <button
                type="button"
                className="cp-m-more-row"
                data-testid="mobile-more-session-voice"
                onClick={() => {
                  onClose();
                  activeSession.onVoiceCompanion();
                }}
              >
                <span className="cp-m-more-row-left">
                  <Icon name="audio" size={17} />
                  <span>{label("语音伴学", "Voice companion")}</span>
                </span>
                <Icon name="chevron-right" size={15} />
              </button>

              <button
                type="button"
                className="cp-m-more-row"
                data-testid="mobile-more-session-intake"
                onClick={() => {
                  onClose();
                  activeSession.onIntake();
                }}
              >
                <span className="cp-m-more-row-left">
                  <Icon name="user" size={17} />
                  <span>{label("反向访谈建档", "Profile intake")}</span>
                </span>
                <Icon name="chevron-right" size={15} />
              </button>

              <button
                type="button"
                className="cp-m-more-row"
                data-testid="mobile-more-session-podcast"
                onClick={() => {
                  onClose();
                  activeSession.onPodcast();
                }}
              >
                <span className="cp-m-more-row-left">
                  <Icon name="headphones" size={17} />
                  <span>{label("合成双人播客", "Synthesize podcast")}</span>
                </span>
                <Icon name="chevron-right" size={15} />
              </button>

              {activeSession.onDeleteSession && (
                <button
                  type="button"
                  className="cp-m-more-row is-danger"
                  data-testid="mobile-more-session-delete"
                  onClick={() => {
                    onClose();
                    activeSession.onDeleteSession?.();
                  }}
                >
                  <span className="cp-m-more-row-left">
                    <Icon name="trash" size={17} />
                    <span>{label("删除当前对话", "Delete conversation")}</span>
                  </span>
                </button>
              )}
            </div>
          </div>
        )}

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
