import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter } from "react-router-dom";
import { act, create } from "react-test-renderer";
import { buildVerifiedPairingCommands } from "../src/api/devices.ts";
import { setLocale } from "../src/i18n.ts";
import { CrossDeviceAskCard, EdgeStatusCapsule } from "../src/interview/layout/EdgeStatusCapsule.tsx";

function collectText(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ");
  if (typeof node === "object" && "children" in node) return collectText(node.children);
  return "";
}

async function flushMicrotasks(rounds = 6) {
  for (let i = 0; i < rounds; i += 1) {
    await act(async () => {
      await Promise.resolve();
    });
  }
}

function setupTestEnv({ mobile = true, clipboardReject = false, handleApi }) {
  const prev = {
    window: Object.getOwnPropertyDescriptor(globalThis, "window"),
    document: Object.getOwnPropertyDescriptor(globalThis, "document"),
    navigator: Object.getOwnPropertyDescriptor(globalThis, "navigator"),
    fetch: Object.getOwnPropertyDescriptor(globalThis, "fetch"),
  };
  const calls = [];
  const nav = {
    language: "zh-CN",
    languages: ["zh-CN"],
    clipboard: {
      writeText: clipboardReject
        ? async () => {
            throw new Error("clipboard denied");
          }
        : async () => undefined,
    },
  };
  const win = Object.assign(new EventTarget(), {
    innerWidth: mobile ? 390 : 1440,
    innerHeight: mobile ? 844 : 900,
    navigator: nav,
    location: { origin: "https://interview-buddy.com", pathname: "/chat", search: "", hash: "" },
    matchMedia: (q) => ({
      media: q,
      matches: q.includes("max-width: 768px") ? mobile : q.includes("min-width: 769px") ? !mobile : false,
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
    body: { style: {}, dataset: {} },
    querySelector: () => null,
  });

  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", { value: doc, configurable: true, writable: true });
  Object.defineProperty(globalThis, "navigator", { value: nav, configurable: true, writable: true });
  globalThis.fetch = async (input, init) => {
    const rawUrl = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const parsed = new URL(rawUrl, "https://interview-buddy.com");
    const method = (init?.method ?? "GET").toUpperCase();
    const rec = { method, path: parsed.pathname };
    calls.push(rec);
    if (handleApi) {
      const resp = handleApi(rec);
      if (resp instanceof Response) return resp;
      if (resp !== undefined) return Response.json(resp);
    }
    return Response.json({ items: [] });
  };

  setLocale("zh-CN");
  return {
    calls,
    cleanup() {
      for (const [k, desc] of Object.entries(prev)) {
        if (desc) Object.defineProperty(globalThis, k, desc);
        else delete globalThis[k];
      }
    },
  };
}

test("IB-10: mobile edge sheet removes remote deep_research lie, shows local guidance + last sync time, and never lies on error", async () => {
  const env = setupTestEnv({
    mobile: true,
    clipboardReject: true,
    handleApi: ({ path }) => {
      if (path.endsWith("/devices")) {
        return {
          items: [
            {
              id: 88,
              name: "Workstation-Win11",
              scopes: ["tasks:pull"],
              capabilities: ["codekit", "wss"],
              repos: [],
              byok_sync_consented: false,
              online: true,
              transport: "wss",
              rtt_ms: 15,
              policy_mode: "workspace",
              plugins_count: 1,
              last_seen_at: "2026-12-12T08:30:00Z",
              revoked_at: null,
              queued_tasks_count: 0,
            },
          ],
          total_count: 1,
          online_count: 1,
          queued_tasks_count: 0,
        };
      }
      if (path.endsWith("/devices/approvals/pending")) {
        return { items: [], total_count: 0 };
      }
      return undefined;
    },
  });

  let view;
  try {
    await act(async () => {
      view = create(h(MemoryRouter, null, h(EdgeStatusCapsule)));
    });
    await flushMicrotasks();

    const capsule = view.root.findByProps({ "data-testid": "edge-status-capsule" });
    await act(async () => {
      capsule.props.onClick();
    });
    await flushMicrotasks();

    const sheet = view.root.findByProps({ "data-testid": "mobile-edge-status-sheet" });
    // Unexecutable remote deep_research button must be completely removed
    assert.equal(sheet.findAllByProps({ "data-testid": "mobile-wake-deep-research-btn" }).length, 0);

    const lastSyncEl = sheet.findByProps({ "data-testid": "mobile-edge-last-sync" });
    assert.match(collectText(lastSyncEl), /设备最近活动：2026-12-12/);

    const guidanceEl = sheet.findByProps({ "data-testid": "mobile-edge-local-guidance" });
    const guidanceText = collectText(guidanceEl);
    assert.match(guidanceText, /interviewbuddy research/);
    assert.match(guidanceText, /interviewbuddy daemon start/);

    const sheetText = collectText(sheet);
    assert.match(sheetText, /在线 · 15ms/);
    assert.doesNotMatch(sheetText, /18ms|最近同步时间|云端资料已同步/);
    assert.doesNotMatch(sheetText, /已向本地电脑发送|已发送刷新|已排队|可远程刷新项目深扫/);

    // Clipboard failure must report honest failure, never fake "已复制"
    const copyBtn = sheet.findByProps({ "data-testid": "mobile-copy-desktop-url-btn" });
    await act(async () => {
      await copyBtn.props.onClick();
    });
    await flushMicrotasks();
    assert.doesNotMatch(collectText(copyBtn), /已复制/);
    assert.match(collectText(copyBtn), /剪贴板不可用/);

    // Zero remote RPC calls issued from mobile sheet
    assert.equal(env.calls.filter((c) => c.path.includes("/devices/rpc")).length, 0);
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});

test("IB-09: CrossDeviceAskCard surfaces delivery_failed / 502 errors honestly without claiming execution", async () => {
  const env = setupTestEnv({
    mobile: false,
    handleApi: ({ method, path }) => {
      if (method === "POST" && path.endsWith("/devices/approvals/appr-fail/decide")) {
        return new Response(
          JSON.stringify({
            detail: {
              code: "APPROVAL_DELIVERY_FAILED",
              status: "delivery_failed",
              message: "审批结果投递到本机失败，状态已记为 delivery_failed，一次性同意不会自动重放。",
            },
          }),
          { status: 502, headers: { "Content-Type": "application/json" } },
        );
      }
      if (path.endsWith("/devices/approvals/pending")) {
        return { items: [], total_count: 0 };
      }
      return undefined;
    },
  });

  let view;
  try {
    await act(async () => {
      view = create(
        h(CrossDeviceAskCard, {
          initialApprovals: [
            {
              approval_id: "appr-fail",
              device_id: 101,
              device_name: "Win-Desktop",
              action_kind: "read_slices",
              target_summary: "server/app/main.py:1-20",
              connection_epoch: 1,
              status: "pending",
            },
          ],
        }),
      );
    });
    await flushMicrotasks();

    await act(async () => {
      view.root.findByProps({ "data-testid": "ask-approve-btn-appr-fail" }).props.onClick();
    });
    await flushMicrotasks();

    const errBanner = view.root.findByProps({ "data-testid": "ask-decision-error" });
    const errText = collectText(errBanner);
    assert.match(errText, /投递|失败|失效/);
    assert.doesNotMatch(errText, /已发送|已执行/);
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});

test("IB-12: buildVerifiedPairingCommands uses explicit installed CLI path for both PowerShell 5.1 and POSIX", () => {
  const cmds = buildVerifiedPairingCommands(
    {
      pairing_code: "778899",
      expires_in_seconds: 600,
      byok_sync_consented: false,
      server_url: "https://interview-buddy.example",
      cli_command: "interviewbuddy pair 778899 --server https://interview-buddy.example",
    },
    "https://fallback.example",
  );
  assert.doesNotMatch(cmds.powershell, /&&|\|\|/);
  assert.match(cmds.powershell, /Set-Alias -Name interviewbuddy -Value \$IbExe/);
  assert.match(cmds.powershell, /interviewbuddy\.cmd/);
  assert.match(cmds.powershell, /interviewbuddy daemon start/);
  assert.match(cmds.posix, /"\$\{IB_BIN_DIR:-\$HOME\/\.local\/bin\}"\/interviewbuddy pair 778899/);
  assert.match(cmds.posix, /"\$\{IB_BIN_DIR:-\$HOME\/\.local\/bin\}"\/interviewbuddy daemon start/);
  assert.doesNotMatch(cmds.posix, /\| sh && interviewbuddy /);
});

test("Pairing or mailbox traffic alone cannot advertise a connection or an invented latency", async () => {
  const { isLiveDevice, deviceLatency } = await import("../src/api/devices.ts");
  const paired = { online: true, transport: "offline", rtt_ms: 14 };
  assert.equal(isLiveDevice(paired), false);
  assert.equal(deviceLatency(paired), "");
  assert.equal(deviceLatency({ ...paired, transport: "wss", rtt_ms: null }), "");
  assert.equal(deviceLatency({ ...paired, transport: "wss", rtt_ms: 0 }), "");
  assert.equal(isLiveDevice({ ...paired, transport: "wss", revoked_at: "2026-01-01" }), false);
});
