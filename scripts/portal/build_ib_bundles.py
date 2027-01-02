#!/usr/bin/env python3
"""Build sanitized `ib-bank/v1` public bundles, Markdown archives, registry.json, and web snapshot.

Outputs:
1. `portal/dist/bundles/<slug>.ib-bank.json` (lossless portable packages hosted on OSS)
2. `portal/dist/bundles/<slug>-markdown.zip` (human-readable Obsidian/Notion archives)
3. `portal/dist/bundles/registry.json` (lightweight multi-industry catalog with 3 sample previews/pack)
4. `portal/.cache/ai-agent-full-979.ib-bank.json` (build input for `portal/build.mjs`)
5. `web/src/public/banks/registrySnapshot.ts` (tiny ~18 KB fallback snapshot bundled with frontend)
"""
from __future__ import annotations

import argparse
import gzip
import json
import pathlib
import sys
from collections import Counter
from datetime import datetime, timezone

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "server"))

from app.domains.bank.pack_bundle import (  # noqa: E402
    IB_BANK_SCHEMA_VERSION,
    BankPackMeta,
    BankQuestionItem,
    IbBankBundle,
    build_markdown_zip,
    build_taxonomy_buckets,
    compute_bundle_sha256,
    sanitize_question_record,
    scan_privacy_violations,
)

PORTAL_ORIGIN = "https://agent-interview.icu"

HIGH_FREQ_COMPANIES = frozenset({
    "字节跳动",
    "阿里巴巴",
    "阿里云",
    "淘天",
    "腾讯",
    "蚂蚁集团",
    "美团",
    "商汤科技",
    "英伟达",
    "小红书",
    "小米",
    "携程",
    "京东",
    "理想汽车",
    "月之暗面",
    "MiniMax",
    "阶跃星辰",
    "蝴蝶效应",
    "虾皮",
    "石头科技",
    "科大讯飞",
    "唯品会",
    "B站",
    "OpenAI",
    "Anthropic",
    "Google",
})


def _make_bundle(
    *,
    slug: str,
    version: str,
    industry_key: str,
    industry_name_zh: str,
    industry_name_en: str,
    pack_id: str | None,
    title_zh: str,
    title_en: str,
    summary_zh: str,
    summary_en: str,
    portal_url: str | None,
    questions: list[BankQuestionItem],
    featured: bool = False,
    badge_zh: str = "",
    badge_en: str = "",
) -> tuple[IbBankBundle, dict]:
    updated_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    meta = BankPackMeta(
        slug=slug,
        version=version,
        industry_key=industry_key,
        industry_name_zh=industry_name_zh,
        industry_name_en=industry_name_en,
        pack_id=pack_id,
        title_zh=title_zh,
        title_en=title_en,
        summary_zh=summary_zh,
        summary_en=summary_en,
        license="CC-BY-NC-SA-4.0",
        author="InterviewBuddy Curated",
        portal_url=portal_url,
        updated_at=updated_at,
        question_count=len(questions),
        content_sha256=compute_bundle_sha256(questions),
        taxonomy=build_taxonomy_buckets(questions, industry_key=industry_key),
    )
    bundle = IbBankBundle(schema_version=IB_BANK_SCHEMA_VERSION, pack=meta, questions=questions)

    qtype_counts = Counter(q.qtype for q in questions)
    ans_lens = sorted(len(q.answer_markdown) for q in questions)
    median_chars = ans_lens[len(ans_lens) // 2] if ans_lens else 0

    samples = []
    for q in questions[:3]:
        samples.append({
            "short_code": q.short_code,
            "slug": q.slug,
            "title": q.title,
            "topic": q.topic,
            "qtype": q.qtype,
            "difficulty": q.difficulty,
            "company": q.company,
            "summary_one_liner": q.summary_one_liner,
            "has_exhibit": bool(q.exhibit),
            "exhibit_title": (q.exhibit or {}).get("title") if q.exhibit else None,
        })

    extra_meta = {
        "featured": featured,
        "badge_zh": badge_zh,
        "badge_en": badge_en,
        "qtype_counts": dict(qtype_counts),
        "median_answer_chars": median_chars,
        "has_exhibit_count": sum(1 for q in questions if q.exhibit),
        "sample_questions": samples,
    }
    return bundle, extra_meta


def main() -> int:
    parser = argparse.ArgumentParser(description="Build ib-bank/v1 bundles & registry snapshot.")
    parser.add_argument("--raw-979", required=True, help="Path to raw exported 979-question JSON array")
    parser.add_argument(
        "--out-bundles",
        default=str(REPO_ROOT / "portal" / "dist" / "bundles"),
        help="Output directory for OSS bundles",
    )
    parser.add_argument(
        "--out-portal-cache",
        default=str(REPO_ROOT / "portal" / ".cache" / "ai-agent-full-979.ib-bank.json"),
        help="Output path for portal/build.mjs master input",
    )
    parser.add_argument(
        "--out-web-snapshot",
        default=str(REPO_ROOT / "web" / "src" / "public" / "banks" / "registrySnapshot.json"),
        help="Output path for lightweight frontend fallback snapshot",
    )
    parser.add_argument("--version", default="2026.12.31", help="Bundle release version")
    args = parser.parse_args()

    raw_items = json.loads(pathlib.Path(args.raw_979).read_text(encoding="utf-8"))
    if not isinstance(raw_items, list) or not raw_items:
        raise SystemExit("Raw 979 JSON must be a non-empty list")

    # 1. Sanitize all 979 AI Engineering questions
    ai_questions: list[BankQuestionItem] = []
    seen_slugs: set[str] = set()
    for idx, raw in enumerate(raw_items, start=1):
        item = sanitize_question_record(raw, industry_key="tech_ai", for_public=True, index=idx)
        base_slug = item.slug
        n = 2
        while item.slug in seen_slugs:
            item.slug = f"{base_slug}-{n}"
            n += 1
        seen_slugs.add(item.slug)
        ai_questions.append(item)

    # Hard privacy gate (fail-closed)
    violations = scan_privacy_violations(ai_questions)
    if violations:
        print("PRIVACY GATE FAILED:\n" + "\n".join(violations[:20]), file=sys.stderr)
        return 2

    # 2. Load Management Consulting starter bank
    mc_path = REPO_ROOT / "packs" / "management-consulting" / "starter_bank.json"
    mc_raw = json.loads(mc_path.read_text(encoding="utf-8"))
    mc_questions = [
        sanitize_question_record(
            {
                **q,
                "topic": (
                    "商业盈利与战略 Case"
                    if q.get("format") == "case_proposal"
                    else "商业量化与 Exhibit"
                    if q.get("exhibit")
                    else "咨询基本功与 PEI"
                ),
            },
            industry_key="management_consulting",
            for_public=True,
            index=i,
        )
        for i, q in enumerate(mc_raw.get("questions", []), start=1)
    ]
    mc_violations = scan_privacy_violations(mc_questions)
    if mc_violations:
        print("MC PRIVACY GATE FAILED:\n" + "\n".join(mc_violations[:20]), file=sys.stderr)
        return 2

    # 3. Auto-slice curated sub-packs from the 979 master set
    core_100 = [q for q in ai_questions if "核心100题" in q.tags]
    coding_bug = [q for q in ai_questions if q.qtype in {"coding", "code", "spot_bug"}]
    interactive_36 = [q for q in ai_questions if q.qtype in {"mcq", "multi_choice", "fill_blank", "spot_bug"}]
    bigtech_freq = [
        q
        for q in ai_questions
        if any(c in HIGH_FREQ_COMPANIES for c in q.companies)
    ]

    bundle_specs = [
        _make_bundle(
            slug="ai-agent-full-979",
            version=args.version,
            industry_key="tech_ai",
            industry_name_zh="AI 工程",
            industry_name_en="Tech & AI Engineering",
            pack_id="ai-engineering",
            title_zh=f"AI Agent 社招全景题库（全量 {len(ai_questions)} 题）",
            title_en=f"AI Agent Senior Interview Bank ({len(ai_questions)} Questions)",
            summary_zh=(
                "完整覆盖 9 大能力支柱与 8 种题型（问答 / 行为 / 手撕代码 / 客观互动自测），"
                "每题附深度原理图解、选型量化边界、Rubric 评分要点与参考工程案例。"
            ),
            summary_en=(
                "Complete 9-pillar, 8-format senior AI Agent engineering bank with architecture diagrams, "
                "quantitative trade-offs, scoring rubrics, and production case studies."
            ),
            portal_url=f"{PORTAL_ORIGIN}/questions/",
            questions=ai_questions,
            featured=True,
            badge_zh="官方旗舰全景包",
            badge_en="Flagship Complete Pack",
        ),
        _make_bundle(
            slug="ai-agent-core-100",
            version=args.version,
            industry_key="tech_ai",
            industry_name_zh="AI 工程",
            industry_name_en="Tech & AI Engineering",
            pack_id="ai-engineering",
            title_zh=f"核心高频 {len(core_100)} 题冲刺包",
            title_en=f"Core High-Frequency {len(core_100)} Sprint Pack",
            summary_zh="从 979 题主库按核心高频标签自动切片，覆盖 Agent / RAG / Harness / 评测高频必考，适合 2 周突击复盘。",
            summary_en="Auto-sliced top high-frequency AI Agent engineering questions for focused 2-week interview sprints.",
            portal_url=f"{PORTAL_ORIGIN}/questions/?collection=core100",
            questions=core_100,
            badge_zh="2 周冲刺推荐",
            badge_en="Sprint Pick",
        ),
        _make_bundle(
            slug="ai-agent-coding-debug-58",
            version=args.version,
            industry_key="tech_ai",
            industry_name_zh="AI 工程",
            industry_name_en="Tech & AI Engineering",
            pack_id="ai-engineering",
            title_zh=f"手撕代码与线上排错专项包（{len(coding_bug)} 题）",
            title_en=f"Agent Coding & Production Debug Pack ({len(coding_bug)} Questions)",
            summary_zh="汇总 ReAct 执行器、检索重排、限流熔断、状态机手撕与 8 道真实 Agent 故障挑错题。",
            summary_en="Hands-on coding implementations and real-world Agent loop spot-the-bug diagnostics.",
            portal_url=f"{PORTAL_ORIGIN}/questions/?collection=coding",
            questions=coding_bug,
            badge_zh="编码与排错",
            badge_en="Coding & Debug",
        ),
        _make_bundle(
            slug="ai-agent-interactive-36",
            version=args.version,
            industry_key="tech_ai",
            industry_name_zh="AI 工程",
            industry_name_en="Tech & AI Engineering",
            pack_id="ai-engineering",
            title_zh=f"Agent / RAG 客观互动自测包（{len(interactive_36)} 题）",
            title_en=f"Interactive Objective Self-Check Pack ({len(interactive_36)} Questions)",
            summary_zh="包含单选、多选、填空与代码挑错题，支持工作台自动判分与错题本闭环沉淀。",
            summary_en="Single-choice, multi-choice, fill-in-the-blank, and spot-bug drills with instant grading.",
            portal_url=f"{PORTAL_ORIGIN}/questions/?collection=interactive",
            questions=interactive_36,
            badge_zh="即时判分",
            badge_en="Auto-Graded",
        ),
        _make_bundle(
            slug="ai-agent-bigtech-real",
            version=args.version,
            industry_key="tech_ai",
            industry_name_zh="AI 工程",
            industry_name_en="Tech & AI Engineering",
            pack_id="ai-engineering",
            title_zh=f"大厂社招高频真题精选（{len(bigtech_freq)} 题）",
            title_en=f"Big-Tech Real Interview Selection ({len(bigtech_freq)} Questions)",
            summary_zh="已脱敏清洗的字节跳动、阿里巴巴、腾讯、商汤、英伟达、美团等一线大厂高频社招真题。",
            summary_en="Sanitized real-world senior interview questions from top AI & cloud engineering teams.",
            portal_url=f"{PORTAL_ORIGIN}/questions/?collection=bigtech",
            questions=bigtech_freq,
            badge_zh="一线大厂",
            badge_en="Big-Tech Real",
        ),
        _make_bundle(
            slug="management-consulting-case-pei",
            version=args.version,
            industry_key="management_consulting",
            industry_name_zh="管理咨询",
            industry_name_en="Management Consulting",
            pack_id="management-consulting",
            title_zh=f"管理咨询 MBB / Strategy Case & PEI 实战包（{len(mc_questions)} 题）",
            title_en=f"Management Consulting Case & PEI Pack ({len(mc_questions)} Questions)",
            summary_zh="覆盖 MECE 盈利诊断、市场测算 Sizing、Exhibit 商业图表解读与 PEI 领导力追问，附完整结构化评分要点。",
            summary_en="MECE profitability cases, market sizing, Exhibit tables, and PEI leadership drills with structured rubrics.",
            portal_url=None,
            questions=mc_questions,
            badge_zh="含 Exhibit 图表",
            badge_en="With Exhibits",
        ),
    ]

    out_bundles = pathlib.Path(args.out_bundles)
    out_bundles.mkdir(parents=True, exist_ok=True)
    cache_path = pathlib.Path(args.out_portal_cache)
    cache_path.parent.mkdir(parents=True, exist_ok=True)

    registry_entries = []
    for bundle, extra in bundle_specs:
        slug = bundle.pack.slug
        json_text = bundle.model_dump_json(indent=None)
        json_bytes = json_text.encode("utf-8")
        gz_bytes = gzip.compress(json_bytes, compresslevel=9)
        md_zip_bytes = build_markdown_zip(bundle)

        json_file = out_bundles / f"{slug}.ib-bank.json"
        zip_file = out_bundles / f"{slug}-markdown.zip"
        json_file.write_bytes(json_bytes)
        zip_file.write_bytes(md_zip_bytes)

        if slug == "ai-agent-full-979":
            cache_path.write_bytes(json_bytes)

        registry_entries.append({
            **bundle.pack.model_dump(),
            **extra,
            "json_bytes": len(json_bytes),
            "gzip_bytes": len(gz_bytes),
            "markdown_zip_bytes": len(md_zip_bytes),
            "download_json_url": f"{PORTAL_ORIGIN}/bundles/{slug}.ib-bank.json",
            "download_markdown_url": f"{PORTAL_ORIGIN}/bundles/{slug}-markdown.zip",
        })

    registry = {
        "schema_version": IB_BANK_SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "portal_origin": PORTAL_ORIGIN,
        "industries": [
            {
                "key": "tech_ai",
                "name_zh": "AI 工程",
                "name_en": "Tech & AI Engineering",
                "status": "active",
                "pack_count": sum(1 for e in registry_entries if e["industry_key"] == "tech_ai"),
                "question_count": len(ai_questions),
            },
            {
                "key": "management_consulting",
                "name_zh": "管理咨询",
                "name_en": "Management Consulting",
                "status": "active",
                "pack_count": sum(1 for e in registry_entries if e["industry_key"] == "management_consulting"),
                "question_count": len(mc_questions),
            },
            {
                "key": "backend_distributed",
                "name_zh": "后端与分布式",
                "name_en": "Backend & Distributed Systems",
                "status": "community_open",
                "pack_count": 0,
                "question_count": 0,
            },
            {
                "key": "product_strategy",
                "name_zh": "产品与商业",
                "name_en": "Product & Business",
                "status": "community_open",
                "pack_count": 0,
                "question_count": 0,
            },
            {
                "key": "finance_quant",
                "name_zh": "金融与量化",
                "name_en": "Finance & Quant",
                "status": "community_open",
                "pack_count": 0,
                "question_count": 0,
            },
        ],
        "packs": registry_entries,
    }

    reg_bytes = json.dumps(registry, ensure_ascii=False, indent=2).encode("utf-8")
    (out_bundles / "registry.json").write_bytes(reg_bytes)

    web_snap = pathlib.Path(args.out_web_snapshot)
    web_snap.parent.mkdir(parents=True, exist_ok=True)
    web_snap.write_bytes(reg_bytes)

    print(f"Built {len(registry_entries)} ib-bank/v1 bundles -> {out_bundles}")
    for e in registry_entries:
        print(
            f"  {e['slug']:32s} | {e['question_count']:4d} qs | "
            f"json={e['json_bytes']/1024:6.1f} KB (gz={e['gzip_bytes']/1024:5.1f} KB) | "
            f"md.zip={e['markdown_zip_bytes']/1024:6.1f} KB"
        )
    print(f"Registry snapshot -> {web_snap} ({len(reg_bytes)/1024:.1f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
