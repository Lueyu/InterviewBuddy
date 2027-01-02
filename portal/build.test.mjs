import assert from 'node:assert/strict';
import { existsSync, readFileSync, statSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import test from 'node:test';

const __dirname = dirname(fileURLToPath(import.meta.url));
const DIST = process.env.PORTAL_DIST || join(__dirname, 'dist');

test('portal dist contains all 979 question pages, lightweight shell, and 64 legacy SEO redirects', () => {
  const indexPath = join(DIST, 'data', 'questions-index.json');
  assert.ok(existsSync(indexPath), 'data/questions-index.json must exist');
  const idx = JSON.parse(readFileSync(indexPath, 'utf8'));
  assert.equal(idx.total, 979, 'index total must be 979');
  assert.equal(idx.questions.length, 979, 'index questions length must be 979');

  // Lightweight hall & home pages (< 80 KB each, never 6-10 MB monolithic inline!)
  const homeBytes = statSync(join(DIST, 'index.html')).size;
  const hallBytes = statSync(join(DIST, 'questions', 'index.html')).size;
  assert.ok(homeBytes < 80_000, `index.html too large: ${homeBytes} bytes`);
  assert.ok(hallBytes < 80_000, `questions/index.html too large: ${hallBytes} bytes`);

  // Every single question has an independent SSG page
  for (const q of idx.questions) {
    const p = join(DIST, 'questions', q.s, 'index.html');
    assert.ok(existsSync(p), `Missing SSG page for ${q.c} (${q.s})`);
  }

  // Legacy q-1..q-64 redirects exist
  for (let i = 1; i <= 64; i += 1) {
    const p = join(DIST, 'questions', `q-${i}`, 'index.html');
    assert.ok(existsSync(p), `Missing legacy SEO redirect q-${i}`);
  }
});

test('sanitization hygiene holds across index and sample pages', () => {
  const rawIdx = readFileSync(join(DIST, 'data', 'questions-index.json'), 'utf8');
  assert.ok(!rawIdx.includes('小红书面经'), 'dirty company 小红书面经 must be sanitized');
  assert.ok(!rawIdx.includes('福报厂'), 'author bio clue 福报厂 must be sanitized');
  assert.ok(rawIdx.includes('小红书'), 'legitimate employer name 小红书 should remain');

  // Check Mermaid container and interactive quiz exist
  const xhs2 = readFileSync(join(DIST, 'questions', 'xhs-002', 'index.html'), 'utf8');
  assert.ok(xhs2.includes('ib-mermaid'), 'xhs-002 should render dual-theme mermaid container');
  assert.ok(xhs2.includes('ib-veil-box'), 'xhs-002 should render frosted self-test veil');

  const mcq = readFileSync(join(DIST, 'questions', 'sp-a0bd49cb9', 'index.html'), 'utf8');
  assert.ok(mcq.includes('ib-interactive-quiz'), 'sp-a0bd49cb9 should render interactive quiz widget');

  // Check OSS bundles exist alongside portal dist
  const regPath = join(DIST, 'bundles', 'registry.json');
  assert.ok(existsSync(regPath), 'bundles/registry.json must exist');
  const reg = JSON.parse(readFileSync(regPath, 'utf8'));
  assert.equal(reg.packs.length, 6, 'registry must contain 6 packs (5 AI + 1 Consulting)');
});
