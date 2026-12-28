import { useEffect, useState } from "react";
import { normalizeError } from "../../api/client";
import {
  isExecutionResult,
  sandboxApi,
  type RunExamCodeResponse,
  type SandboxExecStatus,
  type SandboxStatusResponse,
} from "../../api/sandbox";
import { onlineTarget } from "./sandboxTarget";

export type CopyFn = (zh: string, en: string) => string;

export function sandboxStatusLabel(status: SandboxExecStatus, copy: CopyFn): string {
  switch (status) {
    case "passed":
      return copy("用例通过", "Passed");
    case "failed":
      return copy("用例未通过", "Failed");
    case "no_test_cases":
      return copy("语法/运行完成 (无预设用例)", "Ran (no test cases)");
    case "timeout":
      return copy("执行超时", "Timeout");
    case "resource_exceeded":
      return copy("资源超限", "Resource exceeded");
    case "security_blocked":
      return copy("安全策略拦截", "Security blocked");
    case "unavailable":
      return copy("设备暂不可用", "Sandbox unavailable");
    default:
      return copy("运行异常", "Error");
  }
}

export function useTimedExamSandbox({
  attemptId,
  questionOrderNo,
  isCodingQuestion,
  currentCodeText,
  copy,
}: {
  attemptId: number;
  questionOrderNo: number | undefined;
  isCodingQuestion: boolean;
  currentCodeText: string;
  copy: CopyFn;
}) {
  const [sandboxStatus, setSandboxStatus] = useState<SandboxStatusResponse | null>(null);
  const [sandboxResultsByOrder, setSandboxResultsByOrder] = useState<
    Record<number, RunExamCodeResponse>
  >({});
  const [selectedDevice, setSelectedDevice] = useState("");
  const [probe, setProbe] = useState(0);
  const [probeFailed, setProbeFailed] = useState(false);
  const [sandboxRunningOrder, setSandboxRunningOrder] = useState<number | null>(null);
  const [sandboxErrorByOrder, setSandboxErrorByOrder] = useState<Record<number, string | null>>({});

  const targetDevice = onlineTarget(sandboxStatus, selectedDevice);
  const probing = sandboxStatus === null && !probeFailed;

  useEffect(() => {
    if (!isCodingQuestion) return;
    setSandboxStatus(null);
    setProbeFailed(false);
    const controller = new AbortController();
    void sandboxApi
      .getStatus(controller.signal)
      .then((status) => {
        if (!controller.signal.aborted) setSandboxStatus(status);
      })
      .catch(() => {
        if (!controller.signal.aborted) setProbeFailed(true);
      });
    return () => controller.abort();
  }, [isCodingQuestion, probe]);

  const runSandboxCode = async () => {
    if (
      questionOrderNo === undefined ||
      !isCodingQuestion ||
      !targetDevice ||
      sandboxRunningOrder !== null
    ) {
      return;
    }
    if (!currentCodeText.trim()) return;
    const targetOrder = questionOrderNo;
    setSandboxRunningOrder(targetOrder);
    setSandboxResultsByOrder((prev) => {
      const next = { ...prev };
      delete next[targetOrder];
      return next;
    });
    setSandboxErrorByOrder((prev) => ({ ...prev, [targetOrder]: null }));
    try {
      const res = await sandboxApi.runExamQuestionCode(attemptId, targetOrder, {
        code: currentCodeText,
        language: "python",
        device_id: targetDevice,
        queue_if_offline: false,
      });
      if (!isExecutionResult(res)) {
        const message = res?.task_id
          ? copy(
              "仅收到任务回执，请在设备任务中查看进度。",
              "Request recorded. Check device tasks for progress.",
            )
          : copy(
              "未确认执行结果，请先在电脑上检查运行记录。",
              "Result unknown. Check the computer before retrying.",
            );
        setSandboxErrorByOrder((prev) => ({ ...prev, [targetOrder]: message }));
        return;
      }
      setSandboxResultsByOrder((prev) => ({ ...prev, [targetOrder]: res }));
    } catch (failure) {
      const msg = normalizeError(
        failure,
        copy("沙箱运行失败。", "Sandbox execution failed."),
      ).message;
      setSandboxErrorByOrder((prev) => ({ ...prev, [targetOrder]: msg }));
    } finally {
      setSandboxRunningOrder((cur) => (cur === targetOrder ? null : cur));
    }
  };

  return {
    sandboxStatus,
    selectedDevice,
    setSelectedDevice,
    targetDevice,
    probing,
    probeFailed,
    reprobe: () => setProbe((n) => n + 1),
    sandboxRunning: questionOrderNo !== undefined && sandboxRunningOrder === questionOrderNo,
    currentSandboxResult:
      questionOrderNo !== undefined ? sandboxResultsByOrder[questionOrderNo] : undefined,
    currentSandboxError:
      questionOrderNo !== undefined ? sandboxErrorByOrder[questionOrderNo] : undefined,
    runSandboxCode,
  };
}
