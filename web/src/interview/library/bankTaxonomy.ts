export type PillarTone =
  | "eng"
  | "agent"
  | "harness"
  | "eval"
  | "ops"
  | "scenario"
  | "rag"
  | "llm"
  | "algo";

export interface PillarMeta {
  key: string;
  shortLabel: string;
  tone: PillarTone;
  order: number;
}

export const PILLAR_LIST: readonly PillarMeta[] = [
  { key: "一、工程底子", shortLabel: "工程底子", tone: "eng", order: 1 },
  { key: "二、LLM与Agent原理", shortLabel: "LLM与Agent原理", tone: "agent", order: 2 },
  { key: "三、Harness与框架选型", shortLabel: "Harness与选型", tone: "harness", order: 3 },
  { key: "四、评测", shortLabel: "评测体系", tone: "eval", order: 4 },
  { key: "五、线上工程化", shortLabel: "线上工程化", tone: "ops", order: 5 },
  { key: "六、场景与取舍", shortLabel: "场景与取舍", tone: "scenario", order: 6 },
  { key: "七、RAG与记忆系统", shortLabel: "RAG与记忆", tone: "rag", order: 7 },
  { key: "八、LLM底层原理与推理", shortLabel: "LLM底层与推理", tone: "llm", order: 8 },
  { key: "九、算法与数据结构", shortLabel: "算法与手撕", tone: "algo", order: 9 },
] as const;

export const PILLAR_BY_KEY: ReadonlyMap<string, PillarMeta> = new Map(
  PILLAR_LIST.map((item) => [item.key, item]),
);

const SYSTEM_TAG_SET = new Set([
  "ai_live",
  "open",
  "mcq",
  "coding",
  "code",
  "behavioral",
  "single_choice",
  "multi_choice",
  "fill_blank",
  "spot_bug",
]);

export function getPillarMeta(name: string | null | undefined): PillarMeta | undefined {
  if (!name) return undefined;
  return PILLAR_BY_KEY.get(name.trim());
}

export function splitQuestionTaxonomy(
  topic: string | null | undefined,
  tags: readonly string[] | null | undefined,
): { pillars: PillarMeta[]; subTags: string[] } {
  const pillarKeys = new Set<string>();
  const pillars: PillarMeta[] = [];
  const subTags: string[] = [];
  const seenSub = new Set<string>();

  const addPillar = (name: string) => {
    const meta = PILLAR_BY_KEY.get(name);
    if (meta && !pillarKeys.has(meta.key)) {
      pillarKeys.add(meta.key);
      pillars.push(meta);
    }
  };

  if (topic && PILLAR_BY_KEY.has(topic.trim())) {
    addPillar(topic.trim());
  }

  for (const raw of tags ?? []) {
    const clean = (raw ?? "").trim();
    if (!clean || SYSTEM_TAG_SET.has(clean)) continue;
    if (PILLAR_BY_KEY.has(clean)) {
      addPillar(clean);
    } else if (!seenSub.has(clean)) {
      seenSub.add(clean);
      subTags.push(clean);
    }
  }

  pillars.sort((a, b) => a.order - b.order);
  return { pillars, subTags };
}
