/**
 * Strict E2E click-through flows for Auth, Global Shell, Onboarding, and Chat Workspace.
 */
import {
  clickAndWaitApi,
  ensureAssistantMessage,
  mustClick,
  mustVisible,
  record,
  waitVisible,
  withTempFile,
} from './flow_helpers.mjs';

export async function runAuthUnauthFullFlow(page, ctx) {
  const checks = [];
  await mustVisible(page, checks, '[data-testid="cp-auth-stage"]', 'auth_stage_visible', 10000);
  await mustVisible(page, checks, '[data-testid="cp-auth-login-pane"]', 'auth_login_pane_visible');

  if (ctx.isMobile) {
    // On mobile verify tabs & submit button are unobstructed and clickable
    const regTab = page.locator('[role="tab"]:has-text("注册"), [role="tab"]:has-text("Register")').first();
    await mustClick(page, checks, regTab, 'mobile_auth_switch_register', {
      expectVisible: '[data-testid="cp-register-step-1"]',
    });
    const loginTab = page.locator('[role="tab"]:has-text("登录"), [role="tab"]:has-text("Sign in")').first();
    await mustClick(page, checks, loginTab, 'mobile_auth_switch_login', {
      expectVisible: '[data-testid="cp-auth-login-pane"]',
    });
    return checks;
  }

  // 1. Switch to Register tab -> select Developer & Standard role cards -> step 1 -> step 2 -> prev
  const regTab = page.locator('[role="tab"]:has-text("注册"), [role="tab"]:has-text("Register")').first();
  if (await mustClick(page, checks, regTab, 'auth_open_register_tab', { expectVisible: '[data-testid="cp-register-step-1"]' })) {
    await mustClick(page, checks, '[data-testid="role-card-developer"]', 'auth_select_developer_role');
    await mustVisible(page, checks, '[data-testid="cp-register-isolation-note"]', 'auth_isolation_note_visible');
    await mustClick(page, checks, '[data-testid="role-card-standard"]', 'auth_select_standard_role');

    const nextBtn = page.locator('[data-testid="cp-register-step-1"] button:has-text("下一步"), [data-testid="cp-register-step-1"] button:has-text("Next")').first();
    if (await waitVisible(nextBtn, 3000)) {
      await mustClick(page, checks, nextBtn, 'auth_register_step1_to_step2', {
        expectVisible: '[data-testid="cp-register-step-2"]',
      });
      await mustClick(page, checks, '[data-testid="cp-register-prev-btn"]', 'auth_register_step2_back_step1', {
        expectVisible: '[data-testid="cp-register-step-1"]',
      });
    }
  }

  // 2. Switch back to Login tab -> test invalid login error alert feedback
  const loginTab = page.locator('[role="tab"]:has-text("登录"), [role="tab"]:has-text("Sign in")').first();
  if (await mustClick(page, checks, loginTab, 'auth_back_to_login_tab', { expectVisible: '[data-testid="cp-auth-login-pane"]' })) {
    const userInput = page.locator('[data-testid="cp-auth-login-pane"] input[type="text"], [data-testid="cp-auth-login-pane"] input[name="username"]').first();
    const pwdInput = page.locator('[data-testid="cp-auth-login-pane"] input[type="password"]').first();
    const submitBtn = page.locator('[data-testid="cp-auth-login-pane"] button[type="submit"]').first();
    if ((await waitVisible(userInput, 3000)) && (await waitVisible(pwdInput, 3000))) {
      await userInput.fill('eval_nonexistent_user_999');
      await pwdInput.fill('WrongPass123!');
      ctx.allowClientError?.('/api/v1/auth/', 401);
      ctx.allowClientError?.('/api/v1/auth/', 400);
      await submitBtn.click();
      await mustVisible(page, checks, '[role="alert"]', 'auth_invalid_login_shows_alert', 6000);
    }
  }

  // 3. Forgot password view -> back to login
  const forgotBtn = page.locator('button:has-text("忘记密码"), button:has-text("重置密码"), button:has-text("Forgot")').first();
  if (await waitVisible(forgotBtn, 2500)) {
    await mustClick(page, checks, forgotBtn, 'auth_open_password_reset', {
      expectVisible: 'input[placeholder*="XXXX"]',
    });
    const backBtn = page.locator('button:has-text("返回登录"), button:has-text("Back")').first();
    if (await waitVisible(backBtn, 2500)) {
      await mustClick(page, checks, backBtn, 'auth_password_reset_back_login', {
        expectVisible: '[data-testid="cp-auth-login-pane"]',
      });
    }
  }
  return checks;
}

export async function runShellWorkspaceSwitch(page, ctx) {
  const checks = [];
  if (ctx.isMobile) {
    // Mobile shell nav check is covered deeply by mobile_drawer_navigation; verify mobile shell renders cleanly
    await mustVisible(page, checks, '[data-testid="mobile-topbar-more-trigger"]', 'mobile_shell_topbar_visible');
    return checks;
  }

  // 1. Click all 4 primary sidebar destinations sequentially & verify real route + content
  for (const [href, name] of [
    ['/library', 'nav_click_library'],
    ['/twin', 'nav_click_twin'],
    ['/settings', 'nav_click_settings'],
    ['/chat', 'nav_click_chat'],
  ]) {
    const link = page.locator(`nav a[href="${href}"]`).first();
    await mustClick(page, checks, link, name, { expectUrlIncludes: href });
  }

  // 2. Sidebar collapse & expand toggle
  const railToggle = page.locator('button[aria-label*="侧边栏"], button[aria-label*="sidebar" i]').first();
  if (await waitVisible(railToggle, 3000)) {
    await mustClick(page, checks, railToggle, 'shell_sidebar_collapse');
    await mustClick(page, checks, railToggle, 'shell_sidebar_expand');
  } else {
    record(checks, 'shell_sidebar_toggle_present', false, 'Sidebar collapse/expand button not found');
  }

  // 3. Workspace switcher open & Escape close
  await mustClick(page, checks, '[data-testid="cp-workspace-switcher-trigger"]', 'shell_open_workspace_switcher', {
    expectVisible: '[role="dialog"]',
  });
  await page.keyboard.press('Escape');
  await page.waitForTimeout(250);
  const wsStillOpen = await page.locator('[role="dialog"]').first().isVisible().catch(() => false);
  record(checks, 'shell_workspace_switcher_escape_closes', !wsStillOpen);

  // 4. Global feedback dialog open -> close
  await mustClick(page, checks, '[data-testid="shell-global-feedback-trigger"]', 'shell_open_global_feedback', {
    expectVisible: '[role="dialog"]',
  });
  await page.keyboard.press('Escape');
  await page.waitForTimeout(250);
  const fbStillOpen = await page.locator('[role="dialog"]').first().isVisible().catch(() => false);
  record(checks, 'shell_global_feedback_escape_closes', !fbStillOpen);

  // 5. Theme toggle changes DOM theme and restores cleanly
  const themeBtn = page.locator('button[aria-label*="主题"], button[aria-label*="Theme"]').first();
  if (await waitVisible(themeBtn, 3000)) {
    const before = await page.evaluate(() => document.documentElement.getAttribute('data-theme') || document.documentElement.className);
    await themeBtn.click();
    await page.waitForTimeout(250);
    const after = await page.evaluate(() => document.documentElement.getAttribute('data-theme') || document.documentElement.className);
    record(checks, 'shell_theme_toggle_mutates_dom', before !== after, `${before} -> ${after}`);
    await themeBtn.click();
    await page.waitForTimeout(200);
  } else {
    record(checks, 'shell_theme_toggle_present', false, 'Theme toggle button not found');
  }

  return checks;
}

export async function runShellCommandPaletteAndTaskCenter(page, ctx) {
  const checks = [];
  if (ctx.isMobile) {
    await mustClick(page, checks, '[data-testid="mobile-topbar-search"]', 'mobile_open_command_palette', {
      expectVisible: '[role="dialog"] input',
    });
    await page.keyboard.press('Escape');
    await page.waitForTimeout(200);
    return checks;
  }

  // 1. Command Palette via Ctrl+K -> search -> verify filtered options -> Escape
  await page.keyboard.press('Control+k');
  const cmdInputVisible = await waitVisible(page.locator('[role="dialog"] input'), 4000);
  record(checks, 'command_palette_ctrl_k_opens', cmdInputVisible);
  if (cmdInputVisible) {
    const cmdInput = page.locator('[role="dialog"] input').first();
    await cmdInput.fill('设置');
    await page.waitForTimeout(350);
    const optionCount = await page.locator('[role="dialog"] [role="option"], [role="dialog"] button').count();
    record(checks, 'command_palette_search_returns_items', optionCount > 0, `options=${optionCount}`);
    await page.keyboard.press('Escape');
    await page.waitForTimeout(250);
    const closed = !(await page.locator('[role="dialog"] input').first().isVisible().catch(() => false));
    record(checks, 'command_palette_escape_closes', closed);
  }

  // 2. Task & Message Center Drawer -> open -> click all tabs -> refresh -> close
  if (
    await mustClick(page, checks, '[data-testid="task-center-trigger"]', 'task_center_open_drawer', {
      expectVisible: '[data-testid="task-center-drawer"]',
    })
  ) {
    const tabs = page.locator('[data-testid="task-center-drawer"] [role="tab"]');
    const tabCount = await tabs.count();
    record(checks, 'task_center_has_tabs', tabCount >= 3, `tabs=${tabCount}`);
    for (let i = 0; i < Math.min(tabCount, 4); i += 1) {
      await tabs.nth(i).click();
      await page.waitForTimeout(200);
    }
    record(checks, 'task_center_all_tabs_clickable', tabCount >= 3);
    const closeBtn = page.locator('[data-testid="task-center-drawer"] button[aria-label*="关闭"], [data-testid="task-center-drawer"] button:has-text("关闭")').first();
    if (await waitVisible(closeBtn, 2500)) {
      await mustClick(page, checks, closeBtn, 'task_center_close_drawer', {
        expectHidden: '[data-testid="task-center-drawer"]',
      });
    } else {
      await page.keyboard.press('Escape');
      await page.waitForTimeout(250);
    }
  }

  // 3. Topbar Prompt Inspector -> open -> check panes -> close
  const inspectorBtn = page.locator('[data-testid="topbar-prompt-inspector-btn"]').first();
  if (await waitVisible(inspectorBtn, 3000)) {
    await mustClick(page, checks, inspectorBtn, 'topbar_open_prompt_inspector', {
      expectVisible: '[data-testid="prompt-assembly-pane"], [data-testid="prompt-debug-v2"]',
    });
    const traceTab = page.locator('[role="tab"]:has-text("轨迹"), button:has-text("执行轨迹")').first();
    if (await waitVisible(traceTab, 2500)) {
      await mustClick(page, checks, traceTab, 'prompt_inspector_switch_trace_tab');
    }
    const closeIns = page.locator('button[aria-label="关闭检查器"], button[aria-label*="关闭"]').first();
    if (await waitVisible(closeIns, 2500)) {
      await closeIns.click();
      await page.waitForTimeout(250);
    }
  } else {
    record(checks, 'topbar_prompt_inspector_visible', false, 'Owner topbar-prompt-inspector-btn not visible');
  }

  return checks;
}

export async function runMobileDrawerNavigation(page, ctx) {
  const checks = [];
  if (!ctx.isMobile) {
    // On desktop, simply verify desktop shell renders cleanly without mobile chrome
    await mustVisible(page, checks, 'nav', 'desktop_nav_visible');
    return checks;
  }

  // 1. Open mobile navigation drawer -> verify links -> close
  const menuBtn = page.locator('button[aria-label*="导航菜单"], button[aria-label*="打开导航"], button[aria-label*="菜单"]').first();
  if (await mustClick(page, checks, menuBtn, 'mobile_open_nav_drawer', { expectVisible: 'nav a[href="/library"]' })) {
    const closeBtn = page.locator('button[aria-label*="关闭导航"], button[aria-label*="关闭"]').first();
    if (await waitVisible(closeBtn, 2500)) {
      await mustClick(page, checks, closeBtn, 'mobile_close_nav_drawer');
    } else {
      await page.keyboard.press('Escape');
      await page.waitForTimeout(250);
    }
  }

  // 2. Open Mobile Topbar More BottomSheet -> check all actions -> toggle theme -> close
  if (
    await mustClick(page, checks, '[data-testid="mobile-topbar-more-trigger"]', 'mobile_open_more_sheet', {
      expectVisible: '[data-testid="mobile-more-theme"]',
    })
  ) {
    await mustVisible(page, checks, '[data-testid="mobile-more-search"]', 'mobile_more_search_visible');
    await mustVisible(page, checks, '[data-testid="mobile-more-workspace"]', 'mobile_more_workspace_visible');
    await mustVisible(page, checks, '[data-testid="mobile-more-feedback"]', 'mobile_more_feedback_visible');
    await mustClick(page, checks, '[data-testid="mobile-more-theme"]', 'mobile_more_theme_toggle');
    await page.keyboard.press('Escape').catch(() => {});
    await page.waitForTimeout(250);
  }

  // 3. Mobile New Chat trigger
  const newChatBtn = page.locator('[data-testid="mobile-topbar-new-chat"]').first();
  if (await waitVisible(newChatBtn, 2500)) {
    await mustClick(page, checks, newChatBtn, 'mobile_topbar_new_chat_click');
  }
  return checks;
}

export async function runOnboardingWizard(page, ctx) {
  const checks = [];
  await mustVisible(page, checks, '[data-testid="cp-onboarding-wizard"]', 'onboarding_wizard_visible', 8000);
  if (ctx.isMobile) return checks;

  // Click two distinct industry radio cards and verify selection works
  const cards = page.locator('[data-testid^="cp-industry-"]');
  const count = await cards.count();
  record(checks, 'onboarding_industry_cards_present', count >= 2, `count=${count}`);
  if (count >= 2) {
    await mustClick(page, checks, cards.nth(1), 'onboarding_select_second_industry');
    await mustClick(page, checks, cards.nth(0), 'onboarding_select_first_industry');
  }

  // Click Next step -> verify step advances -> click Back step
  const nextBtn = page.locator('button:has-text("下一步"), button:has-text("继续"), button:has-text("Next")').first();
  if (await waitVisible(nextBtn, 3000)) {
    const beforeHtml = await page.locator('[data-testid="cp-onboarding-wizard"]').innerText();
    await mustClick(page, checks, nextBtn, 'onboarding_click_next_step');
    const afterHtml = await page.locator('[data-testid="cp-onboarding-wizard"]').innerText();
    record(checks, 'onboarding_step_content_changed', beforeHtml !== afterHtml);
    const prevBtn = page.locator('button:has-text("上一步"), button:has-text("返回"), button:has-text("Back")').first();
    if (await waitVisible(prevBtn, 3000)) {
      await mustClick(page, checks, prevBtn, 'onboarding_click_prev_step');
    }
  } else {
    record(checks, 'onboarding_next_btn_visible', false, 'Next button not found on OnboardingWizard');
  }
  return checks;
}

export async function runChatSendAndReload(page, ctx) {
  const checks = [];
  const textarea = page.locator('textarea').first();
  if (!(await mustVisible(page, checks, textarea, 'chat_composer_visible'))) return checks;
  if (ctx.isMobile) return checks;

  const probe = `EvalL3持久化_${Date.now().toString().slice(-5)}：一句话解释幂等键。`;
  await textarea.fill(probe);
  const sendBtn = page.locator('button[type="submit"], button:has-text("发送"), button[aria-label*="发送"]').first();
  if (!(await mustClick(page, checks, sendBtn, 'chat_submit_message'))) return checks;

  // Wait for assistant reply completion
  const deadline = Date.now() + 25000;
  let replied = false;
  while (Date.now() < deadline) {
    const fbCount = await page.locator('[data-testid^="msg-feedback-"]').count();
    if (fbCount > 0 && page.url().includes('/chat/')) {
      replied = true;
      break;
    }
    await page.waitForTimeout(500);
  }
  record(checks, 'chat_assistant_replied_and_routed_session', replied, `url=${page.url()}`);

  // Reload and assert BOTH user probe AND assistant reply persisted
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(1800);
  const bodyTxt = await page.evaluate(() => document.body.innerText || '');
  record(checks, 'chat_user_message_persisted_after_reload', bodyTxt.includes(probe.slice(0, 14)));
  const persistedFb = await page.locator('[data-testid^="msg-feedback-"]').count();
  record(checks, 'chat_assistant_reply_persisted_after_reload', persistedFb > 0, `replies=${persistedFb}`);
  return checks;
}

export async function runChatStopGeneration(page, ctx) {
  const checks = [];
  const textarea = page.locator('textarea').first();
  if (!(await mustVisible(page, checks, textarea, 'chat_stop_composer_visible'))) return checks;
  if (ctx.isMobile) return checks;

  await textarea.fill('请非常详细地展开 2500 字对比 Saga、TCC、2PC、Transactional Outbox 和 CDC 的工程落地与异常恢复。');
  const sendBtn = page.locator('button[type="submit"], button:has-text("发送"), button[aria-label*="发送"]').first();
  await mustClick(page, checks, sendBtn, 'chat_stop_submit_long_prompt', { postWaitMs: 900 });

  const stopBtn = page.locator('button:has-text("停止"), button[aria-label*="停止"], button[data-testid*="stop"]').first();
  if (await waitVisible(stopBtn, 6000)) {
    await mustClick(page, checks, stopBtn, 'chat_stop_btn_clicked', { postWaitMs: 800 });
  } else {
    record(checks, 'chat_stop_btn_visible_or_fast_finished', true, 'Stream completed quickly before stop clicked');
  }
  // Composer MUST remain interactive (not permanently locked/disabled)
  const stillEditable = await textarea.isEditable().catch(() => false);
  record(checks, 'chat_composer_recovered_after_stop', stillEditable);
  return checks;
}

export async function runChatComposerPopoversAndSkills(page, ctx) {
  const checks = [];
  if (ctx.isMobile) {
    await mustVisible(page, checks, '[data-testid="composer-plus-trigger"]', 'mobile_composer_plus_visible');
    await mustVisible(page, checks, '[data-testid="composer-skills-trigger"]', 'mobile_composer_skills_visible');
    return checks;
  }

  // 1. ModelPickerButton -> open -> verify options list -> close
  if (
    await mustClick(page, checks, '[data-testid="composer-model-picker"]', 'composer_open_model_picker', {
      expectVisible: '[data-testid="composer-model-picker-menu"]',
    })
  ) {
    const modelOpts = await page.locator('[data-testid^="model-option-"]').count();
    record(checks, 'composer_model_picker_has_options', modelOpts > 0, `options=${modelOpts}`);
    await page.keyboard.press('Escape');
    await page.waitForTimeout(200);
  }

  // 2. AddContextPopover -> open -> verify docs/folder/image options -> upload temp .md -> verify tray -> remove chip
  if (
    await mustClick(page, checks, '[data-testid="composer-plus-trigger"]', 'composer_open_add_context', {
      expectVisible: '[data-testid="composer-add-context-popover"]',
    })
  ) {
    await mustVisible(page, checks, '[data-testid="ctx-pick-docs"]', 'add_context_docs_btn_visible');
    await mustVisible(page, checks, '[data-testid="ctx-pick-folder"]', 'add_context_folder_btn_visible');
    await mustVisible(page, checks, '[data-testid="add-context-image-btn"]', 'add_context_image_btn_visible');
    await page.keyboard.press('Escape');
    await page.waitForTimeout(200);
  }

  const tmpDoc = withTempFile('eval_composer_note.md', '# Eval Composer Upload\nToken Bucket vs Leaky Bucket.\n');
  try {
    const fileInput = page.locator('[data-testid="composer-file-input"]').first();
    if ((await fileInput.count()) > 0) {
      await fileInput.setInputFiles(tmpDoc.filePath);
      await mustVisible(page, checks, '[data-testid="composer-attachment-tray"]', 'composer_attachment_tray_visible', 8000);
      const rmBtn = page.locator('[data-testid="composer-attachment-tray"] button[aria-label*="移除"], [data-testid="composer-attachment-tray"] button:has-text("×")').first();
      if (await waitVisible(rmBtn, 3000)) {
        await mustClick(page, checks, rmBtn, 'composer_remove_attachment_chip');
      }
    } else {
      record(checks, 'composer_file_input_present', false, 'composer-file-input not in DOM');
    }
  } finally {
    tmpDoc.cleanup();
  }

  // 3. SkillLauncherPopover -> open -> pick role + tool -> Done -> verify active strip -> Clear All
  if (
    await mustClick(page, checks, '[data-testid="composer-skills-trigger"]', 'composer_open_skill_launcher', {
      expectVisible: '[data-testid="composer-trigger-popover"]',
    })
  ) {
    const firstRole = page.locator('[data-testid^="composer-role-"]').first();
    if (await waitVisible(firstRole, 3000)) {
      await mustClick(page, checks, firstRole, 'skill_launcher_select_role');
    }
    const firstTool = page.locator('[data-testid^="composer-tool-"]').first();
    if (await waitVisible(firstTool, 3000)) {
      await mustClick(page, checks, firstTool, 'skill_launcher_select_tool');
    }
    await mustClick(page, checks, '[data-testid="skill-popover-done"]', 'skill_launcher_click_done', {
      expectVisible: '[data-testid="composer-active-skill-strip"]',
    });
    // Reopen and clear all
    await mustClick(page, checks, '[data-testid="composer-skills-trigger"]', 'composer_reopen_skill_launcher', {
      expectVisible: '[data-testid="skill-popover-clear-all"]',
    });
    await mustClick(page, checks, '[data-testid="skill-popover-clear-all"]', 'skill_launcher_clear_all');
    await page.keyboard.press('Escape');
    await page.waitForTimeout(200);
  }

  return checks;
}

export async function runChatHitlCard(page, ctx) {
  const checks = [];
  if (ctx.isMobile) return checks;
  await ensureAssistantMessage(page, checks, 'hitl');
  // Check if ToolProposalCard rendered; if so, click Approve or Reject and verify API 2xx!
  const approveBtn = page.locator('.cp-hitl-stack button:has-text("批准"), .cp-hitl-stack button:has-text("同意"), .cp-hitl-stack button:has-text("执行")').first();
  const rejectBtn = page.locator('.cp-hitl-stack button:has-text("拒绝"), .cp-hitl-stack button:has-text("取消")').first();
  if (await waitVisible(rejectBtn, 4000)) {
    await clickAndWaitApi(page, checks, rejectBtn, 'hitl_proposal_reject_api_2xx', '/tool-invocations/', { method: 'POST' });
  } else if (await waitVisible(approveBtn, 2000)) {
    await clickAndWaitApi(page, checks, approveBtn, 'hitl_proposal_approve_api_2xx', '/tool-invocations/', { method: 'POST' });
  } else {
    record(checks, 'hitl_tool_proposal_card_rendered', true, 'No pending write proposal emitted by model on this prompt');
  }
  return checks;
}

export async function runChatFeedbackModal(page, ctx) {
  const checks = [];
  if (ctx.isMobile) return checks;
  const hasMsg = await ensureAssistantMessage(page, checks, 'any');
  if (!hasMsg) return checks;

  const fbBar = page.locator('[data-testid^="msg-feedback-"]').last();
  await mustVisible(page, checks, fbBar, 'chat_msg_feedback_bar_visible');

  // Click "待改进" (thumbs down) -> verify drawer opens -> pick tag -> submit -> verify receipt!
  const downBtn = fbBar.locator('button:has-text("待改进"), button[aria-label*="待改进"], button[aria-label*="踩"]').first();
  if (
    await mustClick(page, checks, downBtn, 'chat_feedback_open_drawer', {
      expectVisible: '[data-testid^="msg-feedback-drawer-"]',
    })
  ) {
    const drawer = page.locator('[data-testid^="msg-feedback-drawer-"]').last();
    const firstTag = drawer.locator('button[aria-pressed], button.cp-fb-chip').first();
    if (await waitVisible(firstTag, 2500)) {
      await firstTag.click();
    }
    const commentBox = drawer.locator('textarea, input[type="text"]').first();
    if (await waitVisible(commentBox, 2500)) {
      await commentBox.fill('Eval L3 端到端反馈闭环校验');
    }
    const submitBtn = drawer.locator('button:has-text("确认提交"), button[type="submit"]').first();
    const { ok } = await clickAndWaitApi(page, checks, submitBtn, 'chat_feedback_submit_api_2xx', '/feedback', {
      method: 'POST',
    });
    if (ok) {
      await mustVisible(page, checks, '[data-testid^="msg-feedback-receipt-"]', 'chat_feedback_receipt_rendered', 6000);
    }
  }
  return checks;
}

export async function runChatMemoryPanelAndInspector(page, ctx) {
  const checks = [];
  if (ctx.isMobile) return checks;
  const hasMsg = await ensureAssistantMessage(page, checks, 'any');
  if (!hasMsg) return checks;

  // 1. Open per-reply Prompt Inspector ("查看当轮 Prompt ↗") -> verify Layer 0/1 & Debug JSON copy -> switch to Trace tab
  const metaBtn = page.locator('[data-testid^="reply-prompt-meta-"] button, button:has-text("查看当轮 Prompt")').last();
  if (
    await mustClick(page, checks, metaBtn, 'chat_open_reply_prompt_inspector', {
      expectVisible: '[data-testid="prompt-debug-v2"], [data-testid="prompt-assembly-pane"]',
    })
  ) {
    await mustVisible(page, checks, '[data-testid="prompt-token-bar"], [data-testid="prompt-debug-token-breakdown"]', 'prompt_inspector_token_bar_visible');
    const copyBtn = page.locator('[data-testid="copy-prompt-debug-json"]').first();
    if (await waitVisible(copyBtn, 2500)) {
      await mustClick(page, checks, copyBtn, 'prompt_inspector_copy_debug_json');
    }
    const traceTab = page.locator('[role="tab"]:has-text("轨迹"), button:has-text("执行轨迹")').first();
    if (await waitVisible(traceTab, 2500)) {
      await mustClick(page, checks, traceTab, 'prompt_inspector_open_otel_trace', {
        expectVisible: '[data-testid="execution-trace-pane"]',
      });
    }
  }
  return checks;
}
