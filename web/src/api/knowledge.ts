import { localFetch } from './localTransport';

interface KnowledgeDocDebug {
  raw_sha256: string;
  error_code?: string | null;
  parser_meta: Record<string, unknown>;
  active_embedding_model: string;
  parent_chunk_count: number;
  child_chunk_count: number;
  fencing_token: number;
}

interface KnowledgeOutlineItem {
  id: string;
  level: number;
  title: string;
  locator_label: string;
}

export interface KnowledgeDocumentItem {
  id: number;
  title: string;
  file_name: string;
  file_suffix: string;
  format_label: string;
  file_size_bytes: number;
  page_count: number;
  status: 'UPLOADED' | 'PARSING' | 'INDEXING' | 'READY' | 'FAILED' | string;
  progress_pct: number;
  error_message: string | null;
  created_at: string | null;
  updated_at: string | null;
  _debug?: KnowledgeDocDebug;
}

export interface KnowledgeDocumentDetail extends KnowledgeDocumentItem {
  outline: KnowledgeOutlineItem[];
  clean_markdown: string;
}

export interface KnowledgeSummaryCounts {
  uploaded_file: number;
  library_note: number;
  library_question: number;
  library_interview_set: number;
  project_dossier: number;
  jd_source: number;
}

export interface KnowledgeSummaryResponse {
  counts_by_kind: KnowledgeSummaryCounts;
  total_ready: number;
}

export type JdCollectionState = 'SHORTLISTED' | 'ARCHIVED';

export type BenchmarkJdSkillHit =
  | string
  | { skill_key?: string; skill_name?: string; hits?: number };

export interface BenchmarkJdItem {
  id: number;
  title: string;
  company: string | null;
  role: string | null;
  level: string | null;
  status: string;
  collection_state: JdCollectionState;
  created_at: string | null;
  skill_hits: BenchmarkJdSkillHit[];
}

export interface BenchmarkJdListResponse {
  target_jd: Record<string, unknown> | null;
  items: BenchmarkJdItem[];
}

export interface ImportJdPayload {
  text: string;
  title?: string;
  company?: string;
  role?: string;
  level?: string;
  apply?: boolean;
}

export interface ImportJdResponse {
  id: number;
  title: string;
  status: string;
  collection_state: JdCollectionState;
  parsed: Record<string, unknown>;
  applied: boolean | Record<string, unknown>;
}

export interface KnowledgeDocumentListResponse {
  items: KnowledgeDocumentItem[];
  indexed_counts_by_kind?: KnowledgeSummaryCounts;
  supported_suffixes: string[];
  max_file_bytes: number;
}

interface KnowledgeParentChunkDiag {
  id: number;
  parent_index: number;
  section_path: string;
  locator_label: string;
  char_count: number;
  body_markdown: string;
}

interface KnowledgeChildChunkDiag {
  id: number;
  chunk_index: number;
  parent_chunk_id: number | null;
  parent_index: number | null;
  locator_label: string;
  contextual_header: string;
  doc_len: number;
  unique_terms: number;
  embedding_model: string;
  chunk_text: string;
}

export interface KnowledgeDiagnosticsResponse {
  document: KnowledgeDocumentItem;
  parent_chunks: KnowledgeParentChunkDiag[];
  child_chunks: KnowledgeChildChunkDiag[];
}

interface SandboxResultItem {
  document_id: number | null;
  source_kind: string;
  source_id: string;
  title: string;
  file_name: string;
  file_suffix: string;
  locator_label: string;
  section_path: string;
  excerpt: string;
  _debug?: {
    ce_score: number;
    rrf_score: number;
    rrf_rank: number;
    bm25_score: number;
    bm25_rank: number | null;
    dense_sim: number;
    dense_rank: number | null;
    parent_indices: number[];
    matched_child_indices: number[];
  };
}

export interface SandboxQueryResponse {
  results: SandboxResultItem[];
  diagnostics?: {
    mode: string;
    original_query: string;
    rewritten_query: string;
    rewrite_triggered: boolean;
    rewrite_method: string;
    query_terms: string[];
    term_idf: Record<string, number>;
    corpus_stats: { chunk_count: number; avg_doc_len: number };
    stage_counts: {
      bm25_candidates: number;
      dense_candidates: number;
      rrf_fused: number;
      rerank_passed: number;
      documents_returned: number;
    };
    embedding_model: string;
    rerank_model: string;
    stage_timings_ms: Record<string, number>;
    top_child_candidates: Array<{
      chunk_id: number;
      source_kind: string;
      source_id: string;
      chunk_index: number;
      locator_label: string;
      bm25_score: number;
      dense_sim: number;
      rrf_rank: number;
      ce_score: number;
      preview: string;
    }>;
  };
}

async function kbJson<T>(path: string, init: RequestInit = {}): Promise<T> {
  const isFormData = typeof FormData !== 'undefined' && init.body instanceof FormData;
  const res = await localFetch(path, {
    cache: 'no-store',
    ...init,
    headers: {
      ...(init.body && !isFormData ? { 'Content-Type': 'application/json' } : {}),
      ...init.headers,
    },
  });
  if (!res.ok) {
    let msg = `请求失败 (${res.status})`;
    try {
      const payload = await res.json();
      if (typeof payload?.detail === 'string') msg = payload.detail;
      else if (payload?.detail?.message) msg = payload.detail.message;
      else if (payload?.error?.message) msg = payload.error.message;
    } catch {
      /* ignore */
    }
    throw new Error(msg);
  }
  return (await res.json()) as T;
}

const scopeListeners = new Set<() => void>();

export function notifyKnowledgeScopeChanged() {
  for (const listener of scopeListeners) {
    try {
      listener();
    } catch {
      /* ignore subscriber errors */
    }
  }
}

export function subscribeKnowledgeScopeChanged(listener: () => void): () => void {
  scopeListeners.add(listener);
  return () => {
    scopeListeners.delete(listener);
  };
}

export const knowledgeApi = {
  getSummary: () => kbJson<KnowledgeSummaryResponse>('/knowledge/summary'),
  listDocuments: (params?: { q?: string; suffix?: string; status?: string }) => {
    const qs = new URLSearchParams();
    if (params?.q?.trim()) qs.set('q', params.q.trim());
    if (params?.suffix?.trim()) qs.set('suffix', params.suffix.trim());
    if (params?.status?.trim()) qs.set('status', params.status.trim());
    const tail = qs.toString();
    return kbJson<KnowledgeDocumentListResponse>(`/knowledge/documents${tail ? `?${tail}` : ''}`);
  },
  uploadDocuments: (files: File[], opts?: { sync?: boolean }) => {
    const form = new FormData();
    for (const f of files) form.append('files', f, f.name);
    const syncParam = opts?.sync ? '?sync=true' : '';
    return kbJson<{ items: KnowledgeDocumentItem[] }>(`/knowledge/documents${syncParam}`, {
      method: 'POST',
      body: form,
    });
  },
  getDocument: (id: number) => kbJson<KnowledgeDocumentDetail>(`/knowledge/documents/${id}`),
  retryDocument: (id: number) =>
    kbJson<KnowledgeDocumentItem>(`/knowledge/documents/${id}/retry`, { method: 'POST' }),
  deleteDocument: (id: number) =>
    kbJson<{ deleted: boolean; id: number }>(`/knowledge/documents/${id}`, { method: 'DELETE' }),
  getDiagnostics: (id: number) =>
    kbJson<KnowledgeDiagnosticsResponse>(`/knowledge/documents/${id}/diagnostics`),
  sandboxQuery: (body: {
    query: string;
    history?: Array<{ role: 'user' | 'assistant'; content: string }>;
    document_id?: number;
    mode?: string;
    top_k?: number;
  }) =>
    kbJson<SandboxQueryResponse>('/knowledge/sandbox-query', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  listJds: () => kbJson<BenchmarkJdListResponse>('/benchmark/jds'),
  updateJdCollectionState: (jdId: number, collection_state: JdCollectionState) =>
    kbJson<{ id: number; title: string; status: string; collection_state: JdCollectionState }>(
      `/benchmark/jds/${jdId}`,
      {
        method: 'PATCH',
        body: JSON.stringify({ collection_state }),
      },
    ),
  importJd: (payload: ImportJdPayload) =>
    kbJson<ImportJdResponse>('/benchmark/jd', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
};
