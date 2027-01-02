import assert from 'node:assert/strict';
import { test } from 'node:test';
import { sanitizeNextPath } from '../src/interview/auth/AuthGate.tsx';
import { isZeroCostPublicRoute } from '../src/public/editorialTheme.ts';
import { BYO_AI_INDUSTRY_PRESETS, buildByoAiBankPrompt } from '../src/public/banks/byoAiPrompt.ts';
import { BANK_REGISTRY_FALLBACK } from '../src/public/banks/registrySnapshot.ts';

test('sanitizeNextPath blocks backslash, control-char, protocol-relative, and auth-loop redirects', () => {
  assert.equal(sanitizeNextPath('/banks?import=ai-agent-core-100#top'), '/banks?import=ai-agent-core-100#top');
  assert.equal(sanitizeNextPath('/library/questions?pack_drawer=import'), '/library/questions?pack_drawer=import');
  assert.equal(sanitizeNextPath('/\\evil.com'), '/chat');
  assert.equal(sanitizeNextPath('/\t/evil.com'), '/chat');
  assert.equal(sanitizeNextPath('/\n/evil.com'), '/chat');
  assert.equal(sanitizeNextPath('//evil.com/phish'), '/chat');
  assert.equal(sanitizeNextPath('https://evil.com'), '/chat');
  assert.equal(sanitizeNextPath('/login?next=/banks'), '/chat');
  assert.equal(sanitizeNextPath('/register'), '/chat');
});

test('/banks is a zero-cost public route (zero anonymous /api/v1/* calls)', () => {
  assert.equal(isZeroCostPublicRoute('/banks'), true);
  assert.equal(isZeroCostPublicRoute('/banks/ai-agent-full-979'), true);
  assert.equal(isZeroCostPublicRoute('/library/questions'), false);
});

test('BANK_REGISTRY_FALLBACK contains AI Engineering (979 + slices) and Management Consulting packs with valid OSS URLs', () => {
  assert.equal(BANK_REGISTRY_FALLBACK.schema_version, 'ib-bank/v1');
  assert.equal(BANK_REGISTRY_FALLBACK.packs.length, 6);
  const full = BANK_REGISTRY_FALLBACK.packs.find((p) => p.slug === 'ai-agent-full-979');
  assert.ok(full, 'ai-agent-full-979 must exist in fallback snapshot');
  assert.equal(full.question_count, 979);
  assert.equal(full.taxonomy.length, 9);
  assert.match(full.download_json_url, /^https:\/\/agent-interview\.icu\/bundles\/.+\.ib-bank\.json$/);
  assert.match(full.download_markdown_url, /^https:\/\/agent-interview\.icu\/bundles\/.+-markdown\.zip$/);

  const mc = BANK_REGISTRY_FALLBACK.packs.find((p) => p.industry_key === 'management_consulting');
  assert.ok(mc, 'management_consulting pack must exist');
  assert.ok(mc.question_count >= 14);
});

test('buildByoAiBankPrompt emits strict ib-bank/v1 prompt tailored to custom industry and count', () => {
  assert.ok(BYO_AI_INDUSTRY_PRESETS.length >= 5);
  const zhPrompt = buildByoAiBankPrompt({
    industryName: '新能源汽车三电研发',
    industryKey: 'ev_battery',
    targetRole: 'BMS 资深算法工程师',
    focusTopics: 'SOC 估算、热失控预警、均衡控制',
    questionCount: 25,
    practicalFormat: 'coding',
    english: false,
  });
  assert.match(zhPrompt, /ib-bank\/v1/);
  assert.match(zhPrompt, /新能源汽车三电研发/);
  assert.match(zhPrompt, /25 题/);
  assert.match(zhPrompt, /ev_battery-bank-25/);
  assert.match(zhPrompt, /rubric/);

  const enPrompt = buildByoAiBankPrompt({
    industryName: 'BioMed Clinical Trials',
    industryKey: 'biomed',
    targetRole: 'Clinical Trial Lead',
    focusTopics: 'Endpoints, Phase III stats',
    questionCount: 15,
    practicalFormat: 'case_proposal',
    english: true,
  });
  assert.match(enPrompt, /ib-bank\/v1/);
  assert.match(enPrompt, /BioMed Clinical Trials/);
  assert.match(enPrompt, /15/);
});
