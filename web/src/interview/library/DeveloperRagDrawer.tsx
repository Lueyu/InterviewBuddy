import { useEffect, useState, type FormEvent } from 'react';
import {
  knowledgeApi,
  type KnowledgeDiagnosticsResponse,
  type SandboxQueryResponse,
} from '../../api/knowledge';
import { SkeletonRows } from '../kit/MotionFeedback';
import './knowledge.css';

interface DeveloperRagDrawerProps {
  documentId: number;
  onClose: () => void;
}

export default function DeveloperRagDrawer({ documentId, onClose }: DeveloperRagDrawerProps) {
  const [tab, setTab] = useState<'chunks' | 'sandbox'>('chunks');
  const [diag, setDiag] = useState<KnowledgeDiagnosticsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState<string | null>(null);

  const [query, setQuery] = useState('');
  const [scopeThisDoc, setScopeThisDoc] = useState(true);
  const [sbxBusy, setSbxBusy] = useState(false);
  const [sbxRes, setSbxRes] = useState<SandboxQueryResponse | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setErr(null);
    void knowledgeApi
      .getDiagnostics(documentId)
      .then((res) => {
        if (!cancelled) setDiag(res);
      })
      .catch((e) => {
        if (!cancelled) setErr(e instanceof Error ? e.message : String(e));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [documentId]);

  async function runSandbox(e: FormEvent) {
    e.preventDefault();
    if (!query.trim() || sbxBusy) return;
    setSbxBusy(true);
    setErr(null);
    try {
      const res = await knowledgeApi.sandboxQuery({
        query: query.trim(),
        document_id: scopeThisDoc ? documentId : undefined,
        top_k: 5,
      });
      setSbxRes(res);
    } catch (er) {
      setErr(er instanceof Error ? er.message : String(er));
    } finally {
      setSbxBusy(false);
    }
  }

  const dbg = diag?.document._debug;
  const parserName = String(dbg?.parser_meta?.parser || 'structured-markdown');

  return (
    <aside className="cp-dev-rag-drawer" aria-label="开发者工程透视台">
      <div className="cp-dev-rag-head">
        <h3>开发者工程透视台 · Developer Lens</h3>
        <button
          type="button"
          className="cp-dev-rag-close-btn"
          onClick={onClose}
        >
          收起
        </button>
      </div>

      <div className="cp-dev-rag-tabs">
        <button
          type="button"
          className={`cp-dev-rag-tab${tab === 'chunks' ? ' is-active' : ''}`}
          onClick={() => setTab('chunks')}
        >
          Small-to-Big 父子切块
        </button>
        <button
          type="button"
          className={`cp-dev-rag-tab${tab === 'sandbox' ? ' is-active' : ''}`}
          onClick={() => setTab('sandbox')}
        >
          四阶混合检索沙盒
        </button>
      </div>

      {loading && <SkeletonRows rows={3} compact label="正在加载索引与切块遥测…" />}
      {err && <p role="alert" className="cp-dev-rag-error">{err}</p>}

      {!loading && diag && tab === 'chunks' && (
        <>
          <div className="cp-dev-rag-kv-grid">
            <div className="cp-dev-rag-kv">
              <span>解析管线 (Parser)</span>
              <strong>{parserName}</strong>
            </div>
            <div className="cp-dev-rag-kv">
              <span>向量模型 (Bi-Encoder)</span>
              <strong>{dbg?.active_embedding_model || 'BAAI/bge-small-zh-v1.5'}</strong>
            </div>
            <div className="cp-dev-rag-kv">
              <span>Parent Chunks (上下文块)</span>
              <strong>{diag.parent_chunks.length}</strong>
            </div>
            <div className="cp-dev-rag-kv">
              <span>Child Chunks (检索子块)</span>
              <strong>{diag.child_chunks.length}</strong>
            </div>
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: 8, maxHeight: 460, overflowY: 'auto' }}>
            {diag.child_chunks.slice(0, 24).map((ch) => (
              <div key={ch.id} className="cp-dev-chunk-card">
                <div className="cp-dev-chunk-meta">
                  <span>
                    Child #{ch.chunk_index} → Parent #{ch.parent_index ?? 0}
                  </span>
                  <span>
                    {ch.locator_label ? `${ch.locator_label} · ` : ''}dl={ch.doc_len} · terms={ch.unique_terms}
                  </span>
                </div>
                <div className="cp-dev-chunk-body">
                  {ch.chunk_text.length > 260 ? `${ch.chunk_text.slice(0, 260)}…` : ch.chunk_text}
                </div>
              </div>
            ))}
          </div>
        </>
      )}

      {!loading && tab === 'sandbox' && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          <form onSubmit={runSandbox} className="cp-dev-sandbox-input-row">
            <input
              type="text"
              className="cp-dev-sandbox-input"
              placeholder="输入测试问题验证 BM25 + HNSW + RRF + Cross-Encoder…"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            <button type="submit" className="cp-dev-sandbox-btn" disabled={sbxBusy}>
              {sbxBusy ? '检索中…' : '运行诊断'}
            </button>
          </form>

          <label className="cp-dev-rag-checkbox">
            <input
              type="checkbox"
              checked={scopeThisDoc}
              onChange={(e) => setScopeThisDoc(e.target.checked)}
            />
            <span>仅在当前文档内检索（取消勾选则检索全部个人知识库）</span>
          </label>

          {sbxRes?.diagnostics && (
            <div className="cp-dev-rag-kv-grid">
              <div className="cp-dev-rag-kv">
                <span>候选漏斗 (BM25 / Dense → RRF → CE)</span>
                <strong>
                  {sbxRes.diagnostics.stage_counts.bm25_candidates} /{' '}
                  {sbxRes.diagnostics.stage_counts.dense_candidates} →{' '}
                  {sbxRes.diagnostics.stage_counts.rrf_fused} →{' '}
                  {sbxRes.diagnostics.stage_counts.rerank_passed}
                </strong>
              </div>
              <div className="cp-dev-rag-kv">
                <span>端到端延迟 (Total / CE Rerank)</span>
                <strong>
                  {sbxRes.diagnostics.stage_timings_ms.total_ms ?? 0}ms /{' '}
                  {sbxRes.diagnostics.stage_timings_ms.rerank_ms ?? 0}ms
                </strong>
              </div>
            </div>
          )}

          {sbxRes && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8, maxHeight: 360, overflowY: 'auto' }}>
              {sbxRes.results.length === 0 ? (
                <div className="cp-dev-chunk-card cp-dev-chunk-warn">
                  已触发 Cross-Encoder 相关性阈值拒答门控（无达标分块返回，避免超纲幻觉）。
                </div>
              ) : (
                sbxRes.results.map((hit, i) => (
                  <div key={`${hit.source_id}-${i}`} className="cp-dev-chunk-card">
                    <div className="cp-dev-chunk-meta">
                      <span>
                        #{i + 1} {hit.title} {hit.locator_label ? `(${hit.locator_label})` : ''}
                      </span>
                      {hit._debug && (
                        <span>
                          CE={hit._debug.ce_score.toFixed(4)} · RRF#{hit._debug.rrf_rank} · BM25=
                          {hit._debug.bm25_score.toFixed(2)} · Cos={hit._debug.dense_sim.toFixed(3)}
                        </span>
                      )}
                    </div>
                    <div className="cp-dev-chunk-body">
                      {hit.excerpt.length > 280 ? `${hit.excerpt.slice(0, 280)}…` : hit.excerpt}
                    </div>
                  </div>
                ))
              )}
            </div>
          )}
        </div>
      )}
    </aside>
  );
}
