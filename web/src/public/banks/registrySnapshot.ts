// Auto-generated types & fallback loader for ib-bank/v1 registry snapshot.
// Full .ib-bank.json & Markdown archives are hosted statically on OSS (zero 2C2G bandwidth).
import snapshotData from './registrySnapshot.json' with { type: 'json' };

export interface BankRegistryTaxonomy {
  key: string;
  count: number;
}

export interface BankRegistrySample {
  short_code: string;
  slug: string;
  title: string;
  topic: string;
  qtype: string;
  difficulty: number;
  company: string | null;
  summary_one_liner: string;
  has_exhibit: boolean;
  exhibit_title: string | null;
}

export interface BankRegistryPack {
  slug: string;
  version: string;
  industry_key: string;
  industry_name_zh: string;
  industry_name_en: string;
  pack_id: string | null;
  title_zh: string;
  title_en: string;
  summary_zh: string;
  summary_en: string;
  license: string;
  author: string;
  portal_url: string | null;
  updated_at: string;
  question_count: number;
  content_sha256: string;
  taxonomy: BankRegistryTaxonomy[];
  featured: boolean;
  badge_zh: string;
  badge_en: string;
  qtype_counts: Record<string, number>;
  median_answer_chars: number;
  has_exhibit_count: number;
  sample_questions: BankRegistrySample[];
  json_bytes: number;
  gzip_bytes: number;
  markdown_zip_bytes: number;
  download_json_url: string;
  download_markdown_url: string;
}

export interface BankRegistryIndustry {
  key: string;
  name_zh: string;
  name_en: string;
  status: 'active' | 'community_open';
  pack_count: number;
  question_count: number;
}

export interface BankRegistryPayload {
  schema_version: string;
  generated_at: string;
  portal_origin: string;
  industries: BankRegistryIndustry[];
  packs: BankRegistryPack[];
}

export const BANK_REGISTRY_FALLBACK: BankRegistryPayload =
  snapshotData as unknown as BankRegistryPayload;
