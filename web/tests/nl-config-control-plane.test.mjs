import { beginCookieWorkspace } from "../src/api/localTransport.ts";
import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { MemoryRouter } from "react-router-dom";
import { api } from "../src/api/client.ts";
import { PolicyDecisionCard } from "../src/interview/chat/PolicyDecisionCard.tsx";
import { applyClientEffects, detectDirectUploadIntent } from "../src/interview/chat/clientEffects.ts";

function setupEnv(t) {
  const prev = {
    window: globalThis.window,
    localStorage: globalThis.localStorage,
    sessionStorage: globalThis.sessionStorage,
  };
  const makeStore = () => {
    const map = new Map();
    return {
      getItem: (k) => (map.has(k) ? map.get(k) : null),
      setItem: (k, v) => map.set(k, String(v)),
      removeItem: (k) => map.delete(k),
      clear: () => map.clear(),
    };
  };
  const ls = makeStore();
  const ss = makeStore();
  globalThis.localStorage = ls;
  globalThis.sessionStorage = ss;
  globalThis.window = Object.assign(new EventTarget(), {
    localStorage: ls,
    sessionStorage: ss,
    location: { assign: () => {} },
    setTimeout,
    clearTimeout,
  });
  t.after(() => {
    globalThis.window = prev.window;
    globalThis.localStorage = prev.localStorage;
    globalThis.sessionStorage = prev.sessionStorage;
  });
}

function collectText(node) {
  if (!node) return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join("");
  if (node.children) return node.children.map(collectText).join("");
  return "";
}

test("applyClientEffects dispatches theme/locale/model/sound once per dedupKey and detectDirectUploadIntent routes uploads", (t) => {
  setupEnv(t);
  const calls = [];
  const handlers = {
    setTheme: (v) => calls.push(["theme", v]),
    setLocale: (v) => calls.push(["locale", v]),
    setTactileSound: (v) => calls.push(["sound", v]),
    setSessionModel: (v) => calls.push(["model", v]),
  };
  const effects = [
    { type: "set_theme", value: "dark" },
    { type: "set_locale", value: "en" },
    { type: "set_tactile_sound", enabled: false },
    { type: "set_session_model", model_id: "deepseek::deepseek-chat" },
  ];
  const first = applyClientEffects(effects, handlers, "msg:999");
  assert.equal(first, 4);
  assert.equal(calls.length, 4);

  // Replaying same dedupKey after reload must be a no-op
  const second = applyClientEffects(effects, handlers, "msg:999");
  assert.equal(second, 0);
  assert.equal(calls.length, 4);

  assert.equal(detectDirectUploadIntent("把这份 PDF 存到知识库"), "knowledge_document");
  assert.equal(detectDirectUploadIntent("帮我导入这个简历项目"), "ephemeral_project_upload");
  assert.equal(detectDirectUploadIntent("整理一下这份面经"), "interview_notes");
});

test("ConfigCard submits masked LLM API key directly to encrypted settings endpoint and supports T1 audit undo", async (t) => {
  setupEnv(t);
  beginCookieWorkspace("personal", 101);
  const putCalls = [];
  const postCalls = [];
  t.mock.method(api, "put", async (path, body) => {
    putCalls.push([path, body]);
    return { ok: true };
  });
  t.mock.method(api, "post", async (path, body) => {
    postCalls.push([path, body]);
    return { ok: true, client_effects: [{ type: "set_theme", value: "light" }] };
  });

  // 1. Secret form card
  let tree;
  await act(async () => {
    tree = create(
      h(
        MemoryRouter,
        null,
        h(PolicyDecisionCard, {
          card: {
            kind: "secret_form",
            secret_target: "llm_provider",
            title: "安全配置模型 Provider & API Key",
            preset: "deepseek",
          },
        }),
      ),
    );
  });

  const pwInput = tree.root.find((n) => n.type === "input" && n.props.type === "password");
  await act(async () => {
    pwInput.props.onChange({ target: { value: "sk-test-1234567890abcdef" } });
  });
  const form = tree.root.find((n) => n.type === "form");
  await act(async () => {
    await form.props.onSubmit({ preventDefault() {} });
  });
  assert.equal(putCalls.length, 0, "LLM API key must NEVER be pushed to cloud DB");
  const savedLocalRaw = globalThis.localStorage.getItem("cp:u:101:ws:personal:ib.local_byok.v1");
  assert.ok(savedLocalRaw && savedLocalRaw.includes("sk-test-1234567890abcdef"), "LLM API key must be stored strictly in local browser vault");

  // 2. Audit receipt Undo button
  const receivedEffects = [];
  let undoTree;
  await act(async () => {
    undoTree = create(
      h(
        MemoryRouter,
        null,
        h(PolicyDecisionCard, {
          card: {
            kind: "audit_receipt",
            audit_id: 42,
            title: "已应用界面偏好",
            summary: "主题切换为 dark",
            undo_supported: true,
          },
          onClientEffects: (effs) => receivedEffects.push(...effs),
        }),
      ),
    );
  });
  const undoBtn = undoTree.root.find((n) => n.type === "button" && collectText(n).includes("撤销"));
  await act(async () => {
    await undoBtn.props.onClick();
  });
  assert.equal(postCalls[0][0], "/config-actions/audit/42/undo");
  assert.equal(receivedEffects[0].type, "set_theme");
});

test("ToolProposalCard enforces T3 confirm_phrase before sending approve request with confirm_text", async (t) => {
  setupEnv(t);
  const approveCalls = [];
  t.mock.method(api, "post", async (path, body) => {
    approveCalls.push([path, body]);
    return { invocation_id: 77, status: "EXECUTED", revision: 2 };
  });

  let tree;
  await act(async () => {
    tree = create(
      h(PolicyDecisionCard, {
        proposal: {
          invocation_id: 77,
          tool_name: "propose_archive_project",
          side_effect_level: "PROPOSAL_WRITE",
          idempotency_key: "abcdef1234567890",
          status: "PENDING_APPROVAL",
          risk_tier: "T3",
          confirm_phrase: "CareerPilot",
          title: "归档删除项目：CareerPilot",
          summary: "高危操作",
          diff_fields: [{ label: "项目状态", before: "活跃", after: "已归档" }],
          revision: 1,
        },
      }),
    );
  });

  const approveBtn = () =>
    tree.root.find((n) => n.type === "button" && collectText(n).includes("批准执行"));
  assert.equal(approveBtn().props.disabled, true);

  const confirmInput = tree.root.find((n) => n.type === "input" && n.props.type === "text");
  await act(async () => {
    confirmInput.props.onChange({ target: { value: "CareerPilot" } });
  });
  assert.equal(approveBtn().props.disabled, false);

  await act(async () => {
    await approveBtn().props.onClick();
  });
  assert.equal(approveCalls.length, 1);
  assert.equal(approveCalls[0][0], "/tool-invocations/77/approve");
  assert.deepEqual(approveCalls[0][1], { expected_revision: 1, confirm_text: "CareerPilot" });
});
