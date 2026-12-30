import { useLocale } from "../../i18n";
import { CoachRetakeCard } from "../chat/CoachRetakeCard";
import { JdBattlegroundCard, type JdBattlegroundCardData } from "../chat/JdBattlegroundCard";
import type { DiagramAskNodePayload } from "./DiagramCanvas";
import { FormulaBreakdownView } from "./FormulaBreakdownView";
import { CodeBlockView, MetricChartView, MicroCheckView } from "./renderers/CodeAndChartRenderers";
import { AnalogyCardView, DiagramView, type CopyFn } from "./renderers/DiagramAndCardRenderers";
import { DeclarativeLabView, LegacyPresetLab, StepStepperView } from "./renderers/LabRenderers";
import { InterviewPlaybookView, MindmapView } from "./renderers/PlaybookAndMindmapRenderers";
import { TableView } from "./renderers/TableRenderer";
import type { TeachingBlock, TeachingEvidence } from "./teachingTypes";

export { isShortTableBadge, resolveTablePresentation } from "./renderers/TableRenderer";


/* -------------------------------------------------------------------------- */
/* Unified Dispatcher                                                         */
/* -------------------------------------------------------------------------- */

export function TeachingBlockBody({
  block,
  sources,
  onRetest,
  sessionId,
  onStartMock,
  onAskNode,
}: {
  block: TeachingBlock;
  sources: TeachingEvidence[];
  onRetest?: (topic: string) => void;
  sessionId?: number;
  onStartMock?: (durationMinutes: 15 | 30 | 45, block: JdBattlegroundCardData) => void;
  onAskNode?: (payload: DiagramAskNodePayload) => void;
}) {
  const locale = useLocale();
  const english = locale === "en";
  const copy: CopyFn = (zh, en) => (english ? en : zh);
  const resetKey = `${block.id}:${block.type}:${block.version_message_id ?? 0}:${block.title}`;

  switch (block.type) {
    case "analogy_card":
      return <AnalogyCardView key={resetKey} block={block} copy={copy} />;
    case "diagram":
      return <DiagramView key={resetKey} block={block} sources={sources} copy={copy} onAskNode={onAskNode} english={english} />;
    case "table":
      return <TableView key={resetKey} block={block} copy={copy} />;
    case "step_stepper":
      return <StepStepperView key={resetKey} block={block} copy={copy} />;
    case "demo":
      return <LegacyPresetLab key={resetKey} block={block} copy={copy} />;
    case "interactive_lab":
      return <DeclarativeLabView key={resetKey} block={block} copy={copy} />;
    case "code_block":
      return <CodeBlockView key={resetKey} block={block} copy={copy} />;
    case "chart":
      return <MetricChartView key={resetKey} block={block} sources={sources} copy={copy} />;
    case "micro_check":
      return <MicroCheckView key={resetKey} block={block} copy={copy} onRetest={onRetest} />;
    case "interview_playbook":
      return <InterviewPlaybookView key={resetKey} block={block} copy={copy} />;
    case "formula_breakdown":
      return <FormulaBreakdownView key={resetKey} block={block} copy={copy} english={english} />;
    case "mindmap":
      return <MindmapView key={resetKey} block={block} copy={copy} english={english} />;
    case "coach_retake_card":
      return <CoachRetakeCard key={resetKey} block={block} sessionId={sessionId} />;
    case "jd_battleground_card":
      return <JdBattlegroundCard key={resetKey} block={block} onStartMock={onStartMock} />;
  }
}
