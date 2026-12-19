import assert from "node:assert/strict";
import {
  assertH5SecurityHeaders,
  assertNoBrokenMedia,
  assertNoHorizontalOverflow,
  attachPageTelemetry,
  loginViaUi,
  runFlow,
  saveAuditScreenshot,
} from "../helpers/fullstack-helpers.mjs";

export async function runJourney01({ browser, env, screenshotDir }) {
  const flows = [];
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    locale: "zh-CN",
  });
  const page = await context.newPage();
  const telemetry = await attachPageTelemetry(page);

  try {
    await runFlow(
      flows,
      "J1.1 Public /welcome & /docs render cleanly on desktop + H5 CSP",
      async () => {
        const welcomeResp = await page.goto(`${env.baseUrl}/welcome`, { waitUntil: "networkidle" });
        assertH5SecurityHeaders(welcomeResp, "GET /welcome");
        assert.equal(new URL(page.url()).pathname, "/welcome", `Expected /welcome route, got ${page.url()}`);
        await page.locator("main, h1").first().waitFor({ state: "visible", timeout: 10_000 });
        await assertNoHorizontalOverflow(page, "/welcome desktop");
        await assertNoBrokenMedia(page, "/welcome desktop");

        const docsResp = await page.goto(`${env.baseUrl}/docs`, { waitUntil: "networkidle" });
        assertH5SecurityHeaders(docsResp, "GET /docs");
        assert.equal(new URL(page.url()).pathname, "/docs", `Expected /docs route, got ${page.url()}`);
        await page.locator("h1, article, main").first().waitFor({ state: "visible", timeout: 10_000 });
        await assertNoHorizontalOverflow(page, "/docs desktop");
        await assertNoBrokenMedia(page, "/docs desktop");
        await telemetry.assertClean("J1.1 public desktop");
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J1.2 Public /welcome & /docs render cleanly on mobile 390x844",
      async () => {
        await page.setViewportSize({ width: 390, height: 844 });
        await page.goto(`${env.baseUrl}/welcome`, { waitUntil: "networkidle" });
        assert.equal(new URL(page.url()).pathname, "/welcome", `Expected /welcome mobile route, got ${page.url()}`);
        await assertNoHorizontalOverflow(page, "/welcome mobile");
        await assertNoBrokenMedia(page, "/welcome mobile");

        await page.goto(`${env.baseUrl}/docs`, { waitUntil: "networkidle" });
        assert.equal(new URL(page.url()).pathname, "/docs", `Expected /docs mobile route, got ${page.url()}`);
        await assertNoHorizontalOverflow(page, "/docs mobile");
        await assertNoBrokenMedia(page, "/docs mobile");
        await telemetry.assertClean("J1.2 public mobile");
        await page.setViewportSize({ width: 1440, height: 900 });
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J1.3 Invalid credentials show clear error without crash",
      async () => {
        telemetry.clear();
        await page.goto(`${env.baseUrl}/login`, { waitUntil: "networkidle" });
        await page.locator("#cp-auth-username").fill(env.accounts.standard.username);
        await page.locator("#cp-auth-password").fill("WrongPassword999!");
        await page.locator('form button[type="submit"]').first().click();

        const alertEl = page.locator('[role="alert"], .cp-auth-error').first();
        await alertEl.waitFor({ state: "visible", timeout: 10_000 });
        const errText = ((await alertEl.textContent()) || "").trim();
        assert.ok(errText.length > 0, "Expected non-empty invalid credential error text");
        await telemetry.assertClean("J1.3 invalid login", {
          allowHttp: [(e) => e.status === 401 && e.url.includes("/api/v1/auth/login")],
          allowConsolePatterns: [/401|Unauthorized|Failed to load resource/i],
        });
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J1.4 Standard user login + strict dual-role isolation (zero /ops or /dev/telemetry links & zero background 403s)",
      async () => {
        telemetry.clear();
        await telemetry.clearCsp();
        await loginViaUi(page, env.baseUrl, env.accounts.standard);
        await page.locator('[data-testid="hub-nav-chat"]').waitFor({ state: "visible", timeout: 10_000 });

        // Zero privileged nav links for standard user
        const devLinkCount = await page
          .locator('a[href*="/dev/telemetry"], a[href*="/observatory"], a[href*="/ops"], [data-testid="owner-dev-telemetry-link"]')
          .count();
        assert.equal(devLinkCount, 0, `Standard user must see 0 developer/ops links, found ${devLinkCount}`);

        // Zero background 403 or privileged probes on mount
        const forbiddenProbes = telemetry.state.allResponses.filter(
          (r) => r.url.includes("/api/v1/ops") || r.url.includes("/api/v1/observatory") || r.status === 403,
        );
        assert.deepEqual(
          forbiddenProbes,
          [],
          `Standard user mount triggered forbidden/privileged requests: ${JSON.stringify(forbiddenProbes)}`,
        );
        await telemetry.assertClean("J1.4 standard login mount");

        // Direct navigation to /dev/telemetry must be blocked/redirected away deterministically
        await page.goto(`${env.baseUrl}/dev/telemetry`, { waitUntil: "domcontentloaded" });
        await page.waitForURL((u) => !u.pathname.startsWith("/dev/telemetry"), { timeout: 10_000 });
        assert.equal(
          await page.locator('[data-testid="dev-telemetry-page"]').count(),
          0,
          "DevTelemetryPage must never render for standard user",
        );

        // Direct navigation to /observatory must also be cleanly redirected away
        await page.goto(`${env.baseUrl}/observatory`, { waitUntil: "domcontentloaded" });
        await page.waitForURL((u) => !u.pathname.startsWith("/observatory"), { timeout: 10_000 });

        // Verify zero 403s or console errors across blocked route redirects
        await telemetry.assertClean("J1.4 standard blocked routes");

        // Persistence across reload
        await page.reload({ waitUntil: "networkidle" });
        await page.locator('[data-testid="hub-nav-chat"]').waitFor({ state: "visible", timeout: 10_000 });
        await saveAuditScreenshot(page, screenshotDir, "j01_standard_isolated_chat.png");
      },
      { page, screenshotDir },
    );

    const regCtx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "zh-CN" });
    const regPage = await regCtx.newPage();
    const regTel = await attachPageTelemetry(regPage);
    try {
      await runFlow(
        flows,
        "J1.5 Real account registration flow (2-step standard signup + recovery ceremony + workspace handoff)",
        async () => {
          const uname = `e2e_reg_${Date.now().toString(36).slice(-5)}`;
          await regPage.goto(`${env.baseUrl}/register`, { waitUntil: "networkidle" });
          await regPage.locator('[data-testid="cp-register-step-1"]').waitFor({ state: "visible", timeout: 10_000 });
          await regPage.locator('input[name="username"], #cp-auth-username').first().fill(uname);
          await regPage.locator('form button[type="submit"]').first().click();

          // Step 2: password + confirm
          const pwdInputs = regPage.locator('input[type="password"]');
          await pwdInputs.first().waitFor({ state: "visible", timeout: 10_000 });
          await pwdInputs.nth(0).fill("RegPass123!@#");
          await pwdInputs.nth(1).fill("RegPass123!@#");
          await regPage.locator('form button[type="submit"]').first().click();

          // Explicitly wait for the post-registration RecoveryCeremony component
          const ceremony = regPage.locator('[data-testid="cp-recovery-ceremony"]');
          await ceremony.waitFor({ state: "visible", timeout: 15_000 });

          const chunks = ceremony.locator(".cp-auth-recovery-chunk");
          await chunks.first().waitFor({ state: "visible", timeout: 8_000 });
          const chunkTexts = (await chunks.allTextContents()).map((s) => s.trim()).filter(Boolean);
          assert.ok(chunkTexts.length >= 4, `Expected >= 4 recovery code chunks, got ${JSON.stringify(chunkTexts)}`);

          // Primary CTA stays disabled until confirmation checkbox is checked
          const continueBtn = ceremony.locator("button.cp-auth-primary-btn");
          assert.equal(await continueBtn.isDisabled(), true, "Recovery continue CTA must be disabled before confirmation");

          await ceremony.locator("label.cp-auth-checkbox-label").click();
          assert.equal(await continueBtn.isDisabled(), false, "Recovery continue CTA must enable after confirmation");
          await continueBtn.click();

          // Verify transition into authenticated 3-step onboarding / workspace
          await regPage.waitForURL((u) => !u.pathname.startsWith("/register") && !u.pathname.startsWith("/login"), {
            timeout: 15_000,
          });
          await regPage
            .locator('[data-testid="cp-onboarding-wizard"], [data-testid="hub-nav-chat"], textarea.ia-composer-input, h1, h2')
            .first()
            .waitFor({ state: "visible", timeout: 15_000 });
          await regTel.assertClean("J1.5 registration");
        },
        { page: regPage, screenshotDir },
      );
    } finally {
      await regCtx.close();
    }

    await runFlow(
      flows,
      "J1.6 AI Engineering pack binding lock (409 PACK_BINDING_LOCKED), mismatch guard (422) & reverse isolation",
      async () => {
        // Logged in as standard AI Engineering user (pack locked by seeded onboarding)
        const probe = await page.evaluate(async () => {
          const patchWsLock = await fetch("/api/v1/settings/workspace", {
            method: "PATCH",
            credentials: "include",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ pack_id: "management-consulting" }),
          });
          const patchObLock = await fetch("/api/v1/onboarding/state", {
            method: "PATCH",
            credentials: "include",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ action: "save_profile", pack_id: "management-consulting" }),
          });
          const patchMismatch = await fetch("/api/v1/settings/workspace", {
            method: "PATCH",
            credentials: "include",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ pack_id: "ai-engineering", industry_key: "management_consulting" }),
          });
          const patchSamePack = await fetch("/api/v1/settings/workspace", {
            method: "PATCH",
            credentials: "include",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ target_role: "AI Agent 架构师", target_level: "senior_3_5" }),
          });
          const overviewResp = await fetch("/api/v1/settings/overview", { credentials: "include" });
          const sourcePolicyResp = await fetch("/api/v1/devices/source-policy", { credentials: "include" });
          return {
            wsLockStatus: patchWsLock.status,
            wsLockBody: await patchWsLock.json().catch(() => null),
            obLockStatus: patchObLock.status,
            obLockBody: await patchObLock.json().catch(() => null),
            mismatchStatus: patchMismatch.status,
            mismatchBody: await patchMismatch.json().catch(() => null),
            samePackStatus: patchSamePack.status,
            samePackBody: await patchSamePack.json().catch(() => null),
            overviewStatus: overviewResp.status,
            overviewBody: await overviewResp.json().catch(() => null),
            sourcePolicyStatus: sourcePolicyResp.status,
          };
        });

        assert.equal(probe.wsLockStatus, 409, `Expected 409 on AI->MC workspace switch, got ${probe.wsLockStatus}`);
        assert.equal(probe.wsLockBody?.detail?.code, "PACK_BINDING_LOCKED");
        assert.equal(probe.obLockStatus, 409, `Expected 409 on AI->MC onboarding switch, got ${probe.obLockStatus}`);
        assert.equal(probe.obLockBody?.detail?.code, "PACK_BINDING_LOCKED");
        assert.equal(probe.mismatchStatus, 422, `Expected 422 on AI+MC mismatch, got ${probe.mismatchStatus}`);
        assert.equal(probe.mismatchBody?.detail?.code, "PACK_INDUSTRY_MISMATCH");
        assert.equal(probe.samePackStatus, 200, `Expected 200 on same-pack AI role update, got ${probe.samePackStatus}`);
        assert.equal(probe.samePackBody?.workspace?.target_role, "AI Agent 架构师");
        assert.equal(probe.overviewStatus, 200);
        assert.equal(probe.overviewBody?.ui_capabilities?.repo_scan, true);
        assert.equal(probe.overviewBody?.ui_capabilities?.code_ide, true);
        assert.equal(probe.overviewBody?.ui_capabilities?.case_exhibit, false);
        assert.equal(probe.overviewBody?.ui_capabilities?.pptx_redaction, false);
        assert.equal(probe.sourcePolicyStatus, 200, "AI user must retain /api/v1/devices/source-policy access");

        await telemetry.assertClean("J1.6 AI pack binding & reverse capability check", {
          allowHttp: [
            (e) => e.status === 409 && (e.url.includes("/api/v1/settings/workspace") || e.url.includes("/api/v1/onboarding/state")),
            (e) => e.status === 422 && e.url.includes("/api/v1/settings/workspace"),
          ],
          allowConsolePatterns: [/409|422|Failed to load resource/i],
        });
      },
      { page, screenshotDir },
    );

    return { journey: "01-auth-and-role-isolation", ok: true, flows };
  } finally {
    await context.close();
  }
}
