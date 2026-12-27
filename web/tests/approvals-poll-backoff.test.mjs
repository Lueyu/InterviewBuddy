import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { DEVICES_CHANGED_EVENT } from "../src/api/devices.ts";
import { CrossDeviceAskCard } from "../src/interview/layout/EdgeStatusCapsule.tsx";

function installMockPollEnv(fetchHandler) {
  const prev = {
    window: Object.getOwnPropertyDescriptor(globalThis, "window"),
    document: Object.getOwnPropertyDescriptor(globalThis, "document"),
    localStorage: Object.getOwnPropertyDescriptor(globalThis, "localStorage"),
    sessionStorage: Object.getOwnPropertyDescriptor(globalThis, "sessionStorage"),
    fetch: Object.getOwnPropertyDescriptor(globalThis, "fetch"),
  };

  let now = 0;
  let nextId = 1;
  const timers = new Map();

  const schedule = (fn, delay, repeat) => {
    const id = nextId++;
    timers.set(id, {
      id,
      fn,
      delay: Math.max(0, Number(delay) || 0),
      runAt: now + Math.max(0, Number(delay) || 0),
      repeat,
    });
    return id;
  };
  const cancel = (id) => {
    timers.delete(id);
  };

  const mem = () => {
    const m = new Map();
    return {
      getItem: (k) => (m.has(k) ? m.get(k) : null),
      setItem: (k, v) => m.set(k, String(v)),
      removeItem: (k) => m.delete(k),
      clear: () => m.clear(),
    };
  };
  const localStorage = mem();
  const sessionStorage = mem();
  const doc = Object.assign(new EventTarget(), {
    visibilityState: "visible",
    documentElement: { lang: "zh-CN", dataset: {} },
  });
  const win = Object.assign(new EventTarget(), {
    localStorage,
    sessionStorage,
    navigator: { language: "zh-CN", languages: ["zh-CN"] },
    setTimeout: (fn, ms) => schedule(fn, ms, false),
    clearTimeout: cancel,
    setInterval: (fn, ms) => schedule(fn, ms, true),
    clearInterval: cancel,
  });

  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", { value: doc, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: localStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "sessionStorage", { value: sessionStorage, configurable: true, writable: true });
  globalThis.fetch = async (input, init = {}) => {
    const url = typeof input === "string" ? input : input.url;
    return fetchHandler(url, init);
  };

  async function flushMicrotasks() {
    for (let i = 0; i < 6; i += 1) {
      await Promise.resolve();
    }
  }

  async function advanceBy(ms) {
    const target = now + ms;
    while (true) {
      let next = null;
      for (const t of timers.values()) {
        if (t.runAt <= target && (!next || t.runAt < next.runAt)) {
          next = t;
        }
      }
      if (!next) break;
      now = next.runAt;
      if (next.repeat) {
        next.runAt = now + next.delay;
      } else {
        timers.delete(next.id);
      }
      await act(async () => {
        next.fn();
        await flushMicrotasks();
      });
    }
    now = target;
  }

  return {
    win,
    doc,
    advanceBy,
    flushMicrotasks,
    cleanup() {
      timers.clear();
      for (const [k, d] of Object.entries(prev)) {
        if (d) Object.defineProperty(globalThis, k, d);
        else delete globalThis[k];
      }
    },
  };
}

function jsonResponse(status, body, headers = {}) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: new Headers({ "content-type": "application/json", ...headers }),
    json: async () => body,
    text: async () => JSON.stringify(body),
  };
}

test("CrossDeviceAskCard halts polling immediately on 401 and resumes only after cp-session-changed", async () => {
  let pollCount = 0;
  let statusToReturn = 401;
  const env = installMockPollEnv((url) => {
    if (url.includes("/devices/approvals/pending")) {
      pollCount += 1;
      if (statusToReturn === 401) {
        return jsonResponse(401, { code: "UNAUTHORIZED", message: "invalid token" });
      }
      return jsonResponse(200, { items: [], total_count: 0 });
    }
    return jsonResponse(200, {});
  });

  let view;
  try {
    await act(async () => {
      view = create(h(CrossDeviceAskCard, { enabled: true }));
      await env.flushMicrotasks();
    });
    assert.equal(pollCount, 1);

    // Advance 30s (would be 6 more requests with unguarded 5s setInterval)
    await env.advanceBy(30_000);
    assert.equal(pollCount, 1, "Must NOT keep polling after 401 unauthorized");

    // Re-authenticated session resumes polling cleanly
    statusToReturn = 200;
    await act(async () => {
      env.win.dispatchEvent(new CustomEvent("cp-session-changed"));
      await env.flushMicrotasks();
    });
    assert.equal(pollCount, 2, "Must resume once session changes");
  } finally {
    if (view) act(() => view.unmount());
    env.cleanup();
  }
});

test("CrossDeviceAskCard halts polling immediately on 403 and resumes after explicit device refresh", async () => {
  let pollCount = 0;
  let statusToReturn = 403;
  const env = installMockPollEnv((url) => {
    if (url.includes("/devices/approvals/pending")) {
      pollCount += 1;
      if (statusToReturn === 403) {
        return jsonResponse(403, { code: "FORBIDDEN", message: "workspace access denied" });
      }
      return jsonResponse(200, { items: [], total_count: 0 });
    }
    return jsonResponse(200, {});
  });

  let view;
  try {
    await act(async () => {
      view = create(h(CrossDeviceAskCard, { enabled: true }));
      await env.flushMicrotasks();
    });
    assert.equal(pollCount, 1);

    await env.advanceBy(30_000);
    assert.equal(pollCount, 1, "Must NOT keep polling after 403 forbidden");

    statusToReturn = 200;
    await act(async () => {
      env.win.dispatchEvent(new Event(DEVICES_CHANGED_EVENT));
      await env.flushMicrotasks();
    });
    assert.equal(pollCount, 2, "Must resume after explicit devices-changed refresh");
  } finally {
    if (view) act(() => view.unmount());
    env.cleanup();
  }
});

test("CrossDeviceAskCard respects 429 AUTH_RATE_LIMITED Retry-After and exponential backoff before recovering", async () => {
  let pollCount = 0;
  let remaining429s = 2;
  const env = installMockPollEnv((url) => {
    if (url.includes("/devices/approvals/pending")) {
      pollCount += 1;
      if (remaining429s > 0) {
        remaining429s -= 1;
        return jsonResponse(
          429,
          {
            error: {
              code: "AUTH_RATE_LIMITED",
              status: 429,
              message: "请求未能完成。",
              retry_after: 6,
            },
          },
          { "Retry-After": "6" },
        );
      }
      return jsonResponse(200, { items: [], total_count: 0 });
    }
    return jsonResponse(200, {});
  });

  let view;
  try {
    await act(async () => {
      view = create(h(CrossDeviceAskCard, { enabled: true }));
      await env.flushMicrotasks();
    });
    assert.equal(pollCount, 1);

    // 1st 429 (retry_after=6): must back off >= 15s (not hammer every 5s)
    await env.advanceBy(14_000);
    assert.equal(pollCount, 1, "Must back off at least 15s after first 429 (retry_after=6)");

    // At 15s, 2nd attempt fires and hits a 2nd 429 -> exponential backoff doubles to 30s
    await env.advanceBy(1_000);
    assert.equal(pollCount, 2, "Should retry once first 15s backoff window elapses");

    await env.advanceBy(29_000);
    assert.equal(pollCount, 2, "Must double backoff to 30s on consecutive 429");

    // At +30s, 3rd attempt succeeds with 200 (empty pending) and restores 30s idle online cadence
    await env.advanceBy(1_000);
    assert.equal(pollCount, 3, "Should retry after 30s exponential backoff elapses");
    await env.advanceBy(25_000);
    assert.equal(pollCount, 3, "Idle online device with 0 pending approvals must wait 30s");
    await env.advanceBy(5_000);
    assert.equal(pollCount, 4, "Should poll after 30s idle online cadence");
  } finally {
    if (view) act(() => view.unmount());
    env.cleanup();
  }
});

test("CrossDeviceAskCard honors large 429 Retry-After values above 15s floor", async () => {
  let pollCount = 0;
  let rateLimited = true;
  const env = installMockPollEnv((url) => {
    if (url.includes("/devices/approvals/pending")) {
      pollCount += 1;
      if (rateLimited) {
        return jsonResponse(
          429,
          {
            error: {
              code: "API_RATE_LIMITED",
              status: 429,
              message: "请求过于频繁。",
              retry_after: 25,
            },
          },
          { "Retry-After": "25" },
        );
      }
      return jsonResponse(200, { items: [], total_count: 0 });
    }
    return jsonResponse(200, {});
  });

  let view;
  try {
    await act(async () => {
      view = create(h(CrossDeviceAskCard, { enabled: true }));
      await env.flushMicrotasks();
    });
    assert.equal(pollCount, 1);

    // retry_after=25 -> (25 + 2)s = 27s backoff
    await env.advanceBy(26_000);
    assert.equal(pollCount, 1, "Must wait at least Retry-After + 2s buffer (27s)");

    rateLimited = false;
    await env.advanceBy(1_000);
    assert.equal(pollCount, 2, "Should retry once Retry-After + 2s window elapses");
  } finally {
    if (view) act(() => view.unmount());
    env.cleanup();
  }
});

test("CrossDeviceAskCard pauses background polling while tab is hidden and resumes on visibilitychange", async () => {
  let pollCount = 0;
  const env = installMockPollEnv((url) => {
    if (url.includes("/devices/approvals/pending")) {
      pollCount += 1;
      return jsonResponse(200, { items: [], total_count: 0 });
    }
    return jsonResponse(200, {});
  });

  let view;
  try {
    await act(async () => {
      view = create(h(CrossDeviceAskCard, { enabled: true }));
      await env.flushMicrotasks();
    });
    assert.equal(pollCount, 1);

    env.doc.visibilityState = "hidden";
    await env.advanceBy(25_000);
    assert.equal(pollCount, 1, "Must not poll while document is hidden");

    env.doc.visibilityState = "visible";
    await act(async () => {
      env.doc.dispatchEvent(new Event("visibilitychange"));
      await env.flushMicrotasks();
    });
    assert.equal(pollCount, 2, "Must poll once tab becomes visible again");
  } finally {
    if (view) act(() => view.unmount());
    env.cleanup();
  }
});

test("CrossDeviceAskCard slows polling to 30s when no paired device is online and no approval is pending", async () => {
  let pollCount = 0;
  const env = installMockPollEnv((url) => {
    if (url.includes("/devices/approvals/pending")) {
      pollCount += 1;
      return jsonResponse(200, { items: [], total_count: 0 });
    }
    return jsonResponse(200, {});
  });

  let view;
  try {
    await act(async () => {
      view = create(h(CrossDeviceAskCard, { enabled: true, hasOnlineDevice: false }));
      await env.flushMicrotasks();
    });
    assert.equal(pollCount, 1);

    await env.advanceBy(25_000);
    assert.equal(pollCount, 1, "Offline device with no pending approvals must wait 30s");

    await env.advanceBy(5_000);
    assert.equal(pollCount, 2, "Should poll after 30s offline interval");
  } finally {
    if (view) act(() => view.unmount());
    env.cleanup();
  }
});

test("CrossDeviceAskCard preserves 429 backoff across hidden->visible toggle, caps at 60s, and stops on unmount", async () => {
  let pollCount = 0;
  const env = installMockPollEnv((url) => {
    if (url.includes("/devices/approvals/pending")) {
      pollCount += 1;
      return jsonResponse(
        429,
        {
          error: {
            code: "AUTH_RATE_LIMITED",
            status: 429,
            message: "请求未能完成。",
            retry_after: 6,
          },
        },
        { "Retry-After": "6" },
      );
    }
    return jsonResponse(200, {});
  });

  let view;
  try {
    await act(async () => {
      view = create(h(CrossDeviceAskCard, { enabled: true }));
      await env.flushMicrotasks();
    });
    assert.equal(pollCount, 1);

    // Toggle hidden -> visible during active 429 backoff: must NOT fire immediately
    env.doc.visibilityState = "hidden";
    await act(async () => {
      env.doc.dispatchEvent(new Event("visibilitychange"));
      await env.flushMicrotasks();
    });
    env.doc.visibilityState = "visible";
    await act(async () => {
      env.doc.dispatchEvent(new Event("visibilitychange"));
      await env.flushMicrotasks();
    });
    assert.equal(pollCount, 1, "hidden->visible toggle must NOT bypass active 429 backoff");

    await env.advanceBy(14_000);
    assert.equal(pollCount, 1, "Must still wait out full 15s backoff window after returning visible");

    // Hit 2nd 429 at +15s -> 30s backoff
    await env.advanceBy(1_000);
    assert.equal(pollCount, 2);

    // Hit 3rd 429 at +30s -> 60s cap
    await env.advanceBy(30_000);
    assert.equal(pollCount, 3);

    // Must wait full 60s cap, then retry at +60s (4th 429) and stay capped at 60s (not 120s)
    await env.advanceBy(59_000);
    assert.equal(pollCount, 3, "3rd 429 must back off for 60s max cap");
    await env.advanceBy(1_000);
    assert.equal(pollCount, 4);

    await env.advanceBy(59_000);
    assert.equal(pollCount, 4, "4th 429 must remain capped at 60s");
    await env.advanceBy(1_000);
    assert.equal(pollCount, 5, "Should retry at 60s max cap without exceeding 60s");

    // Unmount must stop all timers and detach event listeners
    act(() => view.unmount());
    view = null;
    await env.advanceBy(120_000);
    await act(async () => {
      env.win.dispatchEvent(new CustomEvent("cp-session-changed"));
      env.win.dispatchEvent(new Event(DEVICES_CHANGED_EVENT));
      env.doc.dispatchEvent(new Event("visibilitychange"));
      await env.flushMicrotasks();
    });
    assert.equal(pollCount, 5, "Must issue 0 polls after unmount");
  } finally {
    if (view) act(() => view.unmount());
    env.cleanup();
  }
});

test("CrossDeviceAskCard ignores stale in-flight 401 from previous session after cp-session-changed", async () => {
  let pollCount = 0;
  let resolveFirst;
  let firstSignal;
  const env = installMockPollEnv((url, init) => {
    if (url.includes("/devices/approvals/pending")) {
      pollCount += 1;
      if (pollCount === 1) {
        firstSignal = init?.signal;
        return new Promise((resolve) => {
          resolveFirst = resolve;
        });
      }
      return jsonResponse(200, { items: [], total_count: 0 });
    }
    return jsonResponse(200, {});
  });

  let view;
  try {
    await act(async () => {
      view = create(h(CrossDeviceAskCard, { enabled: true }));
      await env.flushMicrotasks();
    });
    assert.equal(pollCount, 1);

    // Session switches while poll #1 is still in-flight
    await act(async () => {
      env.win.dispatchEvent(new CustomEvent("cp-session-changed"));
      await env.flushMicrotasks();
    });
    assert.equal(firstSignal?.aborted, true, "Stale in-flight request signal should be aborted on session switch");
    assert.equal(pollCount, 2, "New session must immediately trigger a fresh poll");

    // Stale poll #1 resolves late with 401 (worst-case transport ignoring AbortSignal)
    await act(async () => {
      resolveFirst(jsonResponse(401, { code: "UNAUTHORIZED", message: "stale session token" }));
      await env.flushMicrotasks();
    });

    // Polling for the new session must remain alive at 30s idle online cadence (NOT frozen by stale 401)
    await env.advanceBy(30_000);
    assert.equal(pollCount, 3, "Stale 401 from previous session must NOT freeze polling on new session");
  } finally {
    if (view) act(() => view.unmount());
    env.cleanup();
  }
});

test("CrossDeviceAskCard polls every 5s when approvals are pending and relaxes to 30s when online idle", async () => {
  let pollCount = 0;
  let hasPending = true;
  const env = installMockPollEnv((url) => {
    if (url.includes("/devices/approvals/pending")) {
      pollCount += 1;
      return jsonResponse(
        200,
        hasPending
          ? { items: [{ id: "apr_1", status: "pending", action: "read_slices", target: "app.py" }], total_count: 1 }
          : { items: [], total_count: 0 },
      );
    }
    return jsonResponse(200, {});
  });

  let view;
  try {
    await act(async () => {
      view = create(h(CrossDeviceAskCard, { enabled: true, hasOnlineDevice: true }));
      await env.flushMicrotasks();
    });
    assert.equal(pollCount, 1);
    await env.advanceBy(5_000);
    assert.equal(pollCount, 2, "Active pending approval must keep responsive 5s polling");

    hasPending = false;
    await env.advanceBy(5_000);
    assert.equal(pollCount, 3);
    await env.advanceBy(25_000);
    assert.equal(pollCount, 3, "Once approvals clear, idle online polling must relax to 30s");
    await env.advanceBy(5_000);
    assert.equal(pollCount, 4);
  } finally {
    if (view) act(() => view.unmount());
    env.cleanup();
  }
});
