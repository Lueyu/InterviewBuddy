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
    useMobileKeyboardOpen(true);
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
      doc.activeElement = { tagName: "TEXTAREA" };
      vv.height = 466;
      vv.offsetTop = 32;
      vv.dispatchEvent(new Event("resize"));
    });
    assert.equal(root.dataset.cpMobileKeyboard, "open");
    assert.equal(styles.get("--cp-visual-height"), "466px");
    assert.equal(styles.get("--cp-visual-top"), "32px");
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
  for (const file of ["interview", "mobile/mobile-native", "chat/chat", "exam/exam", "library/library", "styles/editorial-v5"]) {
    const css = readFileSync(new URL("../src/interview/" + file + ".css", import.meta.url), "utf8");
    assert.ok(css.includes("@media " + MOBILE_VIEWPORT_QUERY + " {"), file);
  }
  assert.match(MOBILE_VIEWPORT_QUERY, /pointer: coarse/);
  assert.match(MOBILE_VIEWPORT_QUERY, /max-height:/);
});

test("the chat menu and status styles only refer to defined theme tokens", () => {
  const source = (file) => readFileSync(new URL("../src/interview/" + file, import.meta.url), "utf8");
  const css = source("chat/chat.css");
  const palette = source("styles/tokens-v4.css") + source("styles/editorial-v5.css") + css;
  for (const [, name] of css.matchAll(/var\((--cp-(?:accent|status|shadow)[\w-]*)\)/g)) {
    assert.ok(palette.includes(name + ":"), "Missing " + name);
  }
});
