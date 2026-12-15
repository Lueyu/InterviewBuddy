import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { MemoryRouter } from "react-router-dom";
import { api } from "../src/api/client.ts";
import { PolicyDecisionCard } from "../src/interview/chat/PolicyDecisionCard.tsx";
import { studyPreview } from "../src/interview/chat/studyPreview.ts";
import { applyClientEffects } from "../src/interview/chat/clientEffects.ts";

function setupEnv(t) {
  const prev = {
    window: globalThis.window,
    document: globalThis.document,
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
  const elements = new Map();
  globalThis.localStorage = ls;
  globalThis.sessionStorage = ss;
  globalThis.document = {
    querySelector: (sel) => {
      const m = /\[data-section="([^"]+)"\]/.exec(sel);
      if (!m) return null;
      if (!elements.has(m[1])) {
        const attrs = new Map();
        elements.set(m[1], {
          setAttribute: (k, v) => attrs.set(k, String(v)),
          getAttribute: (k) => attrs.get(k) ?? null,
          scrollIntoView: () => {},
          attrs,
        });
      }
      return elements.get(m[1]);
    },
  };
  globalThis.window = Object.assign(new EventTarget(), {
    localStorage: ls,
    sessionStorage: ss,
    location: { assign: () => {} },
    setTimeout,
    clearTimeout,
  });
  t.after(() => {
    globalThis.window = prev.window;
    globalThis.document = prev.document;
    globalThis.localStorage = prev.localStorage;
    globalThis.sessionStorage = prev.sessionStorage;
  });
  return { elements };
}

function collectText(node) {
  if (!node) return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join("");
  if (node.children) return node.children.map(collectText).join("");
  return "";
}

test("PolicyDecisionCard renders receipt+undo, diff_approve, confirm_phrase, secret_form, deny_with_link, and status_card", async (t) => {
  setupEnv(t);
  const postCalls = [];
  const putCalls = [];

  t.mock.method(api, "post", async (path, body) => {
    postCalls.push([path, body]);
    if (path.includes("/undo")) {
      return { ok: true, client_effects: [{ type: "set_theme", value: "light" }] };
    }
    if (path.endsWith("/approve")) {
      return { invocation_id: 91, status: "EXECUTED", revision: 2 };
    }
    if (path.endsWith("/reject")) {
      return { invocation_id: 91, status: "REJECTED", revision: 2 };
    }
    return { ok: true };
  });
  t.mock.method(api, "put", async (path, body) => {
    putCalls.push([path, body]);
    return { ok: true };
  });

  // 1. T1 receipt + 1-click undo
  const effectsSeen = [];
  let receiptTree;
  await act(async () => {
    receiptTree = create(
      h(
        MemoryRouter,
        null,
        h(PolicyDecisionCard, {
          card: {
            card_kind: "receipt",
            title: "界面主题已切换",
            message: "主题已改为 dark",
            risk_tier: "T1",
            audit_id: 108,
            undo_supported: true,
          },
          onClientEffects: (effs) => effectsSeen.push(...effs),
        }),
      ),
    );
  });
  const undoBtn = receiptTree.root.find((n) => n.type === "button" && collectText(n).includes("撤销"));
  await act(async () => {
    await undoBtn.props.onClick();
  });
  assert.equal(postCalls[0][0], "/config-actions/audit/108/undo");
  assert.equal(effectsSeen[0].type, "set_theme");

  // 2. T2 diff_approve (Before -> After + Approve/Reject)
  let diffTree;
  await act(async () => {
    diffTree = create(
      h(
        MemoryRouter,
        null,
        h(PolicyDecisionCard, {
          proposal: {
            invocation_id: 91,
            tool_name: "propose_settings_patch",
            side_effect_level: "PROPOSAL_WRITE",
            idempotency_key: "1122334455667788",
            status: "PENDING_APPROVAL",
            risk_tier: "T2",
            title: "调整目标岗位",
            summary: "将更新 target_role",
            diff_fields: [{ label: "目标岗位", before: "后端工程师", after: "AI Agent 工程师" }],
            revision: 1,
          },
        }),
      ),
    );
  });
  assert.match(collectText(diffTree.toJSON()), /后端工程师/);
  assert.match(collectText(diffTree.toJSON()), /AI Agent 工程师/);
  const rejectBtn = diffTree.root.find((n) => n.type === "button" && collectText(n).includes("驳回"));
  await act(async () => {
    await rejectBtn.props.onClick();
  });
  assert.equal(postCalls[1][0], "/tool-invocations/91/reject");

  // 3. T3 confirm_phrase (Approve disabled until exact phrase typed)
  let t3Tree;
  await act(async () => {
    t3Tree = create(
      h(
        MemoryRouter,
        null,
        h(PolicyDecisionCard, {
          proposal: {
            invocation_id: 91,
            tool_name: "propose_resource_change",
            side_effect_level: "PROPOSAL_WRITE",
            idempotency_key: "deadbeef1234",
            status: "PENDING_APPROVAL",
            risk_tier: "T3",
            confirm_phrase: "ws-prod",
            title: "删除工作区 ws-prod",
            summary: "不可逆删除",
            revision: 1,
          },
        }),
      ),
    );
  });
  const approveT3Btn = () =>
    t3Tree.root.find((n) => n.type === "button" && collectText(n).includes("批准执行"));
  assert.equal(approveT3Btn().props.disabled, true);
  const phraseInput = t3Tree.root.find((n) => n.type === "input" && n.props.type === "text");
  await act(async () => {
    phraseInput.props.onChange({ target: { value: "wrong" } });
  });
  assert.equal(approveT3Btn().props.disabled, true);
  await act(async () => {
    phraseInput.props.onChange({ target: { value: "ws-prod" } });
  });
  assert.equal(approveT3Btn().props.disabled, false);
  await act(async () => {
    await approveT3Btn().props.onClick();
  });
  assert.equal(postCalls[2][0], "/tool-invocations/91/approve");
  assert.deepEqual(postCalls[2][1], { expected_revision: 1, confirm_text: "ws-prod" });

  // 4. secret_form (masked password input submitting to encrypted settings endpoint)
  let secTree;
  await act(async () => {
    secTree = create(
      h(
        MemoryRouter,
        null,
        h(PolicyDecisionCard, {
          card: {
            card_kind: "secret_form",
            secret_field: "github_pat",
            title: "安全配置 GitHub Token",
            message: "密钥加密直达后端",
          },
        }),
      ),
    );
  });
  const pw = secTree.root.find((n) => n.type === "input" && n.props.type === "password");
  await act(async () => {
    pw.props.onChange({ target: { value: "ghp_1234567890abcdef" } });
  });
  const form = secTree.root.find((n) => n.type === "form");
  await act(async () => {
    await form.props.onSubmit({ preventDefault() {} });
  });
  assert.equal(putCalls[0][0], "/settings/workspace-github");
  assert.equal(putCalls[0][1].token, "ghp_1234567890abcdef");

  // 5. deny_with_link
  let denyTree;
  await act(async () => {
    denyTree = create(
      h(
        MemoryRouter,
        null,
        h(PolicyDecisionCard, {
          card: {
            card_kind: "deny_with_link",
            reason_code: "READONLY_FIELD",
            title: "受保护只读字段",
            message: "能力分仅由独立评测计算。",
            ui_navigate: "/twin",
          },
        }),
      ),
    );
  });
  const link = denyTree.root.find((n) => n.type === "a");
  assert.equal(link.props.href, "/twin");
  assert.match(collectText(denyTree.toJSON()), /能力分仅由独立评测计算/);
});

test("clientEffects handles navigate + highlight with sessionStorage dedup and rejects external URLs", (t) => {
  const { elements } = setupEnv(t);
  const navCalls = [];
  const hlCalls = [];
  const modelCalls = [];
  const soundCalls = [];
  const localeCalls = [];

  const handlers = {
    navigate: (target, hl) => navCalls.push([target, hl]),
    highlight: (target) => hlCalls.push(target),
    setSessionModel: (m) => modelCalls.push(m),
    setTactileSound: (v) => soundCalls.push(v),
    setLocale: (l) => localeCalls.push(l),
  };

  const effects = [
    { type: "navigate", target: "/settings?tab=models", highlight: "asr" },
    { type: "navigate", target: "https://evil.example/phish" },
    { type: "highlight", target: "llm" },
    { type: "set_session_model", value: "deepseek::deepseek-chat" },
    { type: "set_tactile_sound", value: false },
    { type: "set_locale", value: "en-US" },
  ];

  const count1 = applyClientEffects(effects, handlers, "msg:501");
  assert.equal(count1, 5);
  assert.deepEqual(navCalls, [["/settings?tab=models", "asr"]]);
  assert.deepEqual(hlCalls, ["llm"]);
  assert.equal(elements.get("llm")?.getAttribute("data-highlight"), "true");
  assert.deepEqual(modelCalls, ["deepseek::deepseek-chat"]);
  assert.deepEqual(soundCalls, [false]);
  assert.deepEqual(localeCalls, ["en"]);

  // Replay with same dedupKey is ignored
  const count2 = applyClientEffects(effects, handlers, "msg:501");
  assert.equal(count2, 0);
  assert.equal(navCalls.length, 1);
});

test("undo needs explicit success and both receipt types retain their undone state on reload", async (t) => {
  setupEnv(t);
  const card = { card_kind: "receipt", audit_id: 8, undo_supported: true };
  const proposal = { status: "EXECUTED", invocation_id: 14, audit_id: 8, result: { ok: true } };
  let view;
  let refreshes = 0;
  t.mock.method(api, "post", async () => ({ ok: false }));
  await act(async () => {
    view = create(h(MemoryRouter, null, h(PolicyDecisionCard, { card, onMutated: () => refreshes++ })));
  });
  await act(async () => { await view.root.findByType("button").props.onClick(); });
  assert.equal(refreshes, 0);
  assert.match(collectText(view.toJSON()), /未确认撤销成功/);
  assert.doesNotMatch(collectText(view.toJSON()), /已撤销/);
  for (const props of [{ card: { ...card, undone: true } }, { proposal: { ...proposal, undone: true } }]) {
    await act(async () => { view = create(h(MemoryRouter, null, h(PolicyDecisionCard, props))); });
    assert.equal(view.root.findAllByType("button").length, 0);
    assert.match(collectText(view.toJSON()), /已撤销/);
    assert.doesNotMatch(collectText(view.toJSON()), /已批准执行/);
  }
});

test("study approval shows one complete review of approved fields, including legacy missing or truncated previews", async (t) => {
  setupEnv(t);
  const longText = "批准前需要看到最后一行。".repeat(42) + "最终验收";
  for (const [kind, op, params, expected] of [
    ["plan_task", "create", { title: "重放练习", kind: "PRACTICE", due_in_days: 0, est_minutes: 25, acceptance: longText },
      ["新增学习任务", "练习", "25 分钟", "批准当天", "验收标准"]],
    ["note", "propose", { title: "重放练习", body_markdown: longText, tags: ["边界", "幂等"] },
      ["保存学习笔记", "正文", "边界、幂等"]],
  ]) {
    const diff = [{ label: "title", before: "—", after: params.title }];
    const proposal = { invocation_id: 29, status: "PENDING_APPROVAL", title: kind + "." + op, tool_name: "propose_resource_change",
      risk_tier: "T2", idempotency_key: "hidden-client-token", arguments: { kind, op, params: { ...params, ignored: "private marker" } },
      preview_fields: diff, diff_fields: diff, revision: 1 };
    let view;
    await act(async () => { view = create(h(MemoryRouter, null, h(PolicyDecisionCard, { proposal }))); });
    const content = collectText(view.toJSON());
    for (const text of [...expected, longText, "待你确认", "批准执行"]) assert.ok(content.includes(text), text);
    assert.equal(content.split(params.title).length, 2);
    assert.doesNotMatch(content, /IDEM|PRACTICE|T2|private marker|hidden-client-token|body_markdown|plan_task|note\.propose/);
    assert.equal(view.root.findByType("section").props["data-risk-tier"], "T2");
    assert.equal(view.root.findAllByType("button").length, 2);
  }
});

test("a proposed memory shows the entire requested text once, with readable metadata and unchanged controls", async (t) => {
  setupEnv(t);
  const full = "需要确认的内容。".repeat(40) + "\n最后一行仍需审核";
  const params = { content: full, mtype: "KnowledgeGapSignal", tier: "long_term",
    slot_key: null, ttl_days: null, reason: "两次作答遗漏同一前提", extra: "private marker" };
  const diff = Object.entries(params).map(([label, value]) => ({ label, before: "—", after: String(value).slice(0, 200) }));
  const proposal = { tool_name: "propose_resource_change", invocation_id: 12, revision: 4, risk_tier: "T2",
    status: "PENDING_APPROVAL", title: "memory.create", summary: "由 memory.edit_approval 控制",
    arguments: { kind: "memory", op: "create", params }, diff_fields: diff, preview_fields: diff };
  const original = structuredClone(proposal);
  let view;
  await act(async () => { view = create(h(MemoryRouter, null, h(PolicyDecisionCard, { proposal }))); });
  const text = collectText(view.toJSON());
  for (const s of ["保存记忆", "薄弱信号", "长期", params.reason, "驳回", "批准执行"]) assert.ok(text.includes(s), s);
  assert.equal(text.split(full).length, 2);
  assert.equal(text.split(full.slice(0, 200)).length, 2);
  assert.doesNotMatch(text, /memory\.|mtype|KnowledgeGapSignal|long_term|ttl_days|slot_key|private marker|未设置/);
  assert.equal(view.root.findByType("section").props["data-risk-tier"], "T2");
  assert.equal(view.root.findAllByType("button").length, 2);
  assert.deepEqual(proposal, original);
});

test("memory previews distinguish storage, short-term expiry and grouping from the proposed text", () => {
  const make = (params, op = "create") => ({ tool_name: "propose_resource_change",
    arguments: { kind: "memory", op, params } });
  const fields = { content: "复习索引", mtype: "WorkingFocus", tier: "short_term", ttl_days: 6, slot_key: "week-1" };
  const shown = studyPreview(make(fields), true);
  assert.equal(shown.title, "Save memory");
  assert.deepEqual(shown.rows.map((r) => r.value), ["复习索引", "Working focus", "Short-term", "6 days", "week-1"]);
  assert.match(JSON.stringify(studyPreview(make({ ...fields, tier: "core", ttl_days: null }), false)), /核心/);
  assert.match(JSON.stringify(studyPreview(make({ ...fields, tier: "auto" }), false)), /自动/);
  assert.equal(studyPreview(make({ ...fields, content: "" }), false), null);
  assert.equal(studyPreview(make(fields, "update"), false), null);
  assert.equal(studyPreview(make(fields, "delete"), false), null);
});
