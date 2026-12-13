import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { test } from "node:test";
import { formatSourcePreviewText } from "../src/interview/chat/model.ts";
import {
  areSkillsIncompatible,
  BUILTIN_SKILLS,
  extractSlashSkillsFromText,
  getBuiltinSkill,
  mergeCoreAndPackSkills,
  normalizeCompatibleSkills,
  packSkillToBuiltinSpec,
  resolveCoordinatedSkillRole,
  resolveSkillAlias,
  SHARED_SKILL_SPEC,
  toggleCompatibleSkills,
} from "../src/interview/chat/builtinSkills.ts";

test("builtin_skills_v1.json is byte-identical between web and server", () => {
  const fePath = resolve(process.cwd(), "src/interview/chat/builtin_skills_v1.json");
  const bePath = resolve(process.cwd(), "../server/app/domains/study/builtin_skills_v1.json");
  const feHash = createHash("sha256").update(readFileSync(fePath)).digest("hex");
  const beHash = createHash("sha256").update(readFileSync(bePath)).digest("hex");
  assert.equal(feHash, beHash);
  assert.ok(SHARED_SKILL_SPEC.folder_filter.sensitive_filenames.includes("id_rsa"));
  assert.ok(SHARED_SKILL_SPEC.folder_filter.sensitive_filenames.includes("service-account.json"));
  assert.ok(SHARED_SKILL_SPEC.folder_filter.blocked_extensions.includes(".jks"));
});

test("formatSourcePreviewText strips raw UNTRUSTED_SOURCE_V1 / provenance JSON envelopes", () => {
  const envelope = JSON.stringify({
    content: "用户名为 Lueyu，是本系统的核心开发者。",
    provenance: "user_memory",
    updated_at: "2026-12-04T09:22:49+00:00",
  });
  assert.equal(formatSourcePreviewText(envelope), "用户名为 Lueyu，是本系统的核心开发者。");

  const truncatedBare = '{"用户名为 Lueyu，是本系统已验证事实。", "provenance": "2026-12-04T09:22:49';
  assert.equal(formatSourcePreviewText(truncatedBare), "用户名为 Lueyu，是本系统已验证事实。");

  assert.equal(formatSourcePreviewText("普通文本引用摘录"), "普通文本引用摘录");
});

test("extractSlashSkillsFromText only extracts leading consecutive slash commands", () => {
  const one = extractSlashSkillsFromText("/grill InterviewBuddy");
  assert.deepEqual(one.skillIds, ["grill"]);
  assert.equal(one.cleanedText, "InterviewBuddy");

  const multi = extractSlashSkillsFromText("/grill /star 拷打并精修 InterviewBuddy 架构");
  assert.deepEqual(multi.skillIds, ["grill", "review"]);
  assert.deepEqual(multi.skillParamsById, { review: { mode: "star" } });
  assert.equal(multi.cleanedText, "拷打并精修 InterviewBuddy 架构");

  const mockAlias = extractSlashSkillsFromText("/mock 系统设计追问");
  assert.deepEqual(mockAlias.skillIds, ["grill"]);
  assert.deepEqual(mockAlias.skillParamsById, { grill: { mode: "mock" } });

  // Paths, URLs, and mid-sentence /commands must NOT trigger
  assert.deepEqual(extractSlashSkillsFromText("/tmp/test.py 报错了").skillIds, []);
  assert.deepEqual(extractSlashSkillsFromText("帮我对比 /mock 和 /grill 的区别").skillIds, []);
  assert.deepEqual(
    extractSlashSkillsFromText("帮我看下 https://github.com/Lueyu/InterviewBuddy").skillIds,
    [],
  );
});

test("skill mutual exclusion, legacy aliases, Pack overrides, and shared role_priority work consistently", () => {
  assert.equal(areSkillsIncompatible("exam", "grill"), true);
  assert.equal(areSkillsIncompatible("grill", "exam"), true);
  assert.equal(areSkillsIncompatible("grill", "review"), false);

  const exam = getBuiltinSkill("exam");
  const grill = getBuiltinSkill("grill");
  const review = getBuiltinSkill("review");
  assert.ok(exam && grill && review);

  // Legacy aliases map cleanly to Core 5 + default mode params
  const mockAlias = resolveSkillAlias("mock");
  assert.equal(mockAlias.skill?.id, "grill");
  assert.deepEqual(mockAlias.defaultParams, { mode: "mock" });
  assert.equal(getBuiltinSkill("feynman")?.id, "review");
  assert.equal(getBuiltinSkill("jd")?.id, "plan");

  // Toggling incompatible skill replaces conflicting one
  const afterReplace = toggleCompatibleSkills([exam, review], grill);
  assert.deepEqual(
    afterReplace.map((s) => s.id),
    ["review", "grill"],
  );

  const norm = normalizeCompatibleSkills([exam, grill, review]);
  assert.deepEqual(
    norm.kept.map((s) => s.id),
    ["exam", "review"],
  );
  assert.deepEqual(
    norm.dropped.map((s) => s.id),
    ["grill"],
  );

  assert.equal(resolveCoordinatedSkillRole([review, grill]), "interviewer");

  // Pack skill extends/overrides Core catalog cleanly
  const packRepo = packSkillToBuiltinSpec({
    name: "repo",
    title: "仓库深度分析",
    description: "GitHub/local repo dossier",
    command: "/repo",
    pack_id: "ai-engineering",
  });
  const merged = mergeCoreAndPackSkills(BUILTIN_SKILLS, [packRepo]);
  assert.equal(merged.length, 6);
  assert.equal(resolveSkillAlias("profile", merged).skill?.id, "repo");
});
