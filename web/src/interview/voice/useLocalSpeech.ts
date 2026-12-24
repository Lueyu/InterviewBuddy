import { useEffect, useState } from "react";

type SpeechStatus = "idle" | "starting" | "speaking" | "busy" | "unavailable";

export function prepareLocalSpeech() {
  try {
    // Chromium may load the voice list asynchronously on first access.
    window.speechSynthesis?.getVoices();
  } catch {
    // Permission errors are reported on play, without breaking the page.
  }
}

export class LocalSpeech {
  private cancelCurrent: (() => void) | null = null;

  stop() {
    this.cancelCurrent?.();
  }

  private pickVoice(synth: SpeechSynthesis, lang: string): SpeechSynthesisVoice | null {
    const all = synth.getVoices?.() ?? [];
    if (!all.length) return null;
    const lower = lang.toLowerCase();
    const prefix = lower.slice(0, 2);
    // Prefer exact locale match (including high-quality Edge/Chrome online natural voices),
    // then same language prefix, rather than excluding online voices via localService.
    const exact = all.filter((v) => v.lang.toLowerCase() === lower);
    if (exact.length) {
      return exact.find((v) => /natural|online|google|xiaoxiao|yunxi/i.test(v.name)) ?? exact[0];
    }
    const samePrefix = all.filter((v) => v.lang.toLowerCase().split(/[-_]/)[0] === prefix);
    if (samePrefix.length) {
      return samePrefix.find((v) => /natural|online|google/i.test(v.name)) ?? samePrefix[0];
    }
    return null;
  }

  play(text: string, english: boolean, rate: number, notify: (state: SpeechStatus) => void) {
    this.stop();
    try {
      const synth = window.speechSynthesis;
      if (!synth || typeof SpeechSynthesisUtterance === "undefined" || !text.trim()) {
        return notify("unavailable");
      }
      const lang = english ? "en-US" : "zh-CN";
      const startSpeak = () => {
        if (synth.speaking || synth.pending) return notify("busy");
        const voice = this.pickVoice(synth, lang);
        const utterance = new SpeechSynthesisUtterance(text);
        if (voice) {
          utterance.voice = voice;
          utterance.lang = voice.lang;
        } else {
          utterance.lang = lang;
        }
        utterance.rate = rate;
        const timer = setTimeout(() => {
          if (this.cancelCurrent !== cancel) return;
          cancel();
          notify("unavailable");
        }, 7000);
        const release = () => {
          clearTimeout(timer);
          this.cancelCurrent = null;
          utterance.onstart = utterance.onend = utterance.onerror = null;
        };
        // cancel() can affect other tabs. Never call it after our utterance ends.
        const cancel = () => {
          release();
          try { synth.cancel(); } catch { /* Engine already gone. */ }
        };
        this.cancelCurrent = cancel;
        utterance.onstart = () => {
          if (this.cancelCurrent !== cancel) return;
          clearTimeout(timer);
          notify("speaking");
        };
        const finish = (status: SpeechStatus) => {
          if (this.cancelCurrent !== cancel) return;
          release();
          notify(status);
        };
        utterance.onend = () => {
          if (this.cancelCurrent !== cancel) return;
          release();
          // Some engines deliver onend before clearing their speaking flag.
          // Wait only for the just-finished utterance. A stop during this gap
          // must leave the browser's next (possibly unrelated) voice alone.
          let retries = 5;
          let pending: ReturnType<typeof setTimeout>;
          const stopWaiting = () => {
            clearTimeout(pending);
            this.cancelCurrent = null;
          };
          const advance = () => {
            if (this.cancelCurrent !== stopWaiting) return;
            if (synth.speaking && !synth.pending && retries-- > 0) {
              pending = setTimeout(advance, 16);
              return;
            }
            this.cancelCurrent = null;
            notify("idle");
          };
          this.cancelCurrent = stopWaiting;
          advance();
        };
        utterance.onerror = () => finish("unavailable");
        notify("starting");
        try {
          synth.speak(utterance);
        } catch {
          finish("unavailable");
        }
      };

      // Chromium/Edge often populate getVoices() asynchronously after first call.
      if ((synth.getVoices?.() ?? []).length === 0 && typeof synth.addEventListener === "function") {
        let settled = false;
        const onReady = () => {
          if (settled) return;
          settled = true;
          clearTimeout(waitTimer);
          synth.removeEventListener("voiceschanged", onReady);
          this.cancelCurrent = null;
          startSpeak();
        };
        const waitTimer = setTimeout(onReady, 450);
        this.cancelCurrent = () => {
          if (settled) return;
          settled = true;
          clearTimeout(waitTimer);
          synth.removeEventListener("voiceschanged", onReady);
          this.cancelCurrent = null;
        };
        synth.addEventListener("voiceschanged", onReady, { once: true });
        notify("starting");
        return;
      }

      startSpeak();
    } catch {
      notify("unavailable");
    }
  }
}

export function useLocalSpeech(text: string, english: boolean) {
  const [player] = useState(() => new LocalSpeech());
  const [status, setStatus] = useState<SpeechStatus>("idle");
  useEffect(() => {
    setStatus("idle");
    if (text) prepareLocalSpeech();
    return () => player.stop();
  }, [player, text, english]);

  const active = status === "starting" || status === "speaking";
  function toggle() {
    if (active) {
      player.stop();
      setStatus("idle");
    } else {
      player.play(text, english, 1, setStatus);
    }
  }
  const notice = status === "busy"
    ? (english ? "Another voice is playing. Try again when it stops." : "其他内容正在朗读，请稍后再试。")
    : status === "unavailable"
      ? (english ? "This device cannot read the sample aloud. See the text below." : "当前设备无法朗读，请看示范文字。")
      : "";
  return { status, toggle, notice, active };
}
