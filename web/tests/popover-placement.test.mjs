import assert from "node:assert/strict";
import test from "node:test";
import React from "react";
import renderer, { act } from "react-test-renderer";
import { usePopoverPlacement } from "../src/interview/chat/usePopoverPlacement.ts";

const h = React.createElement;

function installViewportGlobals(t, { innerHeight = 900 } = {}) {
  const prevWindow = globalThis.window;
  const prevResizeObserver = globalThis.ResizeObserver;
  const listeners = new Map();
  const resizeObservers = [];

  globalThis.window = {
    innerHeight,
    visualViewport: {
      height: innerHeight,
      addEventListener() {},
      removeEventListener() {},
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, new Set());
      listeners.get(type).add(fn);
    },
    removeEventListener(type, fn) {
      listeners.get(type)?.delete(fn);
    },
  };

  globalThis.ResizeObserver = class {
    constructor(cb) {
      this.cb = cb;
      this.targets = [];
      resizeObservers.push(this);
    }
    observe(target) {
      this.targets.push(target);
    }
    disconnect() {
      this.disconnected = true;
    }
  };

  t.after(() => {
    globalThis.window = prevWindow;
    if (prevResizeObserver === undefined) {
      delete globalThis.ResizeObserver;
    } else {
      globalThis.ResizeObserver = prevResizeObserver;
    }
  });

  return {
    resizeObservers,
    emitResize() {
      for (const fn of listeners.get("resize") || []) fn();
    },
  };
}

function makeAnchor({ rect, mainRect }) {
  const mainListeners = new Map();
  const mainEl = {
    getBoundingClientRect: () => mainRect.current,
    addEventListener(type, fn) {
      if (!mainListeners.has(type)) mainListeners.set(type, new Set());
      mainListeners.get(type).add(fn);
    },
    removeEventListener(type, fn) {
      mainListeners.get(type)?.delete(fn);
    },
    emit(type) {
      for (const fn of mainListeners.get(type) || []) fn();
    },
  };
  return {
    el: {
      getBoundingClientRect: () => rect.current,
      closest: (selector) => (selector === ".ia-chat-main" ? mainEl : null),
    },
    mainEl,
  };
}

function renderHook(open, anchorRef) {
  let latest;
  function Probe() {
    latest = usePopoverPlacement(open, anchorRef);
    return null;
  }
  let view;
  act(() => {
    view = renderer.create(h(Probe));
  });
  return {
    get current() {
      return latest;
    },
    unmount() {
      act(() => view.unmount());
    },
  };
}

test("usePopoverPlacement keeps centered empty /chat popover clear of 52px topbar including 10px gap", (t) => {
  installViewportGlobals(t, { innerHeight: 900 });
  const rect = { current: { top: 505, bottom: 625 } };
  const mainRect = { current: { top: 52, bottom: 900 } };
  const { el } = makeAnchor({ rect, mainRect });
  const hook = renderHook(true, { current: el });
  t.after(() => hook.unmount());

  assert.equal(hook.current.placement, "top");
  const popoverTop = rect.current.top - 10 - hook.current.maxHeight;
  assert.ok(
    popoverTop >= mainRect.current.top + 12,
    `expected popover top (${popoverTop}) >= topbar bottom + 12px (${mainRect.current.top + 12})`,
  );
  assert.equal(hook.current.maxHeight, 431);
});

test("usePopoverPlacement respects demo banner offset pushed down mainRect.top", (t) => {
  installViewportGlobals(t, { innerHeight: 900 });
  const rect = { current: { top: 520, bottom: 640 } };
  const mainRect = { current: { top: 85, bottom: 900 } };
  const { el } = makeAnchor({ rect, mainRect });
  const hook = renderHook(true, { current: el });
  t.after(() => hook.unmount());

  assert.equal(hook.current.placement, "top");
  const popoverTop = rect.current.top - 10 - hook.current.maxHeight;
  assert.ok(
    popoverTop >= mainRect.current.top + 12,
    `expected popover top (${popoverTop}) >= demo main top + 12px (${mainRect.current.top + 12})`,
  );
  assert.equal(hook.current.maxHeight, 413);
});

test("usePopoverPlacement reclamps when composer grows and shifts upward while open", (t) => {
  const env = installViewportGlobals(t, { innerHeight: 900 });
  const rect = { current: { top: 505, bottom: 625 } };
  const mainRect = { current: { top: 52, bottom: 900 } };
  const { el } = makeAnchor({ rect, mainRect });
  const hook = renderHook(true, { current: el });
  t.after(() => hook.unmount());

  assert.equal(hook.current.maxHeight, 431);
  assert.ok(env.resizeObservers.length > 0, "expected ResizeObserver to observe anchor/main");

  // Simulate adding skill chips / multiline text on centered empty /chat
  rect.current = { top: 430, bottom: 690 };
  act(() => {
    for (const ro of env.resizeObservers) ro.cb();
  });

  const popoverTop = rect.current.top - 10 - hook.current.maxHeight;
  assert.ok(
    popoverTop >= mainRect.current.top + 12,
    `expected reclamped popover top (${popoverTop}) >= ${mainRect.current.top + 12}`,
  );
  assert.equal(hook.current.maxHeight, 356);
});

test("usePopoverPlacement preserves full 460px upward height when composer is anchored at bottom", (t) => {
  installViewportGlobals(t, { innerHeight: 900 });
  const rect = { current: { top: 750, bottom: 880 } };
  const mainRect = { current: { top: 52, bottom: 900 } };
  const { el } = makeAnchor({ rect, mainRect });
  const hook = renderHook(true, { current: el });
  t.after(() => hook.unmount());

  assert.equal(hook.current.placement, "top");
  assert.equal(hook.current.maxHeight, 460);
});

test("usePopoverPlacement flips downward and accounts for 10px gap + 16px bottom clearance", (t) => {
  installViewportGlobals(t, { innerHeight: 600 });
  const rect = { current: { top: 210, bottom: 320 } };
  const mainRect = { current: { top: 52, bottom: 600 } };
  const { el } = makeAnchor({ rect, mainRect });
  const hook = renderHook(true, { current: el });
  t.after(() => hook.unmount());

  assert.equal(hook.current.placement, "bottom");
  const popoverBottom = rect.current.bottom + 10 + hook.current.maxHeight;
  assert.ok(
    popoverBottom <= mainRect.current.bottom - 16,
    `expected popover bottom (${popoverBottom}) <= ${mainRect.current.bottom - 16}`,
  );
  assert.equal(hook.current.maxHeight, 254);
});
