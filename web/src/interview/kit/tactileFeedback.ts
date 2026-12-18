import { type PointerEvent as ReactPointerEvent, useCallback, useEffect, useState } from "react";

export type TactileKind =
  "tick" | "detent" | "toggle-on" | "toggle-off" | "press" | "segment" | "scrub";

const SOUND_STORAGE_KEY = "cp-tactile-sound";
const SOUND_CHANGE_EVENT = "cp-tactile-sound-changed";
const MIN_GAP_MS = 14;

type AudioCtxCtor = new () => AudioContext;

let sharedAudioCtx: AudioContext | null = null;
let lastTriggerTime = 0;
let memorySoundEnabled: boolean | null = null;

function readStorage(key: string): string | null {
  try {
    if (typeof window !== "undefined" && window.localStorage) {
      return window.localStorage.getItem(key);
    }
  } catch {
    // Ignore restricted storage environments.
  }
  return null;
}

function writeStorage(key: string, value: string): boolean {
  try {
    if (typeof window !== "undefined" && window.localStorage) {
      window.localStorage.setItem(key, value);
      return true;
    }
  } catch {
    // Ignore restricted storage environments.
  }
  return false;
}

export function prefersReducedMotion(): boolean {
  try {
    return (
      typeof window !== "undefined" &&
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches
    );
  } catch {
    return false;
  }
}

function hasBrowserUserActivation(): boolean {
  try {
    if (typeof navigator === "undefined") return true;
    const ua = (navigator as Navigator & { userActivation?: { hasBeenActive?: boolean } })
      .userActivation;
    if (ua && typeof ua.hasBeenActive === "boolean") {
      return ua.hasBeenActive;
    }
  } catch {
    // Ignore environments without userActivation API.
  }
  return true;
}

/** Global micro-sound preference; enabled by default with in-memory fallback when storage is blocked. */
export function getTactileSoundEnabled(): boolean {
  const stored = readStorage(SOUND_STORAGE_KEY);
  if (stored === "off") return false;
  if (stored === "on") return true;
  return memorySoundEnabled ?? true;
}

export function setTactileSoundEnabled(enabled: boolean): void {
  memorySoundEnabled = enabled;
  writeStorage(SOUND_STORAGE_KEY, enabled ? "on" : "off");
  try {
    if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
      window.dispatchEvent(new CustomEvent(SOUND_CHANGE_EVENT, { detail: enabled }));
    }
  } catch {
    // Ignore environments without CustomEvent.
  }
}

function getRunningAudioContext(): AudioContext | null {
  if (typeof window === "undefined") return null;
  if (!hasBrowserUserActivation()) return null;

  const ctor =
    (
      window as unknown as {
        AudioContext?: AudioCtxCtor;
        webkitAudioContext?: AudioCtxCtor;
      }
    ).AudioContext ??
    (window as unknown as { webkitAudioContext?: AudioCtxCtor }).webkitAudioContext;
  if (typeof ctor !== "function") return null;
  try {
    if (sharedAudioCtx && sharedAudioCtx.state === "closed") {
      sharedAudioCtx = null;
    }
    if (!sharedAudioCtx) {
      sharedAudioCtx = new ctor();
    }
    if (sharedAudioCtx.state === "suspended") {
      if (typeof sharedAudioCtx.resume === "function") {
        void sharedAudioCtx.resume().catch(() => undefined);
      }
      // Never queue oscillators onto a suspended context (prevents burst + node leak).
      return null;
    }
    return sharedAudioCtx.state === "running" ? sharedAudioCtx : null;
  } catch {
    return null;
  }
}

function playSynthImpulse(kind: TactileKind): boolean {
  const ctx = getRunningAudioContext();
  if (!ctx) return false;

  try {
    const now = ctx.currentTime;
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    const filter = ctx.createBiquadFilter();

    filter.type = "bandpass";
    osc.connect(filter);
    filter.connect(gain);
    gain.connect(ctx.destination);
    osc.onended = () => {
      try {
        osc.disconnect();
        filter.disconnect();
        gain.disconnect();
      } catch {
        // Ignore teardown errors on closed contexts.
      }
    };

    switch (kind) {
      case "tick": {
        osc.type = "triangle";
        osc.frequency.setValueAtTime(2450, now);
        osc.frequency.exponentialRampToValueAtTime(980, now + 0.006);
        filter.frequency.setValueAtTime(1950, now);
        filter.Q.setValueAtTime(2.4, now);
        gain.gain.setValueAtTime(0.001, now);
        gain.gain.linearRampToValueAtTime(0.085, now + 0.001);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.007);
        osc.start(now);
        osc.stop(now + 0.008);
        break;
      }
      case "detent": {
        osc.type = "sine";
        osc.frequency.setValueAtTime(980, now);
        osc.frequency.exponentialRampToValueAtTime(320, now + 0.014);
        filter.frequency.setValueAtTime(840, now);
        filter.Q.setValueAtTime(1.8, now);
        gain.gain.setValueAtTime(0.001, now);
        gain.gain.linearRampToValueAtTime(0.14, now + 0.0015);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.016);
        osc.start(now);
        osc.stop(now + 0.018);
        break;
      }
      case "toggle-on": {
        osc.type = "triangle";
        osc.frequency.setValueAtTime(1280, now);
        osc.frequency.exponentialRampToValueAtTime(2040, now + 0.011);
        filter.frequency.setValueAtTime(1600, now);
        filter.Q.setValueAtTime(2.0, now);
        gain.gain.setValueAtTime(0.001, now);
        gain.gain.linearRampToValueAtTime(0.11, now + 0.0015);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.013);
        osc.start(now);
        osc.stop(now + 0.015);
        break;
      }
      case "toggle-off": {
        osc.type = "triangle";
        osc.frequency.setValueAtTime(1180, now);
        osc.frequency.exponentialRampToValueAtTime(560, now + 0.011);
        filter.frequency.setValueAtTime(960, now);
        filter.Q.setValueAtTime(1.8, now);
        gain.gain.setValueAtTime(0.001, now);
        gain.gain.linearRampToValueAtTime(0.095, now + 0.0015);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.013);
        osc.start(now);
        osc.stop(now + 0.015);
        break;
      }
      case "segment": {
        osc.type = "sine";
        osc.frequency.setValueAtTime(1520, now);
        osc.frequency.exponentialRampToValueAtTime(760, now + 0.009);
        filter.frequency.setValueAtTime(1320, now);
        filter.Q.setValueAtTime(2.1, now);
        gain.gain.setValueAtTime(0.001, now);
        gain.gain.linearRampToValueAtTime(0.09, now + 0.001);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.01);
        osc.start(now);
        osc.stop(now + 0.012);
        break;
      }
      case "scrub": {
        osc.type = "triangle";
        osc.frequency.setValueAtTime(2800, now);
        osc.frequency.exponentialRampToValueAtTime(1350, now + 0.0045);
        filter.frequency.setValueAtTime(2300, now);
        filter.Q.setValueAtTime(2.6, now);
        gain.gain.setValueAtTime(0.001, now);
        gain.gain.linearRampToValueAtTime(0.055, now + 0.001);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.005);
        osc.start(now);
        osc.stop(now + 0.006);
        break;
      }
      case "press": {
        osc.type = "triangle";
        osc.frequency.setValueAtTime(1720, now);
        osc.frequency.exponentialRampToValueAtTime(720, now + 0.007);
        filter.frequency.setValueAtTime(1450, now);
        filter.Q.setValueAtTime(2.0, now);
        gain.gain.setValueAtTime(0.001, now);
        gain.gain.linearRampToValueAtTime(0.075, now + 0.001);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.008);
        osc.start(now);
        osc.stop(now + 0.01);
        break;
      }
    }
    return true;
  } catch {
    return false;
  }
}

const HAPTIC_PATTERNS: Record<TactileKind, number | number[]> = {
  tick: 6,
  detent: [10, 14, 14],
  "toggle-on": 10,
  "toggle-off": 8,
  press: 5,
  segment: 7,
  scrub: 4,
};

/** Fires tri-modal tactile feedback: mobile navigator.vibrate + subtle synthesized micro-click. */
export function triggerTactile(kind: TactileKind): void {
  const nowMs = Date.now();
  if (kind !== "detent" && nowMs - lastTriggerTime < MIN_GAP_MS) {
    return;
  }

  let fired = false;
  if (!prefersReducedMotion() && hasBrowserUserActivation()) {
    try {
      if (typeof navigator !== "undefined" && typeof navigator.vibrate === "function") {
        navigator.vibrate(HAPTIC_PATTERNS[kind]);
        fired = true;
      }
    } catch {
      // Ignore unsupported vibration APIs.
    }
  }

  if (getTactileSoundEnabled()) {
    if (playSynthImpulse(kind)) {
      fired = true;
    }
  }

  if (fired) {
    lastTriggerTime = nowMs;
  }
}

export function useTactileSoundPreference() {
  const [soundEnabled, setEnabledState] = useState<boolean>(() => getTactileSoundEnabled());

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.addEventListener !== "function") return;
    const onCustom = (event: Event) => {
      const detail = (event as CustomEvent<unknown>).detail;
      setEnabledState(typeof detail === "boolean" ? detail : getTactileSoundEnabled());
    };
    const onStorage = (event: StorageEvent) => {
      if (event.key === SOUND_STORAGE_KEY || event.key === null) {
        if (event.key === null) memorySoundEnabled = null;
        setEnabledState(getTactileSoundEnabled());
      }
    };
    window.addEventListener(SOUND_CHANGE_EVENT, onCustom);
    window.addEventListener("storage", onStorage);
    return () => {
      window.removeEventListener(SOUND_CHANGE_EVENT, onCustom);
      window.removeEventListener("storage", onStorage);
    };
  }, []);

  const setSoundEnabled = useCallback((next: boolean) => {
    setTactileSoundEnabled(next);
    setEnabledState(next);
    if (next) {
      triggerTactile("toggle-on");
    }
  }, []);

  const toggleSound = useCallback(() => {
    setSoundEnabled(!getTactileSoundEnabled());
  }, [setSoundEnabled]);

  return { soundEnabled, setSoundEnabled, toggleSound };
}

/** Tracks pointer coordinates relative to an element for subtle 240px specular spotlight hover. */
export function useSpotlightHover() {
  const onPointerMove = useCallback((event: ReactPointerEvent<HTMLElement>) => {
    if (event.pointerType === "touch") return;
    const el = event.currentTarget;
    if (!el || typeof el.getBoundingClientRect !== "function" || !el.style) return;
    const rect = el.getBoundingClientRect();
    const x = event.clientX - rect.left;
    const y = event.clientY - rect.top;
    el.style.setProperty("--spot-x", `${Math.round(x)}px`);
    el.style.setProperty("--spot-y", `${Math.round(y)}px`);
  }, []);

  const onPointerLeave = useCallback((event: ReactPointerEvent<HTMLElement>) => {
    const el = event.currentTarget;
    if (!el?.style) return;
    el.style.removeProperty("--spot-x");
    el.style.removeProperty("--spot-y");
  }, []);

  return { onPointerMove, onPointerLeave };
}

function normalizeShortcutMatch(event: KeyboardEvent, shortcut: string): boolean {
  if (typeof event.key !== "string") return false;
  const raw = shortcut.trim().toLowerCase();
  if (!raw) return false;
  const key = event.key.toLowerCase();
  if (raw === "⌘k" || raw === "ctrl+k" || raw === "cmd+k") {
    return key === "k" && (event.metaKey || event.ctrlKey);
  }
  if (raw === "←" || raw === "arrowleft") return key === "arrowleft";
  if (raw === "→" || raw === "arrowright") return key === "arrowright";
  if (raw === "↑" || raw === "arrowup") return key === "arrowup";
  if (raw === "↓" || raw === "arrowdown") return key === "arrowdown";
  if (raw === "↵" || raw === "enter") return key === "enter";
  if (raw === "esc" || raw === "escape") return key === "escape";
  if (raw === "tab") return key === "tab";
  if (raw.length === 1) {
    return key === raw && !event.metaKey && !event.ctrlKey && !event.altKey;
  }
  return key === raw;
}

/** Synchronizes a rendered Keycap with physical keyboard presses when livePress is enabled. */
export function useKeycapPress(shortcut?: string, enabled = false): boolean {
  const [pressed, setPressed] = useState(false);

  useEffect(() => {
    if (!enabled || !shortcut) {
      setPressed(false);
      return;
    }
    if (typeof window === "undefined" || typeof window.addEventListener !== "function") return;

    const handleDown = (event: KeyboardEvent) => {
      if (event.repeat) return;
      if (normalizeShortcutMatch(event, shortcut)) {
        setPressed(true);
      }
    };
    const handleUp = () => setPressed(false);

    window.addEventListener("keydown", handleDown);
    window.addEventListener("keyup", handleUp);
    window.addEventListener("blur", handleUp);
    return () => {
      setPressed(false);
      window.removeEventListener("keydown", handleDown);
      window.removeEventListener("keyup", handleUp);
      window.removeEventListener("blur", handleUp);
    };
  }, [shortcut, enabled]);

  return pressed;
}
