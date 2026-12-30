import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

function loadTsModule(relPath, mocks = {}) {
  const fullUrl = new URL(relPath, import.meta.url);
  const src = readFileSync(fullUrl, "utf8");
  const { outputText } = ts.transpileModule(src, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
    fileName: fullUrl.pathname,
  });
  const mod = { exports: {} };
  const fn = new Function("exports", "require", "module", outputText);
  fn(
    mod.exports,
    (spec) => {
      if (spec in mocks) return mocks[spec];
      throw new Error(`Unexpected import ${spec} from ${relPath}`);
    },
    mod,
  );
  return mod.exports;
}

const dispatched = [];
const prevWindow = globalThis.window;
const prevCustomEvent = globalThis.CustomEvent;
globalThis.CustomEvent = class MockCustomEvent {
  constructor(type, init) {
    this.type = type;
    this.detail = init?.detail;
  }
};
globalThis.window = {
  dispatchEvent(ev) {
    dispatched.push(ev);
    return true;
  },
  setTimeout,
};

const podcastStore = loadTsModule("../src/podcasts/podcastStore.ts");
const clientEffects = loadTsModule("../src/interview/chat/clientEffects.ts", {
  "../../api/client": { workspaceStorageKey: (k) => k },
  "../../i18n": {},
  "../../podcasts/podcastStore": podcastStore,
});
const routes = loadTsModule("../src/interview/routes.ts", {
  "./kit/Icon": {},
});
const internalLinks = loadTsModule("../src/interview/kit/internalLinks.ts", {
  "../chat/clientEffects": clientEffects,
  "../routes": routes,
});

test.after(() => {
  globalThis.window = prevWindow;
  globalThis.CustomEvent = prevCustomEvent;
});

test("Slice 3 play_podcast live client effect validates episode_id and dispatches player event", () => {
  assert.equal(clientEffects.isInPlaceLiveClientEffect({ type: "play_podcast", episode_id: 9 }, 1), true);
  assert.equal(clientEffects.isInPlaceLiveClientEffect({ type: "play_podcast", episode_id: 0 }, 1), false);
  assert.equal(clientEffects.isInPlaceLiveClientEffect({ type: "play_podcast", episode_id: -2 }, 1), false);
  assert.equal(clientEffects.isInPlaceLiveClientEffect({ type: "play_podcast", episode_id: true }, 1), false);
  assert.equal(clientEffects.isInPlaceLiveClientEffect({ type: "play_podcast", episode_id: "abc" }, 1), false);
  assert.equal(podcastStore.parsePositiveEpisodeId(9), 9);
  assert.equal(podcastStore.parsePositiveEpisodeId("12"), 12);
  assert.equal(podcastStore.parsePositiveEpisodeId("²"), null);
  assert.equal(podcastStore.parsePositiveEpisodeId(true), null);
  assert.equal(podcastStore.parsePositiveEpisodeId(1.5), null);
  assert.equal(podcastStore.parsePositiveEpisodeId(Number.MAX_SAFE_INTEGER + 2), null);

  const k1 = clientEffects.clientEffectDedupKey(10, 1, { type: "play_podcast", episode_id: 5 });
  const k2 = clientEffects.clientEffectDedupKey(10, 1, { type: "play_podcast", episode_id: 6 });
  assert.notEqual(k1, k2);

  dispatched.length = 0;
  const count = clientEffects.applyClientEffects([{ type: "play_podcast", episode_id: 42 }], {});
  assert.equal(count, 1);
  assert.equal(dispatched.length, 1);
  assert.equal(dispatched[0].type, podcastStore.podcastPlayRequested);
  assert.deepEqual(dispatched[0].detail, { episodeId: 42 });

  const calls = [];
  const count2 = clientEffects.applyClientEffects(
    [{ type: "play_podcast", episode_id: 7 }],
    { playPodcast: (id) => calls.push(id) },
  );
  assert.equal(count2, 1);
  assert.deepEqual(calls, [7]);
});

test("Slice 3 /voice?topic=&from= and podcast/doc internal links validate safely", () => {
  assert.equal(
    internalLinks.isAllowedInternalEntityRoute("/voice?topic=RAG&from=/chat/42"),
    true,
  );
  assert.equal(
    internalLinks.isAllowedInternalEntityRoute("/library/podcasts?episode=7"),
    true,
  );
  assert.equal(
    internalLinks.isAllowedInternalEntityRoute("/library/materials?doc=9"),
    true,
  );
  assert.equal(internalLinks.isAllowedInternalEntityRoute("/ops/metrics"), false);
  assert.equal(internalLinks.isAllowedInternalEntityRoute("/dev/telemetry"), false);

  assert.equal(internalLinks.resolveReturnToChatTarget("/chat/42"), "/chat/42");
  assert.equal(internalLinks.resolveReturnToChatTarget("/chat"), "/chat");
  assert.equal(internalLinks.resolveReturnToChatTarget("https://evil.example/chat/1"), null);
  assert.equal(internalLinks.resolveReturnToChatTarget("//evil.example/chat"), null);
  assert.equal(internalLinks.resolveReturnToChatTarget("/chat/../settings"), null);
  assert.equal(internalLinks.resolveReturnToChatTarget("/dev/telemetry"), null);
});

test("Slice 3 PodcastPlayer/PodcastPlayback/useBedsideVoiceSession Round-2 guards", () => {
  const playerSrc = readFileSync(new URL("../src/podcasts/PodcastPlayer.tsx", import.meta.url), "utf8");
  assert.match(playerSrc, /useCallback\(\(\) => setPendingEpisodeId\(null\), \[\]\)/);
  assert.match(playerSrc, /parsePositiveEpisodeId/);

  const playbackSrc = readFileSync(new URL("../src/podcasts/PodcastPlayback.tsx", import.meta.url), "utf8");
  const wsEffectIdx = playbackSrc.indexOf("lifetime.current = controller;");
  const pendingEffectIdx = playbackSrc.indexOf("const id = parsePositiveEpisodeId(pendingEpisodeId);");
  assert.ok(wsEffectIdx > 0 && pendingEffectIdx > wsEffectIdx, "workspace effect must run before pendingEpisodeId effect");
  assert.match(playbackSrc, /parsePositiveEpisodeId\(pendingEpisodeIdRef\.current\) === null/);
  assert.match(playbackSrc, /audio\.error \|\|/);

  const voiceSrc = readFileSync(new URL("../src/interview/voice/useBedsideVoiceSession.ts", import.meta.url), "utf8");
  assert.match(voiceSrc, /opts\.resumeLatest === false[\s\S]*initialSessionId[\s\S]*initialTopic/);
  assert.match(voiceSrc, /session_id:\s*shouldResume \? initialSessionId : undefined/);
});
