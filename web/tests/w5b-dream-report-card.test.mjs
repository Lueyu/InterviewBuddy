import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { MemoryRouter } from "react-router-dom";
import { api } from "../src/api/client.ts";
import { setLocale } from "../src/i18n.ts";
import { DreamReportCard } from "../src/interview/chat/DreamReportCard.tsx";

const WEB_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");

function collectText(node) {
  if (!node) return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ");
  if (node.children) return node.children.map(collectText).join(" ");
  return "";
}

test("DreamReportCard renders Dream Morning Report stats, token meter, contradictions, agent.md undo, drafts, and embedded PolicyDecisionCard", async (t) => {
  setLocale("zh-CN");
  t.after(() => setLocale("zh-CN"));

  const postCalls = [];
  t.mock.method(api, "post", async (path, body) => {
    postCalls.push([path, body]);
    if (path.includes("/config-actions/audit/")) {
      return { ok: true, client_effects: [{ type: "refresh_context" }] };
    }
    if (path.endsWith("/approve")) {
      return {
        invocation_id: 301,
        status: "EXECUTED",
        revision: 2,
        audit_id: 502,
      };
    }
    if (path.endsWith("/memory/dream/run")) {
      return { ok: true, status: "completed", run_id: "dream-2" };
    }
    return { ok: true };
  });

  const sampleReport = {
    run_id: "dream-1-2026-12-12",
    status: "completed",
    date_shanghai: "2026-12-12",
    tokens_used: 120000,
    nightly_token_budget: 1000000,
    budget_exhausted: false,
    consolidated_count: 4,
    contradictions_linked: 2,
    agent_md_updated: true,
    agent_md_audit_id: 88,
    agent_md_summary: "新增对内讲解偏好：先给生活类比再展开细节",
    delivery_habits_updated: 1,
    proposed_items: [
      { kind: "memory_candidate", mtype: "KnowledgeGapSignal", content: "Hybrid RAG 缺少 RRF 融合说明" },
      { kind: "plan_task", task_kind: "RETEST", title: "复测：RRF 倒数排名融合" },
    ],
    pregenerated_retest_drafts: [
      {
        title: "明日复测：RRF 融合与 Cross-Encoder",
        target_skill: "RAG Retrieval",
        question_stem: "为什么 RRF 对分数尺度不敏感？请结合你的项目说明。",
      },
    ],
    pregenerated_podcast_script: {
      title: "12月12日 晨间复盘播客",
      topic: "Hybrid RAG 融合与排序边界",
      estimated_minutes: 5,
      script_text: "早上好，昨晚我们梳理了你在 Hybrid RAG 里的 RRF 融合盲区……",
    },
    approval_mode: "required",
    tool_invocation_id: 301,
    tool_proposal: {
      invocation_id: 301,
      tool_name: "dreaming_batch_apply",
      side_effect_level: "PROPOSAL_WRITE",
      idempotency_key: "dream-idem-301",
      status: "PENDING_APPROVAL",
      risk_tier: "T2",
      title: "确认昨夜 Dreaming 批量提案（2 项）",
      summary: "新增 1 条薄弱信号记忆 + 1 条明日 RETEST 复测任务",
      diff_fields: [
        { label: "记忆候选", before: "—", after: "Hybrid RAG 缺少 RRF 融合说明" },
        { label: "RETEST 任务", before: "—", after: "复测：RRF 倒数排名融合" },
      ],
      revision: 1,
    },
  };

  let tree;
  await act(async () => {
    tree = create(
      h(
        MemoryRouter,
        null,
        h(DreamReportCard, {
          report: sampleReport,
        }),
      ),
    );
  });

  const textZh = collectText(tree.toJSON());
  assert.match(textZh, /梦境晨报/);
  assert.match(textZh, /120,000/);
  assert.match(textZh, /1,000,000|1M/);
  assert.match(textZh, /4/);
  assert.match(textZh, /2/);
  assert.match(textZh, /agent\.md/);
  assert.match(textZh, /撤销/);
  assert.match(textZh, /为什么 RRF 对分数尺度不敏感/);
  assert.match(textZh, /12月12日 晨间复盘播客/);
  assert.match(textZh, /批准执行/);

  // 1-click Undo on agent.md update
  const undoBtn = tree.root.find((n) => n.type === "button" && collectText(n).includes("撤销"));
  await act(async () => {
    await undoBtn.props.onClick();
  });
  assert.equal(postCalls[0][0], "/config-actions/audit/88/undo");

  // Approve embedded PolicyDecisionCard
  const approveBtn = tree.root.find((n) => n.type === "button" && collectText(n).includes("批准执行"));
  await act(async () => {
    await approveBtn.props.onClick();
  });
  assert.equal(postCalls[1][0], "/tool-invocations/301/approve");

  // English locale rendering
  await act(async () => {
    setLocale("en");
  });
  const textEn = collectText(tree.toJSON());
  assert.match(textEn, /Dream Morning Report/i);
  assert.match(textEn, /Token Budget|Nightly Token/i);
  assert.match(textEn, /Contradictions/i);
});

test("DreamReportCard fetches latest report, renders BYOK_REQUIRED skip, and uses Light/Dark + 390px responsive styles", async (t) => {
  setLocale("zh-CN");
  t.mock.method(api, "get", async (path) => {
    assert.equal(path, "/memory/dream-reports/latest");
    return {
      report: {
        run_id: "dream-skip-1",
        status: "skipped",
        reason_code: "BYOK_REQUIRED",
        date_shanghai: "2026-12-12",
        tokens_used: 0,
        nightly_token_budget: 1000000,
        budget_exhausted: false,
        consolidated_count: 0,
        contradictions_linked: 0,
        agent_md_updated: false,
        delivery_habits_updated: 0,
        proposed_items: [],
        pregenerated_retest_drafts: [],
        pregenerated_podcast_script: null,
      },
      config: { enabled: false, nightly_token_budget: 1000000, requires_byok: true, has_byok: false },
    };
  });

  let tree;
  await act(async () => {
    tree = create(h(MemoryRouter, null, h(DreamReportCard, {})));
  });

  const text = collectText(tree.toJSON());
  assert.match(text, /BYOK|自带模型 Key/);
  assert.equal(tree.root.findByType("a").props.href, "/settings?tab=models");
  await act(async () => {
    tree.update(h(MemoryRouter, null, h(DreamReportCard, {
      report: { status: "skipped", reason_code: "FUTURE_REASON_CODE", run_id: "skipped" },
    })));
  });
  const skipped = collectText(tree.toJSON());
  assert.match(skipped, /未提供具体原因/);
  assert.doesNotMatch(skipped, /不足 2 小时|FUTURE_REASON_CODE/);

  const source = readFileSync(resolve(WEB_ROOT, "src/interview/chat/DreamReportCard.tsx"), "utf8");
  assert.match(source, /--bg-elevated/);
  assert.match(source, /--text-primary/);
  assert.match(source, /max-width:\s*100%|390px|480px/);
});
