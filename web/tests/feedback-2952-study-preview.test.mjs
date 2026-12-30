import assert from "node:assert/strict";
import test from "node:test";
import { studyPreview } from "../src/interview/chat/studyPreview.ts";

test("fb:msg:2952 studyPreview always shows target lesson id/title for update even when topic is empty", () => {
  const emptyTopicUpdate = studyPreview(
    {
      invocation_id: 71,
      tool_name: "run_workflow",
      side_effect_level: "PROPOSAL_WRITE",
      idempotency_key: "inv-71",
      status: "PENDING_APPROVAL",
      title: "curriculum_author.update",
      summary: "",
      risk_tier: "T2",
      revision: 1,
      arguments: {
        workflow: "curriculum_author",
        action: "update",
        params: {
          note_id: 40,
          topic: "",
          external_key: null,
          content_format: "html_explorable",
          runner_type: "cloud_concept",
          user_instructions: "纯视觉美化升级",
        },
      },
    },
    false,
  );
  assert.ok(emptyTopicUpdate);
  const targetRow = emptyTopicUpdate.rows.find((r) => r.label === "目标讲义");
  assert.ok(targetRow, "expected 目标讲义 row when note_id is provided even with blank topic");
  assert.match(targetRow.value, /#40/);

  const joined = emptyTopicUpdate.rows.map((r) => `${r.label}:${r.value}`).join("|");
  assert.doesNotMatch(joined, /html_explorable|cloud_concept|curriculum_author/);

  const enrichedUpdate = studyPreview(
    {
      invocation_id: 72,
      tool_name: "run_workflow",
      side_effect_level: "PROPOSAL_WRITE",
      idempotency_key: "inv-72",
      status: "PENDING_APPROVAL",
      title: "curriculum_author.update",
      summary: "",
      risk_tier: "T2",
      revision: 1,
      arguments: {
        workflow: "curriculum_author",
        action: "update",
        params: {
          note_id: 40,
          topic: "05B · TurnFuse：外层物理熔断五道闸与保缓存收口（零源码可交互精讲）",
          external_key: "05b_turnfuse",
          content_format: "html_explorable",
          runner_type: "builtin",
          source_repo: "agent-interview",
        },
      },
    },
    false,
  );
  assert.ok(enrichedUpdate);
  const enrichedTarget = enrichedUpdate.rows.find((r) => r.label === "目标讲义");
  assert.ok(enrichedTarget);
  assert.equal(
    enrichedTarget.value,
    "#40 · 05B · TurnFuse：外层物理熔断五道闸与保缓存收口（零源码可交互精讲）",
  );
  assert.equal(
    enrichedUpdate.rows.filter((r) => r.label === "讲义主题").length,
    0,
    "should not duplicate the title in both 目标讲义 and 讲义主题",
  );

  const patchTarget = studyPreview(
    {
      invocation_id: 73,
      tool_name: "run_workflow",
      side_effect_level: "PROPOSAL_WRITE",
      idempotency_key: "inv-73",
      status: "PENDING_APPROVAL",
      title: "curriculum_author.patch_from_exam",
      summary: "",
      risk_tier: "T2",
      revision: 1,
      arguments: {
        workflow: "curriculum_author",
        action: "patch_from_exam",
        params: { note_id: 7, extra_instructions: "补洞" },
      },
    },
    true,
  );
  assert.ok(patchTarget);
  const enTarget = patchTarget.rows.find((r) => r.label === "Target Lesson");
  assert.ok(enTarget);
  assert.match(enTarget.value, /#7/);
});
