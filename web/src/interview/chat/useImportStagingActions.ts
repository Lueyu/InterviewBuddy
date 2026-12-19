import type { Dispatch, MutableRefObject, SetStateAction } from "react";
import { api } from "../../api/client";
import { getBuiltinSkill, type BuiltinSkillSpec } from "./builtinSkills";
import type { SendMessageOptions } from "./chatWorkspaceHelpers";
import type {
  ImportStagingItem,
  ImportStagingState,
  Message,
  ModelOption,
  Role,
  Workflow,
} from "./model";
import { sessionPath } from "./useConversation";

interface UseImportStagingActionsOptions {
  sessionId?: number;
  activeStaging?: ImportStagingState;
  busy: boolean;
  generating: Message | undefined;
  unavailable: boolean;
  english: boolean;
  availableSkills: BuiltinSkillSpec[];
  selectedModel: ModelOption | null;
  activeRef: MutableRefObject<boolean>;
  stickToEndRef: MutableRefObject<boolean>;
  setStagingOverride: Dispatch<SetStateAction<ImportStagingState | undefined>>;
  setCommitCardOpen: Dispatch<SetStateAction<boolean>>;
  sendMessage: (
    content: string,
    role: Role,
    options?: SendMessageOptions,
  ) => Promise<boolean>;
  start: (
    workflow: Workflow,
    topic?: string,
    force?: boolean,
    fromComposer?: boolean,
  ) => Promise<boolean | undefined>;
}

export function useImportStagingActions({
  sessionId,
  activeStaging,
  busy,
  generating,
  unavailable,
  english,
  availableSkills,
  selectedModel,
  activeRef,
  stickToEndRef,
  setStagingOverride,
  setCommitCardOpen,
  sendMessage,
  start,
}: UseImportStagingActionsOptions) {
  async function patchImportStaging(
    payload: Record<string, unknown>,
  ): Promise<ImportStagingState | undefined> {
    if (!sessionId) return undefined;
    const res = await api.patch<{ staging: ImportStagingState }>(
      sessionPath(sessionId) + "/import-staging",
      payload,
    );
    if (res?.staging && activeRef.current) {
      setStagingOverride(res.staging);
      if (res.staging.show_commit_card) setCommitCardOpen(true);
    }
    return res?.staging;
  }

  async function handleSelectImportQuestion(index: number, item: ImportStagingItem) {
    if (!sessionId || busy || generating || unavailable) return;
    await patchImportStaging({ active_index: index }).catch(() => {});
    const prompt = english
      ? `Walk me through Question ${item.order_no}: "${item.title}". Use teaching visual cards where helpful.`
      : `请精讲第 ${item.order_no} 题：「${item.title}」，按需调用可视化教学卡片帮我彻底理解。`;
    await sendMessage(prompt, "coach", { modelId: selectedModel?.id });
  }

  async function handleAdvanceImportQuestion() {
    if (!sessionId || !activeStaging || busy || generating || unavailable) return;
    const items = activeStaging.items ?? [];
    const curIdx = Math.max(0, Math.min(items.length - 1, activeStaging.active_index ?? 0));
    const nextIdx = items.findIndex((it, idx) => idx > curIdx && it.teach_status !== "covered");
    if (nextIdx < 0) {
      setCommitCardOpen(true);
      await patchImportStaging({ mark_covered_index: curIdx, show_commit_card: true }).catch(
        () => {},
      );
      return;
    }
    const target = items[nextIdx];
    await patchImportStaging({ mark_covered_index: curIdx, active_index: nextIdx }).catch(() => {});
    const prompt = english
      ? `I got Question ${curIdx + 1}. Please move on to Question ${target.order_no}: "${target.title}".`
      : `第 ${curIdx + 1} 题我理解了，请继续精讲第 ${target.order_no} 题：「${target.title}」。`;
    await sendMessage(prompt, "coach", { modelId: selectedModel?.id });
  }

  async function handleStartImportGrill() {
    if (!sessionId || !activeStaging || busy || generating || unavailable) return;
    const grillSkill = getBuiltinSkill("grill", availableSkills);
    const prompt = english
      ? `Start /grill mode on the imported interview questions (${activeStaging.source_label}). Begin probing me starting with Question 1.`
      : `请开启 /grill 拷打模式，围绕刚导入的「${activeStaging.source_label}」面经题目，从第 1 题开始向我发问追击。`;
    await sendMessage(prompt, grillSkill?.defaultRole ?? "interviewer", {
      actionOverride: grillSkill?.defaultAction ?? "interview",
      modelId: selectedModel?.id,
      activeSkill: "grill",
      activeSkills: ["grill"],
      skillParams: { target: "interview_exp", intensity: "deep" },
      skillParamsMap: { grill: { target: "interview_exp", intensity: "deep" } },
    });
  }

  async function handleStartImportMock() {
    if (!sessionId || !activeStaging || busy || generating || unavailable) return;
    await start("mock", activeStaging.source_label);
  }

  async function handleToggleSelectCurrentImport() {
    if (!sessionId || !activeStaging || busy) return;
    const items = activeStaging.items ?? [];
    const cur = items[Math.max(0, Math.min(items.length - 1, activeStaging.active_index ?? 0))];
    if (!cur || cur.saved_question_id) return;
    await patchImportStaging({
      toggle_item_id: cur.item_id,
      selected_to_save: !cur.selected_to_save,
    }).catch(() => {});
  }

  async function handleOpenCommitCard() {
    setCommitCardOpen(true);
    stickToEndRef.current = true;
    if (sessionId && activeStaging && !activeStaging.show_commit_card) {
      await patchImportStaging({ show_commit_card: true }).catch(() => {});
    }
  }

  return {
    patchImportStaging,
    handleSelectImportQuestion,
    handleAdvanceImportQuestion,
    handleStartImportGrill,
    handleStartImportMock,
    handleToggleSelectCurrentImport,
    handleOpenCommitCard,
  };
}
