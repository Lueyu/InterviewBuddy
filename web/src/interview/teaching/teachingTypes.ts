import type { IconName } from "../kit/Icon";

type VisualTone = "accent" | "pass" | "partial" | "gap" | "neutral";
export type PaletteTone = "accent" | "teal" | "amber" | "rose";
export type BlockLayout = "compact" | "wide";

export interface TeachingEvidence {
  label?: string;
  text?: string;
  kind?: string;
  revision?: string;
  path?: string;
  line_start?: number;
  line_end?: number;
  symbol?: string;
}

interface BaseTeachingBlock {
  id: string;
  title: string;
  summary: string;
  tool?: string;
  layout?: BlockLayout;
  version_message_id?: number;
  parent_message_id?: number;
}

export interface AnalogyCardBlock extends BaseTeachingBlock {
  type: "analogy_card";
  core_intuition: string;
  analogy: string;
  takeaway?: string;
  tags?: string[];
}

export type DiagramNodeRole =
  | "service"
  | "db"
  | "cache"
  | "llm"
  | "queue"
  | "decision"
  | "client"
  | "store";

interface DiagramCodeRef {
  repo?: string;
  path: string;
  symbol?: string;
  start_line?: number;
  end_line?: number;
}

interface DiagramNodeDetail {
  label: string;
  detail?: string;
  subtitle?: string;
  metric?: string;
  role?: DiagramNodeRole;
  tone?: VisualTone;
  code_ref?: DiagramCodeRef;
}

interface DiagramCluster {
  id: string;
  label: string;
  node_indices: number[];
  tone?: PaletteTone;
}

interface DiagramLayerItem {
  level: string;
  label: string;
  tone?: PaletteTone;
  nodes: DiagramNodeDetail[];
}

export interface DiagramBlock extends BaseTeachingBlock {
  type: "diagram";
  kind: "layered_architecture" | "architecture" | "flow" | "state" | "sequence" | "decision_tree";
  basis: "teaching" | "project" | "proposal" | string;
  direction?: "LR" | "TB";
  nodes: string[];
  node_details?: DiagramNodeDetail[];
  clusters?: DiagramCluster[];
  layers?: DiagramLayerItem[];
  edges: [number, number, string][];
  sources: number[];
}

interface TableBadge {
  row: number;
  col: number;
  tone: VisualTone;
}

export interface TableBlock extends BaseTeachingBlock {
  type: "table";
  columns: string[];
  rows: string[][];
  highlight_row?: number | null;
  highlight_col?: number | null;
  highlight_label?: string;
  verdict?: string;
  badges?: TableBadge[];
}

interface StepMetric {
  label: string;
  value: string;
  tone?: VisualTone;
}

interface StepItem {
  label: string;
  state_badge?: string;
  payload?: string;
  metrics?: StepMetric[];
  note: string;
}

export interface StepStepperBlock extends BaseTeachingBlock {
  type: "step_stepper";
  steps: StepItem[];
}

export interface DemoBlock extends BaseTeachingBlock {
  type: "demo";
  preset: "chunk" | "retry" | "checkpoint" | "queue";
}

interface LabControl {
  id: string;
  label: string;
  kind: "segmented" | "slider" | "toggle" | "knob";
  options?: string[];
  min?: number;
  max?: number;
  step?: number;
  unit?: string;
  default: string | number | boolean;
}

interface LabScenario {
  when: Record<string, string | number | boolean>;
  outcome: string;
  metrics: StepMetric[];
}

export interface InteractiveLabBlock extends BaseTeachingBlock {
  type: "interactive_lab";
  preset?: "chunk" | "retry" | "checkpoint" | "queue" | null;
  controls: LabControl[];
  scenarios: LabScenario[];
  default_outcome?: string;
  default_metrics?: StepMetric[];
}

interface CodeLine {
  no?: number | null;
  code: string;
  kind?: "context" | "add" | "del";
  annotation?: string;
}

export interface CodeBlock extends BaseTeachingBlock {
  type: "code_block";
  language: string;
  mode: "annotated" | "diff";
  lines: CodeLine[];
  footnote?: string;
}

interface MetricSeriesPoint {
  label: string;
  value: number;
  delta?: string;
  tone?: VisualTone;
  source_ref?: number | null;
  path?: (string | number)[];
}

export interface MetricChartBlock extends BaseTeachingBlock {
  type: "chart";
  basis: "observed" | "teaching" | "illustrative" | string;
  data_origin?: "observed" | "teaching" | "illustrative" | string;
  chart_kind?: "bar" | "line";
  unit: string;
  points: Array<
    | [string, number, number?, (string | number)[]?]
    | MetricSeriesPoint
  >;
  series_points?: MetricSeriesPoint[];
  footnote?: string;
}

interface MicroBlank {
  label?: string;
  accepted_keywords: string[];
}

export interface MicroCheckBlock extends BaseTeachingBlock {
  type: "micro_check";
  kind: "single_choice" | "fill_blank";
  prompt: string;
  options?: string[];
  answer_index?: number | null;
  blanks?: MicroBlank[];
  explanation: string;
  retest_topic?: string;
}

interface PlaybookLayer {
  tag: string;
  content: string;
}

interface PlaybookFollowUp {
  question: string;
  key_point: string;
}

export interface InterviewPlaybookBlock extends BaseTeachingBlock {
  type: "interview_playbook";
  opening_pitch: string;
  answer_layers: PlaybookLayer[];
  follow_ups?: PlaybookFollowUp[];
  red_flags: string[];
}

interface FormulaTerm {
  symbol: string;
  title: string;
  explanation: string;
  tone?: PaletteTone;
}

export interface FormulaBreakdownBlock extends BaseTeachingBlock {
  type: "formula_breakdown";
  latex: string;
  terms: FormulaTerm[];
  footnote?: string;
}

interface MindmapNode {
  label: string;
  detail?: string;
  note?: string;
}

interface MindmapBranch {
  label: string;
  detail?: string;
  note?: string;
  tone?: PaletteTone;
  children?: Array<MindmapNode | string>;
}

export interface MindmapBlock extends BaseTeachingBlock {
  type: "mindmap";
  root: MindmapNode;
  branches: MindmapBranch[];
}

interface CoachRetakeCardBlock extends BaseTeachingBlock {
  type: "coach_retake_card";
  content_points: string[];
  script_90s?: string | null;
  evidence_anchors?: string[];
  delivery_issue?: {
    habit_id: string;
    user_quote: string;
    coach_tip: string;
    dismiss_action?: string;
    memory_id?: number;
  } | null;
  covered_mode_available?: boolean;
  force_retake?: boolean;
}

interface JdBattlegroundCardBlock extends BaseTeachingBlock {
  type: "jd_battleground_card";
  jd_id?: number;
  jd_title?: string;
  company?: string;
  duration_minutes?: 15 | 30 | 45;
  green_home: Array<{ requirement: string; evidence?: string; reason?: string }>;
  yellow_defense: Array<{ requirement: string; evidence?: string; reason?: string }>;
  red_danger: Array<{ requirement: string; evidence?: string; reason?: string }>;
}

export type TeachingBlock =
  | AnalogyCardBlock
  | DiagramBlock
  | TableBlock
  | StepStepperBlock
  | DemoBlock
  | InteractiveLabBlock
  | CodeBlock
  | MetricChartBlock
  | MicroCheckBlock
  | InterviewPlaybookBlock
  | FormulaBreakdownBlock
  | MindmapBlock
  | CoachRetakeCardBlock
  | JdBattlegroundCardBlock;

export function inferBlockLayout(block: TeachingBlock): BlockLayout {
  if (block.layout === "compact" || block.layout === "wide") return block.layout;
  switch (block.type) {
    case "analogy_card":
      return "compact";
    case "diagram":
      return block.kind === "layered_architecture" ||
        (block.layers?.length ?? 0) > 0 ||
        block.nodes.length > 5
        ? "wide"
        : "compact";
    case "table":
      return block.columns.length <= 3 ? "compact" : "wide";
    case "step_stepper":
    case "demo":
    case "interactive_lab":
    case "mindmap":
      return "wide";
    case "code_block":
      return block.lines.length > 12 ? "wide" : "compact";
    case "chart":
      return block.points.length > 5 ? "wide" : "compact";
    case "micro_check":
      return block.kind === "single_choice" &&
        (block.options?.length ?? 0) <= 3 &&
        block.prompt.length <= 140
        ? "compact"
        : "wide";
    case "interview_playbook":
      return (block.follow_ups?.length ?? 0) === 0 && block.answer_layers.length <= 3
        ? "compact"
        : "wide";
    case "formula_breakdown":
      return block.terms.length <= 3 ? "compact" : "wide";
    case "coach_retake_card":
    case "jd_battleground_card":
      return "wide";
  }
}

export interface BlockCategoryMeta {
  icon: IconName;
  shortLabel: string;
  badgeLabel: string;
  tone: PaletteTone;
}

export function blockCategoryMeta(
  block: TeachingBlock,
  copy: (zh: string, en: string) => string,
): BlockCategoryMeta {
  switch (block.type) {
    case "analogy_card":
      return {
        icon: "sparkles",
        shortLabel: copy("直觉类比", "Intuition"),
        badgeLabel: copy("直觉类比", "Analogy"),
        tone: "amber",
      };
    case "diagram":
      return {
        icon: "layers",
        shortLabel: copy("交互图解", "Diagram"),
        badgeLabel:
          block.kind === "layered_architecture"
            ? copy("分层架构", "Layered Arch")
            : block.kind === "sequence"
              ? copy("时序交互", "Sequence")
              : block.kind === "state"
                ? copy("状态机", "State Machine")
                : block.kind === "decision_tree"
                  ? copy("决策树", "Decision Tree")
                  : copy("交互图解", "Diagram"),
        tone: "accent",
      };
    case "table":
      return {
        icon: "table",
        shortLabel: copy("方案权衡", "Trade-offs"),
        badgeLabel: copy("权衡矩阵", "Comparison"),
        tone: "teal",
      };
    case "step_stepper":
      return {
        icon: "git-branch",
        shortLabel: copy("单步推演", "Walkthrough"),
        badgeLabel: copy("单步推演", "Step-by-step"),
        tone: "accent",
      };
    case "demo":
    case "interactive_lab":
      return {
        icon: "sliders",
        shortLabel: copy("动手实验", "Lab"),
        badgeLabel: copy("互动沙盒", "Interactive Lab"),
        tone: "teal",
      };
    case "code_block":
      return {
        icon: "code",
        shortLabel: copy("代码剖析", "Code"),
        badgeLabel:
          block.mode === "diff" ? copy("踩坑 Diff", "Code Diff") : copy("代码剖析", "Code"),
        tone: "accent",
      };
    case "chart":
      return {
        icon: "chart",
        shortLabel: copy("指标对比", "Metrics"),
        badgeLabel:
          (block.data_origin ?? block.basis) === "observed"
            ? copy("实测指标", "Observed")
            : copy("示意指标", "Illustrative"),
        tone: "amber",
      };
    case "micro_check":
      return {
        icon: "check",
        shortLabel: copy("随堂微测", "Check"),
        badgeLabel: copy("随堂检验", "Micro Check"),
        tone: "teal",
      };
    case "interview_playbook":
      return {
        icon: "target",
        shortLabel: copy("面试骨架", "Playbook"),
        badgeLabel: copy("面试答题骨架", "Playbook"),
        tone: "accent",
      };
    case "formula_breakdown":
      return {
        icon: "sigma",
        shortLabel: copy("公式拆解", "Formula"),
        badgeLabel: copy("公式拆解", "Formula"),
        tone: "amber",
      };
    case "mindmap":
      return {
        icon: "network",
        shortLabel: copy("思维导图", "Mindmap"),
        badgeLabel: copy("概念导图", "Mindmap"),
        tone: "teal",
      };
    case "coach_retake_card":
      return {
        icon: "target",
        shortLabel: copy("改口重练", "Retake"),
        badgeLabel: copy("表达改口重练", "Coach Retake"),
        tone: "teal",
      };
    case "jd_battleground_card":
      return {
        icon: "layers",
        shortLabel: copy("JD 战况图", "Battleground"),
        badgeLabel: copy("在投 JD 战况图", "JD Battleground"),
        tone: "teal",
      };
  }
}

export interface ComposedBlockSlot {
  block: TeachingBlock;
  index: number;
  span: "half" | "full";
}

/**
 * Deterministic equal-height grid packer:
 * - 0 blocks -> []
 * - 1 block  -> single full-width card
 * - >=2 blocks -> adjacent `compact` cards pair cleanly into equal-height 2-col rows;
 *   any `wide` block or unpaired trailing/isolated `compact` card spans full width (no orphan holes).
 */
export function composeTeachingGrid(blocks: TeachingBlock[]): ComposedBlockSlot[] {
  if (blocks.length === 0) return [];
  if (blocks.length === 1) {
    return [{ block: blocks[0], index: 0, span: "full" }];
  }
  const slots: ComposedBlockSlot[] = [];
  let i = 0;
  while (i < blocks.length) {
    const curLayout = inferBlockLayout(blocks[i]);
    const nextLayout = i + 1 < blocks.length ? inferBlockLayout(blocks[i + 1]) : null;
    if (curLayout === "compact" && nextLayout === "compact") {
      slots.push({ block: blocks[i], index: i, span: "half" });
      slots.push({ block: blocks[i + 1], index: i + 1, span: "half" });
      i += 2;
    } else {
      slots.push({ block: blocks[i], index: i, span: "full" });
      i += 1;
    }
  }
  return slots;
}
