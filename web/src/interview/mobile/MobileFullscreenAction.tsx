import { useEffect, useId, useRef, useState } from "react";
import { useLocale } from "../../i18n";
import { Icon } from "../kit/Icon";
import { useMediaQuery } from "./useMobileViewport";

type WebKitDocument = Document & {
  webkitFullscreenElement?: Element | null;
  webkitFullscreenEnabled?: boolean;
  webkitExitFullscreen?: () => Promise<void> | void;
};
type WebKitRoot = HTMLElement & { webkitRequestFullscreen?: () => Promise<void> | void };

function fullscreenElement() {
  const doc = document as WebKitDocument;
  return doc.fullscreenElement ?? doc.webkitFullscreenElement ?? null;
}

export function MobileFullscreenAction({ onClose }: { onClose: () => void }) {
  const english = useLocale() === "en";
  const label = (zh: string, en: string) => (english ? en : zh);
  const installed = useMediaQuery("(display-mode: standalone), (display-mode: fullscreen)");
  const [element, setElement] = useState(fullscreenElement);
  const [expanded, setExpanded] = useState(false);
  const [failed, setFailed] = useState(false);
  const requested = useRef<boolean | null>(null);
  const guideId = useId();
  const doc = document as WebKitDocument;
  const root = doc.documentElement as WebKitRoot;
  const active = element === root;
  const enter = root.requestFullscreen ?? root.webkitRequestFullscreen;
  const exit = doc.exitFullscreen ?? doc.webkitExitFullscreen;
  const supported = (doc.fullscreenEnabled ?? doc.webkitFullscreenEnabled) !== false && !!enter && !!exit;

  useEffect(() => {
    function sync() {
      const current = fullscreenElement();
      setElement(current);
      setFailed(false);
      // A system exit or a video player must never dismiss an unrelated sheet.
      const desired = requested.current;
      requested.current = null;
      if (desired !== null && current === (desired ? root : null)) onClose();
    }
    function reject() {
      if (requested.current === null) return;
      requested.current = null;
      setFailed(true);
    }
    doc.addEventListener("fullscreenchange", sync);
    doc.addEventListener("webkitfullscreenchange", sync);
    doc.addEventListener("fullscreenerror", reject);
    doc.addEventListener("webkitfullscreenerror", reject);
    return () => {
      doc.removeEventListener("fullscreenchange", sync);
      doc.removeEventListener("webkitfullscreenchange", sync);
      doc.removeEventListener("fullscreenerror", reject);
      doc.removeEventListener("webkitfullscreenerror", reject);
    };
  }, [doc, root, onClose]);

  if (element && !active) return null;
  if (!active && (installed || (window.navigator as Navigator & { standalone?: boolean })?.standalone)) return null;
  const guide = !active && !supported;
  const showSteps = !active && (failed || expanded);

  async function toggle() {
    if (guide) {
      setExpanded(!expanded);
      return;
    }
    if (requested.current !== null) return;
    requested.current = !active;
    setFailed(false);
    try {
      // Keep the native request inside the tap. WebKit may report success only by event.
      if (active) await exit.call(doc);
      else await enter.call(root);
    } catch {
      requested.current = null;
      setFailed(true);
    }
  }

  return (
    <>
      <button
        type="button"
        className="cp-m-more-row"
        data-testid="mobile-more-fullscreen"
        aria-expanded={guide ? expanded : undefined}
        aria-controls={showSteps ? guideId : undefined}
        onClick={toggle}
      >
        <span className="cp-m-more-row-left">
          <Icon name={guide ? "home-plus" : active ? "minimize" : "maximize"} size={17} />
          <span>{guide ? label("添加到主屏幕", "Add to Home Screen")
            : active ? label("退出全屏", "Exit fullscreen") : label("进入全屏", "Enter fullscreen")}</span>
        </span>
        <span className="cp-m-more-row-right cp-m-fullscreen-status" aria-hidden="true">
          {guide ? label(expanded ? "收起" : "看步骤", expanded ? "Hide" : "Steps")
            : active ? label("全屏中", "On") : label("可用", "Available")}
        </span>
      </button>
      {(showSteps || failed) && (
        <div className="cp-m-fullscreen-help" id={guideId} role="status">
          {failed && <p>{active
            ? label("未能退出全屏，请使用系统的退出手势。", "Use the system gesture to exit fullscreen.")
            : label("未能进入全屏。可重试或从主屏幕打开。", "Fullscreen was blocked. Retry or open from your Home Screen.")}</p>}
          {showSteps && <>
            <p>{label("iPhone 在 Safari 中点「分享」→「添加到主屏幕」，如有「作为网页 App 打开」请开启，再点「添加」。",
              "In Safari on iPhone, tap Share → Add to Home Screen. Turn on Open as Web App if shown, then tap Add.")}</p>
            <p>{label("安卓在 Chrome 菜单选择「安装应用」或「添加到主屏幕」。",
              "In Chrome on Android, open the menu and choose Install app or Add to Home screen.")}</p>
            <p>{label("从主屏幕图标打开，系统状态栏可能仍会显示。",
              "Launch from the Home Screen icon. The system status bar may remain visible.")}</p>
          </>}
        </div>
      )}
    </>
  );
}
