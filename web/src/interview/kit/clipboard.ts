/**
 * Honest clipboard copy helper that works on both HTTPS/localhost (navigator.clipboard)
 * and non-secure HTTP LAN origins (hidden textarea + execCommand fallback).
 * Returns true ONLY when the copy operation actually succeeded.
 */
export async function safeCopyText(text: string): Promise<boolean> {
  try {
    if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fall through to legacy execCommand fallback
  }
  try {
    if (
      typeof document !== "undefined" &&
      typeof document.createElement === "function" &&
      document.body &&
      typeof document.execCommand === "function"
    ) {
      const el = document.createElement("textarea");
      el.value = text;
      el.setAttribute("readonly", "true");
      el.style.position = "fixed";
      el.style.opacity = "0";
      document.body.appendChild(el);
      try {
        el.select();
        return Boolean(document.execCommand("copy"));
      } finally {
        document.body.removeChild(el);
      }
    }
  } catch {
    return false;
  }
  return false;
}
