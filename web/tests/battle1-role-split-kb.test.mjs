import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { act, create } from 'react-test-renderer';
import { MemoryRouter } from 'react-router-dom';
import AccountForm from '../src/interview/auth/AccountForm.tsx';
import KnowledgeBaseWorkspace from '../src/interview/library/KnowledgeBaseWorkspace.tsx';
import { KnowledgeCitationCard } from '../src/interview/library/KnowledgeCitationCard.tsx';
import { WorkspaceSessionProviderForTest } from '../src/interview/auth/AuthGate.tsx';

const flush = () => new Promise((resolve) => setImmediate(resolve));
const renderJsonText = (tree) => JSON.stringify(tree.toJSON());

test.beforeEach(() => {
  const store = new Map();
  globalThis.localStorage = globalThis.sessionStorage = {
    getItem: (k) => store.get(k) ?? null,
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  };
});

test('Registration form classifies Standard vs Developer accounts and gates developer_token input', async () => {
  let tree;
  await act(async () => {
    tree = create(
      React.createElement(
        MemoryRouter,
        { future: { v7_startTransition: true, v7_relativeSplatPath: true } },
        React.createElement(AccountForm, {
          providers: {
            registration_enabled: true,
            has_any_account: true,
            oauth: [],
            password_rules: { min_length: 8, max_length: 128, require_mixed_classes: false },
          },
          initialMode: 'register',
          onAuthenticated: () => {},
          onOpenReset: () => {},
          onOpenPat: () => {},
          onOpenWeChatQr: () => {},
        }),
      ),
    );
    await flush();
  });

  try {
    const stdOut = renderJsonText(tree);
    assert.match(stdOut, /普通用户/);
    assert.match(stdOut, /个人档案/);
    assert.doesNotMatch(stdOut, /工作区|工作空间/);
    assert.doesNotMatch(stdOut, /物理隔离|独立加密|physically isolated/i);
    assert.match(stdOut, /开发者/);
    // Standard tier is default -> developer token input is NOT shown yet
    assert.doesNotMatch(stdOut, /cp_dev_live_/);

    // Selecting Developer role card reveals the Owner-issued developer token input
    const devRoleBtn = tree.root.findByProps({ 'data-testid': 'role-card-developer' });
    await act(async () => {
      devRoleBtn.props.onClick();
      await flush();
    });
    const devOut = renderJsonText(tree);
    assert.match(devOut, /cp_dev_live_/);
  } finally {
    await act(async () => tree.unmount());
  }
});

test('Standard User Knowledge Base hides all RAG/vector/chunk/parser jargon while Developer unlocks Developer Lens', async () => {
  const sampleDoc = {
    id: 42,
    title: 'PostgreSQL 生产调优指南',
    file_name: 'pg_tuning.pdf',
    file_suffix: '.pdf',
    format_label: 'PDF 文档',
    file_size_bytes: 204800,
    page_count: 18,
    status: 'READY',
    progress_pct: 100,
    error_message: null,
    created_at: '2026-12-03T08:00:00Z',
    updated_at: '2026-12-03T08:01:00Z',
  };

  // 1. Standard User session (`isDeveloper: false`)
  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.includes('/knowledge/documents/42')) {
      return Response.json({
        ...sampleDoc,
        outline: [{ id: 'sec-1', level: 2, title: '共享缓冲区调优', locator_label: '第 3 页' }],
        clean_markdown: '## 共享缓冲区调优\n\n建议将 shared_buffers 设置为物理内存的 25%。',
      });
    }
    return Response.json({
      items: [sampleDoc],
      supported_suffixes: ['.pdf', '.pptx', '.docx', '.xlsx', '.md'],
      max_file_bytes: 52428800,
    });
  };

  let stdTree;
  await act(async () => {
    stdTree = create(
      React.createElement(
        MemoryRouter,
        { future: { v7_startTransition: true, v7_relativeSplatPath: true } },
        React.createElement(
          WorkspaceSessionProviderForTest,
          { isOwner: false, isDeveloper: false, accountTier: 'standard' },
          React.createElement(KnowledgeBaseWorkspace),
        ),
      ),
    );
    await flush();
  });

  try {
    const out = renderJsonText(stdTree);
    assert.match(out, /PostgreSQL 生产调优指南/);
    assert.match(out, /PDF 文档/);
    assert.doesNotMatch(out, /Developer Lens|开发者工程透视台|bge-small|Cross-Encoder|BM25|HNSW|512d|Parent #/);

    // Open clean reader as Standard User
    const openBtn = stdTree.root.findByProps({ 'data-testid': 'kb-open-doc-42' });
    await act(async () => {
      openBtn.props.onClick();
      await flush();
    });
    const readerOut = renderJsonText(stdTree);
    assert.match(readerOut, /共享缓冲区调优/);
    const ask = stdTree.root.findAllByType('a').find((link) => link.props.href?.startsWith('/chat?'));
    const params = new URL(ask.props.href, 'http://localhost').searchParams;
    assert.match(params.get('topic'), /PostgreSQL 生产调优指南/);
    assert.match(params.get('topic'), /pg_tuning.pdf/);
    assert.equal(params.has('prompt'), false);
    assert.doesNotMatch(readerOut, /开发者工程透视台|检索调试沙盒|Parent Chunks/);
  } finally {
    await act(async () => stdTree.unmount());
  }

  // 2. Developer session (`isDeveloper: true`) with `_debug` metadata
  const devDoc = {
    ...sampleDoc,
    _debug: {
      raw_sha256: 'abc123',
      parser_meta: { parser: 'pdfplumber+pypdfium2+rapidocr', ocr_pages: 0 },
      active_embedding_model: 'BAAI/bge-small-zh-v1.5',
      parent_chunk_count: 6,
      child_chunk_count: 24,
      fencing_token: 1,
    },
  };
  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.includes('/diagnostics')) {
      return Response.json({
        document: devDoc,
        parent_chunks: [
          {
            id: 101,
            parent_index: 0,
            section_path: '共享缓冲区调优',
            locator_label: '第 3 页',
            char_count: 1420,
            body_markdown: '### 共享缓冲区调优\nshared_buffers = 25% RAM',
          },
        ],
        child_chunks: [
          {
            id: 501,
            chunk_index: 0,
            parent_chunk_id: 101,
            parent_index: 0,
            locator_label: '第 3 页',
            contextual_header: '[文档: PostgreSQL 生产调优指南 | 位置: 第 3 页]',
            doc_len: 42,
            unique_terms: 19,
            embedding_model: 'BAAI/bge-small-zh-v1.5',
            chunk_text: 'shared_buffers 设置说明',
          },
        ],
      });
    }
    if (u.includes('/knowledge/documents/42')) {
      return Response.json({
        ...devDoc,
        outline: [{ id: 'sec-1', level: 2, title: '共享缓冲区调优', locator_label: '第 3 页' }],
        clean_markdown: '## 共享缓冲区调优\n\n建议将 shared_buffers 设置为物理内存的 25%。',
      });
    }
    return Response.json({
      items: [devDoc],
      supported_suffixes: ['.pdf', '.pptx', '.docx', '.xlsx', '.md'],
      max_file_bytes: 52428800,
    });
  };

  let devTree;
  await act(async () => {
    devTree = create(
      React.createElement(
        MemoryRouter,
        { future: { v7_startTransition: true, v7_relativeSplatPath: true } },
        React.createElement(
          WorkspaceSessionProviderForTest,
          { isOwner: false, isDeveloper: true, accountTier: 'developer' },
          React.createElement(KnowledgeBaseWorkspace),
        ),
      ),
    );
    await flush();
  });

  try {
    const listOut = renderJsonText(devTree);
    assert.match(listOut, /Parent 6/);
    assert.match(listOut, /Child 24/);

    const openBtn = devTree.root.findByProps({ 'data-testid': 'kb-open-doc-42' });
    await act(async () => {
      openBtn.props.onClick();
      await flush();
    });
    const lensToggle = devTree.root.findByProps({ 'data-testid': 'toggle-developer-lens' });
    await act(async () => {
      lensToggle.props.onClick();
      await flush();
    });
    const drawerOut = renderJsonText(devTree);
    assert.match(drawerOut, /开发者工程透视台/);
    assert.match(drawerOut, /pdfplumber/);
    assert.match(drawerOut, /BAAI\/bge-small-zh-v1\.5/);
  } finally {
    await act(async () => devTree.unmount());
  }
});

test('KnowledgeCitationCard renders clean citation for Standard User and telemetry strip only for Developer', async () => {
  const sourcePayload = {
    kind: 'knowledge_doc',
    id: 42,
    label: 'PostgreSQL 生产调优指南 · 第 3 页',
    provenance: 'knowledge_document',
    text: JSON.stringify({
      文档: 'PostgreSQL 生产调优指南',
      文件名: 'pg_tuning.pdf',
      格式: '.pdf',
      位置: '第 3 页',
      章节: '3.1 HNSW 迭代扫描',
      摘录: '开启 iterative_scan 避免高选择率过滤漏召回。',
      _debug: {
        ce_score: 0.9412,
        rrf_rank: 1,
        bm25_score: 9.84,
        dense_sim: 0.812,
        parent_indices: [2],
      },
    }),
  };

  let userCard;
  await act(async () => {
    userCard = create(
      React.createElement(
        MemoryRouter,
        { future: { v7_startTransition: true, v7_relativeSplatPath: true } },
        React.createElement(KnowledgeCitationCard, { source: sourcePayload, isDeveloper: false }),
      ),
    );
  });
  const userText = renderJsonText(userCard);
  assert.match(userText, /PostgreSQL 生产调优指南/);
  assert.match(userText, /第 3 页/);
  assert.doesNotMatch(userText, /0\.9412|BM25|RRF/);
  await act(async () => userCard.unmount());

  let devCard;
  await act(async () => {
    devCard = create(
      React.createElement(
        MemoryRouter,
        { future: { v7_startTransition: true, v7_relativeSplatPath: true } },
        React.createElement(KnowledgeCitationCard, { source: sourcePayload, isDeveloper: true }),
      ),
    );
  });
  const devText = renderJsonText(devCard);
  assert.match(devText, /0\.9412/);
  assert.match(devText, /BM25/);
  await act(async () => devCard.unmount());
});
