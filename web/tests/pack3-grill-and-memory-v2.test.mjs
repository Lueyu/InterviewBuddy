import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { MemoryRouter } from "react-router-dom";
import { api } from "../src/api/client.ts";
import { WorkspaceSessionProviderForTest } from "../src/interview/auth/AuthGate.tsx";
import { GrillProgressBar } from "../src/interview/chat/GrillProgressBar.tsx";
import LongTermMemorySection from "../src/interview/library/LongTermMemorySection.tsx";
import { chatPromptLink } from "../src/interview/library/ui.tsx";

function collectText(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ").replace(/\s+/g, " ");
  if (typeof node === "object" && "children" in node) return collectText(node.children);
  return "";
}

test("chatPromptLink forwards optional project_id and import_id query params cleanly", () => {
  assert.equal(
    chatPromptLink("/grill InterviewBuddy", { projectId: 7 }),
    "/chat?prompt=%2Fgrill+InterviewBuddy&project_id=7",
  );
  assert.equal(
    chatPromptLink("/grill 字节面经", { importId: 12 }),
    "/chat?prompt=%2Fgrill+%E5%AD%97%E8%8A%82%E9%9D%A2%E7%BB%8F&import_id=12",
  );
});

test("GrillProgressBar renders AI Agent 3-layer project stepper and interview-exp progress mode", async () => {
  let projTree;
  await act(async () => {
    projTree = create(
      h(GrillProgressBar, {
        grillState: {
          active: true,
          target: "project",
          rubric_pack_id: "tech_ai_agent",
          rubric_pack_label_zh: "AI Agent 社招 · 三层法",
          project_name: "InterviewBuddy",
          current_stage_index: 1,
          stalled_this_turn: true,
          stages: [
            { id: "functional", label_zh: "1. 功能层", label_en: "1. Functional" },
            { id: "design", label_zh: "2. 设计层", label_en: "2. Design" },
            { id: "engineering", label_zh: "3. 工程层", label_en: "3. Engineering" },
            { id: "debrief", label_zh: "4. 复盘卡", label_en: "4. Debrief" },
          ],
        },
      }),
    );
  });
  const projText = collectText(projTree.toJSON());
  assert.match(projText, /GRILL · 项目深挖/);
  assert.match(projText, /InterviewBuddy/);
  assert.match(projText, /AI Agent 社招 · 三层法/);
  assert.match(projText, /已触发图示\/代码拆解与复测/);
  assert.match(projText, /1\. 功能层/);
  assert.match(projText, /2\. 设计层/);
  await act(async () => projTree.unmount());

  let expTree;
  await act(async () => {
    expTree = create(
      h(GrillProgressBar, {
        grillState: {
          active: true,
          target: "interview_exp",
          rubric_pack_id: "interview_exp",
          rubric_pack_label_zh: "面经刷题 · 拷打教学闭环",
          questions_progress: {
            passed: 2,
            total: 8,
            current_index: 2,
            source_label: "新建 文本文档.txt",
            notes_count: 2,
          },
        },
      }),
    );
  });
  const expText = collectText(expTree.toJSON());
  assert.match(expText, /GRILL · 面经刷题/);
  assert.match(expText, /已通过 2 \/ 8 题 · 当前第 3 题/);
  assert.match(expText, /已剥离 2 条非题目备忘/);
  await act(async () => expTree.unmount());
});

test("LongTermMemorySection renders Legacy Noise Cleanup banner, SUPERSEDE trail, and archives noise via POST /memory/cleanup-noise", async (t) => {
  const prevWindow = globalThis.window;
  globalThis.window = Object.assign(new EventTarget(), { setTimeout, clearTimeout });
  t.after(() => {
    globalThis.window = prevWindow;
  });
  const postCalls = [];
  let items = [
    {
      id: 1,
      mtype: "TaskCompletion",
      tier: "long_term",
      content: "已记录考试完成：限时练习",
      status: "ACTIVE",
      is_legacy_noise: true,
      noise_reason: "活动流水账日志",
      high_value_group: "noise",
    },
    {
      id: 20,
      mtype: "Feedback",
      tier: "long_term",
      content: "已能用背景-对比-代价讲清自研 Harness 与 1024 保底裁剪",
      status: "ACTIVE",
      is_legacy_noise: false,
      high_value_group: "capability",
      supersedes_id: 12,
      superseded_preview: "不知道 Harness 拦截空召回后具体做哪些步骤",
    },
  ];
  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/memory") return { items, legacy_noise_count: items.filter((i) => i.is_legacy_noise).length };
    throw new Error(`Unexpected GET ${reqPath}`);
  });
  t.mock.method(api, "post", async (reqPath, body) => {
    postCalls.push([reqPath, body]);
    items = items.filter((i) => !i.is_legacy_noise);
    return { archived_count: 1, archived_ids: [1] };
  });

  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        null,
        h(
          WorkspaceSessionProviderForTest,
          { isOwner: true, isDeveloper: false, accountTier: "standard" },
          h(LongTermMemorySection),
        ),
      ),
    );
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));
  });

  const text = collectText(view.toJSON());
  assert.match(text, /可归档 1 条/);
  const archive = view.root.findByProps({ "data-testid": "ltm-noise-cleanup-banner" });
  assert.equal(archive.type, "details");
  assert.equal(Boolean(archive.props.open), false);
  assert.match(collectText(archive), /已从对话检索中排除/);
  assert.equal(view.root.findByProps({ "data-testid": "ltm-filter-all" }).props["aria-pressed"], true);
  assert.match(text, /已更新演进/);
  assert.match(text, /不知道 Harness 拦截空召回后具体做哪些步骤/);
  assert.match(text, /能力与短板/);

  await act(async () => {
    view.root.findByProps({ "data-testid": "ltm-archive-noise-btn" }).props.onClick();
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));
  });

  assert.equal(postCalls.length, 1);
  assert.equal(postCalls[0][0], "/memory/cleanup-noise");
  assert.deepEqual(postCalls[0][1], { ids: [1] });
  await act(async () => view.unmount());
});
