"""InterviewBuddy 种子数据脚本。

用法(在 server/ 目录): python -m app.seed

幂等: 已存在的数据跳过。
内容:
1. 8 个能力域 Skill + JobStandard v1.1(种子权重/目标等级 P6, PRD 表)
2. personal 工作空间 + 独立 owner, 无示例证据或任务
3. 161 道公开题(从 ../web/src/data/bank.json 迁移, topic→skill 映射)
4. 仅 --demo: 示例证据 / 记忆 / trace(全部显式标记 DEMO)
5. 仅 --demo: 为 demo 跑 Competency Engine + Learning Planner; 默认不修改 demo
"""
from __future__ import annotations

if __name__ == "__main__":
    from app.config import get_settings

    get_settings().require_secure_personal_startup()

import argparse
import asyncio
import json
import sys

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert

from app.db import SessionLocal, engine
from app.domains.bank.experienced_pack import has_only_curation_meta, install_pack
from app.domains.bank.tag_facets import LEGACY_BANK_TOPICS, PILLAR_SET, TOPIC_SKILL
from app.domains.study.answer_guides import update_published_references
from app.models import (
    Base,
    JobStandard,
    JobStandardTarget,
    Question,
    Skill,
)
from app.platform.workspace.seed_paths import BANK_PATH
from app.platform.workspace.setup import ensure_personal_workspace

# 目标级别 P6(阿里 P6): 对标「能独立承担系统设计」, backend/eval 门槛显著提高
SKILLS = [
    ("agent", "Agent 架构与规划", "ReAct / 计划分解 / 多智能体编排 / harness 设计", 18, 4.5),
    ("tools", "工具调用与 MCP", "Function calling / MCP 协议 / 工具选择与组合", 14, 4.0),
    ("memory", "状态管理与 Memory", "短期记忆 / 长期记忆 / 状态一致性 / 上下文压缩", 12, 4.0),
    ("rag", "RAG 与上下文工程", "检索增强 / 上下文窗口管理 / prompt 工程", 10, 4.0),
    ("eval", "Agent Evaluation", "评测设计 / 离线在线评估 / benchmark / 回归防护", 16, 5.0),
    ("backend", "后端与系统设计", "API 设计 / 并发 / 数据库 / 算法与复杂度", 12, 4.5),
    ("reliability", "可靠性与安全", "失败处理 / 重试 / 幻觉与注入防护 / 权限边界", 12, 4.0),
    ("deploy", "部署与可观测性", "部署 / 监控 / 日志 / 成本观测", 6, 3.5),
]

async def seed(*, include_demo: bool = False) -> None:
    del include_demo
    async with engine.begin() as conn, SessionLocal(bind=conn) as session:
        # Serialize bootstrap as well as pack installation on a fresh database.
        await conn.execute(text('SELECT pg_advisory_xact_lock(20261120, 1)'))
        await conn.run_sync(Base.metadata.create_all)
        personal = await ensure_personal_workspace(session)
        print(f"[seed] personal workspace ready: {personal.slug} (no sample evidence/tasks)")
        # ---------- 1) 能力域 + 岗位标准 ----------
        skills: dict[str, Skill] = {s.key: s for s in (await session.execute(select(Skill))).scalars().all()}
        created_skills = 0
        for key, name, desc, _w, _t in SKILLS:
            if key not in skills:
                s = Skill(key=key, name=name, description=desc, dimensions=["理论理解", "工程实践", "问题诊断", "表达沟通", "AI协作"])
                session.add(s)
                skills[key] = s
                created_skills += 1
        await session.flush()
        if created_skills:
            print(f"[seed] skills: {created_skills} created")

        standard = (
            await session.execute(select(JobStandard).where(JobStandard.is_seed.is_(True)))
        ).scalar_one_or_none()
        if standard is None:
            standard = JobStandard(
                role="AI Agent 应用开发工程师",
                level="P6",
                version="v1.1",
                jd_sample_count=3,
                is_seed=True,
            )
            session.add(standard)
            await session.flush()
            for key, _n, _d, weight, target in SKILLS:
                session.add(
                    JobStandardTarget(
                        standard_id=standard.id, skill_id=skills[key].id,
                        weight_pct=weight, target_level=target,
                    )
                )
            await session.flush()
            print("[seed] JobStandard v1.1 (seed) created with 8 targets")

        # ---------- 2) 161 道公开题 ----------
        if BANK_PATH.exists():
            bank = json.loads(BANK_PATH.read_text(encoding="utf-8"))
            codes = [q["id"] for q in bank["questions"]]
            existing_rows = {
                row.short_code: row
                for row in (await session.scalars(select(Question).where(Question.short_code.in_(codes)))).all()
            }
            missing = []
            upgraded_public = 0
            for q in bank["questions"]:
                skill_key = TOPIC_SKILL.get(q["topic"], "agent")
                tags = q.get("tags") or []
                existing = existing_rows.get(q["id"])
                if existing is not None:
                    # Idempotently upgrade unmodified legacy 8-code public rows to the 9-pillar tech-tutor taxonomy.
                    if (
                        existing.workspace_id is None
                        and existing.source_type == "PUBLIC_LICENSED"
                        and not existing.is_demo
                        and existing.canonical_question_id is None
                        and existing.qtype == "open"
                        and has_only_curation_meta(existing.generation_meta)
                        and existing.title == q["title"]
                        and existing.topic in LEGACY_BANK_TOPICS
                        and q["topic"] in PILLAR_SET
                    ):
                        existing.topic = q["topic"]
                        existing.tags = tags
                        existing.skill_id = skills[skill_key].id
                        if q.get("html"):
                            existing.answer_html = q["html"]
                        upgraded_public += 1
                    continue
                kw_tokens = (q.get("kw") or "").split()
                points = [
                    {"title": f"要点: {tag}", "keywords": [tag] + kw_tokens[:2]}
                    for tag in tags[:3]
                ] or [{"title": "要点: 核心概念", "keywords": kw_tokens[:3] or [q["title"][:6]]}]
                missing.append(
                    dict(
                        short_code=q["id"],
                        workspace_id=None,  # 公共题库
                        title=q["title"],
                        qtype="open",
                        topic=q["topic"],
                        skill_id=skills[skill_key].id,
                        difficulty=int(q.get("difficulty") or 3),
                        options=None,
                        answer_html=q.get("html") or "",
                        rubric={"points": points, "max_points": 5.0, "advice": "按要点覆盖度评分"},
                        company=q.get("company"),
                        source_type="PUBLIC_LICENSED",
                        tags=tags,
                        keywords=kw_tokens,
                        is_demo=False,
                    )
                )
            if missing:
                await session.execute(insert(Question).values(missing).on_conflict_do_nothing(index_elements=[Question.short_code]))
            if upgraded_public:
                print(f"[seed] public bank taxonomy upgraded: {upgraded_public} rows")

        created, existing, collisions = await install_pack(session, skills)
        await update_published_references(session)
        print(f"[seed] experienced bank: {created} created, {existing} already installed, {len(collisions)} collisions")
        for code in collisions:
            print(f"[seed] experienced bank short_code collision: {code!r} (existing row kept)")

        await session.commit()
        print("[seed] done (personal + shared bank).")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Initialize shared bank and clean personal workspace")
    parser.parse_args()
    asyncio.run(seed())
