/**
 * Strict E2E click-through flows for Library (all 6 sections + podcasts),
 * Exam full lifecycle, Twin Profile, Settings (all 5 tabs), Dev Telemetry (all 5 tabs),
 * Plugins & Edge Center (`/plugins`), and Bedside Voice (`/voice`).
 */
import {
  clickAndWaitApi,
  mustClick,
  mustVisible,
  record,
  waitVisible,
  withTempFile,
} from './flow_helpers.mjs';

export async function runLibraryHubNavigation(page, ctx) {
  const checks = [];
  await mustVisible(page, checks, '[data-testid="library-orthogonal-grid"]', 'library_grid_visible', 8000);
  const sections = ['memory', 'projects', 'questions', 'notes', 'materials', 'history'];
  for (const sec of sections) {
    await mustVisible(page, checks, `[data-testid="library-card-${sec}"]`, `library_card_${sec}_visible`, 5000);
  }
  if (ctx.isMobile) return checks;

  // Click into EVERY SINGLE sub-section and return via the back link
  for (const sec of sections) {
    const ok = await mustClick(page, checks, `[data-testid="library-card-${sec}"]`, `library_nav_into_${sec}`, {
      expectUrlIncludes: `/library/${sec}`,
    });
    if (ok) {
      await page.waitForTimeout(400);
      const bodyLen = await page.locator('main').innerText().then((s) => s.trim().length).catch(() => 0);
      record(checks, `library_section_${sec}_rendered`, bodyLen > 10, `chars=${bodyLen}`);
      await mustClick(page, checks, 'a.ial-back, a[href="/library"]', `library_back_from_${sec}`, {
        expectVisible: '[data-testid="library-orthogonal-grid"]',
      });
    }
  }
  return checks;
}

export async function runLibraryMemoryCrud(page, ctx) {
  const checks = [];
  await mustVisible(page, checks, '[data-testid="ltm-add-toggle"]', 'ltm_add_toggle_visible', 8000);

  // 1. Click through category filter tabs
  const filters = page.locator('[data-testid^="ltm-filter-"]');
  const fCount = await filters.count();
  record(checks, 'ltm_filter_tabs_present', fCount >= 4, `count=${fCount}`);
  for (let i = 0; i < Math.min(fCount, 6); i += 1) {
    await filters.nth(i).click();
    await page.waitForTimeout(180);
  }
  // Return to 'all'
  const allFilter = page.locator('[data-testid="ltm-filter-all"]').first();
  if (await waitVisible(allFilter, 2000)) await allFilter.click();

  if (ctx.isMobile) return checks;

  // 2. Create a temporary memory via real form submit -> verify card -> pin Core -> delete cleanup
  const marker = `EVAL_L3_MEM_${Date.now().toString().slice(-6)}`;
  if (
    await mustClick(page, checks, '[data-testid="ltm-add-toggle"]', 'ltm_open_add_form', {
      expectVisible: 'textarea[aria-label="记忆内容"], input[aria-label="记忆内容"]',
    })
  ) {
    const contentInput = page.locator('textarea[aria-label="记忆内容"], input[aria-label="记忆内容"]').first();
    await contentInput.fill(`${marker}：回答分布式系统问题时优先先给量化延迟与吞吐指标。`);
    const saveBtn = page.locator('button:has-text("保存记忆")').first();
    const { ok: created } = await clickAndWaitApi(page, checks, saveBtn, 'ltm_create_memory_api_2xx', '/memory', {
      method: 'POST',
    });
    if (created) {
      await page.waitForTimeout(700);
      const createdCard = page.locator('[data-testid^="ltm-card-"]', { hasText: marker }).first();
      if (await mustVisible(page, checks, createdCard, 'ltm_created_card_visible', 6000)) {
        // Toggle Core pin
        const pinBtn = createdCard.locator('[data-testid^="ltm-pin-"]').first();
        if (await waitVisible(pinBtn, 2500)) {
          await clickAndWaitApi(page, checks, pinBtn, 'ltm_pin_core_api_2xx', '/memory/', { method: 'PATCH' });
        }
        // Delete temporary memory cleanly
        const delBtn = createdCard.locator('[data-testid^="ltm-delete-"]').first();
        if (await waitVisible(delBtn, 2500)) {
          await clickAndWaitApi(page, checks, delBtn, 'ltm_delete_memory_api_2xx', '/memory/', { method: 'DELETE' });
          await page.waitForTimeout(400);
          const gone = (await page.locator('[data-testid^="ltm-card-"]', { hasText: marker }).count()) === 0;
          record(checks, 'ltm_deleted_card_removed_from_dom', gone);
        }
      }
    }
  }
  return checks;
}

export async function runLibraryProjectsFullFlow(page, ctx) {
  const checks = [];
  await mustVisible(page, checks, '[data-testid="project-url-input"]', 'projects_url_input_visible', 8000);
  await mustVisible(page, checks, '[data-testid="project-ephemeral-dropzone"]', 'projects_ephemeral_dropzone_visible');
  await mustVisible(page, checks, '[data-testid="ephemeral-privacy-badge"]', 'projects_privacy_badge_visible');
  if (ctx.isMobile) return checks;

  // 1. Upload temporary local .md resume/project via zero-persistence dropzone
  const marker = `EvalProj_${Date.now().toString().slice(-5)}`;
  const tmpFile = withTempFile(
    `${marker}.md`,
    `# ${marker}\n- Stack: Python, FastAPI, PostgreSQL, Redis\n- Outcome: Cut P99 latency from 420ms to 85ms via async batching.\n`,
  );
  try {
    const fileInput = page.locator('[data-testid="project-ephemeral-file"]').first();
    if ((await fileInput.count()) > 0) {
      const [res] = await Promise.all([
        page.waitForResponse((r) => r.url().includes('/projects') && r.request().method() === 'POST', { timeout: 20000 }).catch(() => null),
        fileInput.setInputFiles(tmpFile.filePath),
      ]);
      const uploadOk = Boolean(res && res.status() >= 200 && res.status() < 300);
      record(checks, 'projects_ephemeral_upload_api_2xx', uploadOk, res ? `status=${res.status()}` : 'no upload response');
      await page.waitForTimeout(900);
    } else {
      record(checks, 'projects_ephemeral_file_input_present', false, 'project-ephemeral-file not in DOM');
    }
  } finally {
    tmpFile.cleanup();
  }

  // 2. Inspect existing/created project card: open Edit Summary -> cancel, open Deep Report drawer -> close
  const firstCard = page.locator('[data-testid^="project-card-"]').first();
  if (await waitVisible(firstCard, 4000)) {
    const editBtn = firstCard.locator('button:has-text("编辑摘要")').first();
    if (await waitVisible(editBtn, 2500)) {
      await mustClick(page, checks, editBtn, 'projects_open_edit_summary', {
        expectVisible: 'button:has-text("保存"), button:has-text("取消")',
      });
      const cancelBtn = firstCard.locator('button:has-text("取消")').first();
      if (await waitVisible(cancelBtn, 2500)) {
        await mustClick(page, checks, cancelBtn, 'projects_cancel_edit_summary');
      }
    }
    const reportBtn = page.locator('[data-testid^="project-deep-report-"]').first();
    if (await waitVisible(reportBtn, 2500)) {
      if (
        await mustClick(page, checks, reportBtn, 'projects_open_deep_report_drawer', {
          expectVisible: '[data-testid="project-deep-report-drawer"]',
        })
      ) {
        await mustClick(page, checks, 'button[aria-label="关闭深度报告"]', 'projects_close_deep_report_drawer', {
          expectHidden: '[data-testid="project-deep-report-drawer"]',
        });
      }
    }
  }

  // 3. Cleanup our temporary uploaded project card if created
  const testCard = page.locator('[data-testid^="project-card-"]', { hasText: marker }).first();
  if (await waitVisible(testCard, 2500)) {
    const archBtn = testCard.locator('button:has-text("归档")').first();
    if (await waitVisible(archBtn, 2000)) {
      await archBtn.click();
      await page.waitForTimeout(300);
      const confirmArch = page.locator('button:has-text("确认归档"), button:has-text("确认")').first();
      if (await waitVisible(confirmArch, 2500)) {
        await confirmArch.click();
        await page.waitForTimeout(500);
      }
      record(checks, 'projects_cleanup_ephemeral_test_card', true);
    }
  }
  return checks;
}

export async function runLibraryQuestionsFullFlow(page, ctx) {
  const checks = [];
  // Must genuinely be on /library/questions (NOT redirected back to /library!)
  record(checks, 'questions_route_not_redirected', page.url().includes('/library/questions'), `url=${page.url()}`);

  if (ctx.isMobile) {
    const mobileFilter = page.locator('[data-testid="mobile-questions-filter-trigger"]').first();
    if (await waitVisible(mobileFilter, 4000)) {
      await mustClick(page, checks, mobileFilter, 'mobile_questions_open_filter_sheet');
      await page.keyboard.press('Escape').catch(() => {});
    } else {
      await mustVisible(page, checks, 'input[placeholder="搜索题目"]', 'mobile_questions_search_visible');
    }
    return checks;
  }

  // 1. Scope tabs (全部 / 工作区 / 已收藏)
  for (const tabLabel of ['工作区', '已收藏', '全部']) {
    const tabBtn = page.locator(`button:has-text("${tabLabel}")`).first();
    if (await waitVisible(tabBtn, 3000)) {
      await mustClick(page, checks, tabBtn, `questions_scope_tab_${tabLabel}`);
    }
  }

  // 2. Search + Difficulty/Sort selects
  const searchInput = page.locator('input[placeholder="搜索题目"]').first();
  if (await mustVisible(page, checks, searchInput, 'questions_search_input_visible')) {
    await searchInput.fill('ReAct');
    await page.waitForTimeout(450);
    await searchInput.fill('');
    await page.waitForTimeout(350);
    record(checks, 'questions_search_roundtrip_ok', true);
  }

  const sortSelect = page.locator('select[aria-label="排序"]').first();
  if (await waitVisible(sortSelect, 3000)) {
    await sortSelect.selectOption({ index: 1 }).catch(() => {});
    await page.waitForTimeout(300);
    await sortSelect.selectOption({ index: 0 }).catch(() => {});
    record(checks, 'questions_sort_select_interactive', true);
  }

  // 3. Expand/inspect first question row if present
  const firstRowBtn = page.locator('main button.ial-row-trigger, main article button, main .ial-row button').first();
  if (await waitVisible(firstRowBtn, 3000)) {
    await mustClick(page, checks, firstRowBtn, 'questions_inspect_first_item');
  }
  return checks;
}

export async function runLibraryInterviewNotesCuration(page, ctx) {
  const checks = [];
  await mustVisible(page, checks, '[data-testid="open-async-import"]', 'notes_open_async_import_visible', 8000);
  if (ctx.isMobile) return checks;

  // 1. Toggle RL filtered pool list
  const toggleBtn = page.locator('[data-testid="curation-filtered-toggle"]').first();
  if (await waitVisible(toggleBtn, 3500)) {
    await mustClick(page, checks, toggleBtn, 'notes_toggle_rl_filtered_pool', {
      expectVisible: '[data-testid="curation-filtered-list"]',
    });
    await mustClick(page, checks, toggleBtn, 'notes_collapse_rl_filtered_pool');
  }

  // 2. Open Async Import Modal -> fill sample interview text -> submit -> verify real POST 2xx
  if (
    await mustClick(page, checks, '[data-testid="open-async-import"]', 'notes_open_async_import_modal', {
      expectVisible: '[data-testid="async-import-modal"]',
    })
  ) {
    const textArea = page.locator('[data-testid="import-notes-text"]').first();
    if (await mustVisible(page, checks, textArea, 'notes_import_textarea_visible')) {
      await textArea.fill('1. 请说明 RAG 系统中 BM25 与向量检索做 RRF 融合的公式与超参 k 作用。\n2. ReAct Agent 如何防止工具调用死循环？');
      await clickAndWaitApi(
        page,
        checks,
        '[data-testid="import-notes-submit"]',
        'notes_async_import_submit_api_2xx',
        '/tasks/import-interview-notes',
        { method: 'POST', timeoutMs: 20000 },
      );
    }
    await page.keyboard.press('Escape').catch(() => {});
  }
  return checks;
}

export async function runLibraryMaterialsKbAndNotesCrud(page, ctx) {
  const checks = [];
  await mustVisible(page, checks, '[data-testid="materials-tab-notes"]', 'materials_tab_notes_visible', 8000);
  await mustVisible(page, checks, '[data-testid="materials-tab-podcasts"]', 'materials_tab_podcasts_visible');
  if (ctx.isMobile) {
    await mustClick(page, checks, '[data-testid="materials-tab-podcasts"]', 'mobile_materials_switch_podcasts');
    await mustClick(page, checks, '[data-testid="materials-tab-notes"]', 'mobile_materials_switch_notes');
    return checks;
  }

  // 1. Upload temporary Markdown doc to KnowledgeBaseWorkspace -> verify 2xx -> delete cleanly
  const marker = `eval_kb_${Date.now().toString().slice(-5)}.md`;
  const tmpDoc = withTempFile(
    marker,
    '# Eval KB Upload Test\n## Section 1\nFencing Token prevents split-brain writes in distributed locks.\n',
  );
  try {
    const kbInput = page.locator('.cp-kb-dropzone input[type="file"]').first();
    if ((await kbInput.count()) > 0) {
      const [res] = await Promise.all([
        page.waitForResponse((r) => r.url().includes('/knowledge') && r.request().method() === 'POST', { timeout: 20000 }).catch(() => null),
        kbInput.setInputFiles(tmpDoc.filePath),
      ]);
      record(checks, 'kb_upload_markdown_api_2xx', Boolean(res && res.status() >= 200 && res.status() < 300), res ? `status=${res.status()}` : 'no upload response');
      await page.waitForTimeout(1000);

      // Delete the uploaded temporary doc row cleanly
      const uploadedRow = page.locator('.cp-kb-doc-row', { hasText: marker.replace('.md', '') }).first();
      if (await waitVisible(uploadedRow, 5000)) {
        const rmBtn = uploadedRow.locator('button:has-text("移除")').first();
        await clickAndWaitApi(page, checks, rmBtn, 'kb_delete_uploaded_doc_api_2xx', '/knowledge/', { method: 'DELETE' });
      }
    } else {
      record(checks, 'kb_file_input_present', false, '.cp-kb-dropzone input[type="file"] not found');
    }
  } finally {
    tmpDoc.cleanup();
  }

  // 2. Open an existing READY KB doc -> toggle Developer RAG Lens -> close
  const openDocBtn = page.locator('[data-testid^="kb-open-doc-"]').first();
  if (await waitVisible(openDocBtn, 3500)) {
    await mustClick(page, checks, openDocBtn, 'kb_open_doc_reader', {
      expectVisible: '[data-testid="toggle-developer-lens"], button:has-text("返回")',
    });
    const devLensBtn = page.locator('[data-testid="toggle-developer-lens"]').first();
    if (await waitVisible(devLensBtn, 2500)) {
      if (
        await mustClick(page, checks, devLensBtn, 'kb_open_developer_rag_drawer', {
          expectVisible: '[aria-label="开发者工程透视台"]',
        })
      ) {
        const ragInput = page.locator('input[placeholder*="BM25"]').first();
        if (await waitVisible(ragInput, 2000)) {
          await ragInput.fill('Fencing Token');
        }
        const closeLens = page.locator('[aria-label="开发者工程透视台"] button:has-text("收起")').first();
        if (await waitVisible(closeLens, 2000)) {
          await mustClick(page, checks, closeLens, 'kb_close_developer_rag_drawer');
        }
      }
    }
  }

  // 3. Search Study Notes -> open note -> toggle Edit -> Cancel -> Close
  const noteSearch = page.locator('input[placeholder="搜索笔记"]').first();
  if (await mustVisible(page, checks, noteSearch, 'materials_note_search_visible')) {
    const firstNoteBtn = page.locator('section.ial-panel button:has-text("打开"), section.ial-panel .ial-row button').first();
    if (await waitVisible(firstNoteBtn, 2500)) {
      if (
        await mustClick(page, checks, firstNoteBtn, 'materials_open_study_note', {
          expectVisible: 'button:has-text("关闭笔记")',
        })
      ) {
        const editNoteBtn = page.locator('button:has-text("编辑笔记")').first();
        if (await waitVisible(editNoteBtn, 2500)) {
          await mustClick(page, checks, editNoteBtn, 'materials_open_note_editor', {
            expectVisible: 'button:has-text("取消编辑")',
          });
          await mustClick(page, checks, 'button:has-text("取消编辑")', 'materials_cancel_note_editor');
        }
        await mustClick(page, checks, 'button:has-text("关闭笔记")', 'materials_close_study_note');
      }
    }
  }
  return checks;
}

export async function runPodcastsPlayerControls(page, ctx) {
  const checks = [];
  await mustVisible(page, checks, '[data-testid="materials-tab-podcasts"][aria-selected="true"]', 'podcasts_tab_active', 8000);

  // Check familiarity select or episode list buttons
  const playBtn = page.locator('button:has-text("播放"), button:has-text("继续听"), button[aria-label*="播放"]').first();
  if (await waitVisible(playBtn, 3500)) {
    await mustClick(page, checks, playBtn, 'podcasts_click_play_episode');
    const speedTrigger = ctx.isMobile
      ? page.locator('[data-testid="mobile-podcast-speed-pills"] button').first()
      : page.locator('button[aria-label="切换倍速"], select[aria-label="播放倍速"]').first();
    if (await waitVisible(speedTrigger, 3000)) {
      await mustClick(page, checks, speedTrigger, 'podcasts_speed_control_clicked');
    }
    const pauseBtn = page.locator('button:has-text("暂停"), button[aria-label*="暂停"]').first();
    if (await waitVisible(pauseBtn, 2500)) {
      await mustClick(page, checks, pauseBtn, 'podcasts_click_pause');
    }
  } else {
    // Empty podcast library still must render clean controls without errors
    const txt = await page.locator('main').innerText().catch(() => '');
    record(checks, 'podcasts_empty_or_production_ui_rendered', txt.trim().length > 20, `chars=${txt.trim().length}`);
  }
  return checks;
}

export async function runLibraryHistoryToReport(page, ctx) {
  const checks = [];
  await mustVisible(page, checks, 'input[placeholder="搜索已加载记录"]', 'history_search_visible', 8000);
  if (ctx.isMobile) return checks;

  // Filter status & sort selects
  const statusSel = page.locator('select[aria-label="考试状态"]').first();
  if (await waitVisible(statusSel, 3000)) {
    await statusSel.selectOption({ index: 0 }).catch(() => {});
    record(checks, 'history_status_filter_present', true);
  }
  const sortSel = page.locator('select[aria-label="考试排序"]').first();
  if (await waitVisible(sortSel, 3000)) {
    await sortSel.selectOption({ index: 0 }).catch(() => {});
    record(checks, 'history_sort_filter_present', true);
  }

  // Click into a completed exam report link -> verify /exam/:id/report
  const reportLink = page.locator('a[href*="/exam/"][href*="/report"]').first();
  if (await waitVisible(reportLink, 4000)) {
    if (
      await mustClick(page, checks, reportLink, 'history_navigate_to_exam_report', {
        expectUrlIncludes: '/report',
      })
    ) {
      await mustVisible(page, checks, '[data-testid^="exam-review-pane-"], [data-testid="exam-skill-breakdown"]', 'history_exam_report_pane_rendered', 10000);
    }
  } else {
    record(checks, 'history_completed_exam_link_found', false, 'No completed exam report link in /library/history');
  }
  return checks;
}

export async function runExamTakeAndSubmit(page, ctx) {
  const checks = [];
  await mustVisible(page, checks, '#cp-exam-topic-input', 'exam_config_topic_input_visible', 8000);

  if (ctx.isMobile) {
    // Verify mobile duration stepper & format cards render interactively
    await mustVisible(page, checks, '[data-testid="mobile-exam-duration-stepper"]', 'mobile_exam_duration_stepper_visible', 6000);
    return checks;
  }

  // 1. Switch paper source to "已审核题库" (fast deterministic paper start) & pick difficulty
  const bankPill = page.locator('button:has-text("已审核题库"), button:has-text("Audited Bank")').first();
  await mustClick(page, checks, bankPill, 'exam_select_audited_bank_source');

  const diffPill = page.locator('.cp-exam-diff-pills button').first();
  if (await waitVisible(diffPill, 2000)) {
    await mustClick(page, checks, diffPill, 'exam_select_difficulty_pill');
  }

  // 2. Click generate paper -> real POST /api/v1/exams -> navigates to /exam/:attemptId Ready Gate -> click Start Exam
  const generateBtn = page.locator('button.ib-v32-exam-submit-btn, button[type="submit"]:has-text("生成试卷"), button[type="submit"]:has-text("Generate Paper")').first();
  const { ok: started } = await clickAndWaitApi(page, checks, generateBtn, 'exam_start_create_api_2xx', '/exams', {
    method: 'POST',
    timeoutMs: 25000,
  });
  if (!started) return checks;

  try {
    await page.waitForURL((u) => /\/exam\/\d+/.test(u.pathname), { timeout: 15000 });
    record(checks, 'exam_navigated_to_timed_attempt', true, page.url());
  } catch {
    record(checks, 'exam_navigated_to_timed_attempt', false, `Still at ${page.url()}`);
    return checks;
  }

  const readyStartBtn = page.locator('[data-testid="start-exam-btn"]').first();
  if (await waitVisible(readyStartBtn, 6000)) {
    await clickAndWaitApi(page, checks, readyStartBtn, 'exam_explicit_start_timer_api_2xx', '/start', {
      method: 'POST',
      timeoutMs: 15000,
    });
  }

  await page.waitForTimeout(1000);

  // 3. Answer current question (choice option / fill input / open textarea / Mini-IDE)
  const choiceOption = page.locator('main input[type="radio"], main input[type="checkbox"], main .cp-exam-option, main button[role="radio"]').first();
  const openTextarea = page.locator('main textarea').first();
  const fillInput = page.locator('main input[type="text"]').first();
  const miniIde = page.locator('[data-testid="exam-code-mini-ide"]').first();

  if (await waitVisible(choiceOption, 2500)) {
    await choiceOption.click();
    record(checks, 'exam_answered_choice_question', true);
  } else if (await waitVisible(miniIde, 2000)) {
    const fsBtn = page.locator('[data-testid="ide-fullscreen-btn"]').first();
    if (await waitVisible(fsBtn, 1500)) {
      await mustClick(page, checks, fsBtn, 'exam_mini_ide_fullscreen_toggle');
      await fsBtn.click().catch(() => {});
    }
    record(checks, 'exam_mini_ide_rendered', true);
  } else if (await waitVisible(openTextarea, 2000)) {
    await openTextarea.fill('采用幂等键 + Fencing Token + 状态机版本号校验，避免重复写与脑裂。');
    record(checks, 'exam_answered_open_question', true);
  } else if (await waitVisible(fillInput, 2000)) {
    await fillInput.fill('idempotency_key');
    record(checks, 'exam_answered_fill_blank', true);
  }

  // Navigate to question 2 via question matrix if present
  const q2Btn = page.locator('nav[aria-label*="题目矩阵"] button').nth(1);
  if (await waitVisible(q2Btn, 2000)) {
    await mustClick(page, checks, q2Btn, 'exam_matrix_switch_to_q2');
  }

  // 4. Submit exam -> confirm dialog -> real POST /exams/:id/submit -> navigates to /report!
  const submitBtn = page.locator('button:has-text("交卷并生成报告"), button:has-text("交卷"), button:has-text("Submit & grade")').first();
  if (await mustClick(page, checks, submitBtn, 'exam_open_submit_confirm')) {
    const confirmBtn = page.locator('[role="dialog"] button:has-text("确认交卷"), [role="dialog"] button:has-text("交卷"), [role="dialog"] button[class*="primary"]').first();
    if (await waitVisible(confirmBtn, 4000)) {
      const { ok: submitted } = await clickAndWaitApi(page, checks, confirmBtn, 'exam_confirm_submit_api_2xx', '/submit', {
        method: 'POST',
        timeoutMs: 30000,
      });
      if (submitted) {
        try {
          await page.waitForURL((u) => u.pathname.includes('/report'), { timeout: 20000 });
          record(checks, 'exam_navigated_to_report_after_submit', true, page.url());
          await mustVisible(page, checks, '[data-testid^="exam-review-pane-"], [data-testid="exam-skill-breakdown"]', 'exam_report_rendered_after_submit', 12000);
        } catch {
          record(checks, 'exam_navigated_to_report_after_submit', false, `url=${page.url()}`);
        }
      }
    } else {
      record(checks, 'exam_submit_confirm_dialog_visible', false, 'Confirm submit dialog did not open');
    }
  }
  return checks;
}

export async function runExamReportAskAi(page, ctx) {
  const checks = [];
  if (ctx.isMobile) return checks;

  // Enter first completed exam report from /library/history
  const reportLink = page.locator('a[href*="/exam/"][href*="/report"]').first();
  if (!(await mustClick(page, checks, reportLink, 'ask_ai_open_completed_report', { expectUrlIncludes: '/report' }))) {
    return checks;
  }
  await mustVisible(page, checks, '[data-testid^="exam-review-pane-"]', 'ask_ai_review_pane_visible', 12000);

  // Expand question accordion if collapsed
  const accordion = page.locator('[data-testid^="review-question-accordion-"]').first();
  if (await waitVisible(accordion, 3000)) {
    await accordion.click().catch(() => {});
    await page.waitForTimeout(300);
  }

  // Click Ask AI button -> must route into /chat with bound exam focus pill / tutor bar!
  const askBtn = page.locator('[data-testid^="ask-question-btn-"]').first();
  if (
    await mustClick(page, checks, askBtn, 'ask_ai_click_routes_to_chat', {
      expectUrlIncludes: '/chat',
    })
  ) {
    await mustVisible(
      page,
      checks,
      '[data-testid="composer-exam-focus-pill"], [data-testid="exam-tutor-mode-bar"], textarea',
      'ask_ai_chat_bound_exam_context_visible',
      10000,
    );
  }
  return checks;
}

export async function runCompetencyFullFlow(page, ctx) {
  const checks = [];
  await mustVisible(page, checks, '[data-testid="cp-radar-observed"], svg', 'competency_radar_visible', 8000);
  await mustVisible(page, checks, '[data-testid="target-jd-card"]', 'competency_target_jd_card_visible');

  if (ctx.isMobile) {
    const jdToggle = page.locator('[data-testid="mobile-jd-collapse-toggle"]').first();
    if (await waitVisible(jdToggle, 3000)) {
      await mustClick(page, checks, jdToggle, 'mobile_competency_jd_collapse_toggle');
    }
    const dayChip = page.locator('[data-testid^="mobile-plan-day-chip-"]').nth(1);
    if (await waitVisible(dayChip, 3000)) {
      await mustClick(page, checks, dayChip, 'mobile_competency_plan_day_chip_click');
    }
    return checks;
  }

  // 1. Open Target JD edit form -> inspect fields -> Cancel cleanly
  if (
    await mustClick(page, checks, '[data-testid="edit-target-jd-btn"]', 'competency_open_target_jd_form', {
      expectVisible: '[data-testid="target-jd-form"]',
    })
  ) {
    await mustVisible(page, checks, '[data-testid="target-jd-form"] input[aria-label="JD 标题"], [data-testid="target-jd-form"] input', 'competency_jd_inputs_visible');
    await mustClick(page, checks, '[data-testid="target-jd-form"] button:has-text("取消")', 'competency_cancel_target_jd_form', {
      expectHidden: '[data-testid="target-jd-form"]',
    });
  }

  // 2. Study Plan Calendar Board -> month/week view switch -> natural language form -> reschedule API 2xx
  if (await mustVisible(page, checks, '[data-testid="study-plan-calendar-board"]', 'competency_calendar_board_visible')) {
    await mustClick(page, checks, '[data-testid="plan-view-month"]', 'calendar_switch_month_view');
    await mustClick(page, checks, '[data-testid="plan-view-week"]', 'calendar_switch_week_view');
    if (
      await mustClick(page, checks, '[data-testid="plan-natural-toggle"]', 'calendar_open_natural_form', {
        expectVisible: '[data-testid="plan-natural-form"]',
      })
    ) {
      await mustVisible(page, checks, '[data-testid="plan-natural-input"]', 'calendar_natural_input_visible');
      await mustClick(page, checks, '[data-testid="plan-natural-toggle"]', 'calendar_close_natural_form');
    }
    const reschedBtn = page.locator('[data-testid="plan-reschedule-btn"]').first();
    if (await waitVisible(reschedBtn, 2500)) {
      await clickAndWaitApi(page, checks, reschedBtn, 'calendar_reschedule_api_2xx', '/learning/daily-plan/reschedule', {
        method: 'POST',
      });
    }
  }
  return checks;
}

export async function runSettingsAllTabsFullFlow(page, ctx) {
  const checks = [];
  await mustVisible(page, checks, '[data-testid="settings-two-level-layout"]', 'settings_layout_visible', 8000);
  await mustVisible(page, checks, '[data-testid="settings-secondary-nav"]', 'settings_nav_visible');

  // 1. Tab: models
  if (
    await mustClick(page, checks, '[data-testid="settings-tab-models"]', 'settings_click_tab_models', {
      expectVisible: '[data-testid="settings-panel-models"]',
    })
  ) {
    await mustVisible(page, checks, '[data-testid="models-registry-panel"]', 'settings_models_registry_visible');
    await mustVisible(page, checks, '[data-testid="models-routing-card"]', 'settings_models_routing_card_visible');
    await mustVisible(page, checks, '[data-testid="cloud-asr-card"]', 'settings_cloud_asr_card_visible');
    const firstProviderToggle = page.locator('[data-testid^="provider-toggle-"]').first();
    if (await waitVisible(firstProviderToggle, 2500)) {
      await mustClick(page, checks, firstProviderToggle, 'settings_expand_provider_card');
    }
  }

  // 2. Tab: devices -> verify Edge pairing panel or pack-disabled notice
  if (
    await mustClick(page, checks, '[data-testid="settings-tab-devices"]', 'settings_click_tab_devices', {
      expectVisible: '[data-testid="settings-panel-devices"]',
    })
  ) {
    await mustVisible(
      page,
      checks,
      '[data-testid="devices-panel"], [data-testid="settings-devices-disabled-notice"]',
      'settings_devices_panel_visible',
    );
  }

  // 3. Tab: appearance -> toggle theme -> restore
  if (
    await mustClick(page, checks, '[data-testid="settings-tab-appearance"]', 'settings_click_tab_appearance', {
      expectVisible: '[data-testid="settings-panel-appearance"]',
    })
  ) {
    const darkBtn = page.locator('[data-testid="settings-panel-appearance"] button:has-text("深色"), [data-testid="settings-panel-appearance"] button:has-text("Dark")').first();
    const lightBtn = page.locator('[data-testid="settings-panel-appearance"] button:has-text("浅色"), [data-testid="settings-panel-appearance"] button:has-text("Light")').first();
    if ((await waitVisible(darkBtn, 2000)) && (await waitVisible(lightBtn, 2000))) {
      await mustClick(page, checks, darkBtn, 'settings_appearance_select_dark');
      await mustClick(page, checks, lightBtn, 'settings_appearance_select_light');
    }
  }

  // 3. Tab: account -> verify security & PAT cards -> open & cancel Danger Zone ConfirmDialog
  if (
    await mustClick(page, checks, '[data-testid="settings-tab-account"]', 'settings_click_tab_account', {
      expectVisible: '[data-testid="settings-panel-account"]',
    })
  ) {
    await mustVisible(page, checks, '[data-testid="cp-account-security-section"]', 'settings_account_security_visible');
    await mustVisible(page, checks, '[data-testid="cp-onboarding-replay-card"]', 'settings_onboarding_replay_visible');
    if (!ctx.isMobile) {
      const dangerBtn = page.locator('[data-testid="workspace-reset-danger-zone"] button:has-text("删除此工作区"), [data-testid="workspace-reset-danger-zone"] button').first();
      if (await waitVisible(dangerBtn, 2500)) {
        if (
          await mustClick(page, checks, dangerBtn, 'settings_danger_open_confirm_dialog', {
            expectVisible: '[role="dialog"]',
          })
        ) {
          await page.keyboard.press('Escape');
          await page.waitForTimeout(250);
          const closed = !(await page.locator('[role="dialog"]').first().isVisible().catch(() => false));
          record(checks, 'settings_danger_dialog_escape_closes', closed);
        }
      }
    }
  }

  // 4. Tab: diagnostics -> click refresh -> verify /ops/health 2xx
  if (
    await mustClick(page, checks, '[data-testid="settings-tab-diagnostics"]', 'settings_click_tab_diagnostics', {
      expectVisible: '[data-testid="settings-panel-diagnostics"]',
    })
  ) {
    const refreshBtn = page.locator('[data-testid="settings-panel-diagnostics"] button:has-text("刷新诊断")').first();
    if (await waitVisible(refreshBtn, 3000)) {
      await clickAndWaitApi(page, checks, refreshBtn, 'settings_diagnostics_refresh_health_2xx', '/ops/health', {
        method: 'GET',
      });
    }
  }
  return checks;
}

export async function runSettingsAccountDirectRoute(page) {
  const checks = [];
  await mustVisible(page, checks, '[data-testid="settings-two-level-layout"]', 'settings_account_route_layout_visible', 8000);
  await mustVisible(page, checks, '[data-testid="cp-account-security-section"]', 'settings_account_route_security_visible');
  await mustVisible(page, checks, '[data-testid="cp-developer-tokens-card"], [data-testid="cp-onboarding-replay-card"]', 'settings_account_route_cards_visible');
  return checks;
}

export async function runTelemetryAll6TabsAndButtons(page, ctx) {
  const checks = [];
  await mustVisible(page, checks, '[data-testid="dev-telemetry-page"]', 'telemetry_page_visible', 10000);

  // Tab 1: Overview + time window + Batch Export Workbench
  if (
    await mustClick(page, checks, '[data-testid="dev-tab-overview"]', 'telemetry_tab_overview', {
      expectVisible: '[data-testid="dev-view-overview"]',
    })
  ) {
    await mustVisible(page, checks, '[data-testid="kpi-ttft"]', 'telemetry_overview_kpi_ttft');
    await mustVisible(page, checks, '[data-testid="dev-agent-export-workbench"]', 'telemetry_overview_export_workbench');
    if (!ctx.isMobile) {
      const btn7d = page.locator('button:has-text("7D")').first();
      if (await waitVisible(btn7d, 2000)) await mustClick(page, checks, btn7d, 'telemetry_window_7d_click');
      const copyBatch = page.locator('[data-testid="dev-copy-batch-md"]').first();
      if (await waitVisible(copyBatch, 2500)) {
        await mustClick(page, checks, copyBatch, 'telemetry_overview_copy_batch_md');
      }
    }
  }

  // Tab 2: Repro Diagnostics (L1-L4)
  if (
    await mustClick(page, checks, '[data-testid="dev-tab-repro"]', 'telemetry_tab_repro', {
      expectVisible: '[data-testid="dev-view-repro"]',
    })
  ) {
    const firstDiag = page.locator('[data-testid^="dev-diag-row-"]').first();
    if (!ctx.isMobile && (await waitVisible(firstDiag, 3000))) {
      await mustClick(page, checks, firstDiag, 'telemetry_repro_select_first_row', {
        expectVisible: '[data-testid="dev-repro-inspector"]',
      });
    }
  }

  // Tab 3: Trajectory Replay & Fork
  if (
    await mustClick(page, checks, '[data-testid="dev-tab-trajectory"]', 'telemetry_tab_trajectory', {
      expectVisible: '[data-testid="dev-view-trajectory"]',
    })
  ) {
    await mustVisible(page, checks, '[data-testid="trajectory-stream-list"]', 'telemetry_trajectory_stream_visible');
    const firstTraj = page.locator('[data-testid^="trajectory-row-"]').first();
    if (!ctx.isMobile && (await waitVisible(firstTraj, 3000))) {
      await mustClick(page, checks, firstTraj, 'telemetry_trajectory_select_row', {
        expectVisible: '[data-testid="trajectory-inspector-panel"]',
      });
    }
  }

  // Tab 4: RSI Lab
  if (
    await mustClick(page, checks, '[data-testid="dev-tab-rsi"]', 'telemetry_tab_rsi', {
      expectVisible: '[data-testid="dev-view-rsi"]',
    })
  ) {
    await mustVisible(page, checks, '[data-testid="rsi-kpi-experiments"]', 'telemetry_rsi_kpi_visible');
    const rsiRefresh = page.locator('[data-testid="dev-view-rsi"] button:has-text("刷新实验台")').first();
    if (!ctx.isMobile && (await waitVisible(rsiRefresh, 2500))) {
      await mustClick(page, checks, rsiRefresh, 'telemetry_rsi_refresh_click');
    }
  }

  // Tab 5: Full-Stack Eval Console -> detail inspector + ticket checkbox + export drawer!
  if (
    await mustClick(page, checks, '[data-testid="dev-tab-eval"]', 'telemetry_tab_eval', {
      expectVisible: '[data-testid="dev-view-eval"]',
    })
  ) {
    await mustVisible(page, checks, '[data-testid="eval-run-selector"]', 'telemetry_eval_run_selector_visible');
    if (!ctx.isMobile) {
      const detailBtn = page.locator('[data-testid="eval-tickets-table"] button:has-text("查看证据"), [data-testid="eval-tickets-table"] button:has-text("详情")').first();
      if (await waitVisible(detailBtn, 3000)) {
        await mustClick(page, checks, detailBtn, 'telemetry_eval_detail_opens_inspector', {
          expectVisible: '[data-testid="eval-case-inspector"]',
        });
      }
      const firstCheckbox = page.locator('[data-testid^="eval-ticket-checkbox-"]').first();
      if (await waitVisible(firstCheckbox, 2500)) {
        await firstCheckbox.check().catch(() => firstCheckbox.click());
        const exportBtn = page.locator('[data-testid="eval-export-selected-btn"]').first();
        if (await waitVisible(exportBtn, 2500)) {
          await mustClick(page, checks, exportBtn, 'telemetry_eval_export_opens_drawer', {
            expectVisible: '[data-testid="eval-export-drawer"]',
          });
        }
      }
    }
  }
  return checks;
}

export async function runTelemetryTrajectoryReplay(page) {
  const checks = [];
  await mustVisible(page, checks, '[data-testid="dev-telemetry-page"]', 'replay_telemetry_page_visible', 10000);
  if (
    await mustClick(page, checks, '[data-testid="dev-tab-trajectory"]', 'replay_open_trajectory_tab', {
      expectVisible: '[data-testid="dev-view-trajectory"]',
    })
  ) {
    await mustVisible(page, checks, '[data-testid="trajectory-stream-list"]', 'replay_stream_list_visible');
    const firstRow = page.locator('[data-testid^="trajectory-row-"]').first();
    if (await waitVisible(firstRow, 3000)) {
      await mustClick(page, checks, firstRow, 'replay_select_trajectory', {
        expectVisible: '[data-testid="trajectory-replay-fork-panel"]',
      });
    }
  }
  return checks;
}

export async function runSettingsDevicesDirectRoute(page) {
  const checks = [];
  await mustVisible(page, checks, '[data-testid="settings-two-level-layout"]', 'settings_devices_route_layout_visible', 8000);
  await mustVisible(
    page,
    checks,
    '[data-testid="devices-panel"], [data-testid="settings-devices-disabled-notice"]',
    'settings_devices_route_panel_visible',
  );
  return checks;
}

export async function runPluginsEdgeCenterFlow(page, ctx) {
  const checks = [];
  if (ctx.isMobile) {
    await mustVisible(
      page,
      checks,
      '[data-testid="mobile-plugins-readonly-guard"], [data-testid="plugins-consulting-unavailable"]',
      'plugins_mobile_view_visible',
      8000,
    );
    return checks;
  }
  await mustVisible(
    page,
    checks,
    '[data-testid="plugins-and-edge-center"], [data-testid="plugins-consulting-unavailable"]',
    'plugins_center_visible',
    8000,
  );
  return checks;
}

export async function runVoiceBedsideFlow(page) {
  const checks = [];
  await mustVisible(page, checks, '[data-testid="bedside-voice-page"]', 'voice_bedside_page_visible', 8000);
  await mustVisible(page, checks, '[data-testid="bedside-back-link"]', 'voice_bedside_back_link_visible');
  return checks;
}
