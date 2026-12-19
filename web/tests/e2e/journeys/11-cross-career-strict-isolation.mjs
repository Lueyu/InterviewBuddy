import assert from "node:assert/strict";
import {
  attachPageTelemetry,
  loginViaUi,
  runFlow,
  saveAuditScreenshot,
} from "../helpers/fullstack-helpers.mjs";

const FORBIDDEN_CONSULTING_PROBE_PATHS = [
  "/api/v1/devices",
  "/api/v1/devices/source-policy",
  "/api/v1/sandbox/status",
  "/api/v1/settings/workspace-github",
  "/api/v1/settings/gitcode",
];

function isForbiddenProbeUrl(rawUrl) {
  let pathname = "";
  try {
    pathname = new URL(rawUrl).pathname;
  } catch {
    return false;
  }
  return FORBIDDEN_CONSULTING_PROBE_PATHS.some(
    (prefix) => pathname === prefix || pathname.startsWith(`${prefix}/`),
  );
}

export async function runJourney11({ browser, env, screenshotDir }) {
  const flows = [];
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    locale: "zh-CN",
  });
  const page = await context.newPage();

  // Attach request recorder BEFORE any navigation/login to catch pre-hydration AND post-hydration probes
  const recordedRequests = [];
  page.on("request", (req) => {
    recordedRequests.push({
      method: req.method(),
      url: req.url(),
      at: Date.now(),
    });
  });

  const telemetry = await attachPageTelemetry(page);

  try {
    await runFlow(
      flows,
      "J11.1 Network-Level Zero-Probe Proof across /chat, /exam, /twin, /library, /settings, /settings?tab=devices & /plugins",
      async () => {
        await loginViaUi(page, env.baseUrl, env.accounts.consulting);

        const routes = [
          "/chat",
          "/exam",
          "/twin",
          "/library",
          "/settings",
          "/settings?tab=devices",
          "/plugins",
        ];
        for (const route of routes) {
          await page.goto(`${env.baseUrl}${route}`, { waitUntil: "networkidle" });
          // Wait briefly post-hydration to catch any delayed effect probes
          await page.waitForTimeout(350);
        }

        const forbiddenHits = recordedRequests.filter((r) => isForbiddenProbeUrl(r.url));
        assert.deepEqual(
          forbiddenHits,
          [],
          `Consulting browser context fired forbidden engineering/device probe requests: ${JSON.stringify(forbiddenHits)}`,
        );

        await telemetry.assertClean("J11.1 zero-probe consulting navigation");
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J11.2 UI Isolation Proof: zero EdgeStatusCapsule, zero settings-tab-devices, friendly notices on /settings?tab=devices & /plugins",
      async () => {
        // 1) /chat has zero EdgeStatusCapsule
        await page.goto(`${env.baseUrl}/chat`, { waitUntil: "networkidle" });
        assert.equal(
          await page.locator('[data-testid="edge-status-capsule"], .cp-edge-capsule').count(),
          0,
          "Consulting /chat must render 0 EdgeStatusCapsule nodes",
        );

        // 2) /settings has zero settings-tab-devices & zero settings-plugins-link
        await page.goto(`${env.baseUrl}/settings`, { waitUntil: "networkidle" });
        await page.locator('[data-testid="settings-two-level-layout"]').waitFor({ state: "visible", timeout: 10_000 });
        assert.equal(await page.locator('[data-testid="settings-tab-devices"]').count(), 0, "Consulting settings must hide devices tab");
        assert.equal(await page.locator('[data-testid="settings-plugins-link"]').count(), 0, "Consulting settings must hide plugins link");

        // 3) /settings?tab=devices shows friendly notice and falls back to models without mounting DevicesPanel
        await page.goto(`${env.baseUrl}/settings?tab=devices`, { waitUntil: "networkidle" });
        const devNotice = page.locator('[data-testid="settings-devices-disabled-notice"]');
        await devNotice.waitFor({ state: "visible", timeout: 10_000 });
        assert.equal(await page.locator('[data-testid="devices-panel"]').count(), 0, "DevicesPanel must not mount for consulting");
        await saveAuditScreenshot(page, screenshotDir, "j11_consulting_settings_devices_notice.png");

        // 4) /plugins renders friendly consulting-unavailable card
        await page.goto(`${env.baseUrl}/plugins`, { waitUntil: "networkidle" });
        await page.locator('[data-testid="plugins-consulting-unavailable"]').waitFor({ state: "visible", timeout: 10_000 });
        assert.equal(
          await page.locator('[data-testid="plugins-and-edge-center"]').count(),
          0,
          "PluginsAndEdgeCenter must not render for consulting",
        );
        await saveAuditScreenshot(page, screenshotDir, "j11_consulting_plugins_unavailable.png");

        // Double check zero forbidden network requests were emitted during UI checks too
        const forbiddenHits = recordedRequests.filter((r) => isForbiddenProbeUrl(r.url));
        assert.deepEqual(forbiddenHits, [], `Forbidden probes after UI checks: ${JSON.stringify(forbiddenHits)}`);
        await telemetry.assertClean("J11.2 consulting UI isolation");
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J11.3 Backend Fail-Closed 403 PACK_CAPABILITY_DISABLED on GitHub, GitCode, source-policy & device repo tasks",
      async () => {
        telemetry.clear();
        const res = await page.evaluate(async () => {
          const calls = [
            ["workspace-github", "/api/v1/settings/workspace-github", { method: "GET" }],
            ["gitcode", "/api/v1/settings/gitcode", { method: "GET" }],
            ["github-repos", "/api/v1/projects/github-repos", { method: "GET" }],
            ["source-policy", "/api/v1/devices/source-policy", { method: "GET" }],
            [
              "devices-tasks-project-scan",
              "/api/v1/devices/tasks",
              {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                  kind: "project.scan",
                  params: { repo: "org/private-repo" },
                }),
              },
            ],
            [
              "devices-tasks-source-import-url",
              "/api/v1/devices/tasks",
              {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                  kind: "source.import_url",
                  params: { url: "https://github.com/org/private-repo" },
                }),
              },
            ],
            [
              "devices-tasks-sandbox-verify",
              "/api/v1/devices/tasks",
              {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                  kind: "sandbox.verify_code",
                  params: { language: "python", code: "print(1)" },
                }),
              },
            ],
          ];
          const out = {};
          for (const [name, url, init] of calls) {
            const r = await fetch(url, { credentials: "include", ...init });
            out[name] = { status: r.status, body: await r.json().catch(() => null) };
          }
          return out;
        });

        for (const [name, outcome] of Object.entries(res)) {
          assert.equal(outcome.status, 403, `Expected 403 for ${name}, got ${outcome.status}: ${JSON.stringify(outcome.body)}`);
          assert.equal(
            outcome.body?.detail?.code,
            "PACK_CAPABILITY_DISABLED",
            `Expected PACK_CAPABILITY_DISABLED for ${name}, got ${JSON.stringify(outcome.body)}`,
          );
        }
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J11.4 Backend Fail-Closed 403 PACK_CAPABILITY_DISABLED on spot_bug & practical_format=code exams",
      async () => {
        const res = await page.evaluate(async () => {
          const rSpotBug = await fetch("/api/v1/exams", {
            method: "POST",
            credentials: "include",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              kind: "bank_exam",
              question_count: 1,
              interview_agent: {
                mode: "practice",
                source: "bank",
                question_types: ["spot_bug"],
              },
            }),
          });
          const rCodePractical = await fetch("/api/v1/exams", {
            method: "POST",
            credentials: "include",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              kind: "diagnosis",
              question_count: 1,
              practical_format: "code",
            }),
          });
          return {
            spotBug: { status: rSpotBug.status, body: await rSpotBug.json().catch(() => null) },
            codePractical: { status: rCodePractical.status, body: await rCodePractical.json().catch(() => null) },
          };
        });

        assert.equal(res.spotBug.status, 403, `Expected 403 for spot_bug exam, got ${res.spotBug.status}`);
        assert.equal(res.spotBug.body?.detail?.code, "PACK_CAPABILITY_DISABLED");
        assert.equal(res.codePractical.status, 403, `Expected 403 for practical_format=code, got ${res.codePractical.status}`);
        assert.equal(res.codePractical.body?.detail?.code, "PACK_CAPABILITY_DISABLED");
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J11.5 Backend Fail-Closed 403 PACK_CAPABILITY_DISABLED on disguised ZIP magic bytes (notes.txt with PK\\x03\\x04)",
      async () => {
        const res = await page.evaluate(async () => {
          const disguisedBytes = new Uint8Array([
            0x50, 0x4b, 0x03, 0x04, 0x14, 0x00, 0x00, 0x00, 0x08, 0x00,
            0x00, 0x00, 0x21, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
          ]);
          const blob = new Blob([disguisedBytes], { type: "text/plain" });
          const fd = new FormData();
          fd.append("file", blob, "notes.txt");
          const r = await fetch("/api/v1/projects/scan-ephemeral-upload", {
            method: "POST",
            credentials: "include",
            body: fd,
          });
          return { status: r.status, body: await r.json().catch(() => null) };
        });

        assert.equal(res.status, 403, `Expected 403 on disguised PK\\x03\\x04 upload, got ${res.status}: ${JSON.stringify(res.body)}`);
        assert.equal(res.body?.detail?.code, "PACK_CAPABILITY_DISABLED");
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J11.6 Backend Fail-Closed 422 PACK_INDUSTRY_MISMATCH on mismatched pack_id + industry_key",
      async () => {
        const res = await page.evaluate(async () => {
          const rWs = await fetch("/api/v1/settings/workspace", {
            method: "PATCH",
            credentials: "include",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              pack_id: "management-consulting",
              industry_key: "ai_engineering",
            }),
          });
          const rOb = await fetch("/api/v1/onboarding/state", {
            method: "PATCH",
            credentials: "include",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              action: "save_profile",
              pack_id: "management-consulting",
              industry_key: "tech_ai",
            }),
          });
          return {
            ws: { status: rWs.status, body: await rWs.json().catch(() => null) },
            ob: { status: rOb.status, body: await rOb.json().catch(() => null) },
          };
        });

        assert.equal(res.ws.status, 422, `Expected 422 on PATCH /settings/workspace mismatch, got ${res.ws.status}`);
        assert.equal(res.ws.body?.detail?.code, "PACK_INDUSTRY_MISMATCH");
        assert.equal(res.ob.status, 422, `Expected 422 on PATCH /onboarding/state mismatch, got ${res.ob.status}`);
        assert.equal(res.ob.body?.detail?.code, "PACK_INDUSTRY_MISMATCH");

        await telemetry.assertClean("J11.3-J11.6 expected 403/422 fail-closed probes", {
          allowHttp: [(e) => e.status === 403 || e.status === 422],
          allowConsolePatterns: [/403|422|Failed to load resource/i],
        });
      },
      { page, screenshotDir },
    );

    return { journey: "11-cross-career-strict-isolation", ok: true, flows };
  } finally {
    await context.close();
  }
}
