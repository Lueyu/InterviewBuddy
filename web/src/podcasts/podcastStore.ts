import type { PodcastEpisode } from '../api/podcasts';

export type EpisodePatch = Partial<Pick<PodcastEpisode, 'familiarity' | 'position_seconds'>>;
export type Resume = { id: number; position: number };
export type ResumeCheckpoint = Resume & { updatedAt: number };

export const podcastLibraryChanged = 'careerpilot-podcast-library-changed';
export const podcastPlayRequested = 'careerpilot-podcast-play-requested';

export function parsePositiveEpisodeId(raw: unknown): number | null {
  if (typeof raw === 'boolean' || raw === null || raw === undefined) return null;
  if (typeof raw === 'number') return Number.isSafeInteger(raw) && raw > 0 ? raw : null;
  if (typeof raw === 'string') {
    const trimmed = raw.trim();
    if (!/^\d+$/.test(trimmed)) return null;
    const n = Number(trimmed);
    return Number.isSafeInteger(n) && n > 0 ? n : null;
  }
  return null;
}

function resumeKey(workspace: string) {
  return 'careerpilot-podcast-resume:' + workspace;
}

export function readPodcastResume(workspace: string): ResumeCheckpoint | undefined {
  if (!workspace || workspace === 'registered:unbound') return undefined;
  try {
    const stored: unknown = JSON.parse(localStorage.getItem(resumeKey(workspace)) ?? 'null');
    if (
      !stored ||
      typeof stored !== 'object' ||
      !('id' in stored) ||
      typeof stored.id !== 'number' ||
      !Number.isSafeInteger(stored.id) ||
      !('position' in stored) ||
      typeof stored.position !== 'number' ||
      !Number.isFinite(stored.position) ||
      stored.position < 0 ||
      !('updatedAt' in stored) ||
      typeof stored.updatedAt !== 'number' ||
      !Number.isFinite(stored.updatedAt)
    ) {
      return undefined;
    }
    return { id: stored.id, position: stored.position, updatedAt: stored.updatedAt };
  } catch {
    return undefined;
  }
}

export function rememberPodcastResume(workspace: string, resume: Resume): ResumeCheckpoint {
  const previous = readPodcastResume(workspace)?.updatedAt ?? 0;
  const checkpoint: ResumeCheckpoint = {
    id: resume.id,
    position: Math.max(0, Math.floor(resume.position)),
    updatedAt: Math.max(Date.now(), previous + 1),
  };
  try {
    if (workspace && workspace !== 'registered:unbound') {
      localStorage.setItem(resumeKey(workspace), JSON.stringify(checkpoint));
    }
  } catch {
    // Resume storage is optional in restricted browser modes.
  }
  return checkpoint;
}

export function clearPodcastResume(workspace: string, id: number): void {
  try {
    if (readPodcastResume(workspace)?.id === id) {
      localStorage.removeItem(resumeKey(workspace));
    }
  } catch {
    // Ignore storage errors when clearing resume checkpoint.
  }
}
