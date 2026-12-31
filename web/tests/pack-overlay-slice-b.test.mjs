import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

import {
  BUILTIN_SKILLS,
  extractSlashSkillsFromText,
  mergeCoreAndPackSkills,
  packSkillToBuiltinSpec,
} from "../src/interview/chat/builtinSkills.ts";
import { studyPreview } from "../src/interview/chat/studyPreview.ts";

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
