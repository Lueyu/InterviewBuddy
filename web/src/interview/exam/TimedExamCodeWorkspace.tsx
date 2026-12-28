import type { RunExamCodeResponse, SandboxStatusResponse } from "../../api/sandbox";
import { TactileButton } from "../kit/TactileControls";
import { HoldToTalkButton } from "../voice/HoldToTalkButton";
import { CodeEditor, type SupportedCodeLang } from "./CodeEditor";
import type { Attempt } from "./examState";
import { sandboxStatusLabel, type CopyFn } from "./useTimedExamSandbox";

export function TimedExamCodeWorkspace({
  attemptId,
  order,
  question,
  codeTitle,
  codeRequirements,
  mobileCodeTab,
  setMobileCodeTab,
  isMobile,
  english,
  disabled,
  currentCodeText,
  activeCodeLang,
  onChangeCode,
  onLanguageChange,
  onTabUsed,
  onTemplateReset,
  onFullscreenToggle,
  appendSpokenNote,
  sandboxStatus,
  selectedDevice,
  setSelectedDevice,
  targetDevice,
  probing,
  probeFailed,
  reprobe,
  sandboxRunning,
  currentSandboxResult,
  currentSandboxError,
  runSandboxCode,
  copy,
}: {
  attemptId: number;
  order: number;
  question: Attempt["questions"][number];
  codeTitle: string;
  codeRequirements: string;
  mobileCodeTab: "stem" | "code" | "voice";
  setMobileCodeTab: (tab: "stem" | "code" | "voice") => void;
  isMobile: boolean;
  english: boolean;
  disabled: boolean;
  currentCodeText: string;
  activeCodeLang: SupportedCodeLang;
  onChangeCode: (next: string) => void;
  onLanguageChange: (nextLang: SupportedCodeLang) => void;
  onTabUsed: () => void;
  onTemplateReset: () => void;
  onFullscreenToggle: (fs: boolean) => void;
  appendSpokenNote: (spoken: string) => void;
  sandboxStatus: SandboxStatusResponse | null;
  selectedDevice: string;
  setSelectedDevice: (deviceId: string) => void;
  targetDevice: number | undefined;
  probing: boolean;
  probeFailed: boolean;
  reprobe: () => void;
  sandboxRunning: boolean;
  currentSandboxResult: RunExamCodeResponse | undefined;
  currentSandboxError: string | null | undefined;
  runSandboxCode: () => Promise<void>;
  copy: CopyFn;
}) {
  return (
    <div
      className="cp-exam-code-split"
      data-testid="exam-code-split-studio"
      data-mobile-code-tab={mobileCodeTab}
    >
      <div
        className="cp-m-code-tabs"
        role="tablist"
        aria-label={copy("代码题视图切换", "Code question view tabs")}
        data-testid="mobile-code-tab-bar"
      >
        {(
          [
            { id: "stem" as const, zh: "题干要求", en: "Prompt" },
            { id: "code" as const, zh: "思路要点", en: "Notes" },
            { id: "voice" as const, zh: "语音备注", en: "Voice" },
          ] as const
        ).map((tab) => (
          <button
            key={tab.id}
            type="button"
            role="tab"
            aria-selected={mobileCodeTab === tab.id}
            className={`cp-m-code-tab${mobileCodeTab === tab.id ? " is-active" : ""}`}
            onClick={() => setMobileCodeTab(tab.id)}
          >
            {copy(tab.zh, tab.en)}
          </button>
        ))}
      </div>
      <div className="cp-exam-code-stem">
        <h2 id="ia-exam-question-title" className="cp-exam-q-title">
          {question.order_no}. {codeTitle}
        </h2>
        {codeRequirements && (
          <p id="ia-code-requirements" className="cp-exam-code-requirements">
            {codeRequirements}
          </p>
        )}
        {question.code_snippet ? (
          <pre className="cp-exam-snippet">
            <code>{question.code_snippet}</code>
          </pre>
        ) : null}
        <p className="cp-exam-code-guide">
          {isMobile
            ? copy(
                "请记录核心思路、数据结构、复杂度与边界条件；完整代码可在电脑端继续补充。",
                "Note your core approach, data structures, complexity, and edge cases; write full code on desktop.",
              )
            : copy(
                "请说明数据结构、边界条件和异常处理。只保留起始模板会视为未作答。",
                "Explain your data structures, edge cases, and error handling. An unchanged starter counts as unanswered.",
              )}
        </p>
      </div>

      <fieldset
        className="cp-exam-answer-fieldset cp-exam-code-ide-col"
        aria-labelledby="ia-exam-question-title"
        aria-describedby={codeRequirements ? "ia-code-requirements" : undefined}
        disabled={disabled}
      >
        <CodeEditor
          key={`${attemptId}-${question.order_no}`}
          value={currentCodeText}
          onChange={onChangeCode}
          language={activeCodeLang}
          onLanguageChange={onLanguageChange}
          starterCode={question.starter_code}
          codeSnippet={question.code_snippet}
          disabled={disabled}
          ariaLabel={copy("我的代码", "My code")}
          placeholder={copy(
            "在此编写核心实现代码或状态机…",
            "Write your implementation or state machine here…",
          )}
          onTabUsed={onTabUsed}
          onTemplateReset={onTemplateReset}
          onFullscreenToggle={onFullscreenToggle}
          extraToolbarSlot={
            <HoldToTalkButton
              key={`${attemptId}-${order}`}
              variant="compact"
              english={english}
              disabled={disabled}
              testId="exam-code-voice-note"
              onTranscript={appendSpokenNote}
            />
          }
        />
        <div
          className="cp-exam-sandbox-bar ib-v5-wasm-box"
          data-testid="exam-sandbox-panel"
          style={{ backgroundColor: "var(--bg-surface)", color: "var(--text-primary)" }}
        >
          <div className="ib-v5-wasm-head">
            <div className="ib-v5-hub-toolbar">
              {((sandboxStatus?.paired_devices?.length ?? 0) > 1 || !!selectedDevice) && (
                <select
                  aria-label={copy("选择运行代码的电脑", "Choose a computer")}
                  value={selectedDevice}
                  disabled={sandboxRunning}
                  onChange={(event) => setSelectedDevice(event.target.value)}
                >
                  <option value="">{copy("选择电脑", "Choose a computer")}</option>
                  {sandboxStatus?.paired_devices?.map((id) => (
                    <option
                      key={id}
                      value={id}
                      disabled={!sandboxStatus?.online_devices?.includes(id)}
                    >
                      {copy("设备", "Device")} {id}
                      {!sandboxStatus?.online_devices?.includes(id) && copy("（离线）", " (offline)")}
                    </option>
                  ))}
                </select>
              )}
              <TactileButton
                type="button"
                variant="secondary"
                size="sm"
                data-testid="exam-run-code-sandbox-btn"
                disabled={
                  disabled ||
                  sandboxRunning ||
                  !targetDevice ||
                  !currentCodeText.trim() ||
                  activeCodeLang !== "python"
                }
                onClick={() => void runSandboxCode()}
              >
                {sandboxRunning
                  ? copy("沙箱运行中…", "Running in sandbox…")
                  : copy("在配对电脑上运行", "Run on paired computer")}
              </TactileButton>
              {activeCodeLang === "python" && (
                <TactileButton
                  type="button"
                  variant="secondary"
                  size="sm"
                  disabled={probing || sandboxRunning}
                  onClick={reprobe}
                >
                  {probing ? copy("检查中…", "Checking…") : copy("检查电脑连接", "Check connection")}
                </TactileButton>
              )}
              {activeCodeLang !== "python" ? (
                <span className="ib-v5-section-sub">
                  {copy("电脑运行仅支持 Python", "Device execution supports Python only")}
                </span>
              ) : !probing ? (
                <span
                  className="cp-exam-meta-pill cp-tabular"
                  data-testid="exam-sandbox-status-pill"
                  role="status"
                >
                  {probeFailed
                    ? copy("连接检查失败，请重试", "Could not check the connection. Try again.")
                    : targetDevice
                      ? copy("代码将经服务器发送至设备", "Code goes via the server to device") +
                        " " +
                        targetDevice
                      : sandboxStatus?.online_devices?.length
                        ? copy("请选择在线电脑", "Choose a connected computer")
                        : isMobile
                          ? copy(
                              "连接电脑后可试跑 Python 代码",
                              "Connect a computer to test Python code",
                            )
                          : copy(
                              "运行前请连接电脑，也可以在上方浏览器中试跑",
                              "Connect a computer or try the browser above",
                            )}
                </span>
              ) : null}
            </div>
            {currentSandboxResult && (
              <span
                className={`cp-exam-meta-pill cp-tabular${
                  currentSandboxResult.status === "passed" ? " is-live" : ""
                }`}
                data-testid="exam-sandbox-result-status"
              >
                {sandboxStatusLabel(currentSandboxResult.status, copy)} ·{" "}
                {currentSandboxResult.total_count > 0 && (
                  <>
                    {currentSandboxResult.passed_count}/{currentSandboxResult.total_count} ·{" "}
                  </>
                )}
                {Math.round(currentSandboxResult.duration_ms)} ms
              </span>
            )}
          </div>

          {currentSandboxError && (
            <p role="alert" className="ib-v5-section-sub" data-testid="exam-sandbox-error">
              {currentSandboxError}
            </p>
          )}

          {currentSandboxResult && (
            <div className="ib-v5-hairline-list">
              {currentSandboxResult.test_results.length > 0 && (
                <div>
                  {currentSandboxResult.test_results.map((tc, tcIdx) => (
                    <div
                      key={`${tc.name}-${tcIdx}`}
                      data-testid={`exam-sandbox-case-${tcIdx}`}
                      className="ib-v5-hairline-row"
                    >
                      <span className="cp-tabular">
                        {tc.passed ? "PASS" : "FAIL"} · {tc.name}
                      </span>
                      {(tc.error || tc.stderr) && (
                        <span className="ib-v5-section-sub">
                          {(tc.error || tc.stderr || "").slice(0, 140)}
                        </span>
                      )}
                    </div>
                  ))}
                </div>
              )}
              {(currentSandboxResult.stdout || currentSandboxResult.stderr) && (
                <pre className="ib-v5-wasm-out">
                  <code>
                    {[
                      currentSandboxResult.stdout
                        ? `stdout:\n${currentSandboxResult.stdout}`
                        : "",
                      currentSandboxResult.stderr
                        ? `stderr:\n${currentSandboxResult.stderr}`
                        : "",
                    ]
                      .filter(Boolean)
                      .join("\n")}
                  </code>
                </pre>
              )}
            </div>
          )}
        </div>
      </fieldset>
      <div className="cp-m-code-voice-pane">
        <p className="cp-exam-code-guide">
          {copy(
            "用语音口述思路，转写后将自动作为注释追加到你的代码末尾。",
            "Dictate your approach; the transcript appends as a comment in your code.",
          )}
        </p>
        <HoldToTalkButton
          key={`${attemptId}-${order}`}
          variant="bar"
          english={english}
          disabled={disabled}
          testId="exam-code-mobile-voice-note"
          onTranscript={appendSpokenNote}
        />
      </div>
    </div>
  );
}
