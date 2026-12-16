import { useEffect, useId, useRef, useState } from "react";
import { useLocale, useT } from "../../i18n";

interface CoachActions {
  messageId: number;
  muted: boolean;
  onRetake: () => void;
  onToggle?: () => void;
}

export function ReplyCoachActions({ coach, close }: { coach: CoachActions; close?: () => void }) {
  const english = useLocale() === "en";
  const item = close ? { role: "menuitem", tabIndex: -1 } : { className: "ia-minimal-action-btn" };
  const { messageId, muted, onRetake, onToggle } = coach;
  return (
    <>
      <button type="button" {...item} data-testid={`message-retake-btn-${messageId}`}
        onClick={() => { close?.(); onRetake(); }}
      >
        <span>{english ? "Retake" : "改口重练"}</span>
      </button>
      {onToggle && (
        <button type="button" {...item} data-testid={`message-mute-coach-btn-${messageId}`}
          aria-pressed={close ? undefined : muted}
          aria-label={muted
            ? (english ? "Resume coach for this chat" : "恢复点评（仅本会话）")
            : (english ? "Mute coach for this chat" : "暂停点评（仅本会话）")}
          onClick={() => { close?.(); onToggle(); }}
        >
          <span>{muted ? (english ? "Resume coach" : "恢复点评") : (english ? "Mute coach" : "暂停点评")}</span>
        </button>
      )}
    </>
  );
}

export function ReplyMoreMenu({ onSelect, coach }: {
  onSelect?: (action: "practice" | "quiz") => void;
  coach?: CoachActions;
}) {
  const t = useT();
  const english = useLocale() === "en";
  const title = english ? "More actions" : "更多操作";
  const id = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);

  useEffect(() => {
    const panel = menu.current;
    const root = panel?.parentElement;
    if (!open || !panel || !root) return;
    const dismiss = (event: Event) => {
      if (!root.contains(event.target as Node)) setOpen(false);
    };
    const doc = root.ownerDocument;
    doc.addEventListener("pointerdown", dismiss, true);
    doc.addEventListener("focusin", dismiss, true);
    panel.querySelector("button")?.focus({ preventScroll: true });
    panel.scrollIntoView({ block: "nearest", inline: "nearest" });
    return () => {
      doc.removeEventListener("pointerdown", dismiss, true);
      doc.removeEventListener("focusin", dismiss, true);
    };
  }, [open]);

  function close() {
    setOpen(false);
    trigger.current?.focus({ preventScroll: true });
  }

  return (
    <div className="ia-minimal-more-wrap" onKeyDown={(event) => {
      if (event.key === "Escape" && open) {
        event.stopPropagation();
        event.preventDefault();
        close();
      }
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        if (!open) return setOpen(true);
        const items = menu.current?.querySelectorAll("button");
        if (!items?.length) return;
        const index = Array.from(items).indexOf(event.target as HTMLButtonElement);
        items[(index + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length].focus();
      }
    }}>
      <button
        type="button"
        className="ia-minimal-action-btn"
        ref={trigger}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={title}
        aria-controls={open ? id : undefined}
        onClick={() => setOpen((value) => !value)}
      >
        <span>{english ? "More" : "更多"}</span><span aria-hidden="true">···</span>
      </button>
      {open && (
        <div className="ia-minimal-more-menu" role="menu" aria-label={title} id={id} ref={menu}>
          {onSelect && (["practice", "quiz"] as const).map((action) => (
            <button type="button" role="menuitem" key={action} tabIndex={-1}
              onClick={() => {
                close();
                onSelect(action);
              }}
            >
              {action === "practice" ? t("interview.message.practice") : t("interview.message.quiz")}
            </button>
          ))}
          {coach && <ReplyCoachActions coach={coach} close={close} />}
        </div>
      )}
    </div>
  );
}
