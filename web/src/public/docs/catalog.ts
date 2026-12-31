import { CLI_AND_HOST_GUIDES } from './guides/cliAndHost';
import { CORE_LOOP_GUIDES } from './guides/coreLoop';
import { GETTING_STARTED_GUIDES } from './guides/gettingStarted';
import { OBSERVABILITY_AND_TRIAGE_GUIDES } from './guides/observabilityAndTriage';
import { PRIVACY_AND_FAQ_GUIDES } from './guides/privacyAndFaq';
import type {
  DocGroup,
  DocGroupId,
  DocGuide,
  DocSearchHit,
  DocSlug,
  LegacyDocSlug,
  LocalizedText,
} from './types';

export const DOC_GROUPS: ReadonlyArray<DocGroup> = [
  { id: 'getting-started', label: { zh: '上手指南', en: 'Getting Started' } },
  { id: 'core-loop', label: { zh: '核心训练闭环', en: 'Core Practice Loop' } },
  { id: 'cli-hosting', label: { zh: '本机联动与 CLI', en: 'Local Edge & CLI' } },
  { id: 'security-faq', label: { zh: '安全与排错', en: 'Security & FAQ' } },
];

export const DOC_GUIDES: ReadonlyArray<DocGuide> = [
  ...GETTING_STARTED_GUIDES,
  ...CORE_LOOP_GUIDES,
  ...CLI_AND_HOST_GUIDES,
  ...PRIVACY_AND_FAQ_GUIDES,
  ...OBSERVABILITY_AND_TRIAGE_GUIDES,
];

const LEGACY_DOC_SLUG_ALIASES: Readonly<Record<LegacyDocSlug, DocSlug>> = {
  'feynman-loop': 'study-and-skills',
  'local-plugins': 'privacy-and-faq',
  'selfhost-byok': 'selfhost-and-mcp',
};

const GROUP_BY_ID: ReadonlyMap<DocGroupId, DocGroup> = new Map(
  DOC_GROUPS.map((group) => [group.id, group]),
);

export function resolveDocSlug(rawSlug?: string): DocSlug {
  if (!rawSlug) return DOC_GUIDES[0].slug;
  const clean = rawSlug.trim().toLowerCase();
  if (clean in LEGACY_DOC_SLUG_ALIASES) {
    return LEGACY_DOC_SLUG_ALIASES[clean as LegacyDocSlug];
  }
  const direct = DOC_GUIDES.find((g) => g.slug === clean);
  return direct ? direct.slug : DOC_GUIDES[0].slug;
}

export function resolveDocGuide(rawSlug?: string): DocGuide {
  const canonical = resolveDocSlug(rawSlug);
  return DOC_GUIDES.find((g) => g.slug === canonical) ?? DOC_GUIDES[0];
}

export function getDocGroupLabel(groupId: DocGroupId, english: boolean): string {
  const group = GROUP_BY_ID.get(groupId);
  if (!group) return '';
  return english ? group.label.en : group.label.zh;
}

export function searchDocsCatalog(query: string, english: boolean): DocSearchHit[] {
  const pick = (t: LocalizedText) => (english ? t.en : t.zh);
  const q = query.trim().toLowerCase();
  const terms = q ? q.split(/\s+/).filter(Boolean) : [];
  const scored: Array<DocSearchHit & { score: number }> = [];

  for (const guide of DOC_GUIDES) {
    const guideTitle = pick(guide.shortTitle);
    const guideFullTitle = pick(guide.title);
    const groupLabel = getDocGroupLabel(guide.groupId, english);

    for (const sec of guide.sections) {
      const heading = pick(sec.heading);
      const body = sec.paragraphs.map(pick).join(' ');
      const cards = (sec.pathCards || []).map((c) => `${pick(c.title)} ${pick(c.summary)}`).join(' ');
      const steps = (sec.steps || [])
        .map((s) => `${pick(s.title)} ${s.routeTag ? pick(s.routeTag) : ''} ${pick(s.description)}`)
        .join(' ');
      const tracks = (sec.tracks || [])
        .map((tr) => {
          const tbl = tr.table ? [...tr.table.headers, ...tr.table.rows.flat()].map(pick).join(' ') : '';
          const bl = (tr.bullets || []).map(pick).join(' ');
          return `${pick(tr.label)} ${pick(tr.summary)} ${tbl} ${bl} ${tr.tip ? pick(tr.tip) : ''}`;
        })
        .join(' ');
      const bullets = (sec.bullets || []).map(pick).join(' ');
      const table = sec.table ? [...sec.table.headers, ...sec.table.rows.flat()].map(pick).join(' ') : '';
      const callout = sec.callout ? `${pick(sec.callout.title)} ${pick(sec.callout.body)}` : '';
      const cmd = sec.command
        ? `${pick(sec.command.title)} ${sec.command.npx || ''} ${sec.command.uvx || ''} ${sec.command.powershell} ${sec.command.posix}`
        : '';
      const code = sec.codeBlock ? `${sec.codeBlock.label} ${sec.codeBlock.code}` : '';
      const faqs = (sec.faqs || [])
        .map((f) => `${pick(f.question)} ${pick(f.answer)} ${f.command || ''}`)
        .join(' ');
      const kws = (sec.keywords || []).join(' ');

      const headingLower = `${guideTitle} ${guideFullTitle} ${heading}`.toLowerCase();
      const haystack = [
        groupLabel,
        guideTitle,
        guideFullTitle,
        heading,
        body,
        cards,
        steps,
        tracks,
        bullets,
        table,
        callout,
        cmd,
        code,
        faqs,
        kws,
      ]
        .join(' ')
        .toLowerCase();

      if (terms.length === 0 || terms.every((term) => haystack.includes(term))) {
        let score = 1;
        if (q) {
          if (headingLower.includes(q)) score += 10;
          if (kws.toLowerCase().includes(q)) score += 6;
          if (body.toLowerCase().includes(q)) score += 3;
          for (const term of terms) {
            if (headingLower.includes(term)) score += 4;
            if (kws.toLowerCase().includes(term)) score += 2;
          }
        }
        const rawSnippet = sec.paragraphs[0]
          ? pick(sec.paragraphs[0])
          : sec.callout
            ? pick(sec.callout.body)
            : pick(guide.lead);
        scored.push({
          slug: guide.slug,
          groupId: guide.groupId,
          groupLabel,
          sectionId: sec.id,
          guideTitle,
          sectionHeading: heading,
          snippet: rawSnippet.length > 96 ? `${rawSnippet.slice(0, 96)}…` : rawSnippet,
          score,
        });
      }
    }
  }

  if (q) {
    scored.sort((a, b) => b.score - a.score);
  }
  return scored.slice(0, 14).map(({ score: _score, ...hit }) => hit);
}
