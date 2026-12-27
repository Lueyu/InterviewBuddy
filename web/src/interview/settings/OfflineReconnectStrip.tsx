import { useEffect, useRef, useState } from "react";
import {
  EDGE_RECONNECT_COMMAND,
  EDGE_WAKE_URI,
  triggerLocalDaemonWake,
} from "../../api/devices";
import { useLocale } from "../../i18n";
import { Icon } from "../kit/Icon";
import { TactileButton } from "../kit/TactileControls";

type WakePhase = "idle" | "waking" | "fallback";

export function OfflineReconnectStrip({
  testIdPrefix,
  disabled = false,
  isOnline = false,
  compact = false,
  showWakeButton = true,
  command = EDGE_RECONNECT_COMMAND,
  caption,
  onRefresh,
  onWakeClick,
}: {
  testIdPrefix: string;
  disabled?: boolean;
  isOnline?: boolean;
  compact?: boolean;
  showWakeButton?: boolean;
  command?: string;
  caption?: string;
  onRefresh?: () => void;
  onWakeClick?: () => void;
}) {
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);
  const [wakePhase, setWakePhase] = useState<WakePhase>("idle");
  const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">("idle");
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const timeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const copyTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const clearTimers = () => {
    if (pollRef.current !== null) {
      clearInterval(pollRef.current);
      pollRef.current = null;
    }
    if (timeoutRef.current !== null) {
      clearTimeout(timeoutRef.current);
      timeoutRef.current = null;
    }
    if (copyTimeoutRef.current !== null) {
      clearTimeout(copyTimeoutRef.current);
      copyTimeoutRef.current = null;
    }
  };

  useEffect(() => {
    if (isOnline && wakePhase !== "idle") {
      clearTimers();
      setWakePhase("idle");
    }
  }, [isOnline, wakePhase]);

  useEffect(() => clearTimers, []);

  function handleWake() {
    if (disabled) return;
    clearTimers();
    const invoked = triggerLocalDaemonWake(EDGE_WAKE_URI);
    onWakeClick?.();
    if (!invoked) {
      setWakePhase("fallback");
      return;
    }
    setWakePhase("waking");
    onRefresh?.();
    pollRef.current = setInterval(() => {
      onRefresh?.();
    }, 1500);
    timeoutRef.current = setTimeout(() => {
      clearTimers();
      setWakePhase("fallback");
    }, 12000);
  }

  async function handleCopyCommand() {
    if (copyTimeoutRef.current !== null) {
      clearTimeout(copyTimeoutRef.current);
      copyTimeoutRef.current = null;
    }
    setCopyState("idle");
    try {
      const writeText = globalThis.navigator?.clipboard?.writeText;
      if (typeof writeText !== "function") {
        setCopyState("failed");
        return;
      }
      await writeText.call(globalThis.navigator.clipboard, command);
      setCopyState("copied");
      copyTimeoutRef.current = setTimeout(() => {
        copyTimeoutRef.current = null;
        setCopyState("idle");
      }, 1800);
    } catch {
      setCopyState("failed");
    }
  }

  const barCaption =
    caption ||
    (compact
      ? label("无法唤醒？在终端运行一行命令", "Not waking? Run one line in a terminal")
      : label("命令行兜底（任意终端运行）", "Terminal fallback (run in any shell)"));

  return (
    <div
      className={`ib-wake-strip${compact ? " is-compact" : ""}`}
      data-testid={`${testIdPrefix}-strip`}
      data-wake-phase={wakePhase}
    >
      {showWakeButton ? (
        <div className="ib-wake-actions">
          <TactileButton
            variant="primary"
            size={compact ? "sm" : "md"}
            data-testid={`${testIdPrefix}-wake-btn`}
            disabled={disabled}
            onClick={handleWake}
          >
            <Icon name="zap" size={14} />
            <span>
              {wakePhase === "waking"
                ? label("正在唤醒本机…", "Waking computer…")
                : label("一键唤醒重连", "One-Click Reconnect")}
            </span>
          </TactileButton>
          {onRefresh && !compact ? (
            <TactileButton
              variant="secondary"
              size="md"
              data-testid={`${testIdPrefix}-refresh-btn`}
              disabled={disabled}
              onClick={onRefresh}
            >
              {label("刷新状态", "Refresh")}
            </TactileButton>
          ) : null}
        </div>
      ) : null}

      {wakePhase === "waking" ? (
        <div
          role="status"
          className="ib-wake-feedback is-waking"
          data-testid={`${testIdPrefix}-waking-status`}
        >
          <Icon name="check" size={13} />
          <span>
            {label(
              "已发送本机唤醒指令，正在等待上线…",
              "Wake signal sent via interviewbuddy://reconnect — waiting for connection…",
            )}
          </span>
        </div>
      ) : wakePhase === "fallback" ? (
        <div
          role="status"
          className="ib-wake-feedback is-fallback"
          data-testid={`${testIdPrefix}-fallback-status`}
        >
          <span>
            {label(
              "12 秒内未检测到自动上线，可在终端运行下方命令或先更新 CLI。",
              "No automatic reconnect within 12s — run the command below in your terminal or update the CLI.",
            )}
          </span>
        </div>
      ) : null}

      <div className="ib-short-cmd" data-testid={`${testIdPrefix}-cmd`}>
        <div className="ib-short-cmd-bar">
          <span className="ib-short-cmd-label">{barCaption}</span>
          <button
            type="button"
            className="ib-os-copy-btn"
            data-testid={`${testIdPrefix}-copy-btn`}
            aria-label={label(`复制命令 ${command}`, `Copy command ${command}`)}
            onClick={() => void handleCopyCommand()}
          >
            <Icon name={copyState === "copied" ? "check" : "clipboard"} size={12} />
            <span aria-live="polite">
              {copyState === "copied"
                ? label("已复制", "Copied")
                : copyState === "failed"
                  ? label("请手动复制", "Copy manually")
                  : label("复制", "Copy")}
            </span>
          </button>
        </div>
        <pre className="ib-short-cmd-pre" data-testid={`${testIdPrefix}-cmd-code`}>
          <code>{command}</code>
        </pre>
      </div>
    </div>
  );
}
