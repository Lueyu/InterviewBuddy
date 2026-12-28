import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

const WEB_ROOT = path.resolve(import.meta.dirname, "..");

function readRel(relPath) {
  return fs.readFileSync(path.join(WEB_ROOT, relPath), "utf8");
}

test("StudyMasteryLoopBar wires Pre -> Post, Hake gain, gap drill and zero left-bar / emoji bans", () => {
  const bar = readRel("src/interview/study-pane/StudyMasteryLoopBar.tsx");
  assert.match(bar, /study-mastery-loop-bar/);
  assert.match(bar, /Hake ⟨g⟩/);
  assert.match(bar, /study-mastery-start-pre-btn/);
  assert.match(bar, /study-mastery-start-post-btn/);
  assert.match(bar, /study-mastery-tutor-gaps-btn/);
  assert.match(bar, /baseline_full/);
  assert.doesNotMatch(bar, /[\u{1F300}-\u{1FAFF}\u2600-\u27BF]/u);

  const css = readRel("src/interview/study-pane/studyPane.css");
  const idx = css.indexOf(".cp-study-mastery-bar");
  assert.ok(idx > 0, "studyPane.css must style .cp-study-mastery-bar");
  const masteryCss = css.slice(idx);
  assert.doesNotMatch(masteryCss, /border-left\s*:/i);
  assert.doesNotMatch(masteryCss, /max-width\s*:\s*360px/i);
  assert.doesNotMatch(masteryCss, /--cp-(?:ok|warn|danger)-text/i);
  assert.match(masteryCss, /--cp-status-pass-fg/);
  assert.match(masteryCss, /--cp-status-partial-fg/);
  assert.match(masteryCss, /--cp-status-gap-fg/);
});

test("ExamConfiguration & ExamWorkspace wire note_id, phase, balanced 5Q default and 4+ open >=30m guard", () => {
  const ws = readRel("src/interview/exam/ExamWorkspace.tsx");
  assert.match(ws, /search\.get\('note_id'\)/);
  assert.match(ws, /search\.get\('phase'\)/);
  assert.match(ws, /sourceNoteId=\{sourceNoteId\}/);

  const cfg = readRel("src/interview/exam/ExamConfiguration.tsx");
  assert.match(cfg, /source_note_id:\s*sourceNoteId/);
  assert.match(cfg, /exam_phase:\s*mode\s*===\s*"test"\s*\?\s*effectivePhase\s*:\s*null/);
  assert.match(cfg, /heavyOpenCount\s*=\s*mix\.open\s*\+\s*mix\.code\s*\+\s*mix\.case_proposal/);
  assert.match(cfg, /heavyOpenFloorActive\s*=\s*heavyOpenCount\s*>=\s*4/);
  assert.match(cfg, /exam-timing-guard-note/);
  assert.match(cfg, /exam-note-binding-banner/);
  assert.match(cfg, /mobile-start-note-exam-btn/);
  assert.doesNotMatch(cfg, /讲义 #\$\{sourceNoteId\}/);

  const report = readRel("src/interview/exam/ExamReport.tsx");
  assert.match(report, /report-back-to-note-hake-btn/);
  assert.match(report, /studyNoteHref/);
});
