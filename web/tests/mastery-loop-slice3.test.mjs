import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

const WEB_ROOT = path.resolve(import.meta.dirname, "..");

function readRel(relPath) {
  return fs.readFileSync(path.join(WEB_ROOT, relPath), "utf8");
}

test("Slice 3 on-demand gap patch flow wires modal prefill, cloud_concept update & report link without auto-burn", () => {
  const api = readRel("src/api/curriculum.ts");
  assert.match(api, /\/study\/curriculum\/notes\/\$\{noteId\}\/patch-plan/);
  assert.match(api, /\/study\/curriculum\/notes\/\$\{noteId\}\/patch-from-exam/);

  const modal = readRel("src/interview/library/CurriculumAuthorModal.tsx");
  assert.match(modal, /initialInstructions\?: string/);
  assert.match(modal, /patchSummaryHint\?: string \| null/);
  assert.match(modal, /curriculum-author-patch-hint/);
  assert.match(modal, /supports_modes:\s*\["concept_cloud",\s*"update"\]/);

  const split = readRel("src/interview/study-pane/StudySplitPane.tsx");
  assert.match(split, /onPatchFromExam=\{\(\) => void openPatchModalFromExam\(\)\}/);
  assert.match(split, /curriculumApi\.getNotePatchPlan/);
  assert.match(split, /initialInstructions=\{authorInitialInstructions\}/);
  assert.doesNotMatch(split, /createNotePatchTask\(/, "Opening patch modal must never auto-dispatch paid LLM task");

  const report = readRel("src/interview/exam/ExamReport.tsx");
  assert.match(report, /report-patch-note-gaps-btn/);
  assert.match(report, /patchExamId:\s*attempt\.id/);
  assert.match(report, /sourceNoteId && !practice && gapCount > 0/);
});

test("Slice 3 round-2 review fixes guard concept source_repo pollution, patch-plan races, and mobile duration floor", () => {
  const modal = readRel("src/interview/library/CurriculumAuthorModal.tsx");
  assert.match(modal, /initMode === "create" && !initLesson\?\.source_repo && repos\.length > 0/);
  assert.match(modal, /selectedRunner\.runner_type === "cloud_concept" \? undefined : sourceRepo\.trim\(\) \|\| undefined/);
  assert.match(modal, /setSourceRepo\(found\?\.source_repo \|\| ""\)/);

  const split = readRel("src/interview/study-pane/StudySplitPane.tsx");
  assert.match(split, /patchPlanReqSeqRef/);
  assert.match(split, /note\.id !== effectiveNoteId/);
  assert.match(split, /isClientRejection = err instanceof ApiError && err\.status >= 400 && err\.status < 500/);
  assert.match(
    split,
    /setAuthorOpen\(false\);[\s\S]{0,160}\}, \[effectiveNoteId\]\);/,
    "Author modal reset must only run on effectiveNoteId change, never on refreshNonce completion reload",
  );

  const config = readRel("src/interview/exam/ExamConfiguration.tsx");
  assert.match(config, /canDecrement=\{durationStep > \(heavyOpenFloorActive \? minutesToStep\(30\) : 0\)\}/);
  assert.match(config, /disabled: heavyOpenFloorActive && presetMin < 30/);
});
