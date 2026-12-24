import { useEffect, useId, useRef, useState } from "react";
import { useLocale, useT } from "../../i18n";

export function ReplyMoreMenu({ onSelect }: {
  onSelect?: (action: "practice" | "quiz") => void;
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
        </div>
      )}
    </div>
  );
}
