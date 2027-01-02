import { api, downloadNativeBlob } from '../../api/client';
import {
  BANK_REGISTRY_FALLBACK,
  type BankRegistryPack,
  type BankRegistryPayload,
} from './registrySnapshot';

export interface IbBankBundleJson {
  schema_version: 'ib-bank/v1';
  pack: Record<string, unknown> & {
    slug: string;
    title_zh: string;
    industry_key: string;
    content_sha256?: string;
  };
  questions: Array<Record<string, unknown> & { topic?: string; title?: string }>;
}

export interface PackImportDryRunResult {
  dry_run: true;
  pack: Record<string, unknown> & { slug: string; title_zh: string; question_count: number };
  total_in_bundle: number;
  selected_count: number;
  will_insert: number;
  will_skip: number;
  will_update: number;
  taxonomy: Array<{ key: string; count: number }>;
  sample_new_titles: string[];
}

export interface PackImportCommitResult {
  dry_run: false;
  total_in_bundle: number;
  selected_count: number;
  inserted: number;
  skipped: number;
  updated: number;
}

export interface ChunkedImportProgress {
  processed: number;
  total: number;
  inserted: number;
  skipped: number;
  updated: number;
}

const REGISTRY_REMOTE_URL = `${BANK_REGISTRY_FALLBACK.portal_origin}/bundles/registry.json`;

export async function fetchBankRegistry(
  signal?: AbortSignal,
): Promise<{ registry: BankRegistryPayload; isFallback: boolean; errorMessage: string | null }> {
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), 4500);
  const onAbort = () => controller.abort();
  signal?.addEventListener('abort', onAbort, { once: true });

  try {
    const resp = await fetch(REGISTRY_REMOTE_URL, {
      method: 'GET',
      mode: 'cors',
      cache: 'no-cache',
      signal: controller.signal,
    });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = (await resp.json()) as BankRegistryPayload;
    if (!data || !Array.isArray(data.packs) || !data.packs.length) {
      throw new Error('Empty remote registry');
    }
    return { registry: data, isFallback: false, errorMessage: null };
  } catch (err) {
    const msg = err instanceof Error ? err.message : 'Network error';
    return { registry: BANK_REGISTRY_FALLBACK, isFallback: true, errorMessage: msg };
  } finally {
    clearTimeout(timeoutId);
    signal?.removeEventListener('abort', onAbort);
  }
}

export async function fetchRemotePackBundle(pack: BankRegistryPack, signal?: AbortSignal): Promise<IbBankBundleJson> {
  const resp = await fetch(pack.download_json_url, {
    method: 'GET',
    mode: 'cors',
    signal,
  });
  if (!resp.ok) {
    throw new Error(`无法拉取题库包（HTTP ${resp.status}），请稍后重试或先下载离线文件导入。`);
  }
  const bundle = (await resp.json()) as IbBankBundleJson;
  if (!bundle || bundle.schema_version !== 'ib-bank/v1' || !Array.isArray(bundle.questions)) {
    throw new Error('远端题库包格式不合法（非 ib-bank/v1）。');
  }
  return bundle;
}

export function previewPackImportRaw(
  rawJson: string,
  selectedTopics?: string[],
): Promise<PackImportDryRunResult> {
  return api.post<PackImportDryRunResult>('/bank/packs/import', {
    raw_json: rawJson,
    selected_topics: selectedTopics && selectedTopics.length ? selectedTopics : undefined,
    dry_run: true,
  });
}

export function commitPackImportRaw(
  rawJson: string,
  selectedTopics?: string[],
  overwriteExisting = false,
): Promise<PackImportCommitResult> {
  return api.post<PackImportCommitResult>('/bank/packs/import', {
    raw_json: rawJson,
    selected_topics: selectedTopics && selectedTopics.length ? selectedTopics : undefined,
    dry_run: false,
    overwrite_existing: overwriteExisting,
  });
}

/**
 * Chunked zero-LLM lossless import (100 questions per POST) to protect 2C2G ECS proxy body limits
 * and provide real-time progress for large packs (e.g., 979 questions).
 */
export async function importPackBundleChunked(
  bundle: IbBankBundleJson,
  options: {
    selectedTopics?: string[];
    overwriteExisting?: boolean;
    chunkSize?: number;
    onProgress?: (p: ChunkedImportProgress) => void;
  } = {},
): Promise<PackImportCommitResult> {
  const topicSet = options.selectedTopics && options.selectedTopics.length ? new Set(options.selectedTopics) : null;
  const filtered = topicSet
    ? bundle.questions.filter((q) => typeof q.topic === 'string' && topicSet.has(q.topic))
    : bundle.questions;

  const total = filtered.length;
  const chunkSize = Math.max(20, Math.min(200, options.chunkSize ?? 100));
  let inserted = 0;
  let skipped = 0;
  let updated = 0;
  let processed = 0;

  options.onProgress?.({ processed: 0, total, inserted: 0, skipped: 0, updated: 0 });

  for (let i = 0; i < total; i += chunkSize) {
    const slice = filtered.slice(i, i + chunkSize);
    const res = await api.post<PackImportCommitResult>('/bank/packs/import', {
      bundle: {
        schema_version: 'ib-bank/v1',
        pack: bundle.pack,
        questions: slice,
      },
      dry_run: false,
      overwrite_existing: Boolean(options.overwriteExisting),
    });
    inserted += res.inserted || 0;
    skipped += res.skipped || 0;
    updated += res.updated || 0;
    processed = Math.min(total, i + slice.length);
    options.onProgress?.({ processed, total, inserted, skipped, updated });
  }

  return {
    dry_run: false,
    total_in_bundle: bundle.questions.length,
    selected_count: total,
    inserted,
    skipped,
    updated,
  };
}

export async function downloadWorkspaceBankExport(options: {
  format: 'ib_bank_json' | 'markdown_zip';
  scope: 'all' | 'mine' | 'selected';
  shortCodes?: string[];
  title?: string;
}): Promise<void> {
  const params = new URLSearchParams({
    format: options.format,
    scope: options.scope,
  });
  if (options.title?.trim()) params.set('title', options.title.trim());
  for (const sc of options.shortCodes || []) params.append('short_codes', sc);

  const blob = await downloadNativeBlob(`/bank/export?${params.toString()}`);
  const ext = options.format === 'markdown_zip' ? '-markdown.zip' : '.ib-bank.json';
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `interviewbuddy-shared-bank${ext}`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
