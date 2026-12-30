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
  fn(mod.exports, (spec) => {
    if (spec in mocks) return mocks[spec];
    throw new Error(`Unexpected import ${spec} from ${relPath}`);
  }, mod);
  return mod.exports;
}

const routes = loadTsModule("../src/interview/routes.ts", {
  "./kit/Icon": {},
});

const internalLinks = loadTsModule("../src/interview/kit/internalLinks.ts", {
  "../chat/clientEffects": {
    isSafeInternalRoute(href) {
      return typeof href === "string" && href.startsWith("/") && !href.startsWith("//");
    },
  },
  "../routes": routes,
});

test("Slice 2 SRS card and exam routes are allowed and preserve srs_filter", () => {
  assert.equal(
    internalLinks.isAllowedInternalEntityRoute("/chat?study_note=12&tab=srs&srs_filter=due"),
    true,
  );
  assert.equal(
    internalLinks.isAllowedInternalEntityRoute("/exam/34"),
    true,
  );
  assert.equal(internalLinks.isAllowedInternalEntityRoute("/dev/telemetry"), false);
  assert.equal(internalLinks.isAllowedInternalEntityRoute("/chat/../settings"), false);

  const due = internalLinks.parseInternalEntityLink("/chat?study_note=12&tab=srs&srs_filter=due");
  assert.equal(due.kind, "lesson");
  assert.equal(due.noteId, 12);
  assert.equal(due.studyTab, "srs");
  assert.equal(due.studySrsFilter, "due");

  const weak = internalLinks.parseInternalEntityLink("/chat?study_note=12&tab=srs&srs_filter=weak");
  assert.equal(weak.studySrsFilter, "weak");

  const bogus = internalLinks.parseInternalEntityLink("/chat?study_note=12&tab=srs&srs_filter=bogus");
  assert.equal(bogus.studySrsFilter, undefined);

  const exam = internalLinks.parseInternalEntityLink("/exam/34");
  assert.equal(exam.kind, "exam");
  assert.equal(exam.pathname, "/exam/34");
});
