export interface ScheduleRetestReceipt {
  taskId: number;
  taskIds: number[];
  scheduledDates: string[];
  deduplicated: boolean;
}

export interface ScheduleRetestApiResponse {
  ok?: boolean;
  task_id?: number;
  task_ids?: number[];
  scheduled_dates?: Array<string | null>;
  question_added?: boolean;
  deduplicated?: boolean;
  tasks?: Array<{ id?: number; due_at?: string | null }>;
}

/** Validate that the server returned a real persisted task ID; throw if absent. */
export function parseScheduleRetestReceipt(
  res: ScheduleRetestApiResponse | null | undefined,
  english = false,
): ScheduleRetestReceipt {
  const fromList = Array.isArray(res?.task_ids)
    ? res!.task_ids.filter((id): id is number => typeof id === "number" && id > 0)
    : [];
  const fromTasks = Array.isArray(res?.tasks)
    ? res!.tasks
        .map((item) => item?.id)
        .filter((id): id is number => typeof id === "number" && id > 0)
    : [];
  const taskIds = fromList.length > 0 ? fromList : fromTasks;
  const primaryId =
    typeof res?.task_id === "number" && res.task_id > 0
      ? res.task_id
      : (taskIds[0] ?? null);
  if (!primaryId) {
    throw new Error(
      english
        ? "Server did not confirm a persisted retest task ID."
        : "服务端未返回落库任务编号",
    );
  }
  const rawDates = Array.isArray(res?.scheduled_dates)
    ? res!.scheduled_dates
    : Array.isArray(res?.tasks)
      ? res!.tasks.map((item) => item?.due_at ?? null)
      : [];
  const scheduledDates = rawDates
    .filter((d): d is string => typeof d === "string" && d.trim().length > 0)
    .map((d) => d.trim());
  return {
    taskId: primaryId,
    taskIds: taskIds.length > 0 ? taskIds : [primaryId],
    scheduledDates,
    deduplicated: Boolean(res?.deduplicated),
  };
}

/** Format ISO dates like ["2026-12-15", "2026-12-17"] into compact "12-15 / 12-17". */
export function formatCompactScheduleDates(dates: ReadonlyArray<string>): string {
  return dates
    .map((raw) => {
      const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(raw.trim());
      return m ? `${m[2]}-${m[3]}` : raw.trim();
    })
    .filter(Boolean)
    .join(" / ");
}

export interface AnchorProvenanceMeta {
  anchor: string;
  verified?: boolean;
  is_code_evidence?: boolean;
  badge?: string | null;
  kind?: string;
  source?: string;
  source_kind?: string;
  provenance?: string;
}

const CODE_FILE_PATH_RE =
  /^(?:repo:\s*)?(?:[A-Za-z0-9_.-]+\/)*[A-Za-z0-9_.-]+\.(?:py|ts|tsx|js|jsx|mjs|cjs|go|rs|java|kt|cpp|cc|c|h|hpp|cs|rb|php|sql|yaml|yml|toml|sh)(?::[Ll]?\d+(?:-[Ll]?\d+)?)?$/;

const NON_CODE_ANCHOR_PREFIX_RE =
  /^(?:Memory|user_memory|project_memory|ProjectCard|Question|user_statement|card_|#)/i;

/**
 * Return true ONLY when an anchor represents a verified repository/code provenance reference.
 * Arbitrary text, empty strings, spoken memory IDs, or unverified labels NEVER qualify.
 */
export function isVerifiedCodeAnchor(
  anchor: string | null | undefined,
  options?: {
    verifiedCodeAnchors?: ReadonlyArray<string> | null;
    codeEvidenceAnchors?: ReadonlyArray<string> | null;
    hasCodeEvidence?: boolean | null;
    anchorMetadata?: ReadonlyArray<AnchorProvenanceMeta> | null;
  },
): boolean {
  const trimmed = (anchor ?? "").trim();
  if (!trimmed) return false;
  if (options?.hasCodeEvidence === false) return false;

  if (Array.isArray(options?.anchorMetadata) && options!.anchorMetadata.length > 0) {
    const meta = options!.anchorMetadata.find((m) => m.anchor?.trim() === trimmed);
    if (meta) {
      if (typeof meta.is_code_evidence === "boolean") {
        return meta.is_code_evidence && meta.verified !== false;
      }
      const normKind = String(meta.badge ?? meta.kind ?? meta.source_kind ?? meta.source ?? "").trim().toLowerCase();
      return (
        meta.verified === true &&
        (normKind === "code" ||
          normKind === "code_ast" ||
          normKind === "repo" ||
          normKind === "repo_file" ||
          normKind === "project_code" ||
          normKind === "code_slice" ||
          normKind === "repository_observation")
      );
    }
    return false;
  }

  const explicitList =
    Array.isArray(options?.verifiedCodeAnchors)
      ? options!.verifiedCodeAnchors
      : Array.isArray(options?.codeEvidenceAnchors)
        ? options!.codeEvidenceAnchors
        : null;
  if (explicitList !== null) {
    return explicitList.some((item) => item?.trim() === trimmed);
  }

  if (NON_CODE_ANCHOR_PREFIX_RE.test(trimmed)) return false;
  if (/\s/.test(trimmed)) return false;
  return CODE_FILE_PATH_RE.test(trimmed);
}
