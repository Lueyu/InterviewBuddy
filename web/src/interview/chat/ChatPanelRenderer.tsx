import type { MutableRefObject, ReactNode } from "react";
import { Link } from "react-router-dom";
import type { useT } from "../../i18n";
import type { SrsFilterScope } from "../study-pane/StudySrsPanel";
import type { StudyPaneTab } from "../study-pane/StudySplitPane";
import {
  isActionReply,
  type ChatPanel,
  type ChatWorkspaceProps,
} from "./chatWorkspaceHelpers";
import {
  BenchmarkCard,
  HistoryCard,
  PlanCard,
  ProjectCard,
  QuestionSearchCard,
} from "./DataCards";
import { JdCard, MaterialCard } from "./MaterialCards";
import { examConfigUrl, examTopic, materialText, type Message, type Role } from "./model";
import { PracticeCard } from "./PracticeCards";
import { Card } from "./ui";

export function renderChatPanel({
  activePanel,
  reply,
  sessionId,
  messages,
  latest,
  externalTopic,
  benchmarkRevision,
  unavailable,
  generating,
  selectedModelId,
  english,
  t,
  renderExamConfig,
  setPanel,
  removeQuery,
  bindTaskToChat,
  stickToEndRef,
  setBenchmarkRevision,
  pickQuestion,
  openStudyPane,
  sendMessage,
}: {
  activePanel: ChatPanel;
  reply?: Message;
  sessionId?: number;
  messages: Message[];
  latest?: Message;
  externalTopic?: string;
  benchmarkRevision: number;
  unavailable: boolean;
  generating: Message | undefined;
  selectedModelId?: string;
  english: boolean;
  t: ReturnType<typeof useT>;
  renderExamConfig?: ChatWorkspaceProps["renderExamConfig"];
  setPanel: (next: ChatPanel | undefined) => void;
  removeQuery: (...keys: string[]) => void;
  bindTaskToChat: (taskId: string, sessionId?: number) => void;
  stickToEndRef: MutableRefObject<boolean>;
  setBenchmarkRevision: (updater: (current: number) => number) => void;
  pickQuestion: (title: string, id?: number) => void;
  openStudyPane: (opts?: {
    noteId?: number | null;
    section?: string | null;
    tab?: StudyPaneTab;
    srsFilter?: SrsFilterScope;
  }) => void;
  sendMessage: (
    content: string,
    role: Role,
    options?: { projectId?: number; modelId?: string },
  ) => Promise<boolean>;
}): ReactNode {
  const label = (zh: string, en: string) => (english ? en : zh);
  const { intent, topic, focus } = activePanel;
  switch (intent) {
    case "exam": {
      const subject = examTopic(topic) ?? externalTopic;
      return (
        <div className="ia-chat-output">
          {renderExamConfig ? (
            renderExamConfig({
              sessionId,
              topic: subject,
              onDismiss: () => {
                setPanel(undefined);
                removeQuery("kind");
              },
              onLiveExamStarted: (task) => {
                bindTaskToChat(task.id, sessionId);
                setPanel(undefined);
                removeQuery("kind");
                stickToEndRef.current = true;
              },
            })
          ) : (
            <Card title={t("interview.exam.config")}>
              <Link to={examConfigUrl(sessionId, subject)}>{t("interview.exam.configure")}</Link>
            </Card>
          )}
        </div>
      );
    }
    case "benchmark":
      return <BenchmarkCard key={benchmarkRevision} />;
    case "history":
      return <HistoryCard sessionId={sessionId} />;
    case "plan":
      return <PlanCard sessionId={sessionId} practice={pickQuestion} />;
    case "questions":
      return <QuestionSearchCard content={topic ?? ""} select={pickQuestion} />;
    case "jd":
      return (
        <JdCard
          initial={materialText(topic)}
          onSaved={() => setBenchmarkRevision((current) => current + 1)}
        />
      );
    case "import":
      return <MaterialCard initial={materialText(topic)} sessionId={sessionId} />;
    case "flashcard":
      return (
        <Card
          title={label(
            "艾宾浩斯 SRS 抽查已收口至精读分屏",
            "SRS Spaced Review Moved to Study Split Pane",
          )}
        >
          <p>
            {label(
              "旧版内联闪卡已退役。现在可在右侧精读画布中按 5 阶艾宾浩斯曲线复习全部到期卡，或直接发起闭卷 3 问通关。",
              "Legacy inline flashcards have been retired. Use the right-hand SRS panel for 5-stage spaced repetition and 3-question mastery gates.",
            )}
          </p>
          <button
            type="button"
            className="ia-chat-primary"
            data-testid="open-srs-from-flashcard-bridge-btn"
            onClick={() => openStudyPane({ tab: "srs", srsFilter: "due" })}
          >
            {label("打开今日到期 SRS 抽查 →", "Open Due SRS Cards →")}
          </button>
        </Card>
      );
    case "project":
      return (
        <ProjectCard
          choose={(id, title) =>
            void sendMessage(
              "请结合「" +
                title +
                "」的项目资料，帮我用 STAR 梳理本人贡献。明确还需要我补充哪些事实。",
              "resume",
              { projectId: id, modelId: selectedModelId },
            )
          }
        />
      );
    case "practice":
    case "quiz":
      if (isActionReply(focus ? messages.find((item) => item.id === focus) : (reply ?? latest))) {
        return (
          <p>
            {label(
              "请在知识讲解下选择练习，操作回执不能用来出题。",
              "Choose a lesson to practice. Action receipts cannot be used as questions.",
            )}
          </p>
        );
      }
      return sessionId ? (
        <PracticeCard
          key={`${sessionId}:${focus ?? reply?.id ?? latest?.id ?? "pending"}`}
          sessionId={sessionId}
          focus={focus ?? reply?.id ?? latest?.id}
          kind={intent === "quiz" ? "quiz" : "explain"}
          disabled={unavailable || !!generating}
        />
      ) : (
        <Card
          title={intent === "quiz" ? t("interview.practice.quiz") : t("interview.practice.explain")}
        >
          <p>{t("interview.practice.hint")}</p>
        </Card>
      );
  }
}
