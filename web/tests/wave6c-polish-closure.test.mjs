import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";

test("Wave 6C zero-defect closure: dynamic telemetry origin + demo skip, non-overlapping topbar, Xuan-Paper exam theme, VoiceCallPod CTA specificity & markdown formatting, library causal graph & podcast studio, and mobile plugin tab wrap", async () => {
  const telemetryTs = await readFile(new URL("../src/telemetry.ts", import.meta.url), "utf8");
  const authGateTsx = await readFile(new URL("../src/interview/auth/AuthGate.tsx", import.meta.url), "utf8");
  const shellTsx = await readFile(new URL("../src/interview/InterviewShell.tsx", import.meta.url), "utf8");
  const examCss = await readFile(new URL("../src/interview/exam/exam.css", import.meta.url), "utf8");
  const examCfgTsx = await readFile(new URL("../src/interview/exam/ExamConfiguration.tsx", import.meta.url), "utf8");
  const examWsTsx = await readFile(new URL("../src/interview/exam/ExamWorkspace.tsx", import.meta.url), "utf8");
  const voiceCss = await readFile(new URL("../src/interview/voice/voice.css", import.meta.url), "utf8");
  const voicePodTsx = await readFile(new URL("../src/interview/voice/VoiceCallPod.tsx", import.meta.url), "utf8");
  const sentenceTts = await readFile(new URL("../src/interview/voice/useSentenceTts.ts", import.meta.url), "utf8");
  const chatWsTsx = await readFile(new URL("../src/interview/chat/ChatWorkspace.tsx", import.meta.url), "utf8");
  const chatComposerTsx = await readFile(
    new URL("../src/interview/chat/ChatWorkspaceComposerSection.tsx", import.meta.url),
    "utf8",
  );
  const libraryTsx = await readFile(new URL("../src/interview/library/Library.tsx", import.meta.url), "utf8");
  const mobileCss = await readFile(new URL("../src/interview/mobile/mobile-native.css", import.meta.url), "utf8");

  // 1. Telemetry uses dynamic apiBaseUrl() (zero hardcoded 8000) and skips demo mode
  assert.doesNotMatch(telemetryTs, /127\.0\.0\.1:8000/);
  assert.match(telemetryTs, /apiBaseUrl\(\)/);
  assert.match(telemetryTs, /isReadonlyDemoActive\(\)/);

  // 2. AuthGate removes read-only demo bypass and auto-heals stale demo workspace to personal
  assert.doesNotMatch(authGateTsx, /new URLSearchParams\(nav\.search\)\.get\('demo'\)\s*===\s*'1'/);
  assert.doesNotMatch(authGateTsx, /switchLocalWorkspace\('demo'/);
  assert.match(authGateTsx, /cur === 'demo' \? 'personal' : cur/);

  // 3. InterviewShell removes duplicate legacy DeviceStatusBar and duplicate far-right .ia-theme toggle
  assert.doesNotMatch(shellTsx, /<DeviceStatusBar\s*\/>/);
  assert.match(shellTsx, /data-testid="workspace-theme-pill"/);

  // 4. Exam Cockpit uses Xuan-Paper / Pine-Soot tokens (zero forced dark #101016 / #5852d6 / #6366f1), humanized tags, and Active Frozen Exam resume card
  assert.doesNotMatch(examCss, /#5852d6|#6366f1|#101016|#0f111a/i);
  assert.doesNotMatch(examCfgTsx, />\s*\{card\.key\}\s*</);
  assert.match(examCfgTsx, /概念辨析单选/);
  assert.match(examCfgTsx, /架构权衡多选/);
  assert.match(examCfgTsx, /架构深答题/);
  assert.match(examCfgTsx, /代码实操/);
  assert.match(examWsTsx, /data-testid="active-frozen-exam-card"/);

  // 5. VoiceCallPod primary CTA enforces --text-on-primary contrast, formats markdown subtitles, and probes /audio/capabilities
  assert.match(voiceCss, /\.cp-voice-pod\s+button\.cp-voice-pod__primary-btn[\s\S]*?color:\s*var\(--text-on-primary\)\s*!important;/);
  assert.match(voicePodTsx, /function renderFormattedSubtitle/);
  assert.match(sentenceTts, /probeServerTtsAvailable/);

  // 6. Hub 1 /chat removes bottom quick-pill clutter and DebriefPanel, exposing Voice Companion cleanly
  assert.doesNotMatch(chatWsTsx + "\n" + chatComposerTsx, /empty-hero-core-skills|DebriefPanel/);
  assert.match(chatComposerTsx, /onOpenVoiceCompanion=\{isMinimalEmpty \?/);

  // 7. Hub 4 /library renders natural TTS setup CTA (no robotic speechSynthesis fallback) and IB-16 traceable source list in Podcasts workspace
  const commuteSynthTsx = await readFile(
    new URL("../src/interview/library/CommuteSourceSynthesizer.tsx", import.meta.url),
    "utf8",
  );
  assert.doesNotMatch(libraryTsx, /KNOWLEDGE_LINKS|knowledge_links|speechSynthesis/);
  assert.match(commuteSynthTsx, /data-testid="library-source-list"/);
  assert.match(commuteSynthTsx, /可回查资料来源列表|Traceable sources/);
  assert.match(libraryTsx, /去配置真人音色/);

  // 8. Hub 5 /plugins mobile device tab strip wraps cleanly without horizontal overflow
  assert.match(mobileCss, /\.interview-app\s+\.ib-v5-pill-strip\s*\{[\s\S]*?flex-wrap:\s*wrap;/);
});
