import assert from "node:assert/strict";
import {
  assertH5SecurityHeaders,
  attachPageTelemetry,
  loginViaUi,
  runFlow,
  saveAuditScreenshot,
} from "../helpers/fullstack-helpers.mjs";

export async function runJourney09({ browser, env, screenshotDir }) {
  const flows = [];
  const mcCtx = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    locale: "zh-CN",
  });
  const mcPage = await mcCtx.newPage();
  const mcTel = await attachPageTelemetry(mcPage);

  const mcUser = `e2e_mc_${Date.now().toString(36).slice(-5)}`;
  const mcPass = "ConsultPass123!@#";

  try {
    await runFlow(
      flows,
      "J9.1 Register brand-new Management Consulting account via UI + RecoveryCeremony",
      async () => {
        const resp = await mcPage.goto(`${env.baseUrl}/register`, { waitUntil: "networkidle" });
        assertH5SecurityHeaders(resp, "GET /register");
        await mcPage.locator('[data-testid="cp-register-step-1"]').waitFor({ state: "visible", timeout: 10_000 });
        await mcPage.locator('[data-testid="cp-register-pack-selector"]').waitFor({ state: "visible", timeout: 8_000 });

        // Select Management Consulting track pill
        const mcPill = mcPage.locator('[data-testid="register-pack-management-consulting"]');
        await mcPill.click();
        assert.equal(await mcPill.getAttribute("aria-checked"), "true", "Management Consulting pill must become selected");

        await mcPage.locator("#cp-auth-username").fill(mcUser);
        await mcPage.locator('form button[type="submit"]').first().click();

        // Step 2: password + confirm
        const pwdInputs = mcPage.locator('input[type="password"]');
        await pwdInputs.first().waitFor({ state: "visible", timeout: 10_000 });
        await pwdInputs.nth(0).fill(mcPass);
        await pwdInputs.nth(1).fill(mcPass);
        await mcPage.locator('form button[type="submit"]').first().click();

        // Complete RecoveryCeremony
        const ceremony = mcPage.locator('[data-testid="cp-recovery-ceremony"]');
        await ceremony.waitFor({ state: "visible", timeout: 15_000 });
        const chunks = ceremony.locator(".cp-auth-recovery-chunk");
        await chunks.first().waitFor({ state: "visible", timeout: 8_000 });
        assert.ok((await chunks.count()) >= 4, "Expected >= 4 recovery code chunks");

        const continueBtn = ceremony.locator("button.cp-auth-primary-btn");
        assert.equal(await continueBtn.isDisabled(), true, "Continue button must stay disabled until checkbox checked");
        await ceremony.locator("label.cp-auth-checkbox-label").click();
        assert.equal(await continueBtn.isDisabled(), false, "Continue button must enable after confirmation");
        await continueBtn.click();

        // Should land inside 3-step Onboarding Wizard
        await mcPage.locator('[data-testid="cp-onboarding-wizard"]').waitFor({ state: "visible", timeout: 15_000 });
        await mcTel.assertClean("J9.1 register consulting + recovery ceremony");
      },
      { page: mcPage, screenshotDir },
    );

    await runFlow(
      flows,
      "J9.2 Complete all 3 Onboarding steps for Management Consulting (track card, experience, ready)",
      async () => {
        const wizard = mcPage.locator('[data-testid="cp-onboarding-wizard"]');
        await wizard.waitFor({ state: "visible", timeout: 10_000 });

        // Step 1: track card + binding notice
        const bindingNotice = wizard.locator('[data-testid="cp-ob-binding-notice"]');
        await bindingNotice.waitFor({ state: "visible", timeout: 8_000 });
        const noticeText = (await bindingNotice.textContent()) || "";
        assert.ok(noticeText.includes("绑定一个求职方向"), `Expected 1-track binding notice, got: ${noticeText}`);

        const mcCard = wizard.locator('[data-testid="cp-industry-management_consulting"]');
        await mcCard.waitFor({ state: "visible", timeout: 8_000 });
        assert.equal(
          await mcCard.getAttribute("aria-checked"),
          "true",
          "Management Consulting industry card must be pre-selected from registration",
        );

        await saveAuditScreenshot(mcPage, screenshotDir, "j09_onboarding_step1_consulting.png");

        // Proceed to Step 2
        await wizard.locator("button.cp-ob-cta-btn").click();
        const step2 = wizard.locator('[data-testid="cp-ob-experience-step"]');
        await step2.waitFor({ state: "visible", timeout: 12_000 });

        // AI interviewer ready banner must show (shared stub LLM configured)
        await step2.locator('[data-testid="cp-ob-llm-ready-note"]').waitFor({ state: "visible", timeout: 8_000 });
        const expInput = step2.locator("#cp-ob-exp-input");
        await expInput.fill(
          "主导某华东区连锁零售品牌盈利诊断项目，梳理堂食与外卖毛利漏损并推动履约成本下降 14%。",
        );
        await saveAuditScreenshot(mcPage, screenshotDir, "j09_onboarding_step2_experience.png");

        // Proceed to Step 3
        await wizard.locator("button.cp-ob-cta-btn").click();
        const step3 = wizard.locator('[data-testid="cp-ob-ready-step"]');
        await step3.waitFor({ state: "visible", timeout: 15_000 });
        const summaryText = (await step3.locator('[data-testid="cp-ob-ready-summary"]').textContent()) || "";
        assert.ok(summaryText.includes("管理咨询"), `Step 3 summary must reflect 管理咨询, got: ${summaryText}`);
        const step3Text = (await step3.textContent()) || "";
        assert.ok(
          !step3Text.includes("{{blank_"),
          `Onboarding Step 3 leaked raw template placeholder {{blank_*}}: ${step3Text}`,
        );
        await saveAuditScreenshot(mcPage, screenshotDir, "j09_onboarding_step3_ready.png");

        // Enter workspace (CTA lives in wizard footer)
        await wizard.locator('[data-testid="cp-ob-enter-workspace-btn"]').click();
        await mcPage.waitForURL((u) => u.pathname.startsWith("/chat"), { timeout: 15_000 });

        // SpotlightTour opens after completing onboarding — verify zero coding copy & skip cleanly
        const tour = mcPage.locator('[data-testid="cp-spotlight-tour"]');
        const tourShown = await tour
          .waitFor({ state: "visible", timeout: 6_000 })
          .then(() => true)
          .catch(() => false);
        assert.equal(tourShown, true, "Expected SpotlightTour to open after completing onboarding");
        const tourText = (await tour.textContent()) || "";
        assert.ok(
          !tourText.includes("粘贴一段代码"),
          `Consulting SpotlightTour leaked coding copy: ${tourText}`,
        );
        // Verify spotlight ring tracks the live centered composer after async empty-stage hydration
        await mcPage.waitForFunction(() => {
          const ring = document.querySelector(".cp-tour-spotlight-ring");
          const target = document.querySelector('[data-tour-id="composer"]');
          if (!ring || !target) return false;
          const r = ring.getBoundingClientRect();
          const t = target.getBoundingClientRect();
          return (
            r.width > 100
            && t.width > 100
            && Math.abs(r.left - (t.left - 8)) <= 16
            && Math.abs(r.top - (t.top - 8)) <= 16
          );
        }, { timeout: 6_000 });
        await saveAuditScreenshot(mcPage, screenshotDir, "j09_consulting_spotlight_tour.png");
        await tour.locator('button:has-text("跳过导览")').click();
        await tour.waitFor({ state: "hidden", timeout: 8_000 });

        await mcPage.locator('[data-testid="hub-nav-chat"]').waitFor({ state: "visible", timeout: 10_000 });
        const checklist = mcPage.locator('[data-testid="cp-getting-started-checklist"]');
        if (await checklist.isVisible().catch(() => false)) {
          const clText = (await checklist.textContent()) || "";
          assert.ok(!clText.includes("数字分身"), `Consulting checklist leaked '数字分身': ${clText}`);
          assert.ok(clText.includes("备战档案"), `Consulting checklist must show '备战档案', got: ${clText}`);
        }
        await mcTel.assertClean("J9.2 3-step consulting onboarding");
      },
      { page: mcPage, screenshotDir },
    );

    await runFlow(
      flows,
      "J9.3 Settings displays bound Management Consulting card + switch-track link to AI Engineering",
      async () => {
        await mcPage.locator('[data-testid="cp-account-profile-trigger"]').click();
        await mcPage.locator('[data-testid="settings-two-level-layout"]').waitFor({ state: "visible", timeout: 10_000 });

        const headerPill = mcPage.locator('[data-testid="settings-career-binding-pill"]');
        await headerPill.waitFor({ state: "visible", timeout: 8_000 });
        assert.ok(
          ((await headerPill.textContent()) || "").includes("管理咨询"),
          "Settings header pill must show 管理咨询",
        );

        const headerSwitch = mcPage.locator('[data-testid="settings-header-switch-account-link"]');
        assert.equal(
          await headerSwitch.getAttribute("href"),
          "/register?switch_track=1&pack=ai-engineering",
          "Header switch-track link must target opposite AI Engineering pack",
        );

        await mcPage.locator('[data-testid="settings-tab-account"]').click();
        await mcPage.locator('[data-testid="settings-career-binding-card"]').waitFor({ state: "visible", timeout: 8_000 });
        const badgeText = (await mcPage.locator('[data-testid="settings-career-binding-badge"]').textContent()) || "";
        assert.ok(badgeText.includes("管理咨询"), `Expected bound 管理咨询 badge, got: ${badgeText}`);

        const switchBtn = mcPage.locator('[data-testid="settings-switch-track-btn"]');
        assert.equal(
          await switchBtn.getAttribute("href"),
          "/register?switch_track=1&pack=ai-engineering",
          "Account card switch-track link must point to ?switch_track=1&pack=ai-engineering",
        );
        await saveAuditScreenshot(mcPage, screenshotDir, "j09_settings_consulting_bound.png");
        await mcTel.assertClean("J9.3 consulting settings career binding");
      },
      { page: mcPage, screenshotDir },
    );

    await runFlow(
      flows,
      "J9.4 Direct cross-pack switch returns 409 PACK_BINDING_LOCKED while same-pack role/level edit returns 200 & persists",
      async () => {
        mcTel.clear();
        const apiChecks = await mcPage.evaluate(async () => {
          const rWsBlock = await fetch("/api/v1/settings/workspace", {
            method: "PATCH",
            credentials: "include",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ pack_id: "ai-engineering" }),
          });
          const rObBlock = await fetch("/api/v1/onboarding/state", {
            method: "PATCH",
            credentials: "include",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ action: "save_profile", pack_id: "ai-engineering" }),
          });
          const rSameWs = await fetch("/api/v1/settings/workspace", {
            method: "PATCH",
            credentials: "include",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ target_role: "战略与商业分析顾问", target_level: "lead_mgmt" }),
          });
          const rSameOb = await fetch("/api/v1/onboarding/state", {
            method: "PATCH",
            credentials: "include",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              action: "save_profile",
              pack_id: "management-consulting",
              target_role: "管理咨询项目经理",
              target_level: "senior_3_5",
            }),
          });
          const rOverview = await fetch("/api/v1/settings/overview", { credentials: "include" });
          return {
            wsBlockStatus: rWsBlock.status,
            wsBlockBody: await rWsBlock.json().catch(() => null),
            obBlockStatus: rObBlock.status,
            obBlockBody: await rObBlock.json().catch(() => null),
            sameWsStatus: rSameWs.status,
            sameWsBody: await rSameWs.json().catch(() => null),
            sameObStatus: rSameOb.status,
            sameObBody: await rSameOb.json().catch(() => null),
            overviewStatus: rOverview.status,
            overviewBody: await rOverview.json().catch(() => null),
          };
        });

        assert.equal(apiChecks.wsBlockStatus, 409, `Expected 409 on PATCH /settings/workspace, got ${apiChecks.wsBlockStatus}`);
        assert.equal(apiChecks.wsBlockBody?.detail?.code, "PACK_BINDING_LOCKED");
        assert.equal(apiChecks.obBlockStatus, 409, `Expected 409 on PATCH /onboarding/state, got ${apiChecks.obBlockStatus}`);
        assert.equal(apiChecks.obBlockBody?.detail?.code, "PACK_BINDING_LOCKED");

        assert.equal(apiChecks.sameWsStatus, 200, `Expected 200 on same-pack /settings/workspace edit, got ${apiChecks.sameWsStatus}`);
        assert.equal(apiChecks.sameWsBody?.workspace?.target_role, "战略与商业分析顾问");
        assert.equal(apiChecks.sameObStatus, 200, `Expected 200 on same-pack /onboarding/state edit, got ${apiChecks.sameObStatus}`);
        assert.equal(apiChecks.sameObBody?.workspace?.target_role, "管理咨询项目经理");
        assert.equal(apiChecks.overviewStatus, 200);
        assert.equal(apiChecks.overviewBody?.workspace?.target_role, "管理咨询项目经理");
        assert.equal(apiChecks.overviewBody?.workspace?.target_level, "senior_3_5");
        assert.equal(apiChecks.overviewBody?.pack_binding?.locked, true);

        await mcPage.reload({ waitUntil: "networkidle" });
        const persisted = await mcPage.evaluate(async () => {
          const r = await fetch("/api/v1/settings/overview", { credentials: "include" });
          return r.json();
        });
        assert.equal(persisted?.workspace?.target_role, "管理咨询项目经理", "Same-pack role edit must persist across reload");

        await mcTel.assertClean("J9.4 pack binding lock & same-pack edit", {
          allowHttp: [
            (e) => e.status === 409 && (e.url.includes("/api/v1/settings/workspace") || e.url.includes("/api/v1/onboarding/state")),
          ],
          allowConsolePatterns: [/409|Failed to load resource/i],
        });
      },
      { page: mcPage, screenshotDir },
    );

    // Account A (logged-in AI user) -> clicks "换方向？新建账号" -> registers Account B (Management Consulting)
    const switchCtx = await browser.newContext({
      viewport: { width: 1440, height: 900 },
      locale: "zh-CN",
    });
    const swPage = await switchCtx.newPage();
    const swTel = await attachPageTelemetry(swPage);
    const acctBUser = `e2e_swb_${Date.now().toString(36).slice(-5)}`;
    let acctASlug = "";

    try {
      await runFlow(
        flows,
        "J9.5 Logged-in AI user clicks '换方向？新建账号' -> /register?switch_track=1&pack=management-consulting pre-selected -> registers Account B",
        async () => {
          await loginViaUi(swPage, env.baseUrl, env.accounts.standard);
          swTel.clear();

          // Read Account A workspace slug before switching track
          acctASlug = await swPage.evaluate(async () => {
            const me = await (await fetch("/api/v1/auth/me", { credentials: "include" })).json();
            return me?.workspace?.slug || "";
          });
          assert.ok(acctASlug.length > 0, "Expected non-empty Account A workspace slug");

          await swPage.locator('[data-testid="cp-account-profile-trigger"]').click();
          await swPage.locator('[data-testid="settings-tab-account"]').click();
          const switchLink = swPage.locator('[data-testid="settings-switch-track-btn"]');
          await switchLink.waitFor({ state: "visible", timeout: 10_000 });
          await switchLink.click();

          await swPage.waitForURL(
            (u) => u.pathname === "/register" && u.searchParams.get("switch_track") === "1" && u.searchParams.get("pack") === "management-consulting",
            { timeout: 10_000 },
          );
          await swPage.locator('[data-testid="cp-register-step-1"]').waitFor({ state: "visible", timeout: 10_000 });
          const mcRadio = swPage.locator('[data-testid="register-pack-management-consulting"]');
          assert.equal(
            await mcRadio.getAttribute("aria-checked"),
            "true",
            "Management Consulting must be pre-selected when arriving via ?switch_track=1&pack=management-consulting",
          );
          // P1-3: Consulting /register AuthStage must render 案例实证 & browser-ready card with zero CLI/PowerShell/代码实证
          await swPage.locator('[data-testid="cp-auth-consulting-ready"]').waitFor({ state: "visible", timeout: 8_000 });
          assert.equal(
            await swPage.locator('[data-testid="cp-auth-edge-pairing"]').count(),
            0,
            "Consulting /register must not render CLI edge pairing terminal",
          );
          const registerStageText = (await swPage.locator('[data-testid="cp-auth-stage"]').textContent()) || "";
          assert.ok(
            registerStageText.includes("案例") && registerStageText.includes("实证") && registerStageText.includes("网页即开即练"),
            `Consulting /register AuthStage must render consulting seal & browser-ready copy, got: ${registerStageText.slice(0, 300)}`,
          );
          for (const banned of ["PowerShell", "install.ps1", "代码实证", "安装电脑端"]) {
            assert.ok(
              !registerStageText.includes(banned),
              `Consulting /register leaked AI/CLI copy "${banned}"`,
            );
          }
          // Toggle to AI Engineering pill and verify AuthStage switches live, then toggle back to Management Consulting
          await swPage.locator('[data-testid="register-pack-ai-engineering"]').click();
          await swPage.locator('[data-testid="cp-auth-edge-pairing"]').waitFor({ state: "visible", timeout: 5_000 });
          await mcRadio.click();
          await swPage.locator('[data-testid="cp-auth-consulting-ready"]').waitFor({ state: "visible", timeout: 5_000 });
          await saveAuditScreenshot(swPage, screenshotDir, "j09_switch_track_register_preselected.png");

          await swPage.locator("#cp-auth-username").fill(acctBUser);
          await swPage.locator('form button[type="submit"]').first().click();
          const pwds = swPage.locator('input[type="password"]');
          await pwds.first().waitFor({ state: "visible", timeout: 10_000 });
          await pwds.nth(0).fill("SwitchTrackB123!@#");
          await pwds.nth(1).fill("SwitchTrackB123!@#");
          await swPage.locator('form button[type="submit"]').first().click();

          const ceremony = swPage.locator('[data-testid="cp-recovery-ceremony"]');
          await ceremony.waitFor({ state: "visible", timeout: 15_000 });
          await ceremony.locator("label.cp-auth-checkbox-label").click();
          await ceremony.locator("button.cp-auth-primary-btn").click();

          await swPage.locator('[data-testid="cp-onboarding-wizard"]').waitFor({ state: "visible", timeout: 15_000 });
          // Skip wizard into Account B workspace
          await swPage.locator("button.cp-ob-skip-btn").click();
          await swPage.waitForURL((u) => u.pathname.startsWith("/chat"), { timeout: 15_000 });
        },
        { page: swPage, screenshotDir },
      );

      await runFlow(
        flows,
        "J9.6 Account B starts completely isolated with zero Account A workspace/pack/localStorage bleed",
        async () => {
          // Dismiss tour if visible
          const tour = swPage.locator('[data-testid="cp-spotlight-tour"]');
          const swTourShown = await tour
            .waitFor({ state: "visible", timeout: 2_500 })
            .then(() => true)
            .catch(() => false);
          if (swTourShown) {
            await tour.locator('button:has-text("跳过导览")').click();
            await tour.waitFor({ state: "hidden", timeout: 8_000 });
          }

          const stateB = await swPage.evaluate(async () => {
            const me = await (await fetch("/api/v1/auth/me", { credentials: "include" })).json();
            const ob = await (await fetch("/api/v1/onboarding/state", { credentials: "include" })).json();
            const sessions = await (await fetch("/api/v1/study/sessions", { credentials: "include" })).json();
            const memories = await (await fetch("/api/v1/memory", { credentials: "include" })).json();
            const lsWorkspace = localStorage.getItem("interview-workspace") || localStorage.getItem("cp-workspace") || "";
            const allLsValues = Object.entries(localStorage).map(([k, v]) => `${k}=${v}`);
            return { me, ob, sessions, memories, lsWorkspace, allLsValues };
          });

          assert.equal(stateB.me?.account?.username, acctBUser, "Session must belong strictly to Account B");
          assert.notEqual(stateB.me?.workspace?.slug, acctASlug, "Account B workspace slug must not equal Account A slug");
          assert.equal(stateB.ob?.workspace?.pack_id, "management-consulting", "Account B must be management-consulting");
          assert.equal(stateB.ob?.ui_capabilities?.repo_scan, false, "Account B must have repo_scan=false");
          assert.equal((stateB.sessions?.items || []).length, 0, "Account B must have 0 chat sessions from Account A");
          assert.equal((stateB.memories?.items || []).length, 0, "Account B must have 0 memories from Account A");

          // Verify no Account A workspace slug leaked into active workspace localStorage keys
          const leakedWsKeys = stateB.allLsValues.filter((entry) => entry.includes(acctASlug));
          assert.deepEqual(
            leakedWsKeys,
            [],
            `Found Account A workspace bleed in Account B localStorage: ${JSON.stringify(leakedWsKeys)}`,
          );

          // Confirm consulting greeting renders cleanly on Account B's chat hero without retired starter pills
          const heroB = swPage.locator('[data-testid="minimal-chat-hero"]');
          await heroB.waitFor({ state: "visible", timeout: 10_000 });
          const heroBText = (await heroB.textContent()) || "";
          assert.match(heroBText, /商业案例|PEI|Case/i, `Account B hero should use consulting copy: ${heroBText.slice(0, 200)}`);
          assert.equal(
            await swPage.locator('[data-testid="consulting-starter-cards"]').count(),
            0,
            "Consulting chat hero must not render retired bottom starter pills",
          );
          await swTel.assertClean("J9.5-J9.6 Account A -> Account B switch track isolation");
        },
        { page: swPage, screenshotDir },
      );
    } finally {
      await switchCtx.close();
    }

    return { journey: "09-onboarding-dual-track-and-lock", ok: true, flows };
  } finally {
    await mcCtx.close();
  }
}
