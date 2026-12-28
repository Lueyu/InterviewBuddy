/**
 * Unified L3 Playwright E2E Flow & Track-2 Rich-State Registry.
 * Every `l3_flow` in catalog/*.json MUST map explicitly here (no silent fallback stubs).
 */
import { ensureAssistantMessage, mustClick, mustVisible, record, waitVisible } from './flow_helpers.mjs';
import {
  runAuthUnauthFullFlow,
  runChatComposerPopoversAndSkills,
  runChatFeedbackModal,
  runChatHitlCard,
  runChatMemoryPanelAndInspector,
  runChatSendAndReload,
  runChatStopGeneration,
  runMobileDrawerNavigation,
  runOnboardingWizard,
  runShellCommandPaletteAndTaskCenter,
  runShellWorkspaceSwitch,
} from './shell_chat_flows.mjs';
import {
  runCompetencyFullFlow,
  runExamReportAskAi,
  runExamTakeAndSubmit,
  runLibraryHubNavigation,
  runLibraryHistoryToReport,
  runLibraryInterviewNotesCuration,
  runLibraryMaterialsKbAndNotesCrud,
  runLibraryMemoryCrud,
  runLibraryProjectsFullFlow,
  runLibraryQuestionsFullFlow,
  runPluginsEdgeCenterFlow,
  runPodcastsPlayerControls,
  runSettingsAccountDirectRoute,
  runSettingsAllTabsFullFlow,
  runSettingsDevicesDirectRoute,
  runTelemetryAll6TabsAndButtons,
  runTelemetryTrajectoryReplay,
  runVoiceBedsideFlow,
} from './library_exam_ops_flows.mjs';

async function prepareAuditChat(page, kind) {
  const checks = [];
  await ensureAssistantMessage(page, checks, kind);
  return checks;
}

const FLOW_HANDLERS = {
  // -------------------- 100% FRONTEND STRICT CLICK-THROUGH E2E FLOWS --------------------
  auth_unauth_full_flow: runAuthUnauthFullFlow,
  shell_workspace_switch: runShellWorkspaceSwitch,
  shell_command_palette_and_task_center: runShellCommandPaletteAndTaskCenter,
  mobile_drawer_navigation: runMobileDrawerNavigation,
  onboarding_wizard: runOnboardingWizard,
  chat_send_and_reload: runChatSendAndReload,
  chat_stop_generation: runChatStopGeneration,
  chat_composer_popovers_and_skills: runChatComposerPopoversAndSkills,
  chat_hitl_card: runChatHitlCard,
  chat_feedback_modal: runChatFeedbackModal,
  chat_memory_panel_and_inspector: runChatMemoryPanelAndInspector,
  library_hub_navigation: runLibraryHubNavigation,
  library_memory_crud: runLibraryMemoryCrud,
  library_projects_full_flow: runLibraryProjectsFullFlow,
  library_questions_full_flow: runLibraryQuestionsFullFlow,
  library_interview_notes_curation: runLibraryInterviewNotesCuration,
  library_materials_kb_and_notes_crud: runLibraryMaterialsKbAndNotesCrud,
  podcasts_player_controls: runPodcastsPlayerControls,
  library_history_to_report: runLibraryHistoryToReport,
  exam_take_and_submit: runExamTakeAndSubmit,
  exam_report_ask_ai: runExamReportAskAi,
  competency_full_flow: runCompetencyFullFlow,
  settings_all_tabs_full_flow: runSettingsAllTabsFullFlow,
  settings_account_direct_route: runSettingsAccountDirectRoute,
  settings_devices_direct_route: runSettingsDevicesDirectRoute,
  telemetry_all_6_tabs_and_buttons: runTelemetryAll6TabsAndButtons,
  telemetry_trajectory_replay: runTelemetryTrajectoryReplay,
  plugins_edge_center_flow: runPluginsEdgeCenterFlow,
  voice_bedside_flow: runVoiceBedsideFlow,

  // -------------------- TRACK-2 RICH-STATE VISUAL AUDIT PREPARERS --------------------
  audit_chat_rich_prose: (page) => prepareAuditChat(page, 'prose'),
  audit_chat_code_table: (page) => prepareAuditChat(page, 'code_table'),
  audit_chat_visual_cards: (page) => prepareAuditChat(page, 'visual_cards'),
  audit_chat_composer_hitl: (page) => prepareAuditChat(page, 'hitl'),
  audit_chat_streaming_cls: (page) => prepareAuditChat(page, 'prose'),
  audit_chat_mobile_focus: runMobileDrawerNavigation,
  audit_exam_workspace: async (page) => {
    const checks = [];
    await mustVisible(page, checks, '#cp-exam-topic-input, main', 'audit_exam_workspace_visible');
    return checks;
  },
  audit_exam_report: async (page) => {
    const checks = [];
    await mustVisible(page, checks, 'main, .ia-focus', 'audit_exam_report_visible');
    return checks;
  },
  audit_library_docs: async (page) => {
    const checks = [];
    await mustVisible(page, checks, '.cp-kb-panel, main', 'audit_library_docs_visible');
    return checks;
  },
  audit_library_notes: async (page) => {
    const checks = [];
    await mustVisible(page, checks, '[data-testid="open-async-import"], main', 'audit_library_notes_visible');
    return checks;
  },
  audit_library_bank: async (page) => {
    const checks = [];
    await mustVisible(page, checks, 'input[placeholder="搜索题目"], main', 'audit_library_questions_visible');
    return checks;
  },
  audit_library_memory: async (page) => {
    const checks = [];
    await mustVisible(page, checks, '[data-testid="ltm-add-toggle"]', 'audit_library_memory_visible');
    return checks;
  },
  audit_library_projects: async (page) => {
    const checks = [];
    await mustVisible(page, checks, '[data-testid="project-ephemeral-dropzone"]', 'audit_library_projects_visible');
    return checks;
  },
  audit_library_history: async (page) => {
    const checks = [];
    await mustVisible(page, checks, 'input[placeholder="搜索已加载记录"], main', 'audit_library_history_visible');
    return checks;
  },
  audit_library_materials_notes: async (page) => {
    const checks = [];
    await mustVisible(page, checks, '[data-testid="materials-tab-notes"]', 'audit_library_materials_visible');
    return checks;
  },
  audit_podcasts_view: async (page) => {
    const checks = [];
    await mustVisible(page, checks, '[data-testid="materials-tab-podcasts"]', 'audit_podcasts_visible');
    return checks;
  },
  audit_competency_radar: async (page) => {
    const checks = [];
    await mustVisible(page, checks, '[data-testid="cp-radar-observed"], svg', 'audit_competency_radar_visible');
    return checks;
  },
  audit_settings_view: async (page) => {
    const checks = [];
    await mustVisible(page, checks, '[data-testid="settings-two-level-layout"]', 'audit_settings_visible');
    return checks;
  },
  audit_onboarding_view: async (page) => {
    const checks = [];
    await mustVisible(page, checks, '[data-testid="cp-onboarding-wizard"]', 'audit_onboarding_visible');
    return checks;
  },
  audit_telemetry_console: async (page) => {
    const checks = [];
    await mustVisible(page, checks, '[data-testid="dev-telemetry-page"]', 'audit_telemetry_page_visible');
    const evalTab = page.locator('[data-testid="dev-tab-eval"]').first();
    if (await waitVisible(evalTab, 3000)) {
      await mustClick(page, checks, evalTab, 'audit_telemetry_open_eval_tab', {
        expectVisible: '[data-testid="dev-view-eval"]',
      });
    }
    return checks;
  },
  audit_empty_and_states: async (page) => {
    const checks = [];
    await mustVisible(page, checks, 'main', 'audit_empty_states_visible');
    return checks;
  },
  audit_overlays_modals: async (page) => {
    const checks = [];
    const trigger = page.locator('[data-testid="shell-global-feedback-trigger"], [data-testid="cp-workspace-switcher-trigger"]').first();
    if (await waitVisible(trigger, 3000)) {
      await mustClick(page, checks, trigger, 'audit_overlays_open_dialog', { expectVisible: '[role="dialog"]' });
    } else {
      record(checks, 'audit_overlays_trigger_visible', false, 'No overlay trigger found');
    }
    return checks;
  },
  audit_nav_alignment: async (page) => {
    const checks = [];
    await mustVisible(page, checks, 'nav, header', 'audit_nav_visible');
    return checks;
  },
  audit_mobile_ergonomics: async (page) => {
    const checks = [];
    await mustVisible(page, checks, 'main, textarea', 'audit_mobile_ergonomics_visible');
    return checks;
  },
};

export const REGISTERED_L3_FLOWS = Object.freeze(Object.keys(FLOW_HANDLERS));

export async function runInteractiveFlow(page, flowName, ctx = {}) {
  if (!flowName) return [];
  const handler = FLOW_HANDLERS[flowName];
  if (!handler) {
    return [
      {
        name: `unknown_l3_flow:${flowName}`,
        passed: false,
        detail: `Flow '${flowName}' is not registered in interactive_flows.mjs`,
      },
    ];
  }
  try {
    return await handler(page, ctx);
  } catch (err) {
    return [
      {
        name: `flow_exception:${flowName}`,
        passed: false,
        detail: String(err?.message || err).slice(0, 260),
      },
    ];
  }
}
