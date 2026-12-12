import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, before, test } from 'node:test';
import { fileURLToPath } from 'node:url';

const site = 'https://agent-interview.icu';
const scratch = join(tmpdir(), 'interviewbuddy-portal-');
let dist;
before(() => {
  dist = mkdtempSync(scratch);
  execFileSync(process.execPath, [fileURLToPath(new URL('./build.mjs', import.meta.url))], {
    env: { ...process.env, PORTAL_DIST: dist },
    encoding: 'utf8',
  });
});
after(() => {
  assert.ok(dist.startsWith(scratch));
  rmSync(dist, { recursive: true, force: true });
});

const read = path => readFileSync(join(dist, path), 'utf8');
const fileForUrl = url => url.endsWith('/') ? url + 'index.html' : url;
const guide = '/guides/tool-retry-idempotency/';
const question = '/questions/q-1/';
const internalLinks = html => [...html.matchAll(/\bhref="(\/(?!\/)[^"#?]*)[^"]*"/g)].map(match => match[1]);

test('every canonical page has a static counterpart and resolvable internal links', () => {
  const sitemap = read('sitemap.xml');
  const paths = [...sitemap.matchAll(/<loc>([^<]+)<\/loc>/g)].map(match => new URL(match[1]).pathname);
  assert.equal(new Set(paths).size, paths.length);
  assert.match(read('robots.txt'), /Sitemap: https:\/\/agent-interview\.icu\/sitemap\.xml/);
  for (const page of ['/', '/paths/', '/guides/', '/questions/', '/labs/', '/about/', '/search/', guide, question]) {
    assert.ok(paths.includes(page), page);
    assert.ok(paths.includes('/en' + page), '/en' + page);
  }

  for (const path of paths) {
    const english = path.startsWith('/en/');
    const other = english ? path.slice(3) : '/en' + path;
    const html = read(fileForUrl(path));
    assert.ok(html.includes('lang="' + (english ? 'en' : 'zh-CN') + '" data-theme'), path);
    assert.ok(html.includes('class="language-switch" href="' + other + '"'), path);
    assert.ok(html.includes('rel="canonical" href="' + site + path + '"'), path);
    assert.ok(html.includes('rel="alternate" hreflang="' + (english ? 'zh-CN' : 'en') + '" href="' + site + other + '"'), path);
    for (const href of internalLinks(html)) {
      assert.ok(existsSync(join(dist, fileForUrl(href))), path + ' → ' + href);
      if (english) assert.ok(href === '/favicon.svg' || href === other || href.startsWith('/en/'), path + ' → ' + href);
    }
  }
  assert.match(read('/about/index/index.html'), /http-equiv="refresh" content="0; url=\/about\/"/);
  assert.match(read('/en/about/index/index.html'), /http-equiv="refresh" content="0; url=\/en\/about\/"/);
});

test('English metadata and navigation keep the original article and question text', () => {
  const chineseGuide = read(fileForUrl(guide));
  const englishGuide = read(fileForUrl('/en' + guide));
  assert.match(chineseGuide, /<title>工具调用失败重试的工程实践/);
  assert.match(englishGuide, /<p class="source-title" lang="zh-CN">工具调用失败重试的工程实践/);
  assert.match(englishGuide, /<title>Retrying failed tool calls in AI agents/);
  assert.match(englishGuide, /name="description" content="Make tool-call failures predictable/);
  assert.match(englishGuide, /On this page/);
  assert.match(englishGuide, /href="#一句话结论"/);
  assert.match(englishGuide, /id="一句话结论"/);
  assert.match(englishGuide, /href="\/en\/guides\/observability-for-agents\/"/);
  assert.match(englishGuide, /href="\/en\/guides\/">← Back to Technical guides/);

  const originalBody = html => html.split('<div lang="zh-CN">')[1].split('</div>')[0].replaceAll('href="/en/', 'href="/');
  assert.equal(originalBody(englishGuide), originalBody(chineseGuide));
  assert.match(read('/tool-call-safe-retry/index.html'), /<title>AI Agent 工具调用安全重试指南/);

  const chineseQuestion = read(fileForUrl(question));
  const englishQuestion = read(fileForUrl('/en' + question));
  assert.match(englishQuestion, /Interview question 1 · 设计日均100万查询的企业级RAG系统/);
  assert.match(englishQuestion, /RAG and context engineering/);
  assert.match(englishQuestion, /href="\/en\/questions\/">← Back to interview questions/);
  const answer = html => html.split('<div class="bank-answer" lang="zh-CN">')[1].split('\n      <p style="margin-top:26px">')[0];
  assert.equal(answer(englishQuestion), answer(chineseQuestion));
});

test('both search indexes keep original terms and point to the matching locale', () => {
  const chinese = JSON.parse(read('/search.json'));
  const english = JSON.parse(read('/en/search.json'));
  assert.equal(english.length, chinese.length);
  const recall = english.find(row => row.u === '/en/guides/rag-recall-debug/');
  assert.equal(recall.t, 'Troubleshooting low recall in RAG');
  assert.match(recall.k, /RAG 召回率差怎么排查/);
  for (const [i, row] of english.entries()) {
    assert.equal(row.u, '/en' + chinese[i].u);
    assert.ok(existsSync(join(dist, fileForUrl(row.u))), row.u);
    assert.ok([row.t, row.k].join(' ').includes(chinese[i].t), chinese[i].t);
    if (row.c === 'questions') assert.equal(row.t, chinese[i].t);
  }
  assert.match(read('/search/index.html'), /action="\/search\/"/);
  assert.match(read('/en/search/index.html'), /action="\/en\/search\/"/);
  assert.match(read('/en/search/index.html'), /"index":"\/en\/search\.json"/);
});

test('v3.2 90/10 content-first question bank, bespoke notebook artwork, 2 natural funnel bridges, and zero 台式机 / AI-slop gates hold', () => {
  const home = read('/index.html');
  const enHome = read('/en/index.html');
  const questionsIndex = read('/questions/index.html');
  const antiFakeEssay = read('/guides/anti-fake-ai-eval/index.html');
  const enAntiFakeEssay = read('/en/guides/anti-fake-ai-eval/index.html');
  const q1Detail = read('/questions/q-1/index.html');
  const aboutPage = read('/about/index.html');

  // Dual-mode Warm Xuan-Paper & Pine-Soot palette + v3.2 monoline notebook doodle
  assert.match(home, /--bg-paper:\s*#F6F3EC/i);
  assert.match(home, /html\[data-theme="night"\][\s\S]*?--bg-paper:\s*#141311/i);
  assert.match(home, /class="paper-grain"/);
  assert.match(home, /data-cycle-theme/);
  assert.match(home, /class="hero-notebook-doodle"/);
  assert.match(home, /data-live-q-search/);
  assert.doesNotMatch(home, /prefers-color-scheme:\s*dark/);
  assert.match(enHome, /class="hero-notebook-doodle"/);
  assert.match(antiFakeEssay, /class="toc-rel"/);

  // De-advertised topbar & hero: quiet plain-text InterviewBuddy link, zero loud topbar primary CTA or .cp-cta banner
  assert.match(home, /class="quiet-funnel-link"[^>]*href="https:\/\/interview-buddy\.com\/\?from=portal_nav"/);
  assert.doesNotMatch(home, /<header[\s\S]*?class="btn primary/);
  assert.doesNotMatch(home, /<div class="cp-cta"/);
  assert.doesNotMatch(antiFakeEssay, /<div class="cp-cta"/);

  // All 4 topic filter buckets populated on homepage & questions index
  assert.equal([...home.matchAll(/class="swiss-row(?: is-open)?" data-qid="/g)].length, 64);
  assert.equal([...questionsIndex.matchAll(/class="swiss-row(?: is-open)?" data-qid="/g)].length, 64);
  assert.equal([...questionsIndex.matchAll(/class="rubric-sheet"/g)].length, 64);
  assert.ok([...home.matchAll(/data-cat="harness"/g)].length >= 20, 'home features harness questions');
  assert.ok([...home.matchAll(/data-cat="rag"/g)].length >= 15, 'home features rag questions');
  assert.ok([...home.matchAll(/data-cat="infer"/g)].length >= 5, 'home features infer questions');
  assert.ok([...home.matchAll(/data-cat="eval"/g)].length >= 4, 'home features eval questions');
  assert.ok([...home.matchAll(/data-cat="essays"/g)].length >= 4, 'home features companion essays & roadmap');

  // Anti-AI-Slop, terminology (zero 台式机 -> 本地电脑), and dead-link zero-tolerance across sampled & full pages
  assert.match(aboutPage, /本地电脑/);
  const sitemapPaths = [...read('sitemap.xml').matchAll(/<loc>([^<]+)<\/loc>/g)].map(m => new URL(m[1]).pathname);
  for (const p of sitemapPaths) {
    const html = read(fileForUrl(p));
    assert.doesNotMatch(html, /台式机/, `zero 台式机 allowed on ${p}`);
    assert.doesNotMatch(html, /#0f1218/i);
    assert.doesNotMatch(html, /#8b5cf6/i);
    assert.doesNotMatch(html, /<span class="logo">CP<\/span>/);
    assert.doesNotMatch(html, /[🗺📚📝⭐]/u);
    assert.doesNotMatch(html, /href="#\/glossary"/, `zero dead SPA glossary hashes on ${p}`);
    assert.doesNotMatch(html, /STAGE 0[123]|HUB 0\d|TIER [ABC]\b/);
  }

  for (let n = 1; n <= 64; n += 1) {
    assert.ok(existsSync(join(dist, `/questions/q-${n}/index.html`)), `q-${n}`);
    assert.ok(existsSync(join(dist, `/en/questions/q-${n}/index.html`)), `en/q-${n}`);
  }
  const stageJsonMatch = home.match(/window\.__IB_Q_STAGES__=(\{[^<]+\});/);
  assert.ok(stageJsonMatch, 'embedded 64-question stage map');
  assert.equal(Object.keys(JSON.parse(stageJsonMatch[1])).length, 64);

  // Only 2 Natural Funnel Bridges (+ quiet nav/footer credit):
  // 1) End-of-Answer Xuan-Paper Margin Note inside expanded answers & article footers
  // 2) Dismissible WeakQuestionsBookmark hidden by default until retryCount >= 3
  assert.match(antiFakeEssay, /data-cf-tab="gate"/);
  assert.match(antiFakeEssay, /data-cf-tab="trap"/);
  assert.match(enAntiFakeEssay, /Eliminating Fake-AI Templates/i);
  assert.match(home, /class="margin-funnel-note"[\s\S]*?https:\/\/interview-buddy\.com\/\?from=portal_q&amp;q=/);
  assert.match(q1Detail, /class="margin-funnel-note"[\s\S]*?https:\/\/interview-buddy\.com\/\?from=portal_q_detail&amp;q=/);
  assert.match(antiFakeEssay, /class="margin-funnel-note"[\s\S]*?https:\/\/interview-buddy\.com\/\?from=portal_doc/);
  assert.match(home, /id="weakQuestionsBookmark"[^>]*hidden/);
  assert.match(home, /retryCount < 3/);
  assert.match(home, /https:\/\/interview-buddy\.com\/\?from=portal_footer/);
});

