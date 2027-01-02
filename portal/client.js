/* ==========================================================================
 * agent-interview.icu v4 Client Runtime
 * - Day/Night Warm Xuan-Paper & Pine-Soot theme sync
 * - localStorage Mastery Tracker (979 questions)
 * - Fast client-side multi-facet filtering & pagination on /questions/
 * - Interactive MCQ / Multi-Choice / Spot-Bug / Fill-Blank grader
 * - Lazy self-hosted Dual-Theme Mermaid renderer (961 diagrams)
 * - Cmd+K global instant search across 979 questions + docs
 * ========================================================================== */
(function () {
  const THEME_KEY = 'ib-portal-theme-v3';
  const MASTERY_KEY = 'ib-portal-mastery-v4';
  const LEGACY_MASTERY_KEY = 'ib-portal-mastery-v3';
  const PAGE_SIZE = 40;

  function loadMastery() {
    let map = {};
    try {
      const raw = localStorage.getItem(MASTERY_KEY);
      if (raw) {
        map = JSON.parse(raw) || {};
      } else {
        const old = localStorage.getItem(LEGACY_MASTERY_KEY);
        if (old) {
          const parsed = JSON.parse(old) || {};
          for (const [k, v] of Object.entries(parsed)) {
            if (v === 'mastered' || v === 'retry') map[k] = v;
          }
          localStorage.setItem(MASTERY_KEY, JSON.stringify(map));
        }
      }
    } catch {
      map = {};
    }
    return map;
  }

  function saveMastery(map) {
    try {
      localStorage.setItem(MASTERY_KEY, JSON.stringify(map));
    } catch {
      /* ignore quota errors */
    }
  }

  function getTheme() {
    return document.documentElement.getAttribute('data-theme') === 'night' ? 'night' : 'day';
  }

  function applyTheme(mode) {
    const m = mode === 'night' ? 'night' : 'day';
    document.documentElement.setAttribute('data-theme', m);
    try {
      localStorage.setItem(THEME_KEY, m);
    } catch {}
    document.querySelectorAll('[data-theme-set]').forEach((btn) => {
      btn.classList.toggle('is-active', btn.getAttribute('data-theme-set') === m);
      btn.setAttribute('aria-pressed', btn.getAttribute('data-theme-set') === m ? 'true' : 'false');
    });
    if (window.__IB_MERMAID_READY__) {
      renderMermaidDiagrams();
    }
  }

  document.querySelectorAll('[data-theme-set]').forEach((btn) => {
    btn.addEventListener('click', () => applyTheme(btn.getAttribute('data-theme-set')));
  });
  applyTheme(getTheme());

  // Update mastery counters anywhere on the page
  function refreshMasteryCounters() {
    const m = loadMastery();
    const masteredCount = Object.values(m).filter((v) => v === 'mastered').length;
    document.querySelectorAll('[data-mastery-done]').forEach((el) => {
      el.textContent = String(masteredCount);
    });
  }
  refreshMasteryCounters();

  // ---- Mobile Menu Drawer Toggle ----
  const mobFilterBtn = document.getElementById('ib-mob-filter-toggle');
  const filterControls = document.getElementById('ib-filter-controls');
  if (mobFilterBtn && filterControls) {
    mobFilterBtn.addEventListener('click', () => {
      const open = filterControls.classList.toggle('is-open');
      mobFilterBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
    });
  }

  // ---- Lazy Self-Hosted Dual-Theme Mermaid Renderer ----
  function mermaidThemeConfig(isDark) {
    return {
      startOnLoad: false,
      securityLevel: 'strict',
      theme: 'base',
      fontFamily: "'IBM Plex Sans SC', 'Noto Sans SC', sans-serif",
      themeVariables: isDark
        ? {
            darkMode: true,
            background: '#201E1A',
            primaryColor: '#292620',
            primaryTextColor: '#F2EFE9',
            primaryBorderColor: '#4A443A',
            secondaryColor: '#1C2623',
            tertiaryColor: '#2B2419',
            lineColor: '#7AB0C7',
            textColor: '#F2EFE9',
            mainBkg: '#292620',
            nodeBorder: '#4A443A',
            clusterBkg: '#181714',
            clusterBorder: '#35312A',
            edgeLabelBackground: '#201E1A',
          }
        : {
            darkMode: false,
            background: '#FFFEFA',
            primaryColor: '#F6F3EC',
            primaryTextColor: '#1C1A17',
            primaryBorderColor: '#C5BDA9',
            secondaryColor: '#DCE5DF',
            tertiaryColor: '#EFE1C4',
            lineColor: '#2A5568',
            textColor: '#1C1A17',
            mainBkg: '#FAF8F3',
            nodeBorder: '#C5BDA9',
            clusterBkg: '#F6F3EC',
            clusterBorder: '#DDD7C8',
            edgeLabelBackground: '#FFFEFA',
          },
    };
  }

  async function renderMermaidDiagrams() {
    const nodes = Array.from(document.querySelectorAll('.ib-mermaid[data-mermaid-src]'));
    if (!nodes.length || !window.mermaid) return;
    window.mermaid.initialize(mermaidThemeConfig(getTheme() === 'night'));
    let seq = 0;
    for (const el of nodes) {
      const src = el.getAttribute('data-mermaid-src') || '';
      if (!src.trim()) continue;
      seq += 1;
      try {
        const id = `ib-mmd-${Date.now()}-${seq}`;
        const rendered = await window.mermaid.render(id, src);
        el.innerHTML = rendered.svg;
      } catch {
        // Keep clean readable code fallback on malformed diagram syntax
      }
    }
  }

  const hasMermaid = document.querySelector('.ib-mermaid[data-mermaid-src]');
  if (hasMermaid) {
    const s = document.createElement('script');
    s.src = '/assets/mermaid.min.js';
    s.defer = true;
    s.onload = () => {
      window.__IB_MERMAID_READY__ = true;
      renderMermaidDiagrams();
    };
    document.head.appendChild(s);
  }

  // ---- Shared Index Loader (Cached) ----
  let cachedIndexPromise = null;
  function loadPortalIndex() {
    if (!cachedIndexPromise) {
      cachedIndexPromise = fetch('/data/questions-index.json')
        .then((r) => (r.ok ? r.json() : Promise.reject(new Error('HTTP ' + r.status))))
        .catch(() => ({ questions: [], docs: [] }));
    }
    return cachedIndexPromise;
  }

  function escHtml(s) {
    return String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  const QTYPE_LABEL = {
    open: '问答题',
    behavioral: '行为/复盘',
    coding: '编程手撕',
    code: '编程手撕',
    mcq: '单选题',
    multi_choice: '多选题',
    fill_blank: '填空题',
    spot_bug: '故障挑错',
    case_proposal: '商业案例',
  };

  // ---- /questions/ Interactive 979-Question Hall ----
  const hallRoot = document.getElementById('ib-questions-hall');
  if (hallRoot) {
    const params = new URLSearchParams(window.location.search);
    const state = {
      pillar: params.get('pillar') || 'all',
      collection: params.get('collection') || 'all',
      qtype: params.get('qtype') || 'all',
      diff: params.get('diff') || 'all',
      mastery: params.get('mastery') || 'all',
      q: params.get('q') || '',
      page: Math.max(1, parseInt(params.get('page') || '1', 10) || 1),
    };

    const listEl = document.getElementById('ib-hall-list');
    const countEl = document.getElementById('ib-hall-count');
    const pageInfoEl = document.getElementById('ib-hall-page-info');
    const prevBtn = document.getElementById('ib-hall-prev');
    const nextBtn = document.getElementById('ib-hall-next');
    const searchInput = document.getElementById('ib-hall-search');
    const qtypeSel = document.getElementById('ib-hall-qtype');
    const diffSel = document.getElementById('ib-hall-diff');
    const masteryBtn = document.getElementById('ib-hall-unmastered');

    if (searchInput) searchInput.value = state.q;
    if (qtypeSel) qtypeSel.value = state.qtype;
    if (diffSel) diffSel.value = state.diff;

    let allQuestions = [];

    function syncUrl() {
      const p = new URLSearchParams();
      if (state.pillar !== 'all') p.set('pillar', state.pillar);
      if (state.collection !== 'all') p.set('collection', state.collection);
      if (state.qtype !== 'all') p.set('qtype', state.qtype);
      if (state.diff !== 'all') p.set('diff', state.diff);
      if (state.mastery !== 'all') p.set('mastery', state.mastery);
      if (state.q.trim()) p.set('q', state.q.trim());
      if (state.page > 1) p.set('page', String(state.page));
      const qs = p.toString();
      const nextUrl = window.location.pathname + (qs ? '?' + qs : '');
      window.history.replaceState(null, '', nextUrl);
    }

    function renderHall() {
      const m = loadMastery();
      const qLower = state.q.trim().toLowerCase();

      const filtered = allQuestions.filter((item) => {
        if (state.pillar !== 'all' && item.t !== state.pillar) return false;
        if (state.collection !== 'all' && !(item.col || []).includes(state.collection)) return false;
        if (state.qtype !== 'all') {
          if (state.qtype === 'coding') {
            if (item.qt !== 'coding' && item.qt !== 'code') return false;
          } else if (state.qtype === 'interactive') {
            if (!['mcq', 'multi_choice', 'fill_blank', 'spot_bug'].includes(item.qt)) return false;
          } else if (item.qt !== state.qtype) {
            return false;
          }
        }
        if (state.diff !== 'all' && String(item.d) !== state.diff) return false;
        const st = m[item.s] || 'unseen';
        if (state.mastery === 'unmastered' && st === 'mastered') return false;
        if (state.mastery === 'retry' && st !== 'retry') return false;
        if (qLower) {
          const hay = `${item.c} ${item.h} ${item.t} ${item.co || ''} ${(item.tg || []).join(' ')}`.toLowerCase();
          if (!hay.includes(qLower)) return false;
        }
        return true;
      });

      const totalPages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
      if (state.page > totalPages) state.page = totalPages;
      const start = (state.page - 1) * PAGE_SIZE;
      const slice = filtered.slice(start, start + PAGE_SIZE);

      // Update active states
      document.querySelectorAll('[data-pillar-filter]').forEach((el) => {
        el.classList.toggle('is-active', el.getAttribute('data-pillar-filter') === state.pillar);
      });
      document.querySelectorAll('[data-collection-filter]').forEach((el) => {
        el.classList.toggle('is-active', el.getAttribute('data-collection-filter') === state.collection);
      });
      if (masteryBtn) {
        masteryBtn.classList.toggle('is-active', state.mastery === 'unmastered');
      }

      if (countEl) {
        const end = Math.min(filtered.length, start + slice.length);
        countEl.textContent = filtered.length
          ? `显示第 ${start + 1}–${end} 题，共 ${filtered.length} 题`
          : '当前筛选下暂无匹配题目';
      }
      if (pageInfoEl) pageInfoEl.textContent = `${state.page} / ${totalPages}`;
      if (prevBtn) prevBtn.disabled = state.page <= 1;
      if (nextBtn) nextBtn.disabled = state.page >= totalPages;

      if (!listEl) return;
      if (!slice.length) {
        listEl.innerHTML =
          '<div style="padding:36px 16px;text-align:center;color:var(--text-muted)">没有匹配当前条件的题目。<button type="button" class="ctrl-btn secondary" id="ib-clear-filters" style="margin-left:10px">重置全部筛选</button></div>';
        const clr = document.getElementById('ib-clear-filters');
        if (clr) {
          clr.addEventListener('click', () => {
            state.pillar = 'all';
            state.collection = 'all';
            state.qtype = 'all';
            state.diff = 'all';
            state.mastery = 'all';
            state.q = '';
            state.page = 1;
            if (searchInput) searchInput.value = '';
            if (qtypeSel) qtypeSel.value = 'all';
            if (diffSel) diffSel.value = 'all';
            syncUrl();
            renderHall();
          });
        }
        return;
      }

      const html = slice
        .map((item) => {
          const st = m[item.s] || 'unseen';
          const statusHtml =
            st === 'mastered'
              ? '<span class="q-status is-mastered">已掌握</span>'
              : st === 'retry'
                ? '<span class="q-status is-retry">待复测</span>'
                : '<span class="q-status">未自测</span>';
          const badge = (item.col || []).includes('core100')
            ? '<span class="q-tag">核心 100</span>'
            : (item.col || []).includes('interactive')
              ? '<span class="q-tag">互动判分</span>'
              : (item.col || []).includes('coding')
                ? '<span class="q-tag">手撕专项</span>'
                : '';
          const metaParts = [
            item.t,
            QTYPE_LABEL[item.qt] || item.qt,
            `L${item.d}`,
          ];
          if (item.co) metaParts.push(item.co);
          if (item.w) metaParts.push(`${(item.w / 1000).toFixed(1)}k 字精讲`);
          return `<a class="q-row" href="/questions/${encodeURIComponent(item.s)}/">
            <span class="q-code">${escHtml(item.c)}</span>
            <span class="q-main">
              <div class="q-title">${escHtml(item.h)}</div>
              <div class="q-meta">${escHtml(metaParts.join(' · '))}</div>
            </span>
            <span class="q-right">${badge}${statusHtml}<span class="q-arrow" aria-hidden="true">→</span></span>
          </a>`;
        })
        .join('');
      listEl.innerHTML = html;
      syncUrl();
    }

    document.querySelectorAll('[data-pillar-filter]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.pillar = btn.getAttribute('data-pillar-filter') || 'all';
        state.page = 1;
        renderHall();
      });
    });
    document.querySelectorAll('[data-collection-filter]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const nextCol = btn.getAttribute('data-collection-filter') || 'all';
        state.collection = state.collection === nextCol ? 'all' : nextCol;
        state.page = 1;
        renderHall();
      });
    });
    if (searchInput) {
      let timer = null;
      searchInput.addEventListener('input', () => {
        clearTimeout(timer);
        timer = setTimeout(() => {
          state.q = searchInput.value;
          state.page = 1;
          renderHall();
        }, 120);
      });
    }
    if (qtypeSel) {
      qtypeSel.addEventListener('change', () => {
        state.qtype = qtypeSel.value;
        state.page = 1;
        renderHall();
      });
    }
    if (diffSel) {
      diffSel.addEventListener('change', () => {
        state.diff = diffSel.value;
        state.page = 1;
        renderHall();
      });
    }
    if (masteryBtn) {
      masteryBtn.addEventListener('click', () => {
        state.mastery = state.mastery === 'unmastered' ? 'all' : 'unmastered';
        state.page = 1;
        renderHall();
      });
    }
    if (prevBtn) {
      prevBtn.addEventListener('click', () => {
        if (state.page > 1) {
          state.page -= 1;
          renderHall();
          window.scrollTo({ top: 0, behavior: 'smooth' });
        }
      });
    }
    if (nextBtn) {
      nextBtn.addEventListener('click', () => {
        state.page += 1;
        renderHall();
        window.scrollTo({ top: 0, behavior: 'smooth' });
      });
    }

    loadPortalIndex().then((idx) => {
      allQuestions = idx.questions || [];
      renderHall();
    });
  }

  // ---- Single-Question Detail Interactions ----
  const detailRoot = document.getElementById('ib-question-detail');
  if (detailRoot) {
    const slug = detailRoot.getAttribute('data-slug') || '';
    const veilBox = document.getElementById('ib-veil-box');
    const veilBtn = document.getElementById('ib-veil-toggle');
    const veilOverlayBtn = document.getElementById('ib-veil-overlay-btn');

    function toggleVeil(forceUnmask) {
      if (!veilBox) return;
      const nextMasked = forceUnmask ? false : !veilBox.classList.contains('is-masked');
      veilBox.classList.toggle('is-masked', nextMasked);
      if (veilBtn) veilBtn.textContent = nextMasked ? '揭开参考骨架' : '盖上遮罩重测';
    }
    if (veilBtn) veilBtn.addEventListener('click', () => toggleVeil(false));
    if (veilOverlayBtn) veilOverlayBtn.addEventListener('click', () => toggleVeil(true));

    const statusBadge = document.getElementById('ib-detail-mastery-status');
    function paintDetailMastery() {
      const st = loadMastery()[slug] || 'unseen';
      document.querySelectorAll('[data-mark-mastery]').forEach((b) => {
        b.classList.toggle('is-active', b.getAttribute('data-mark-mastery') === st);
      });
      if (statusBadge) {
        statusBadge.className = st === 'mastered' ? 'q-status is-mastered' : st === 'retry' ? 'q-status is-retry' : 'q-status';
        statusBadge.textContent = st === 'mastered' ? '本机已掌握' : st === 'retry' ? '已标记待复测' : '未自测';
      }
      refreshMasteryCounters();
    }
    document.querySelectorAll('[data-mark-mastery]').forEach((b) => {
      b.addEventListener('click', () => {
        const val = b.getAttribute('data-mark-mastery');
        const map = loadMastery();
        if (map[slug] === val) delete map[slug];
        else map[slug] = val;
        saveMastery(map);
        paintDetailMastery();
      });
    });
    paintDetailMastery();

    // Single-question Markdown export
    const dlMdBtn = document.getElementById('ib-download-single-md');
    const mdRawEl = document.getElementById('ib-question-md-raw');
    if (dlMdBtn && mdRawEl) {
      dlMdBtn.addEventListener('click', () => {
        const md = JSON.parse(mdRawEl.textContent || '""');
        const blob = new Blob([md], { type: 'text/markdown;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = `${slug || 'question'}.md`;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      });
    }

    // Objective Interactive Quiz Grader (MCQ / Multi-Choice / Spot-Bug / Fill-Blank)
    const quizEl = document.getElementById('ib-interactive-quiz');
    const quizDataEl = document.getElementById('ib-quiz-data');
    if (quizEl && quizDataEl) {
      const qd = JSON.parse(quizDataEl.textContent || '{}');
      const selected = new Set();
      const optBtns = Array.from(quizEl.querySelectorAll('[data-opt-idx]'));
      const submitBtn = document.getElementById('ib-quiz-submit');
      const fbEl = document.getElementById('ib-quiz-feedback');

      optBtns.forEach((btn) => {
        btn.addEventListener('click', () => {
          const idx = Number(btn.getAttribute('data-opt-idx'));
          if (qd.qtype === 'multi_choice') {
            if (selected.has(idx)) selected.delete(idx);
            else selected.add(idx);
          } else {
            selected.clear();
            selected.add(idx);
          }
          optBtns.forEach((b) => {
            const bi = Number(b.getAttribute('data-opt-idx'));
            b.classList.remove('is-correct', 'is-wrong');
            b.classList.toggle('is-selected', selected.has(bi));
          });
        });
      });

      if (submitBtn) {
        submitBtn.addEventListener('click', () => {
          if (qd.qtype === 'fill_blank') {
            const inputs = Array.from(quizEl.querySelectorAll('[data-blank-idx]'));
            let allRight = true;
            const summary = [];
            inputs.forEach((inp) => {
              const bi = Number(inp.getAttribute('data-blank-idx'));
              const spec = (qd.blanks || [])[bi] || {};
              const val = (inp.value || '').trim().toLowerCase();
              const kws = (spec.accepted_keywords || []).map((k) => String(k).toLowerCase());
              const ok = Boolean(val) && kws.some((k) => val.includes(k) || k.includes(val));
              if (!ok) allRight = false;
              summary.push(`空 ${bi + 1} 参考：${(spec.accepted_keywords || []).slice(0, 3).join(' / ')}`);
            });
            if (fbEl) {
              fbEl.className = 'quiz-feedback ' + (allRight ? 'ok' : 'bad');
              fbEl.textContent = (allRight ? '全部命中核心概念。' : '部分空位未命中。') + summary.join('；');
            }
            toggleVeil(true);
            return;
          }

          if (!selected.size) {
            if (fbEl) {
              fbEl.className = 'quiz-feedback bad';
              fbEl.textContent = '请先勾选至少一个选项再核对答案。';
            }
            return;
          }
          const correctSet = new Set(
            qd.qtype === 'multi_choice'
              ? (qd.answer_indices || []).map(Number)
              : typeof qd.answer_index === 'number'
                ? [qd.answer_index]
                : []
          );
          const isExact = selected.size === correctSet.size && [...selected].every((x) => correctSet.has(x));
          optBtns.forEach((b) => {
            const bi = Number(b.getAttribute('data-opt-idx'));
            b.classList.remove('is-selected');
            if (correctSet.has(bi)) b.classList.add('is-correct');
            else if (selected.has(bi)) b.classList.add('is-wrong');
          });
          if (fbEl) {
            const letters = [...correctSet].sort((a, b) => a - b).map((i) => String.fromCharCode(65 + i)).join('、');
            fbEl.className = 'quiz-feedback ' + (isExact ? 'ok' : 'bad');
            fbEl.textContent = isExact
              ? `回答正确（标准答案：${letters}），已自动记录为已掌握。`
              : `与标准答案有出入（正确选项：${letters}），建议结合下方解析复盘并标为待复测。`;
          }
          const map = loadMastery();
          map[slug] = isExact ? 'mastered' : 'retry';
          saveMastery(map);
          paintDetailMastery();
          toggleVeil(true);
        });
      }
    }
  }

  // ---- Global Cmd+K Search Dialog ----
  const modal = document.getElementById('ib-cmdk-modal');
  const modalInput = document.getElementById('ib-cmdk-input');
  const modalResults = document.getElementById('ib-cmdk-results');

  function openCmdK() {
    if (!modal) return;
    modal.classList.add('is-open');
    if (modalInput) {
      modalInput.value = '';
      modalInput.focus();
    }
    renderCmdK('');
  }
  function closeCmdK() {
    if (modal) modal.classList.remove('is-open');
  }
  function renderCmdK(query) {
    if (!modalResults) return;
    loadPortalIndex().then((idx) => {
      const q = (query || '').trim().toLowerCase();
      const qs = idx.questions || [];
      const docs = idx.docs || [];
      const hits = [];
      for (const d of docs) {
        if (!q || `${d.title} ${d.desc}`.toLowerCase().includes(q)) {
          hits.push({ url: d.url, title: d.title, meta: `专栏 / 路线 · ${d.desc.slice(0, 60)}` });
        }
      }
      for (const item of qs) {
        if (!q || `${item.c} ${item.h} ${item.t} ${item.co || ''}`.toLowerCase().includes(q)) {
          hits.push({
            url: `/questions/${encodeURIComponent(item.s)}/`,
            title: `${item.c} · ${item.h}`,
            meta: `${item.t} · ${QTYPE_LABEL[item.qt] || item.qt} · L${item.d}${item.co ? ' · ' + item.co : ''}`,
          });
        }
        if (hits.length >= 24) break;
      }
      if (!hits.length) {
        modalResults.innerHTML = '<div style="padding:20px;text-align:center;color:var(--text-muted)">没有找到匹配题目或专栏</div>';
        return;
      }
      modalResults.innerHTML = hits
        .map(
          (h) =>
            `<a class="cmdk-item" href="${h.url}"><span class="cmdk-item-title">${escHtml(h.title)}</span><span class="cmdk-item-meta">${escHtml(h.meta)}</span></a>`
        )
        .join('');
    });
  }

  document.querySelectorAll('[data-open-cmdk]').forEach((btn) => btn.addEventListener('click', openCmdK));
  if (modal) {
    modal.addEventListener('click', (e) => {
      if (e.target === modal) closeCmdK();
    });
  }
  document.querySelectorAll('[data-close-cmdk]').forEach((btn) => btn.addEventListener('click', closeCmdK));
  if (modalInput) {
    modalInput.addEventListener('input', () => renderCmdK(modalInput.value));
  }
  document.addEventListener('keydown', (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
      e.preventDefault();
      if (modal && modal.classList.contains('is-open')) closeCmdK();
      else openCmdK();
    } else if (e.key === 'Escape') {
      closeCmdK();
    }
  });
})();
