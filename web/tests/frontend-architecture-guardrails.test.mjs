import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const WEB_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const SRC_ROOT = path.join(WEB_ROOT, "src");

const DEFAULT_MAX_TS_LINES = 650;

// Ratcheted ceiling for pre-existing monoliths. Refactored modules
// (TeachingRenderers.tsx, Collections.tsx, ChatWorkspace.tsx and their split
// submodules) must stay permanently <= 650 lines and must NEVER be added here.
const LEGACY_TS_LINE_CEILINGS = {
  "src/interview/dev/EvalConsoleTab.tsx": 1525,
  "src/interview/settings/ModelsRegistryPanel.tsx": 1482,
  "src/interview/library/Questions.tsx": 1395,
  "src/interview/chat/Composer.tsx": 1371,
  "src/interview/InterviewShell.tsx": 1368,
  "src/interview/chat/ContextInspector.tsx": 1319,
  "src/interview/library/CurriculumAuthorModal.tsx": 1318,
  "src/interview/voice/VoiceCallPod.tsx": 1260,
  "src/interview/exam/ExamConfiguration.tsx": 1208,
  "src/interview/voice/useSentenceTts.ts": 1201,
  "src/interview/chat/useChatTurnEngine.ts": 1165,
  "src/interview/chat/ChatMessageThread.tsx": 1135,
  "src/api/devTelemetry.ts": 1079,
  "src/interview/chat/AddContextPopover.tsx": 1055,
  "src/interview/library/Library.tsx": 1052,
  "src/interview/study-pane/StudySplitPane.tsx": 1029,
  "src/interview/chat/model.ts": 1012,
  "src/interview/tasks/TaskCenterDrawer.tsx": 990,
  "src/interview/chat/IngestProgressCard.tsx": 988,
  "src/interview/chat/AgentPartsRail.tsx": 984,
  "src/interview/onboarding/OnboardingWizard.tsx": 976,
  "src/interview/tasks/TaskCenterContext.tsx": 941,
  "src/interview/layout/EdgeStatusCapsule.tsx": 921,
  "src/api/client.ts": 919,
  "src/interview/chat/PolicyDecisionCard.tsx": 913,
  "src/interview/library/InterviewNotes.tsx": 909,
  "src/interview/auth/AccountForm.tsx": 900,
  "src/interview/voice/useBedsideVoiceSession.ts": 885,
  "src/interview/library/Podcasts.tsx": 855,
  "src/interview/settings/VoiceModelSection.tsx": 853,
  "src/interview/library/LongTermMemorySection.tsx": 839,
  "src/interview/exam/TimedExam.tsx": 831,
  "src/api/curriculum.ts": 826,
  "src/public/PublicLandingPage.tsx": 800,
  "src/interview/kit/UnifiedProse.tsx": 799,
  "src/interview/exam/ExamReviewPane.tsx": 794,
  "src/api/auth.ts": 791,
  "src/interview/InterviewSettings.tsx": 789,
  "src/interview/voice/BedsideVoicePage.tsx": 773,
  "src/interview/voice/useVoiceActivityDetector.ts": 761,
  "src/interview/settings/TwinMemoryTab.tsx": 732,
  "src/interview/dev/TrajectoryReplayTab.tsx": 731,
  "src/interview/exam/CodeEditor.tsx": 726,
  "src/interview/settings/RagRetrievalSection.tsx": 695,
  "src/interview/settings/TwinProfile.tsx": 693,
  "src/interview/chat/citationPresentation.ts": 688,
  "src/interview/chat/useConversation.ts": 680,
  "src/interview/CommandPalette.tsx": 674,
  "src/interview/voice/webAudioStreamPlayer.ts": 670,
  "src/interview/chat/builtinSkills.ts": 668,
  "src/interview/chat/DataCards.tsx": 668,
  "src/interview/settings/PluginsAndEdgeCenter.tsx": 666,
  "src/interview/teaching/diagramLayout.ts": 661,
  "src/interview/dev/RsiLabTab.tsx": 655,
};

const MAX_CSS_IMPORTANT_OCCURRENCES = 129;

function walkFiles(dir, predicate) {
  const out = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      if (entry.name === "__tests__" || entry.name === "node_modules") continue;
      out.push(...walkFiles(full, predicate));
    } else if (predicate(full)) {
      out.push(full);
    }
  }
  return out;
}

function toRelPosix(absPath) {
  return path.relative(WEB_ROOT, absPath).replace(/\\/g, "/");
}

function countLines(absPath) {
  const text = fs.readFileSync(absPath, "utf8");
  return text === "" ? 0 : text.replace(/\r?\n$/, "").split(/\r?\n/).length;
}

test("Frontend file-size ratchet: new & refactored TS/TSX modules stay <= 650 lines and legacy monoliths cannot grow", () => {
  const tsFiles = walkFiles(SRC_ROOT, (p) => p.endsWith(".ts") || p.endsWith(".tsx"));
  const violations = [];
  const staleGrandfathered = [];

  for (const file of tsFiles) {
    const rel = toRelPosix(file);
    const lines = countLines(file);
    const ceiling = LEGACY_TS_LINE_CEILINGS[rel] ?? DEFAULT_MAX_TS_LINES;
    if (lines > ceiling) {
      violations.push(`${rel}: ${lines} lines (limit ${ceiling})`);
    }
  }

  for (const [rel, ceiling] of Object.entries(LEGACY_TS_LINE_CEILINGS)) {
    const abs = path.join(WEB_ROOT, rel);
    if (!fs.existsSync(abs)) {
      staleGrandfathered.push(`${rel}: deleted — remove from LEGACY_TS_LINE_CEILINGS`);
    } else if (countLines(abs) <= DEFAULT_MAX_TS_LINES) {
      staleGrandfathered.push(
        `${rel}: now <= ${DEFAULT_MAX_TS_LINES} lines (was ceiling ${ceiling}) — remove from LEGACY_TS_LINE_CEILINGS`,
      );
    }
  }

  assert.deepEqual(
    violations,
    [],
    `TS/TSX file-size ratchet violated:\n${violations.join("\n")}`,
  );
  assert.deepEqual(
    staleGrandfathered,
    [],
    `Stale entries in LEGACY_TS_LINE_CEILINGS:\n${staleGrandfathered.join("\n")}`,
  );
});

test("Refactored monolith roots stay permanently split below 650 lines", () => {
  for (const rel of [
    "src/interview/teaching/TeachingRenderers.tsx",
    "src/interview/library/Collections.tsx",
    "src/interview/chat/ChatWorkspace.tsx",
  ]) {
    assert.equal(
      Object.prototype.hasOwnProperty.call(LEGACY_TS_LINE_CEILINGS, rel),
      false,
      `${rel} must not be grandfathered`,
    );
    const lines = countLines(path.join(WEB_ROOT, rel));
    assert.ok(
      lines <= DEFAULT_MAX_TS_LINES,
      `${rel} regressed to ${lines} lines (limit ${DEFAULT_MAX_TS_LINES})`,
    );
  }
});

test("CSS !important ratchet: total !important occurrences across web/src cannot exceed baseline", () => {
  const cssFiles = walkFiles(SRC_ROOT, (p) => p.endsWith(".css"));
  let total = 0;
  for (const file of cssFiles) {
    const matches = fs.readFileSync(file, "utf8").match(/!\s*important\b/gi);
    if (matches) total += matches.length;
  }
  assert.ok(
    total <= MAX_CSS_IMPORTANT_OCCURRENCES,
    `CSS !important count increased to ${total} (ratchet limit ${MAX_CSS_IMPORTANT_OCCURRENCES})`,
  );
});
