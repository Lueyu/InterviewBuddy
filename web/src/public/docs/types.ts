export type DocGroupId =
  | 'getting-started'
  | 'core-loop'
  | 'cli-hosting'
  | 'security-faq';

export type DocSlug =
  | 'quickstart'
  | 'models-and-voice'
  | 'study-and-skills'
  | 'exams-and-dossier'
  | 'library-and-podcasts'
  | 'cli-edge'
  | 'selfhost-and-mcp'
  | 'privacy-and-faq'
  | 'observability-and-triage';

export type LegacyDocSlug = 'feynman-loop' | 'local-plugins' | 'selfhost-byok';

export interface LocalizedText {
  zh: string;
  en: string;
}

export type DocCardIconKey = 'compass' | 'briefcase' | 'mic' | 'terminal';

export interface DocPathCard {
  id: string;
  icon: DocCardIconKey;
  title: LocalizedText;
  summary: LocalizedText;
  to: string;
}

export interface DocStepItem {
  step: string;
  title: LocalizedText;
  routeTag?: LocalizedText;
  description: LocalizedText;
}

export interface DocTableBlock {
  headers: LocalizedText[];
  rows: LocalizedText[][];
}

export interface DocTrackView {
  id: 'ai-engineering' | 'management-consulting';
  label: LocalizedText;
  summary: LocalizedText;
  table?: DocTableBlock;
  bullets?: LocalizedText[];
  tip?: LocalizedText;
}

interface DocCommandSnippet {
  id: string;
  title: LocalizedText;
  npx?: string;
  uvx?: string;
  powershell: string;
  posix: string;
}

export interface DocStaticCodeBlock {
  label: string;
  code: string;
}

export type DocCalloutTone = 'note' | 'tip' | 'warn';

export interface DocCallout {
  tone: DocCalloutTone;
  title: LocalizedText;
  body: LocalizedText;
}

export interface DocFaqItem {
  id: string;
  question: LocalizedText;
  answer: LocalizedText;
  command?: string;
}

type DocDiagramId = 'edge-cloud-arch' | 'learning-loop';

interface DocSection {
  id: string;
  heading: LocalizedText;
  paragraphs: LocalizedText[];
  pathCards?: DocPathCard[];
  steps?: DocStepItem[];
  tracks?: DocTrackView[];
  bullets?: LocalizedText[];
  table?: DocTableBlock;
  diagram?: DocDiagramId;
  codeBlock?: DocStaticCodeBlock;
  command?: DocCommandSnippet;
  callout?: DocCallout;
  faqs?: DocFaqItem[];
  keywords?: string[];
}

export interface DocGroup {
  id: DocGroupId;
  label: LocalizedText;
}

export interface DocGuide {
  slug: DocSlug;
  groupId: DocGroupId;
  order: string;
  tab: LocalizedText;
  shortTitle: LocalizedText;
  title: LocalizedText;
  lead: LocalizedText;
  sections: DocSection[];
}

export interface DocSearchHit {
  slug: DocSlug;
  groupId: DocGroupId;
  groupLabel: string;
  sectionId: string;
  guideTitle: string;
  sectionHeading: string;
  snippet: string;
}
