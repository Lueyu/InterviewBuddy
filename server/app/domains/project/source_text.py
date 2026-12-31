"""HTML extraction, auth-wall/anti-bot detection, multi-project resume splitting, and LLM synthesis."""
from __future__ import annotations

import hashlib
import html
import json
import logging
import re
from typing import Any

import httpx

logger = logging.getLogger(__name__)

MAX_MULTI_PROJECTS = 6
_AUTH_URL_RE = re.compile(r"/(?:authwall|login|signin|sign-in|passport|uas/login|user/login|verify|captcha)\b", re.I)
_AUTH_BODY_RE = re.compile(
    r"(__zp_stoken__|authwall|sign\s+in\s+to\s+view|join\s+linkedin|扫码登录|请先登录|登录查看|安全验证|人机验证|verify\s+you\s+are\s+human|access\s+denied|cf-browser-verification)",
    re.I,
)
_PROJ_HEADER_RE = re.compile(
    r"(?m)^(?:"
    r"\s*#{1,3}\s+(?P<md>[^\n]{2,90})"
    r"|\s*(?:项目(?:名称)?[ \t]*[：:]|项目\s*[一二三四五六七八九十\d]+[：:、.\s]+)(?P<cn>[^\n]{2,90})"
    r"|\s*(?:\d{1,2}[.、)）]\s+)(?P<num>[^\n]{4,90})"
    r"|\s*(?:Project\s*\d*[：:.\-\s]+)(?P<en>[^\n]{2,90})"
    r")$"
)
_SECTION_NOISE_RE = re.compile(
    r"^(?:项目经历|工作经历|教育背景|个人简介|专业技能|自我评价|获奖情况|projects?|experience|education|skills?)$",
    re.I,
)


def extract_structured_html(raw_html: str) -> tuple[str, str]:
    """Extract clean title + main structured text (JSON-LD, OpenGraph, <article>/<main>, body)."""
    if not raw_html:
        return "", ""
    raw_html = re.sub(r"<!--[\s\S]*?-->|<!\[CDATA\[[\s\S]*?\]\]>", " ", raw_html)
    title_m = re.search(r"(?is)<title[^>]*>(.*?)</title>", raw_html)
    og_title_m = re.search(r'(?is)<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']', raw_html)
    og_desc_m = re.search(r'(?is)<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']+)["\']', raw_html)
    meta_desc_m = re.search(r'(?is)<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)["\']', raw_html)

    title = html.unescape((og_title_m.group(1) if og_title_m else (title_m.group(1) if title_m else ""))).strip()
    title = re.sub(r"\s+", " ", title)[:120]

    parts: list[str] = []
    if title:
        parts.append(f"# {title}")
    for m in (og_desc_m, meta_desc_m):
        if m:
            d = html.unescape(m.group(1)).strip()
            if d and d not in parts:
                parts.append(d)

    for ld_m in re.finditer(r'(?is)<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', raw_html):
        try:
            ld = json.loads(ld_m.group(1).strip())
            items = ld if isinstance(ld, list) else [ld]
            for obj in items[:4]:
                if not isinstance(obj, dict):
                    continue
                for k in ("name", "headline", "jobTitle", "description", "skills"):
                    v = obj.get(k)
                    if isinstance(v, str) and v.strip():
                        parts.append(v.strip()[:1200])
                    elif isinstance(v, list):
                        parts.append(", ".join(str(x) for x in v[:12]))
        except Exception:
            continue

    cleaned = re.sub(r"(?is)<(script|style|noscript|svg|nav|footer|header)[^>]*>.*?</\1>", " ", raw_html)
    main_m = re.search(r"(?is)<(?:article|main)[^>]*>(.*?)</(?:article|main)>", cleaned)
    focus = main_m.group(1) if main_m and len(main_m.group(1)) > 160 else cleaned
    body = html.unescape(re.sub(r"(?is)<[^>]+>", "\n", focus))
    body = re.sub(r"[ \t]+", " ", body)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    if body:
        parts.append(body)
    return title, "\n\n".join(parts).strip()[:24000]


def detect_blocked_page(
    status_code: int,
    final_url: str,
    raw_body: str,
    extracted_text: str,
    provider: str,
) -> tuple[str | None, str]:
    """Detect login walls, HTTP 999 / 403 / 401, WAF anti-bot shells, and 404s honestly."""
    from app.domains.project.source_ingest import PLATFORM_META

    label = PLATFORM_META.get(provider, PLATFORM_META["portfolio"])["label_zh"]
    if status_code == 999:
        return "anti_bot_blocked", f"{label} 返回 HTTP 999（反爬/登录拦截），无法直接联网抓取正文。"
    if status_code in (401, 403):
        return "auth_required", f"{label} 返回 HTTP {status_code}（需要登录或访问受限）。"
    if status_code == 429:
        return "anti_bot_blocked", f"{label} 触发访问限流（HTTP 429）。"
    if status_code == 404:
        return "not_found", f"{label} 页面不存在（HTTP 404）。"
    if _AUTH_URL_RE.search(final_url or ""):
        return "auth_required", f"{label} 重定向至登录/验证页，未返回公开项目正文。"
    body_probe = f"{raw_body[:4000]}\n{extracted_text[:1000]}"
    if _AUTH_BODY_RE.search(body_probe) and len(extracted_text.strip()) < 900:
        kind = "anti_bot_blocked" if re.search(r"__zp_stoken__|captcha|安全验证|人机验证|cf-browser", body_probe, re.I) else "auth_required"
        return kind, f"{label} 页面触发了登录墙或安全验证，未返回公开项目内容。"
    if len(extracted_text.strip()) < 60:
        return "fetch_failed", f"{label} 页面未提取到有效正文（可能为纯客户端登录态渲染）。"
    return None, ""


def _failed_bundle(parsed: dict[str, Any], fetch_status: str, warning: str) -> dict[str, Any]:
    from app.domains.project.source_ingest import PLATFORM_META

    meta = PLATFORM_META.get(parsed["provider"], PLATFORM_META["portfolio"])
    return {
        "fetch_status": fetch_status,
        "fetch_mode": "fallback_offline",
        "text": "",
        "file_tree": [],
        "stack_hints": [],
        "name_hint": parsed["repo"] or parsed["owner"] or meta["label_zh"],
        "default_branch": parsed.get("branch") or "",
        "extra_meta": {},
        "fetch_warning": warning,
        "platform_guidance": meta["guidance_zh"],
        "fallback_actions": list(meta["fallback_actions"]),
        "needs_manual_supplement": True,
    }


async def _fetch_webpage_bundle(parsed: dict[str, Any], *, transport: httpx.AsyncBaseTransport | None = None) -> dict[str, Any]:
    from app.domains.project import source_ingest as _si

    out = await _si.safe_fetch_external_url(parsed["url"], transport=transport)
    if out.error_kind == "ssrf_blocked":
        raise ValueError(f"Blocked external URL: {out.error_detail}")
    if out.status_code == 0 and not out.ok:
        return _failed_bundle(parsed, "fetch_failed", f"无法连接 {parsed['platform_label']}（{out.error_kind}）。")
    is_html = "html" in out.content_type or "<html" in out.body[:500].lower() or "<!doctype" in out.body[:500].lower()
    title, extracted = extract_structured_html(out.body) if is_html else ("", out.body[:24000])
    blocked_status, blocked_msg = detect_blocked_page(out.status_code, out.final_url, out.body, extracted, parsed["provider"])
    if blocked_status is not None:
        return _failed_bundle(parsed, blocked_status, blocked_msg)
    return {
        "fetch_status": "live", "fetch_mode": "live", "text": extracted,
        "file_tree": [], "stack_hints": [], "name_hint": title or parsed["owner"] or parsed["host"],
        "default_branch": "", "extra_meta": {"final_url": out.final_url},
        "fetch_warning": "", "platform_guidance": "", "fallback_actions": [], "needs_manual_supplement": False,
    }


def _clean_project_heading(raw: str) -> str:
    cleaned = re.sub(r"[（(]\s*(?:19|20)\d{2}[^)）]{0,30}[)）]", "", raw)
    cleaned = re.sub(r"\s*(?:19|20)\d{2}[./-]\d{1,2}\s*[-~—至]+\s*(?:(?:19|20)\d{2}[./-]\d{1,2}|至今|present|now)\s*", "", cleaned, flags=re.I)
    cleaned = re.sub(r"[`*#]", "", cleaned).strip(" ：:|-—•")
    return cleaned[:120]


def _split_project_blocks(raw_text: str) -> list[tuple[str, str]]:
    text = (raw_text or "").strip()
    if not text:
        return []
    matches = []
    for m in _PROJ_HEADER_RE.finditer(text):
        title = _clean_project_heading(m.group("md") or m.group("cn") or m.group("num") or m.group("en") or "")
        if not title or len(title) < 2 or _SECTION_NOISE_RE.match(title):
            continue
        if re.match(r"^(?:角色|职责|核心职责|项目背景|背景|技术栈|项目成果|成果|难点|亮点|方案|role|tech|stack|result)[：:]", title, re.I):
            continue
        matches.append((m.start(), m.end(), title))
    if len(matches) < 2:
        return [(matches[0][2] if matches else "", text)]
    blocks: list[tuple[str, str]] = []
    for idx, (start, _end, title) in enumerate(matches[:MAX_MULTI_PROJECTS]):
        nxt = matches[idx + 1][0] if idx + 1 < len(matches) else len(text)
        body = text[start:nxt].strip()
        if len(body) >= 35:
            blocks.append((title, body))
    return blocks if len(blocks) >= 2 else [("", text)]


def extract_projects_from_text(
    raw_text: str,
    *,
    source_platform: str = "pasted_text",
    role_hint: str | None = None,
    name_override: str | None = None,
    source_url: str | None = None,
    split_multiple: bool = True,
) -> list[dict[str, Any]]:
    """Extract 1..N structured project dossiers from pasted text or uploaded resume text."""
    from app.domains.project.ephemeral_scanner import _distill_dossier
    from app.domains.project.source_ingest import PLATFORM_META

    clean_text = (raw_text or "").replace("\r\n", "\n").strip()
    if len(clean_text) < 20:
        raise ValueError("请提供至少 20 字的项目或简历描述文本")

    platform = source_platform if source_platform in PLATFORM_META else "pasted_text"
    meta = PLATFORM_META[platform]
    blocks = _split_project_blocks(clean_text) if (split_multiple and not (name_override or "").strip()) else [((name_override or "").strip(), clean_text)]

    dossiers: list[dict[str, Any]] = []
    for idx, (heading, body) in enumerate(blocks[:MAX_MULTI_PROJECTS]):
        inferred = heading or (name_override or "").strip()
        first, _, rest = body.partition("\n")
        header = _PROJ_HEADER_RE.fullmatch(first.strip())
        if not inferred:
            if header:
                inferred = _clean_project_heading(next(value for value in header.groups() if value))
            elif rest.strip() and re.fullmatch(r"[\w .+#/-]{2,48}", first.strip()):
                inferred = _clean_project_heading(first)
        if not inferred or _SECTION_NOISE_RE.match(inferred) or inferred.isnumeric():
            inferred = f"{meta['label_zh']}项目 {idx + 1}" if len(blocks) > 1 else f"{meta['label_zh']}项目"
        role_m = re.search(r"^[ \t*•-]*(?:项目角色|角色|职位|担任|role)[ \t]*[：:][ \t]*([^\n]{2,60})", body, re.I | re.M)
        eff_role = role_m.group(1).strip() if role_m else ""
        dossier = _distill_dossier(
            name=inferred,
            text=rest if rest.strip() and (header or first.strip() == inferred) else body,
            file_tree=[],
            source_kind="text_import",
            file_kind=platform,
            role_hint=eff_role,
            extra={
                "provider": platform,
                "platform_label": meta["label_zh"],
                "category": meta["category"],
                "repo_url": source_url or "",
                "owner": "",
                "repo": "",
                "fetch_status": "live",
                "fetch_mode": "pasted_text",
                "fetch_warning": "",
                "platform_guidance": "",
                "fallback_actions": [],
                "needs_manual_supplement": False,
                "raw_excerpt": body[:6000],
                "text_sha256": hashlib.sha256(body.encode()).hexdigest(),
            },
        )
        dossiers.append(dossier)
    return dossiers


def format_json_resume_to_text(raw_json_text: str) -> str:
    """Convert JSON Resume (or LinkedIn-exported JSON) into clean project sections."""
    try:
        data = json.loads(raw_json_text)
    except Exception:
        return raw_json_text[:24000]
    if not isinstance(data, dict):
        return raw_json_text[:24000]
    sections: list[str] = []
    basics = data.get("basics") if isinstance(data.get("basics"), dict) else {}
    if basics.get("summary"):
        sections.append(f"个人简介：{basics['summary']}")
    proj_entries = data.get("projects") if isinstance(data.get("projects"), list) else []
    work_entries = data.get("work") if isinstance(data.get("work"), list) else []
    for idx, entry in enumerate([*proj_entries, *work_entries][:MAX_MULTI_PROJECTS], start=1):
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or entry.get("company") or entry.get("position") or f"Project {idx}").strip()
        lines = [f"## {name}"]
        if entry.get("position") or entry.get("role"):
            lines.append(f"角色：{entry.get('position') or entry.get('role')}")
        if entry.get("description") or entry.get("summary"):
            lines.append(str(entry.get("description") or entry.get("summary")).strip())
        if isinstance(entry.get("keywords"), list) and entry["keywords"]:
            lines.append("技术栈：" + ", ".join(str(k) for k in entry["keywords"][:12]))
        if isinstance(entry.get("highlights"), list):
            for h in entry["highlights"][:6]:
                if str(h).strip():
                    lines.append(f"- {str(h).strip()}")
        sections.append("\n".join(lines))
    return "\n\n".join(sections)[:24000] if sections else raw_json_text[:24000]


async def enrich_multi_projects_with_llm(
    raw_text: str,
    fallback_dossiers: list[dict[str, Any]],
    *,
    workspace_id: int | None = None,
    source_platform: str = "pasted_text",
    role_hint: str | None = None,
    source_url: str | None = None,
    split_multiple: bool = True,
) -> list[dict[str, Any]]:
    """Optionally split & synthesize 1..N projects via LLM; falls back deterministically."""
    from app.domains.project.ephemeral_scanner import _distill_dossier, enrich_dossier_with_llm
    from app.domains.project.source_ingest import PLATFORM_META

    excerpt = (raw_text or "").strip()[:12000]
    if len(excerpt) < 80:
        return fallback_dossiers
    if not split_multiple and len(fallback_dossiers) == 1:
        enriched = await enrich_dossier_with_llm(
            fallback_dossiers[0], excerpt, workspace_id=workspace_id, role_hint=role_hint
        )
        return [enriched]
    try:
        from app.ai.llm.adapter import AgentAdapter, prompt_messages
        from app.ai.llm.billing import BillingScope
        from app.ai.llm.model_registry import resolve_effective_llm_config
        from app.db import SessionLocal
        from app.domains.study.chat.turn_model_config import resolve_workspace_is_owner

        is_owner = False
        if workspace_id is not None:
            try:
                async with SessionLocal() as owner_session:
                    is_owner = await resolve_workspace_is_owner(owner_session, workspace_id)
            except Exception:
                is_owner = False
        cfg = await resolve_effective_llm_config(workspace_id, is_owner=is_owner)
        if not (isinstance(cfg, dict) and cfg.get("api_key") and cfg.get("model") and cfg.get("base_url")):
            return fallback_dossiers

        platform = source_platform if source_platform in PLATFORM_META else "pasted_text"
        meta = PLATFORM_META[platform]
        sys_prompt = (
            "你是资深技术面试官与简历架构拆解专家。请从用户粘贴的经历/简历中提取所有独立项目（1到6个），"
            "角色与职责只摘录本人陈述，未提供则留空，目标岗位不代表项目角色。严禁编造原文没有的数字或技术栈，仅输出合法 JSON："
            '{"projects":[{"name":"项目名","summary":"180字以内项目背景与核心架构",'
            '"role":"候选人角色","responsibilities":"核心职责与主导决策",'
            '"outcomes":"原文量化指标或工程成果（无则留空）","stack":["核心技术栈"],'
            '"key_highlights":["2-4条技术亮点与架构取舍"],'
            '"interview_probes":["3-5道直击原理、边界、容错与个人贡献的高难追问题"]}]}'
        )
        user_prompt = (
            f"来源平台：{meta['label_zh']}\n目标岗位：{role_hint or 'AI / 后端工程师'}\n\n"
            f"原始文本：\n{excerpt}"
        )
        res = await AgentAdapter().complete(
            prompt_messages(sys_prompt, user_prompt),
            cfg={**cfg, "output_limit": 4096},
            timeout=90.0,
            billing_scope=BillingScope(workspace_id, "project:multi_source_synthesis") if workspace_id else None,
            prompt_bundle="project.multi_source_synthesis",
        )
        if not res.ok or not (res.content or "").strip():
            return fallback_dossiers
        raw_json = res.content.strip()
        start_idx = raw_json.find("{")
        if start_idx < 0:
            return fallback_dossiers
        parsed, _ = json.JSONDecoder().raw_decode(raw_json[start_idx:])
        raw_projects = parsed.get("projects") if isinstance(parsed, dict) else None
        if not isinstance(raw_projects, list) or not raw_projects:
            return fallback_dossiers

        out: list[dict[str, Any]] = []
        for item in raw_projects[:MAX_MULTI_PROJECTS]:
            if not isinstance(item, dict):
                continue
            pname = str(item.get("name") or "").strip()[:120]
            if not pname:
                continue
            summary = str(item.get("summary") or "").strip()[:1200]
            role = str(item.get("role") or "").strip()[:160]
            if role not in raw_text:
                role = ""
            resp = str(item.get("responsibilities") or "").strip()[:1200]
            outcomes = str(item.get("outcomes") or "").strip()[:1200]
            stack = [str(x).strip()[:40] for x in (item.get("stack") or []) if str(x).strip()][:12]
            highlights = [str(x).strip()[:280] for x in (item.get("key_highlights") or []) if str(x).strip()][:5]
            probes = [str(x).strip()[:280] for x in (item.get("interview_probes") or []) if str(x).strip()][:6]
            synth_text = "\n".join(filter(None, [f"# {pname}", summary, resp, outcomes, *highlights]))
            d = _distill_dossier(
                name=pname,
                text=synth_text or excerpt[:1200],
                file_tree=[],
                source_kind="text_import",
                file_kind=platform,
                role_hint=role,
                extra={
                    "provider": platform,
                    "platform_label": meta["label_zh"],
                    "category": meta["category"],
                    "repo_url": source_url or "",
                    "owner": "",
                    "repo": "",
                    "fetch_status": "live",
                    "fetch_mode": "pasted_text",
                    "fetch_warning": "",
                    "platform_guidance": "",
                    "fallback_actions": [],
                    "needs_manual_supplement": False,
                    "text_sha256": hashlib.sha256((pname + "\0" + raw_text).encode()).hexdigest(),
                    "deep_synthesized": True,
                    "generation_mode": "llm",
                },
            )
            if summary:
                d["summary"] = summary
                d["profile"]["background"] = summary
            if resp:
                d["profile"]["responsibilities"] = resp
            if outcomes:
                d["profile"]["outcomes"] = outcomes
            if stack:
                d["stack"] = list(dict.fromkeys([*stack, *d["stack"]]))[:12]
                d["profile"]["stack"] = ", ".join(d["stack"])
            if highlights:
                d["key_highlights"] = highlights
            if probes:
                d["interview_probes"] = probes
            out.append(d)
        return out or fallback_dossiers
    except Exception:
        logger.debug("multi_project_llm_enrich_failed", exc_info=True)
        return fallback_dossiers
