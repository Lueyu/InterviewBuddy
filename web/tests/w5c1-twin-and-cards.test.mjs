import { readFileSync } from "node:fs";
import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { CoachRetakeCard } from "../src/interview/chat/CoachRetakeCard.tsx";
import { JdBattlegroundCard } from "../src/interview/chat/JdBattlegroundCard.tsx";
import { StudyCurriculumReader } from "../src/interview/study-pane/StudyCurriculumReader.tsx";
import { TwinProfile } from "../src/interview/settings/TwinProfile.tsx";
import { inferBlockLayout, blockCategoryMeta } from "../src/interview/teaching/teachingTypes.ts";
import { TeachingBlockBody } from "../src/interview/teaching/TeachingRenderers.tsx";
import { TeachingLayoutComposer } from "../src/interview/teaching/TeachingLayoutComposer.tsx";
import { setLocale } from "../src/i18n.ts";

test("teaching registry supports coach_retake_card and jd_battleground_card", () => {
  const retakeBlock = { id: "r1", title: "改口", summary: "", type: "coach_retake_card", content_points: ["先结论"], evidence_anchors: ["Gateway:L10"] };
  const jdBlock = { id: "j1", title: "战况图", summary: "", type: "jd_battleground_card", green_home: [], yellow_defense: [], red_danger: [] };
  assert.equal(inferBlockLayout(retakeBlock), "wide");
  assert.equal(inferBlockLayout(jdBlock), "wide");
  const retakeMeta = blockCategoryMeta(retakeBlock, (zh) => zh);
  assert.ok(retakeMeta.shortLabel.length > 0 && retakeMeta.badgeLabel.length > 0);
  const bgMeta = blockCategoryMeta(jdBlock, (_zh, en) => en);
  assert.ok(bgMeta.shortLabel.length > 0 && bgMeta.badgeLabel.length > 0);

  const arrangedHtml = renderToStaticMarkup(
    React.createElement(TeachingLayoutComposer, { messageId: 1, blocks: [retakeBlock, jdBlock], sources: [] }),
  );
  assert.match(arrangedHtml, /改口重练|Coach Retake/);
  assert.match(arrangedHtml, /JD 战况图|JD Battleground/);
});

test("CoachRetakeCard hides stripped delivery_issue, hides script_90s when degraded, and renders covered retake UI in zh-CN & en", () => {
  const fullBlock = {
    id: "r2",
    title: "改口重练建议",
    summary: "",
    type: "coach_retake_card",
    content_points: ["先给 P99 42ms 结果", "再展开 iterative_scan 原理"],
    script_90s: "我在项目中通过 iterative_scan 将召回率从 42% 恢复到 96%。",
    evidence_anchors: ["Gateway outbox.py:L12-48"],
    delivery_issue: {
      habit_id: "missing_quant_metrics",
      user_quote: "大概有三千并发吧",
      coach_tip: "去掉大概，直接报实测数值。",
    },
  };
  const zhHtml = renderToStaticMarkup(
    React.createElement(CoachRetakeCard, { block: fullBlock, language: "zh-CN" }),
  );
  assert.match(zhHtml, /遮住重说/);
  assert.match(zhHtml, /帮我改口重练/);
  assert.match(zhHtml, /大概有三千并发吧/);
  assert.match(zhHtml, /iterative_scan/);

  const enHtml = renderToStaticMarkup(
    React.createElement(CoachRetakeCard, { block: fullBlock, language: "en" }),
  );
  assert.match(enHtml, /Blind Retake|Practice Covered/i);
  assert.doesNotMatch(enHtml, /Logged as assisted practice/);
  assert.match(enHtml, /Gateway outbox.py:L12-48/);

  // Degraded card: script_90s=null, delivery_issue=null -> must render outline-only notice without crash
  const degradedHtml = renderToStaticMarkup(
    React.createElement(CoachRetakeCard, {
      block: {
        id: "r3",
        title: "改口重练建议",
        summary: "",
        type: "coach_retake_card",
        content_points: ["补齐真实系统压测指标"],
        script_90s: null,
        evidence_anchors: [],
        delivery_issue: null,
      },
      language: "zh-CN",
    }),
  );
  assert.match(degradedHtml, /补齐真实系统压测指标/);
  assert.doesNotMatch(degradedHtml, /习惯提醒/);

  // Render through TeachingBlockBody dispatch
  const dispatchHtml = renderToStaticMarkup(
    React.createElement(TeachingBlockBody, { block: fullBlock, sources: [] }),
  );
  assert.match(dispatchHtml, /遮住重说|Practice Covered/i);
});

test("retakes without a supported script only offer outline practice", () => {
  const card = (block, language) => renderToStaticMarkup(
    React.createElement(CoachRetakeCard, { block: { content_points: ["目标"], ...block }, language }),
  );
  for (const data of [
    {},
    { script_90s: "无证据示范", evidence_anchors: [" "] },
    { script_90s: "  ", evidence_anchors: ["用户自述"] },
  ]) {
    for (const locale of ["zh-CN", "en"]) {
      const html = card(data, locale);
      assert.doesNotMatch(html, /coach-retake-(cover-toggle|tts)-btn|含示范参考|Guided reference shown|无证据示范/);
      assert.match(html, /coach-retake-enqueue-retest-btn/);
      assert.match(html, /coach-retake-submit-btn/);
      assert.match(html, locale === "en" ? /assisted practice/i : /辅助练习/);
    }
  }
  const visible = card({ script_90s: "示范内容", evidence_anchors: ["用户自述"], covered_mode_available: false }, "zh-CN");
  assert.match(visible, /示范内容/);
  assert.match(visible, /coach-retake-tts-btn/);
  assert.doesNotMatch(visible, /coach-retake-cover-toggle-btn/);
});

test("JdBattlegroundCard renders 3 zones and 15/30/45m mock controls", () => {
  const bgBlock = {
    id: "j2",
    title: "Senior Agent Architect",
    summary: "",
    type: "jd_battleground_card",
    jd_title: "Senior Agent Architect",
    company: "Acme AI",
    duration_minutes: 30,
    green_home: [{ requirement: "Hybrid RAG & HNSW tuning", evidence: "ProjectCard: rag-engine" }],
    yellow_defense: [{ requirement: "Multi-tenant rate limiting", evidence: "SkillState L3" }],
    red_danger: [{ requirement: "RLHF distributed PPO", reason: "No production evidence" }],
  };
  const zhHtml = renderToStaticMarkup(
    React.createElement(JdBattlegroundCard, { block: bgBlock, language: "zh-CN" }),
  );
  assert.match(zhHtml, /主场/);
  assert.match(zhHtml, /防守/);
  assert.match(zhHtml, /高危/);
  assert.match(zhHtml, /开始语音模拟面/);
  assert.match(zhHtml, /15/);
  assert.match(zhHtml, /30/);
  assert.match(zhHtml, /45/);

  setLocale("en");
  try {
    const enHtml = renderToStaticMarkup(
      React.createElement(TeachingBlockBody, { block: bgBlock, sources: [] }),
    );
    assert.match(enHtml, /Start Voice Mock/i);
  } finally {
    setLocale("zh-CN");
  }
});

test("First visit directs a new user to a project and does not present an invented failure", () => {
  const html = renderToStaticMarkup(React.createElement(TwinProfile, {
    language: "zh-CN",
    initialProfile: {
      needs_cold_start: true, has_active_project: false, degraded: true,
      degraded_reason: "NO_ACTIVE_LLM_CREDENTIALS",
      blocks: { target_focus: [], project_chips: [], combat_power: [], pinned_habits: [] },
    },
  }));
  assert.match(html, /href="\/library\/projects"/);
  assert.match(html, /尚未配置模型/);
  assert.doesNotMatch(html, /生成未完成|twin-cold-start-btn/);
});

test("TwinProfile renders editorial tabs: memory & core dossier, projects & habits, and cold-start action", () => {
  const profile = {
    needs_cold_start: true,
    empty_block_count: 2,
    token_count: 420,
    pack_meta: { pack_id: "ai-engineering", name_zh: "AI Agent", name_en: "AI Engineering", domain_count: 1 },
    competency_domains: [
      { key: "rag_retrieval", name_zh: "RAG 与知识检索架构", name_en: "RAG Retrieval", status: "estimated", independent_count: 2, score_estimate: 3.6, calibrated: false, dimensions: ["混合检索"] },
    ],
    blocks: {
      target_focus: ["目标岗位: ai_agent_engineer (P7)", "JD要求: Multi-Agent 编排"],
      project_chips: ["rag-engine (answerability 92%): 采用 iterative_scan [code_ast]"],
      combat_power: ["强项: Hybrid RAG L4", "近期独立失分: Outbox 锁竞争"],
      pinned_habits: [],
    },
    facts: [
      { id: 11, content: "生产环境峰值 QPS 320", source: "user_statement" },
    ],
    habits: [
      { memory_id: 21, habit_id: "hedge_language", status: "PinnedActive", quote: "大概几千吧", streak: 1 },
    ],
    agent_md: {
      explain_style: ["先给直觉比喻，再落代码边界"],
      exam_rubric: ["ai_agent_engineer P7 严守生产量化与源码依据"],
    },
  };
  const overviewHtml = renderToStaticMarkup(
    React.createElement(TwinProfile, { initialProfile: profile, initialTab: "overview", language: "zh-CN" }),
  );
  assert.match(overviewHtml, /1 个能力域/);
  assert.match(overviewHtml, /RAG 与知识检索架构/);
  assert.match(overviewHtml, /整理项目追问/);
  assert.match(overviewHtml, /twin-cold-start-btn/);

  const memoryHtml = renderToStaticMarkup(
    React.createElement(TwinProfile, { initialProfile: profile, initialTab: "memory", language: "zh-CN" }),
  );
  assert.match(memoryHtml, /历史自动记忆体检/);
  assert.match(memoryHtml, /对内讲解风格/);
  assert.match(memoryHtml, /对外考场标尺/);

  const projectsHtml = renderToStaticMarkup(
    React.createElement(TwinProfile, { initialProfile: profile, initialTab: "projects", language: "zh-CN" }),
  );
  assert.match(projectsHtml, /简历与项目/);
  assert.match(projectsHtml, /还没有简历档案|个人简历档案/);
  assert.match(projectsHtml, /30 问项目追问防线/);
  assert.match(projectsHtml, /表达习惯盯防清单/);
  assert.match(projectsHtml, /这条不准/);
});


test("project intake opens a localized, editable chat topic without submitting or exposing project data", () => {
  for (const [language, expected] of [["zh-CN", /项目.*负责/], ["en", /project.*responsible/i]]) {
    const html = renderToStaticMarkup(React.createElement(TwinProfile, {
      initialProfile: {
        blocks: { target_focus: [], project_chips: ["Private-Demo"], combat_power: [], pinned_habits: [] },
        facts: [], habits: [],
      },
      initialTab: "projects",
      language,
    }));
    const link = html.match(/<a\b[^>]*data-testid="twin-jump-reverse-intake-btn"[^>]*>/)?.[0];
    const href = link?.match(/href="([^"]+)"/)?.[1];
    assert.ok(href?.startsWith("/chat?"));
    const params = new URLSearchParams(href.slice(href.indexOf("?") + 1));
    assert.deepEqual([...params.keys()], ["topic"]);
    assert.match(params.get("topic"), expected);
    assert.doesNotMatch(params.get("topic"), /Private-Demo/);
  }
});

test("TwinProfile does not invent readiness, metrics or narrative evidence from project chips", () => {
  const html = renderToStaticMarkup(React.createElement(TwinProfile, {
    initialProfile: { blocks: { target_focus: [], project_chips: ["Demo project"], combat_power: [], pinned_habits: [] }, facts: [], habits: [] },
    initialTab: "projects",
    language: "zh-CN",
  }));
  assert.match(html, /答题就绪情况未验证/);
  assert.match(html, /尚未生成口述稿/);
  assert.match(html, /尚无分析结果/);
  assert.doesNotMatch(html, /84%|生产量化收益|均有实测代码|代码实证/);
});

test("JdBattlegroundCard, ProvenanceBadge, hairline lists, and narrow containers enforce anti-overflow CSS invariants", () => {
  const editorialCss = readFileSync(new URL("../src/interview/styles/editorial-v5.css", import.meta.url), "utf8");
  const teachingCss = readFileSync(new URL("../src/interview/teaching/teaching.css", import.meta.url), "utf8");
  const chatCss = readFileSync(new URL("../src/interview/chat/chat.css", import.meta.url), "utf8");

  const provBlock = editorialCss.slice(
    editorialCss.indexOf(".interview-app .ib-v5-prov-badge {"),
    editorialCss.indexOf(".interview-app .ib-v5-prov-badge.is-code"),
  );
  assert.doesNotMatch(provBlock, /white-space:\s*nowrap/);
  assert.match(provBlock, /max-width:\s*100%/);
  assert.match(provBlock, /overflow-wrap:\s*anywhere/);

  const hairlineBlock = editorialCss.slice(
    editorialCss.indexOf(".interview-app .ib-v5-hairline-list {"),
    editorialCss.indexOf(".interview-app .ib-v5-hairline-row {"),
  );
  assert.match(hairlineBlock, /list-style:\s*none/);
  assert.match(hairlineBlock, /padding:\s*0/);

  assert.match(editorialCss, /container:\s*jd-battleground\s*\/\s*inline-size/);
  assert.match(editorialCss, /@container\s+jd-battleground\s*\(max-width:\s*760px\)/);
  assert.match(teachingCss, /@container\s*\(max-width:\s*620px\)\s*\{[\s\S]*?\.cp-tb-grid/);
  assert.match(chatCss, /@container\s*\(max-width:\s*620px\)\s*\{[\s\S]*?\.ia-mock-rail/);
  assert.match(chatCss, /@container\s*\(max-width:\s*400px\)\s*\{[\s\S]*?\.ia-chat-workspace\[data-inspector-open="true"\]\s+\.ia-mock-rail/);
  assert.ok(
    chatCss.indexOf("@container (max-width: 400px)") > chatCss.indexOf("@media (max-width: 1120px)"),
    ".ia-mock-rail 400px container rule must follow @media (max-width: 1120px)",
  );
  assert.match(chatCss, /@container\s*\(max-width:\s*560px\)\s*\{[\s\S]*?\.cp-grill-stepper/);
  assert.ok(
    chatCss.indexOf("@container (max-width: 300px)") >
      chatCss.indexOf(".cp-grill-exp-meter"),
    ".cp-grill-stepper 300px container rule must follow its mobile @media override",
  );
  assert.match(chatCss, /@container\s*\(max-width:\s*460px\)\s*\{[\s\S]*?\.cp-cfg-card__grid/);

  const lessonHtml = renderToStaticMarkup(
    React.createElement(StudyCurriculumReader, {
      note: {
        id: 32,
        version_id: 1,
        note_id: 32,
        title: "上海三大厂战况对标",
        kind: "curriculum",
        personal_notes_md: "",
        personal_notes_updated_at: null,
        sections: [],
        due_cards_count: 0,
        total_cards_count: 0,
        updated_at: "2026-12-25T00:00:00Z",
        body: [
          "## 战况",
          "```teaching-block",
          JSON.stringify({
            id: "bg_unit",
            type: "jd_battleground_card",
            title: "字节战况图",
            company: "字节跳动",
            green_home: [{ requirement: "多轮缓存", evidence: "server/app/domains/study/llm_gateway.py · 83%" }],
            yellow_defense: [],
            red_danger: [],
          }),
          "```",
        ].join("\n"),
      },
      repoScanAllowed: true,
      liveDeviceOnline: true,
      cloudSourceAllowed: false,
      onAsk: () => {},
    }),
  );
  assert.match(lessonHtml, /class="cp-tb-card is-self-framed" data-block-type="jd_battleground_card"/);
  assert.doesNotMatch(lessonHtml, /class="cp-tb-card-head"/);
  assert.match(lessonHtml, /ib-v5-prov-badge is-code has-anchor/);
});
