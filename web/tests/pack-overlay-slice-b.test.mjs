import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import React from "react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import renderer, { act } from "react-test-renderer";

import { setLocale } from "../src/i18n.ts";
import { AppQueryProvider } from "../src/query/client.tsx";
import { PackOverlayCard } from "../src/interview/settings/PackOverlayCard.tsx";
import {
  BUILTIN_SKILLS,
  extractSlashSkillsFromText,
  mergeCoreAndPackSkills,
  packSkillToBuiltinSpec,
} from "../src/interview/chat/builtinSkills.ts";
import { studyPreview } from "../src/interview/chat/studyPreview.ts";

const h = React.createElement;
const { create } = renderer;

function textOf(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  return (node.children || []).map(textOf).join("");
}

function setupDom() {
  const prevWindow = globalThis.window;
  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  globalThis.window = {
    location: { origin: "http://localhost", pathname: "/settings", search: "?tab=agent", hash: "" },
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() {
      return true;
    },
  };
  globalThis.document = {
    documentElement: { dataset: {}, setAttribute() {}, removeAttribute() {}, getAttribute: () => null },
    addEventListener() {},
    removeEventListener() {},
  };
  return () => {
    globalThis.window = prevWindow;
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
  };
}

const WEB_ROOT = path.resolve(import.meta.dirname, "..");

test("permanent /pack skill is registered in BUILTIN_SKILLS and parses cleanly for all packs", () => {
  const packSkill = BUILTIN_SKILLS.find((s) => s.id === "pack");
  assert.ok(packSkill, "BUILTIN_SKILLS must include permanent /pack skill");
  assert.equal(packSkill.command, "/pack");
  assert.equal(packSkill.category, "authoring");

  for (const packId of ["ai-engineering", "management-consulting"]) {
    const avail = mergeCoreAndPackSkills(BUILTIN_SKILLS, [
      packSkillToBuiltinSpec({ name: "case", title: "Case", description: "Case", pack_id: packId }),
    ]);
    assert.ok(avail.some((s) => s.id === "pack"), `/pack should be available in ${packId}`);
    const parsed = extractSlashSkillsFromText("/pack 把热词加上 SSSG 和 WACC", avail);
    assert.deepEqual(parsed.skillIds, ["pack"]);
    assert.equal(parsed.cleanedText, "把热词加上 SSSG 和 WACC");
  }
});

test("studyPreview humanizes pack_overlay patch and reset proposals without leaking raw JSON", () => {
  const patchPrev = studyPreview(
    {
      invocation_id: 101,
      tool_name: "propose_resource_change",
      side_effect_level: "PROPOSAL_WRITE",
      idempotency_key: "ov-1",
      status: "PENDING_APPROVAL",
      title: "Patch",
      summary: "",
      arguments: {
        kind: "pack_overlay",
        op: "patch",
        params: {
          summary: "追加消费品热词与 Interviewer-led 流派",
          patch: {
            system_prompt_append_zh: "Interviewer-led",
            asr_hotwords_patch: { add: ["SSSG"] },
          },
        },
      },
      revision: 1,
    },
    false,
  );
  assert.ok(patchPrev);
  assert.match(patchPrev.title, /职业能力包/);
  assert.ok(patchPrev.rows.some((r) => r.value.includes("ASR 专业热词")));
  assert.ok(patchPrev.rows.some((r) => r.value.includes("中文面试官流派指令")));

  const resetPrev = studyPreview(
    {
      invocation_id: 102,
      tool_name: "propose_resource_change",
      side_effect_level: "PROPOSAL_WRITE",
      idempotency_key: "ov-2",
      status: "PENDING_APPROVAL",
      title: "Reset",
      summary: "",
      arguments: {
        kind: "pack_overlay",
        op: "reset",
        params: { sections: ["asr_hotwords_patch", "voice_mock_blueprint_patch"] },
      },
      revision: 1,
    },
    false,
  );
  assert.ok(resetPrev);
  assert.match(resetPrev.title, /恢复职业包默认/);
  assert.ok(resetPrev.rows.some((r) => r.value.includes("ASR 专业热词")));
  assert.ok(resetPrev.rows.every((r) => !r.value.includes("asr_hotwords_patch")));
});

test("PackOverlayCard is wired into AgentInstructionsPanel, query keys, and PolicyDecisionCard", () => {
  const panelSrc = fs.readFileSync(
    path.join(WEB_ROOT, "src/interview/settings/AgentInstructionsPanel.tsx"),
    "utf8",
  );
  assert.match(panelSrc, /PackOverlayCard/);

  const cardSrc = fs.readFileSync(
    path.join(WEB_ROOT, "src/interview/settings/PackOverlayCard.tsx"),
    "utf8",
  );
  assert.match(cardSrc, /\/chat\?topic=%2Fpack/);
  assert.match(cardSrc, /\/packs\/overlay\/active/);
  assert.match(cardSrc, /\/packs\/overlay\/reset/);
  assert.match(cardSrc, /custom_relaxed_rubric/);

  const policySrc = fs.readFileSync(
    path.join(WEB_ROOT, "src/interview/chat/PolicyDecisionCard.tsx"),
    "utf8",
  );
  assert.match(policySrc, /resolveFileDiff/);
  const previewSrc = fs.readFileSync(
    path.join(WEB_ROOT, "src/interview/chat/studyPreview.ts"),
    "utf8",
  );
  assert.match(previewSrc, /"pack_overlay"/);
});

test("PackOverlayCard renders human-readable copy without jargon or placeholder repetition and sizes CTA properly", async () => {
  const teardown = setupDom();
  setLocale("zh-CN");
  let resolveFetch;
  globalThis.fetch = () =>
    new Promise((resolve) => {
      resolveFetch = resolve;
    });

  const router = createMemoryRouter(
    [{ path: "/settings", element: h(AppQueryProvider, null, h(PackOverlayCard)) }],
    { initialEntries: ["/settings?tab=agent"] },
  );

  let view;
  try {
    // Pending / loading state must not show placeholder repetition or internal jargon
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 15));
    });
    const pendingText = textOf(view.toJSON());
    assert.doesNotMatch(pendingText, /当前绑定：当前职业包/);
    assert.doesNotMatch(pendingText, /稀疏补丁|T2 Diff|Rubric|流派提示词/);

    // Resolve loaded payload
    await act(async () => {
      resolveFetch(
        Response.json({
          pack_id: "ai-engineering",
          name_zh: "互联网技术 / AI 工程",
          name_en: "AI Engineering",
          has_overlay: false,
          version: 0,
          readonly: false,
          custom_relaxed_rubric: false,
          relaxed_rubric_reasons: [],
          modules: [],
          overlay: {},
          export_json: "{}",
        }),
      );
      await new Promise((r) => setTimeout(r, 30));
    });

    const loadedText = textOf(view.toJSON());
    assert.match(loadedText, /互联网技术 \/ AI 工程/);
    assert.match(loadedText, /教练风格/);
    assert.match(loadedText, /评分维度/);
    assert.match(loadedText, /确认预览/);
    assert.doesNotMatch(loadedText, /当前绑定：当前职业包/);
    assert.doesNotMatch(loadedText, /稀疏补丁|T2 Diff|Rubric|流派提示词/);

    const cta = view.root.findByProps({ "data-testid": "pack-overlay-chat-cta" });
    assert.match(cta.props.className, /\bcp-btn\b/);
    assert.match(cta.props.className, /\bcp-btn--primary\b/);
    assert.match(cta.props.className, /\bcp-btn--md\b/);
    assert.match(cta.props.className, /\bia-pack-overlay-primary-cta\b/);

    const actions = view.root.findByProps({ className: "ia-agent-footer-actions ia-pack-overlay-actions" });
    assert.ok(actions.findByProps({ "data-testid": "pack-overlay-export-btn" }));
    assert.ok(actions.findByProps({ "data-testid": "pack-overlay-import-btn" }));
  } finally {
    if (view) await act(async () => view.unmount());
    teardown();
  }

  const css = fs.readFileSync(
    path.join(WEB_ROOT, "src/interview/settings/agent-instructions.css"),
    "utf8",
  );
  assert.match(css, /\.ia-pack-overlay-card \.ia-agent-footer\s*\{[^}]*gap:\s*12px\s+24px/);
  assert.match(css, /\.ia-pack-overlay-card \.ia-agent-guard-note\s*\{[^}]*text-wrap:\s*pretty/);
  const mobileBlock = css.slice(css.indexOf("@media (max-width: 768px)"));
  assert.match(mobileBlock, /\.ia-pack-overlay-card \.ia-agent-guard-note\s*\{[^}]*flex:\s*none/);
  assert.match(css, /\.ia-pack-overlay-card \.ia-pack-overlay-actions \.cp-btn::after\s*\{[^}]*inset-block:/);
  assert.match(css, /\.ia-pack-overlay-card \.ia-pack-overlay-actions \.cp-btn\s*\{[^}]*overflow:\s*visible/);
});
