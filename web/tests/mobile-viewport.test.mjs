import assert from "node:assert/strict";
import test from "node:test";
import { createElement } from "react";
import { act, create } from "react-test-renderer";
import { readFileSync } from "node:fs";
import { MOBILE_VIEWPORT_QUERY, useMobileKeyboardOpen } from "../src/interview/mobile/useMobileViewport.ts";

test("a short viewport after rotation is not a keyboard, and the keyboard releases its space", async (t) => {
  const vv = Object.assign(new EventTarget(), { height: 844, offsetTop: 0, scale: 1 });
  const viewport = Object.assign(new EventTarget(), {
    visualViewport: vv, innerHeight: 844, setTimeout, clearTimeout,
  });
  const moves = [];
  viewport.scrollBy = (options) => moves.push(options.top);
  const styles = new Map();
  const root = {
    dataset: {},
    style: {
      setProperty: (key, value) => styles.set(key, value),
      removeProperty: (key) => styles.delete(key),
    },
  };
  const doc = Object.assign(new EventTarget(), { documentElement: root, activeElement: null });
  for (const [name, value] of Object.entries({ document: doc, window: viewport })) {
    const old = Object.getOwnPropertyDescriptor(globalThis, name);
    Object.defineProperty(globalThis, name, { value, configurable: true });
    t.after(() => old ? Object.defineProperty(globalThis, name, old) : delete globalThis[name]);
  }
  function Probe() {
    useMobileKeyboardOpen(true, { revealField: true });
    return null;
  }
  let view;
  try {
    await act(async () => { view = create(createElement(Probe)); });
    await act(async () => {
      viewport.innerHeight = vv.height = 390;
      vv.dispatchEvent(new Event("resize"));
      viewport.dispatchEvent(new Event("resize"));
    });
    assert.equal(root.dataset.cpMobileKeyboard, undefined);
    await act(async () => {
      viewport.innerHeight = 844;
      doc.activeElement = {
        tagName: "TEXTAREA",
        getBoundingClientRect: () => ({ top: 420, bottom: 640, height: 220 }),
      };
      vv.height = 466;
      vv.offsetTop = 32;
      vv.dispatchEvent(new Event("resize"));
    });
    assert.equal(root.dataset.cpMobileKeyboard, "open");
    assert.equal(styles.get("--cp-visual-height"), "466px");
    assert.equal(styles.get("--cp-visual-top"), "32px");
    assert.deepEqual(moves, [154], "the answer ends 12px above the keyboard");
    await act(async () => vv.dispatchEvent(new Event("scroll")));
    assert.equal(moves.length, 1, "let the user scroll back to read the question");
    doc.activeElement.getBoundingClientRect = () => ({ top: -10, bottom: 170, height: 180 });
    await act(async () => doc.dispatchEvent(new Event("focusin")));
    assert.equal(moves.at(-1), -54, "switching fields can put the new input above the visual viewport");
    await act(async () => {
      doc.activeElement = { tagName: "BUTTON" };
      doc.dispatchEvent(new Event("focusout"));
      doc.dispatchEvent(new Event("focusin"));
    });
    assert.equal(root.dataset.cpMobileKeyboard, "open", "keep the footer away from the pressed control until the viewport recovers");
    assert.equal(moves.at(-1), -54, "do not move the button under the pointer");
    await act(async () => {
      doc.activeElement = null;
      vv.height = 844;
      vv.offsetTop = 0;
      vv.dispatchEvent(new Event("resize"));
    });
    assert.equal(root.dataset.cpMobileKeyboard, undefined);
    assert.equal(styles.size, 0);
    await act(async () => doc.dispatchEvent(new Event("focusout")));
  } finally {
    await act(async () => view?.unmount());
  }
  assert.equal(root.dataset.cpMobileKeyboard, undefined);
  assert.equal(styles.size, 0);
});

test("mobile shell and workspace styles match the same phone and landscape query as React", () => {
  for (const file of [
    "interview", "mobile/mobile-native", "chat/chat", "exam/exam", "library/library", "styles/editorial-v5",
    "library/knowledge", "tasks/tasks", "../public/public", "../podcasts/podcasts", "../components/observability/genaiSpanTree",
  ]) {
    const css = readFileSync(new URL("../src/interview/" + file + ".css", import.meta.url), "utf8");
    assert.ok(css.includes("@media " + MOBILE_VIEWPORT_QUERY + " {"), file);
    assert.ok(!css.includes("@media (max-width: 768px) {"), file + " must also adapt after phone rotation");
  }
  assert.match(MOBILE_VIEWPORT_QUERY, /pointer: coarse/);
  assert.match(MOBILE_VIEWPORT_QUERY, /max-height:/);
});

test("short fine-pointer windows bound both empty and active composers", () => {
  const css = readFileSync(new URL("../src/interview/styles/editorial-v5.css", import.meta.url), "utf8");
  const field = '.ia-chat-composer-box[data-airy-empty="true"] textarea.ia-composer-input';
  const compact = css.lastIndexOf("@media (min-width: 769px) and (max-height: 520px) and (pointer: fine)");
  assert.ok(css.indexOf(field) >= 0 && compact > css.indexOf(field));
  const rule = css.slice(compact).split(field)[1]?.split("}")[0];
  assert.match(rule, /min-height: 32px;/);
  assert.match(rule, /max-height: min\(96px, 28dvh\);/);
  const chat = readFileSync(new URL("../src/interview/chat/chat.css", import.meta.url), "utf8");
  const shortChat = chat.split("@media (min-width: 769px) and (max-height: 520px) and (pointer: fine)")[1];
  assert.match(shortChat?.split("\n}")[0], /\.ia-chat-composer-box textarea\.ia-composer-input\s*\{[^}]*max-height: min\(96px, 28dvh\)/);
});

test("the chat menu and status styles only refer to defined theme tokens", () => {
  const source = (file) => readFileSync(new URL("../src/interview/" + file, import.meta.url), "utf8");
  const css = source("chat/chat.css");
  const palette = source("styles/tokens-v4.css") + source("styles/editorial-v5.css") + css;
  for (const [, name] of css.matchAll(/var\((--cp-(?:accent|status|shadow)[\w-]*)\)/g)) {
    assert.ok(palette.includes(name + ":"), "Missing " + name);
  }
});
