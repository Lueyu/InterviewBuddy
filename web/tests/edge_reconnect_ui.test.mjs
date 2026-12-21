import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter } from "react-router-dom";
import { act, create } from "react-test-renderer";
import { buildVerifiedPairingCommands } from "../src/api/devices.ts";
import { setLocale } from "../src/i18n.ts";
import { EdgePairingDrawer } from "../src/interview/layout/EdgeStatusCapsule.tsx";
import { OsCommandTerminal } from "../src/public/PublicChrome.tsx";

function collectText(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ");
  if (typeof node === "object" && "children" in node) return collectText(node.children);
  return "";
}

function setupDomEnv({ clipboardTextSink = [], clickedHrefs = [] } = {}) {
  const prev = {
    window: Object.getOwnPropertyDescriptor(globalThis, "window"),
    document: Object.getOwnPropertyDescriptor(globalThis, "document"),
    navigator: Object.getOwnPropertyDescriptor(globalThis, "navigator"),
  };
  const nav = {
    language: "zh-CN",
    languages: ["zh-CN"],
    userAgent: "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    clipboard: {
      writeText: async (text) => {
        clipboardTextSink.push(text);
      },
    },
  };
  const win = Object.assign(new EventTarget(), {
    innerWidth: 1440,
    innerHeight: 900,
    navigator: nav,
    location: {
      origin: "https://interview-buddy.com",
      pathname: "/settings",
      search: "",
      hash: "",
      assign: (href) => clickedHrefs.push(href),
    },
    matchMedia: (q) => ({
      media: q,
      matches: q.includes("min-width: 769px"),
      addEventListener() {},
      removeEventListener() {},
    }),
    setTimeout: globalThis.setTimeout.bind(globalThis),
    clearTimeout: globalThis.clearTimeout.bind(globalThis),
    setInterval: globalThis.setInterval.bind(globalThis),
    clearInterval: globalThis.clearInterval.bind(globalThis),
  });
  const doc = Object.assign(new EventTarget(), {
    activeElement: null,
    documentElement: { dataset: {}, style: {} },
    body: {
      style: {},
      dataset: {},
      appendChild: () => {},
    },
    createElement: (tag) => ({
      tagName: tag.toUpperCase(),
      href: "",
      style: {},
      click() {
        clickedHrefs.push(this.href);
      },
      remove() {},
    }),
    querySelector: () => null,
  });

  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", { value: doc, configurable: true, writable: true });
  Object.defineProperty(globalThis, "navigator", { value: nav, configurable: true, writable: true });
  setLocale("zh-CN");
  return () => {
    for (const [k, desc] of Object.entries(prev)) {
      if (desc) Object.defineProperty(globalThis, k, desc);
      else delete globalThis[k];
    }
  };
}

test("EdgePairingDrawer prioritizes one-click wake and short `interviewbuddy up` command for offline paired devices", async () => {
  const clickedHrefs = [];
  const copied = [];
  const cleanup = setupDomEnv({ clipboardTextSink: copied, clickedHrefs });
  let refreshes = 0;
  let view;
  try {
    const offlineDevice = {
      id: 42,
      name: "Lueyu-Workstation",
      scopes: ["tasks:pull"],
      capabilities: ["codekit", "wss"],
      repos: [],
      byok_sync_consented: false,
      online: false,
      transport: "offline",
      rtt_ms: null,
      policy_mode: "workspace",
      plugins_count: 1,
      last_seen_at: "2026-12-21T06:00:00Z",
      revoked_at: null,
      queued_tasks_count: 0,
    };
    await act(async () => {
      view = create(
        h(
          MemoryRouter,
          null,
          h(EdgePairingDrawer, {
            open: true,
            onClose: () => {},
            devices: [offlineDevice],
            onRefreshDevices: () => {
              refreshes += 1;
            },
          }),
        ),
      );
    });

    const reconnectCard = view.root.findByProps({ "data-testid": "edge-drawer-reconnect-card" });
    assert.match(collectText(reconnectCard), /重连已配对电脑/);
    assert.match(collectText(reconnectCard), /Lueyu-Workstation/);

    const cmdCode = view.root.findByProps({ "data-testid": "edge-drawer-reconnect-cmd-code" });
    assert.equal(collectText(cmdCode).trim(), "interviewbuddy up");

    const copyBtn = view.root.findByProps({ "data-testid": "edge-drawer-reconnect-copy-btn" });
    await act(async () => {
      await copyBtn.props.onClick();
    });
    assert.deepEqual(copied, ["interviewbuddy up"]);

    const wakeBtn = view.root.findByProps({ "data-testid": "edge-drawer-reconnect-wake-btn" });
    await act(async () => {
      wakeBtn.props.onClick();
    });
    assert.deepEqual(clickedHrefs, ["interviewbuddy://reconnect"]);
    assert.ok(refreshes >= 1);
    const wakingStatus = view.root.findByProps({ "data-testid": "edge-drawer-reconnect-waking-status" });
    assert.match(collectText(wakingStatus), /已发送本机唤醒指令/);
  } finally {
    if (view) await act(async () => view.unmount());
    cleanup();
  }
});

test("OsCommandTerminal hides npx/uvx tabs when registry_published is false and renders them when true", async () => {
  const cleanup = setupDomEnv();
  let view;
  try {
    const unpublished = buildVerifiedPairingCommands({
      pairing_code: "123456",
      expires_in_seconds: 600,
      byok_sync_consented: false,
      server_url: "https://interview-buddy.com",
      cli_command: "interviewbuddy pair 123456 --server https://interview-buddy.com",
      cli_command_npx: "npx -y interviewbuddy pair 123456 --server https://interview-buddy.com",
      registry_published: false,
    });
    assert.equal(unpublished.npx, undefined);

    const published = buildVerifiedPairingCommands({
      pairing_code: "123456",
      expires_in_seconds: 600,
      byok_sync_consented: false,
      server_url: "https://interview-buddy.com",
      cli_command: "interviewbuddy pair 123456 --server https://interview-buddy.com",
      cli_command_npx: "npx -y interviewbuddy pair 123456 --server https://interview-buddy.com && npx -y interviewbuddy up",
      cli_command_uvx: "uv tool install --upgrade interviewbuddy-cli && interviewbuddy pair 123456 --server https://interview-buddy.com && interviewbuddy up",
      registry_published: true,
    });
    assert.match(published.npx, /^npx -y interviewbuddy pair 123456/);
    assert.match(published.uvx, /^uv tool install --upgrade interviewbuddy-cli/);

    await act(async () => {
      view = create(
        h(OsCommandTerminal, {
          testIdPrefix: "reg-os-cmd",
          ...published,
        }),
      );
    });
    const npxTab = view.root.findByProps({ "data-testid": "reg-os-cmd-tab-npx" });
    const uvxTab = view.root.findByProps({ "data-testid": "reg-os-cmd-tab-uvx" });
    assert.equal(npxTab.props["aria-selected"], true);
    assert.match(collectText(view.root.findByProps({ "data-testid": "reg-os-cmd-code" })), /npx -y interviewbuddy/);

    await act(async () => {
      uvxTab.props.onClick();
    });
    assert.match(collectText(view.root.findByProps({ "data-testid": "reg-os-cmd-code" })), /uv tool install --upgrade interviewbuddy-cli/);
  } finally {
    if (view) await act(async () => view.unmount());
    cleanup();
  }
});
