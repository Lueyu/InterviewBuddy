import { useCallback, useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { UploadCloud, Wrench } from 'lucide-react';
import {
  knowledgeApi,
  notifyKnowledgeScopeChanged,
  type KnowledgeDocumentDetail,
  type KnowledgeDocumentItem,
} from '../../api/knowledge';
import { useWorkspaceSession } from '../../components/WorkspaceLogin';
import { ConfirmDialog, SkeletonArticle, SkeletonRows } from '../kit/MotionFeedback';
import { UnifiedProse } from '../kit/UnifiedProse';
import { usePackCapabilities } from '../packCapabilities';
import DeveloperRagDrawer from './DeveloperRagDrawer';
import { ButtonLink, chatLink, reveal } from './ui';
import './knowledge.css';

function formatBytes(bytes: number): string {
  if (!bytes || bytes <= 0) return '—';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function friendlyStatus(doc: KnowledgeDocumentItem): { label: string; cls: string } {
  switch (doc.status) {
    case 'READY':
      return { label: '准备就绪 · 可在对话中直接提问', cls: 'is-ready' };
    case 'PARSING':
      return { label: '正在整理文档版面…', cls: 'is-busy' };
    case 'INDEXING':
      return { label: '正在建立智能检索…', cls: 'is-busy' };
    case 'UPLOADED':
      return { label: '已排队等待处理…', cls: 'is-busy' };
    case 'FAILED':
      return { label: doc.error_message || '处理未完成，请重试', cls: 'is-failed' };
    default:
      return { label: '状态待确认', cls: 'is-busy' };
  }
}

export default function KnowledgeBaseWorkspace() {
  const { isDeveloper } = useWorkspaceSession();
  const caps = usePackCapabilities();
  const canRepoScan = caps.canRepoScan;
  const [searchParams, setSearchParams] = useSearchParams();
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const [docs, setDocs] = useState<KnowledgeDocumentItem[]>([]);
  const [query, setQuery] = useState('');
  const [loading, setLoading] = useState(true);
  const [uploading, setUploading] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const docKey = Number(searchParams.get('doc'));
  const selectedId = Number.isSafeInteger(docKey) && docKey > 0 ? docKey : null;
  const [removing, setRemoving] = useState<KnowledgeDocumentItem | null>(null);
  const [pendingId, setPendingId] = useState<number | null>(null);
  const [readError, setReadError] = useState('');
  const [listError, setListError] = useState('');
  const listVersion = useRef(0);
  const lastReadyCountRef = useRef<number | null>(null);
  const currentQuery = useRef(query);
  const [detail, setDetail] = useState<KnowledgeDocumentDetail | null>(null);
  const readerRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (detail?.id === selectedId) readerRef.current?.scrollIntoView({ block: 'start' });
  }, [detail?.id, selectedId]);
  const [lensOpen, setLensOpen] = useState(false);

  const loadList = useCallback(async () => {
    if (query !== currentQuery.current) return;
    const version = ++listVersion.current;
    try {
      const res = await knowledgeApi.listDocuments({ q: query });
      if (version !== listVersion.current) return;
      setDocs(res.items);
      const readyCount = res.items.filter((d) => d.status === 'READY').length;
      if (lastReadyCountRef.current !== null && lastReadyCountRef.current !== readyCount) {
        notifyKnowledgeScopeChanged();
      }
      lastReadyCountRef.current = readyCount;
      setListError('');
    } catch (e) {
      if (version === listVersion.current) setListError(e instanceof Error ? e.message : String(e));
    } finally {
      if (version === listVersion.current) setLoading(false);
    }
  }, [query]);

  const invalidateList = useCallback(() => {
    listVersion.current += 1;
  }, []);

  useEffect(() => {
    currentQuery.current = query;
    void loadList();
    return invalidateList;
  }, [loadList, query, invalidateList]);

  // Auto-poll while any document is actively parsing or indexing
  const hasInFlight = docs.some((d) =>
    ['UPLOADED', 'PARSING', 'INDEXING'].includes(d.status),
  );
  useEffect(() => {
    if (!hasInFlight) return;
    const id = window.setInterval(() => {
      void loadList();
    }, 2500);
    return () => window.clearInterval(id);
  }, [hasInFlight, loadList]);

  useEffect(() => {
    setReadError('');
    if (selectedId == null) {
      setDetail(null);
      setLensOpen(false);
      return;
    }
    setDetail(null);
    setLensOpen(false);
    let cancelled = false;
    void knowledgeApi
      .getDocument(selectedId)
      .then((res) => {
        if (!cancelled) setDetail(res);
      })
      .catch((e) => {
        if (!cancelled) setReadError(e instanceof Error ? e.message : String(e));
      });
    return () => {
      cancelled = true;
    };
  }, [selectedId]);

  async function handleFiles(fileList: FileList | null) {
    if (!fileList || fileList.length === 0 || uploading) return;
    setUploading(true);
    setErr(null);
    try {
      const result = await knowledgeApi.uploadDocuments(Array.from(fileList));
      if (!result?.items?.length || !result.items.every((doc) => doc.id > 0)) {
        throw new Error('未收到文档导入回执，请刷新后核对。');
      }
      await loadList();
      notifyKnowledgeScopeChanged();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = '';
    }
  }

  async function changeDocument(doc: KnowledgeDocumentItem, operation: 'delete' | 'retry') {
    if (pendingId !== null) return;
    setPendingId(doc.id);
    setErr(null);
    try {
      if (operation === 'delete') {
        const result = await knowledgeApi.deleteDocument(doc.id);
        if (!result?.deleted || result.id !== doc.id) throw new Error('未确认移除结果，请刷新后核对。');
      } else {
        const result = await knowledgeApi.retryDocument(doc.id);
        if (result?.id !== doc.id) throw new Error('未确认重试结果，请刷新后核对。');
      }
      await loadList();
      notifyKnowledgeScopeChanged();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setPendingId(null);
    }
  }

  function openReader(id: number) {
    setErr(null);
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev);
      next.set('doc', String(id));
      return next;
    });
  }

  function closeReader() {
    setDetail(null);
    setReadError('');
    setLensOpen(false);
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev);
      next.delete('doc');
      return next;
    });
  }

  return (
    <section className="ial-panel cp-kb-panel" aria-label="多格式个人知识库">
      <ConfirmDialog
        open={removing != null}
        title="从资料库移除这份文档？"
        description={removing?.file_name}
        confirmLabel="移除文档"
        danger
        onCancel={() => setRemoving(null)}
        onConfirm={() => {
          if (removing) void changeDocument(removing, 'delete');
          setRemoving(null);
        }}
      />
      <div className="cp-kb-head-row">
        <div>
          <h2 className="cp-kb-heading">{canRepoScan ? '多格式参考资料库' : '商业参考资料库'}</h2>
          <p className="cp-kb-subtitle">
            {canRepoScan
              ? '上传可分享的学习资料，处理完成后可在对话中查证原文。请勿上传私有源码或密钥。'
              : '上传行业报告、PPT、财务表格或公开案例，处理完成后可在对话与案例模拟中引用。请勿上传涉密客户信息。'}
          </p>
        </div>
        <input
          type="search"
          aria-label="搜索知识库文档"
          placeholder="搜索已导入文档…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          className="cp-kb-search-input"
        />
      </div>

      <div
        className={`cp-kb-dropzone${dragging ? ' is-dragging' : ''}`}
        role="button"
        tabIndex={uploading ? -1 : 0}
        aria-disabled={uploading}
        aria-label={uploading ? '正在上传并准备解析参考资料' : '导入参考资料（单文件最高 50 MB）'}
        onClick={() => { if (!uploading) fileInputRef.current?.click(); }}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            if (!uploading) fileInputRef.current?.click();
          }
        }}
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragging(false);
          void handleFiles(e.dataTransfer.files);
        }}
      >
        <input
          ref={fileInputRef}
          type="file"
          multiple
          hidden
          accept={
            canRepoScan
              ? '.pdf,.pptx,.docx,.xlsx,.xls,.csv,.tsv,.md,.markdown,.txt,.html,.htm,.epub,.ipynb,.py,.ts,.tsx,.js,.go,.java,.rs,.sql,.json,.yaml,.yml,.png,.jpg,.jpeg,.webp,.zip'
              : '.pdf,.pptx,.docx,.xlsx,.xls,.csv,.tsv,.md,.markdown,.txt,.html,.htm,.png,.jpg,.jpeg,.webp'
          }
          onChange={(e) => void handleFiles(e.target.files)}
        />
        <span className="cp-kb-dropzone-icon" aria-hidden="true">
          <UploadCloud size={18} />
        </span>
        <div className="cp-kb-dropzone-copy">
          <p className="cp-kb-dropzone-title">
            {uploading ? '正在上传并准备解析…' : '拖拽文件到此处，或点击选择资料导入（单文件最高 50 MB）'}
          </p>
          <p className="cp-kb-dropzone-mobile-title">
            {uploading ? '正在上传并解析…' : '导入参考资料'}
          </p>
          <p className="cp-kb-dropzone-sub">自动保留章节标题、跨页数据表格与幻灯片演讲者备注</p>
          <p className="cp-kb-dropzone-mobile-sub">
            {canRepoScan ? 'PDF · DOCX · MD · 图片' : 'PDF · PPTX · DOCX · XLSX'}
            <wbr />
            <span className="cp-kb-dropzone-limit">（≤50&nbsp;MB）</span>
          </p>
        </div>
        <span className="cp-kb-dropzone-cta" aria-hidden="true">
          {uploading ? '上传中…' : '选择文件'}
        </span>
        <div className="cp-kb-format-pills" aria-hidden="true">
          {(canRepoScan
            ? ['PDF', 'PPTX', 'DOCX', 'XLSX / CSV', 'Markdown / HTML', 'EPUB / Notebook', '源码文件', '图片扫描件', 'ZIP']
            : ['PDF', 'PPTX', 'DOCX', 'XLSX / CSV', 'Markdown / HTML', '图片扫描件']
          ).map((fmt) => (
            <span key={fmt} className="cp-kb-format-pill">
              {fmt}
            </span>
          ))}
        </div>
      </div>

      {(err || listError || readError) && (
        <div role="alert" className="cp-kb-error" ref={reveal}>
          {readError || err || listError}
          {readError && <button type="button" className="ial-button" onClick={closeReader}>返回资料列表</button>}
          {listError && <button type="button" className="ial-button" onClick={() => void loadList()}>重试</button>}
        </div>
      )}
      {!loading && !listError && query && !docs.length && selectedId == null && (
        <p role="status">没有匹配的文档，请更换关键词。</p>
      )}

      {loading && selectedId == null && (
        <SkeletonRows rows={4} label="正在加载参考文档…" />
      )}

      {!loading && docs.length > 0 && selectedId == null && (
        <div className="cp-kb-doc-list">
          {docs.map((doc) => {
            const st = friendlyStatus(doc);
            const canOpen = doc.status === 'READY';
            return (
              <div key={doc.id} className={`cp-kb-doc-row${canOpen ? ' is-clickable' : ''}`}>
                <div
                  className="cp-kb-doc-main"
                  role={canOpen ? 'button' : undefined}
                  tabIndex={canOpen ? 0 : undefined}
                  onClick={canOpen ? () => openReader(doc.id) : undefined}
                  onKeyDown={
                    canOpen
                      ? (event) => {
                          if (event.key === 'Enter' || event.key === ' ') {
                            event.preventDefault();
                            openReader(doc.id);
                          }
                        }
                      : undefined
                  }
                >
                  <div className="cp-kb-doc-title-row">
                    <span className="cp-kb-format-pill">{doc.format_label}</span>
                    <span className="cp-kb-doc-title">{doc.title}</span>
                    <span className={`cp-kb-status-pill ${st.cls}`}>{st.label}</span>
                  </div>
                  <div className="cp-kb-doc-meta">
                    <span>{doc.file_name}</span>
                    <span>· {formatBytes(doc.file_size_bytes)}</span>
                    {doc.page_count > 1 && <span>· 共 {doc.page_count} 页/节</span>}
                    {isDeveloper && doc._debug && (
                      <span className="cp-kb-dev-telemetry-strip">
                        {`Parent ${doc._debug.parent_chunk_count} · Child ${doc._debug.child_chunk_count} · ${doc._debug.active_embedding_model || 'pending'}`}
                      </span>
                    )}
                  </div>
                </div>

                <div
                  className="cp-kb-row-actions"
                  onClick={(event) => event?.stopPropagation?.()}
                >
                  {doc.status === 'READY' && (
                    <button
                      type="button"
                      data-testid={`kb-open-doc-${doc.id}`}
                      className="ial-button"
                      onClick={() => openReader(doc.id)}
                    >
                      阅读全文
                    </button>
                  )}
                  {doc.status === 'FAILED' && (
                    <button
                      type="button"
                      className="ial-button"
                      disabled={pendingId !== null}
                      onClick={() => void changeDocument(doc, 'retry')}
                    >
                      重试
                    </button>
                  )}
                  <button
                    type="button"
                    className="ial-button"
                    disabled={pendingId !== null}
                    onClick={() => setRemoving(doc)}
                  >
                    移除
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {selectedId != null && !readError && !detail && <SkeletonArticle label="正在读取文档…" />}
      {selectedId != null && detail?.id === selectedId && (
        <div className={`cp-kb-reader-shell${isDeveloper && lensOpen ? ' has-dev-drawer' : ''}`}>
          <div className="cp-kb-reader-card">
            <div className="cp-kb-reader-head" ref={readerRef}>
              <div>
                <div className="cp-kb-reader-title-group">
                  <button type="button" className="ial-button" onClick={closeReader}>
                    ← 返回资料列表
                  </button>
                  <span className="cp-kb-format-pill">{detail.format_label}</span>
                  <strong className="cp-kb-reader-title">{detail.title}</strong>
                </div>
              </div>

              <div className="cp-kb-reader-actions">
                <ButtonLink to={chatLink('review', `请查阅知识库里的《${detail.title}》（${detail.file_name}），讲解重点并注明原文出处。`)} primary>
                  围绕本文提问 →
                </ButtonLink>
                {isDeveloper && (
                  <button
                    type="button"
                    data-testid="toggle-developer-lens"
                    className="cp-kb-lens-btn"
                    onClick={() => setLensOpen((v) => !v)}
                  >
                    <Wrench size={14} aria-hidden="true" />
                    <span>{lensOpen ? '收起透视台' : '开发者工程透视台'}</span>
                  </button>
                )}
              </div>
            </div>

            {(detail.outline.length > 1 || detail.outline[0]?.locator_label) && (
              <div className="cp-kb-outline-bar" aria-label="文档章节目录">
                {detail.outline.slice(0, 14).map((sec) => (
                  <span key={sec.id} className="cp-kb-outline-chip">
                    {sec.title}
                    {sec.locator_label ? ` (${sec.locator_label})` : ''}
                  </span>
                ))}
              </div>
            )}

            <div className="cp-kb-reader-prose">
              <UnifiedProse text={detail.clean_markdown || '暂无正文内容。'} allowLinks={false} />
            </div>
          </div>

          {isDeveloper && lensOpen && (
            <DeveloperRagDrawer documentId={detail.id} onClose={() => setLensOpen(false)} />
          )}
        </div>
      )}
    </section>
  );
}
