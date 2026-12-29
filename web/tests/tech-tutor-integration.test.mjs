import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { MemoryRouter } from "react-router-dom";

import { api } from "../src/api/client.ts";
import { packSkillToBuiltinSpec } from "../src/interview/chat/builtinSkills.ts";
import { studyPreview } from "../src/interview/chat/studyPreview.ts";
import { applyClientEffects } from "../src/interview/chat/clientEffects.ts";
import { PolicyDecisionCard } from "../src/interview/chat/PolicyDecisionCard.tsx";

const WEB_ROOT = path.resolve(import.meta.dirname, "..");

function setupDomEnv(t) {
  const prev = {
    window: globalThis.window,
    document: globalThis.document,
    sessionStorage: globalThis.sessionStorage,
  };
  const listeners = new Map();
  const dispatched = [];
  const win = {
    addEventListener(type, fn) {
      const set = listeners.get(type) ?? new Set();
      set.add(fn);
      listeners.set(type, set);
    },
    removeEventListener(type, fn) {
      listeners.get(type)?.delete(fn);
    },
    dispatchEvent(ev) {
      dispatched.push(ev);
      for (const fn of listeners.get(ev.type) ?? []) fn(ev);
      return true;
    },
    setTimeout: globalThis.setTimeout,
  };
  const store = new Map();
  globalThis.window = win;
  globalThis.document = { querySelector: () => null };
  globalThis.sessionStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  };
  t.after(() => {
    globalThis.window = prev.window;
    globalThis.document = prev.document;
    globalThis.sessionStorage = prev.sessionStorage;
  });
  return { dispatched };
}

function collectText(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ");
  return collectText(node.children);
}

test("packSkillToBuiltinSpec hydrates /tech-tutor with graduation-cap icon and quick stage params", () => {
  const spec = packSkillToBuiltinSpec({
    name: "tech-tutor",
    title: "可探索架构精讲 (Tech-Tutor v3)",
    description: "闭卷前后测 + 缺口靶向推演 + 可交互 HTML 讲义",
    command: "/tech-tutor",
    pack_id: "ai-engineering",
  });
  assert.equal(spec.id, "tech-tutor");
  assert.equal(spec.command, "/tech-tutor");
  assert.equal(spec.icon, "graduation-cap");
  assert.equal(spec.defaultRole, "coach");
  assert.equal(spec.params.length, 2);
  assert.equal(spec.params[0].key, "stage");
  assert.ok(spec.params[0].options.some((o) => o.value === "html"));
  assert.ok(spec.params[0].options.some((o) => o.value === "patch"));
});

test("studyPreview humanizes curriculum_author create/update/patch_from_exam without leaking raw enums", () => {
  const createPrev = studyPreview(
    {
      invocation_id: 101,
      tool_name: "run_workflow",
      side_effect_level: "PROPOSAL_WRITE",
      idempotency_key: "k-create",
      status: "PENDING_APPROVAL",
      title: "curriculum_author.create",
      summary: "",
      risk_tier: "T2",
      revision: 1,
      arguments: {
        workflow: "curriculum_author",
        action: "create",
        params: {
          topic: "05B 分代滚动压缩与 Token 预算",
          content_format: "html_explorable",
          runner_type: "cloud_concept",
          user_instructions: "补一个压缩水位滑块与 30 秒四块口述骨架",
        },
      },
    },
    false,
  );
  assert.ok(createPrev);
  assert.equal(createPrev.title, "生成可交互 HTML 讲义");
  const joined = createPrev.rows.map((r) => `${r.label}:${r.value}`).join("|");
  assert.match(joined, /可交互实验讲义/);
  assert.match(joined, /云端概念精讲引擎/);
  assert.doesNotMatch(joined, /html_explorable|cloud_concept|curriculum_author/);

  const patchPrev = studyPreview(
    {
      invocation_id: 102,
      tool_name: "run_workflow",
      side_effect_level: "PROPOSAL_WRITE",
      idempotency_key: "k-patch",
      status: "PENDING_APPROVAL",
      title: "curriculum_author.patch_from_exam",
      summary: "",
      risk_tier: "T2",
      revision: 1,
      arguments: {
        workflow: "curriculum_author",
        action: "patch_from_exam",
        params: { note_id: 7, extra_instructions: "补强多租户缓存隔离" },
      },
    },
    false,
  );
  assert.ok(patchPrev);
  assert.equal(patchPrev.title, "按考试失分给讲义打补丁");
  assert.ok(patchPrev.rows.some((r) => r.value.includes("多租户缓存隔离")));

  // P2-2: mode='concept_cloud' must normalize runner label to Cloud Concept Engine and hide dirty source_repo
  const conceptFallbackPrev = studyPreview(
    {
      invocation_id: 103,
      tool_name: "run_workflow",
      side_effect_level: "PROPOSAL_WRITE",
      idempotency_key: "k-concept",
      status: "PENDING_APPROVAL",
      title: "curriculum_author.create",
      summary: "",
      risk_tier: "T2",
      revision: 1,
      arguments: {
        workflow: "curriculum_author",
        action: "create",
        params: {
          topic: "05C 观测折叠",
          mode: "concept_cloud",
          content_format: "html_explorable",
          runner_type: "builtin",
          source_repo: "dirty-repo",
        },
      },
    },
    false,
  );
  assert.ok(conceptFallbackPrev);
  const conceptJoined = conceptFallbackPrev.rows.map((r) => `${r.label}:${r.value}`).join("|");
  assert.match(conceptJoined, /云端概念精讲引擎/);
  assert.doesNotMatch(conceptJoined, /dirty-repo|本机安全读码/);
});

test("applyClientEffects dispatches cp-curriculum-updated and interview-context-changed on refresh_curriculum", (t) => {
  const { dispatched } = setupDomEnv(t);
  const count = applyClientEffects(
    [{ type: "refresh_curriculum", task_id: 55, note_id: 9 }],
    {},
    `test-cur-${Date.now()}`,
  );
  assert.equal(count, 1);
  assert.equal(dispatched.length, 2);
  assert.equal(dispatched[0].type, "cp-curriculum-updated");
  assert.equal(dispatched[0].detail.note_id, 9);
  assert.equal(dispatched[1].type, "interview-context-changed");
});

test("PolicyDecisionCard renders humanized T2 curriculum_author approval card and shows live completion link after approval", async (t) => {
  const { dispatched } = setupDomEnv(t);
  const origPost = api.post;
  api.post = async (pathStr) => {
    if (pathStr === "/tool-invocations/301/approve") {
      return {
        invocation_id: 301,
        session_id: 18,
        tool_name: "run_workflow",
        side_effect_level: "PROPOSAL_WRITE",
        idempotency_key: "k-301",
        status: "EXECUTED",
        title: "curriculum_author.create",
        summary: "",
        risk_tier: "T2",
        revision: 2,
        arguments: {
          workflow: "curriculum_author",
          action: "create",
          params: {
            topic: "05A Prefix KV-Cache",
            content_format: "html_explorable",
            runner_type: "cloud_concept",
          },
        },
        result: {
          ok: true,
          task: {
            task_id: 901,
            note_id: 42,
            status: "COMPLETED",
            content_format: "html_explorable",
            runner_type: "cloud_concept",
          },
        },
        client_effects: [{ type: "refresh_curriculum", task_id: 901, note_id: 42 }],
      };
    }
    throw new Error(`Unexpected api.post(${pathStr})`);
  };
  t.after(() => {
    api.post = origPost;
  });

  const receivedEffects = [];
  let renderer;
  await act(async () => {
    renderer = create(
      h(
        MemoryRouter,
        null,
        h(PolicyDecisionCard, {
          proposal: {
            invocation_id: 301,
            session_id: 18,
            tool_name: "run_workflow",
            side_effect_level: "PROPOSAL_WRITE",
            idempotency_key: "k-301",
            status: "PENDING_APPROVAL",
            title: "curriculum_author.create",
            summary: "",
            risk_tier: "T2",
            revision: 1,
            arguments: {
              workflow: "curriculum_author",
              action: "create",
              params: {
                topic: "05A Prefix KV-Cache",
                content_format: "html_explorable",
                runner_type: "cloud_concept",
              },
            },
          },
          onClientEffects: (effs) => receivedEffects.push(...effs),
        }),
      ),
    );
  });

  const beforeText = collectText(renderer.toJSON());
  assert.match(beforeText, /生成可交互 HTML 讲义/);
  assert.match(beforeText, /云端概念精讲引擎/);
  assert.doesNotMatch(beforeText, /curriculum_author\.create|html_explorable|cloud_concept/);

  const approveBtn = renderer.root
    .findAllByType("button")
    .find((b) => collectText(b.props.children).includes("批准执行"));
  assert.ok(approveBtn, "Expected Approve button on T2 card");

  await act(async () => {
    await approveBtn.props.onClick();
  });

  const doneBox = renderer.root.find((n) => n.props["data-testid"] === "pdc-curriculum-author-done");
  assert.ok(doneBox);
  const openLink = renderer.root.find((n) => n.props["data-testid"] === "pdc-open-curriculum-note-link");
  assert.equal(openLink.props.to, "/chat/18?study_note=42&tab=read");
  assert.ok(receivedEffects.some((e) => e.type === "refresh_curriculum" && e.task_id === 901));
  // P1-2: Historical/already-COMPLETED task cards must NOT re-emit refresh storms on mount
  assert.equal(dispatched.filter((e) => e.type === "cp-curriculum-updated").length, 0);

  const splitSrc = fs.readFileSync(path.join(WEB_ROOT, "src/interview/study-pane/StudySplitPane.tsx"), "utf8");
  assert.match(splitSrc, /cp-curriculum-updated/);
  assert.match(splitSrc, /phase === "queued"/);
  assert.match(splitSrc, /personalDirtyRef/);
  assert.match(splitSrc, /lessonsReqSeqRef/);

  const barSrc = fs.readFileSync(
    path.join(WEB_ROOT, "src/interview/chat/CurriculumAuthorTaskStatusBar.tsx"),
    "utf8",
  );
  assert.doesNotMatch(barSrc, /if \(terminal \|\| isPackWait\) return;/);
  assert.match(barSrc, /pdc-retry-author-sync-btn/);

  await act(async () => {
    renderer.unmount();
  });
});

test("PolicyDecisionCard surfaces DEVICE_OFFLINE retryable rejection message instead of swallowing it silently", async (t) => {
  setupDomEnv(t);
  const origPost = api.post;
  api.post = async () => ({
    invocation_id: 305,
    session_id: 18,
    tool_name: "run_workflow",
    side_effect_level: "PROPOSAL_WRITE",
    idempotency_key: "k-305",
    status: "PENDING_APPROVAL",
    title: "curriculum_author.create",
    summary: "",
    risk_tier: "T2",
    revision: 2,
    arguments: {
      workflow: "curriculum_author",
      action: "create",
      params: { topic: "源码精讲", content_format: "html_explorable", runner_type: "builtin" },
    },
    result: {
      ok: false,
      error_code: "DEVICE_OFFLINE",
      message: "当前无在线 Edge WSS 设备，请运行 interviewbuddy daemon start。",
    },
  });
  t.after(() => {
    api.post = origPost;
  });

  let renderer;
  await act(async () => {
    renderer = create(
      h(
        MemoryRouter,
        null,
        h(PolicyDecisionCard, {
          proposal: {
            invocation_id: 305,
            session_id: 18,
            tool_name: "run_workflow",
            side_effect_level: "PROPOSAL_WRITE",
            idempotency_key: "k-305",
            status: "PENDING_APPROVAL",
            title: "curriculum_author.create",
            summary: "",
            risk_tier: "T2",
            revision: 1,
            arguments: {
              workflow: "curriculum_author",
              action: "create",
              params: { topic: "源码精讲", content_format: "html_explorable", runner_type: "builtin" },
            },
          },
        }),
      ),
    );
  });

  const approveBtn = renderer.root
    .findAllByType("button")
    .find((b) => collectText(b.props.children).includes("批准执行"));
  await act(async () => {
    await approveBtn.props.onClick();
  });

  const alertText = collectText(renderer.toJSON());
  assert.match(alertText, /当前无在线 Edge WSS 设备/);

  await act(async () => {
    renderer.unmount();
  });
});

test("studyPreview and PolicyDecisionCard preserve full curriculum_author instructions beyond 260 chars without ellipsis truncation", async (t) => {
  setupDomEnv(t);
  const longTail = "所有数字标注为「讲义已核对」，末尾附 30 秒口述骨架与 5 条诚实代价表。";
  const longInstructions = `${"本讲义只打透 TurnFuse 外层物理保险丝与保缓存收口。".repeat(12)}${longTail}`;
  assert.ok(longInstructions.length > 260);

  const createPrev = studyPreview(
    {
      invocation_id: 306,
      tool_name: "run_workflow",
      side_effect_level: "PROPOSAL_WRITE",
      idempotency_key: "k-long-create",
      status: "PENDING_APPROVAL",
      title: "curriculum_author.create",
      summary: "",
      risk_tier: "T2",
      revision: 1,
      arguments: {
        workflow: "curriculum_author",
        action: "create",
        params: {
          topic: "05B · TurnFuse 外层物理熔断与保缓存收口",
          content_format: "html_explorable",
          runner_type: "cloud_concept",
          user_instructions: longInstructions,
        },
      },
    },
    false,
  );
  assert.ok(createPrev);
  const instrRow = createPrev.rows.find((r) => r.label === "精修要点");
  assert.ok(instrRow, "Expected 精修要点 row");
  assert.equal(instrRow.value, longInstructions);

  const patchPrev = studyPreview(
    {
      invocation_id: 307,
      tool_name: "run_workflow",
      side_effect_level: "PROPOSAL_WRITE",
      idempotency_key: "k-long-patch",
      status: "PENDING_APPROVAL",
      title: "curriculum_author.patch_from_exam",
      summary: "",
      risk_tier: "T2",
      revision: 1,
      arguments: {
        workflow: "curriculum_author",
        action: "patch_from_exam",
        params: { note_id: 7, extra_instructions: longInstructions },
      },
    },
    false,
  );
  assert.ok(patchPrev);
  const patchRow = patchPrev.rows.find((r) => r.label === "补洞要点");
  assert.ok(patchRow, "Expected 补洞要点 row");
  assert.equal(patchRow.value, longInstructions);

  let renderer;
  await act(async () => {
    renderer = create(
      h(
        MemoryRouter,
        null,
        h(PolicyDecisionCard, {
          proposal: {
            invocation_id: 306,
            session_id: 18,
            tool_name: "run_workflow",
            side_effect_level: "PROPOSAL_WRITE",
            idempotency_key: "k-long-create",
            status: "PENDING_APPROVAL",
            title: "curriculum_author.create",
            summary: "",
            risk_tier: "T2",
            revision: 1,
            arguments: {
              workflow: "curriculum_author",
              action: "create",
              params: {
                topic: "05B · TurnFuse 外层物理熔断与保缓存收口",
                content_format: "html_explorable",
                runner_type: "cloud_concept",
                user_instructions: longInstructions,
              },
            },
          },
        }),
      ),
    );
  });

  const cardText = collectText(renderer.toJSON());
  assert.ok(cardText.includes(longInstructions), "PolicyDecisionCard should render full 精修要点 without truncation");

  await act(async () => {
    renderer.unmount();
  });
});
