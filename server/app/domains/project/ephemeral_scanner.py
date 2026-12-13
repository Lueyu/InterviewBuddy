"""Privacy-first RAM-only ephemeral file/ZIP & safe external URL project scanner.

All uploaded bytes stay in memory (`bytearray` / `io.BytesIO`) and are explicitly zeroed
and closed in `finally`. Zero raw user files are ever written to disk or DB.
"""
from __future__ import annotations

import hashlib
import html
import io
import ipaddress
import json
import logging
import re
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlsplit
from xml.etree import ElementTree

import httpx

from app.platform.security.outbound import ModelOutboundPolicy, OutboundPolicyError, parse_endpoint, vetted_target

logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 15 * 1024 * 1024
MAX_ZIP_ENTRIES = 200
MAX_ZIP_READ_BYTES = 1_500_000
MAX_EXTRACTED_CHARS = 24_000

_IGNORED_DIRS = frozenset({
    ".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".next", ".mypy_cache", ".pytest_cache",
})
_BINARY_SUFFIXES = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".svg", ".mp4", ".mp3", ".wav", ".pdf", ".pptx", ".ppt",
    ".woff", ".woff2", ".ttf", ".eot", ".pyc", ".pyo", ".so", ".dll", ".dylib", ".exe", ".bin", ".zip", ".tar", ".gz",
})
_PRIORITY_NAMES = frozenset({
    "readme.md", "readme.txt", "readme", "package.json", "pyproject.toml",
    "requirements.txt", "go.mod", "cargo.toml", "pom.xml", "dockerfile", "docker-compose.yml",
})
_STACK_VOCAB: tuple[tuple[str, str], ...] = (
    ("python", "Python"), ("fastapi", "FastAPI"), ("django", "Django"), ("flask", "Flask"),
    ("pytorch", "PyTorch"), ("tensorflow", "TensorFlow"), ("langgraph", "LangGraph"),
    ("langchain", "LangChain"), ("llamaindex", "LlamaIndex"), ("vllm", "vLLM"),
    ("rag", "RAG"), ("pgvector", "pgvector"), ("milvus", "Milvus"), ("qdrant", "Qdrant"),
    ("mcp", "MCP"), ("agent", "AI Agent"), ("postgresql", "PostgreSQL"), ("postgres", "PostgreSQL"),
    ("mysql", "MySQL"), ("redis", "Redis"), ("kafka", "Kafka"), ("elasticsearch", "Elasticsearch"),
    ("clickhouse", "ClickHouse"), ("docker", "Docker"), ("kubernetes", "Kubernetes"), ("k8s", "Kubernetes"),
    ("react", "React"), ("typescript", "TypeScript"), ("next.js", "Next.js"), ("nextjs", "Next.js"),
    ("vue", "Vue"), ("node.js", "Node.js"), ("nodejs", "Node.js"), ("vite", "Vite"),
    ("golang", "Go"), ("spring boot", "Spring Boot"), ("java", "Java"), ("rust", "Rust"),
    ("grpc", "gRPC"), ("graphql", "GraphQL"), ("sqlalchemy", "SQLAlchemy"), ("celery", "Celery"),
    ("prometheus", "Prometheus"), ("opentelemetry", "OpenTelemetry"), ("openai", "OpenAI API"), ("gemini", "Gemini API"),
)


_PG_UNSAFE_CHARS_RE = re.compile(r"[\x00\ud800-\udfff]")


def _sanitize_pg_text(value: str) -> str:
    """Strip NUL bytes and lone UTF-16 surrogates rejected by PostgreSQL TEXT/JSONB."""
    return _PG_UNSAFE_CHARS_RE.sub("", value) if value else ""


def _decode_text_bytes(raw: bytes | bytearray) -> str:
    data = bytes(raw)
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return _sanitize_pg_text(data.decode(enc))
        except UnicodeDecodeError:
            continue
    return _sanitize_pg_text(data.decode("utf-8", errors="replace"))


def _zero_and_close(buf: bytearray | None, streams: list[io.BytesIO]) -> None:
    for st in streams:
        try:
            st.close()
        except Exception:
            pass
    streams.clear()
    if buf is not None:
        if len(buf):
            buf[:] = b"\x00" * len(buf)
        buf.clear()


def parse_redaction_map_json(raw_json: str | None) -> list[dict[str, Any]]:
    """Validate optional JSON `redaction_map` list of `{find, replace}` rules."""
    if raw_json is None or not str(raw_json).strip():
        return []
    try:
        parsed = json.loads(raw_json)
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid redaction_map JSON") from exc
    if not isinstance(parsed, list):
        raise ValueError("redaction_map must be a JSON array")
    if len(parsed) > 200:
        raise ValueError("redaction_map exceeds maximum of 200 rules")
    rules: list[dict[str, Any]] = []
    for idx, item in enumerate(parsed):
        if not isinstance(item, Mapping):
            raise ValueError(f"redaction_map[{idx}] must be an object")
        find, replace = item.get("find"), item.get("replace")
        if not isinstance(find, str) or not find.strip() or not isinstance(replace, str):
            raise ValueError(f"redaction_map[{idx}] requires non-empty string 'find' and string 'replace'")
        rules.append({"find": find, "replace": replace, "case_sensitive": bool(item.get("case_sensitive", False))})
    return rules


def apply_redaction_rules(text: str, rules: Sequence[Mapping[str, Any]] | None) -> str:
    """Apply longest-match-first single-pass NDA redaction rules strictly in memory."""
    if not text or not rules:
        return text
    normalized: dict[str, tuple[str, str, bool]] = {}
    for item in rules:
        if not isinstance(item, Mapping):
            continue
        find, replace = item.get("find"), item.get("replace")
        if isinstance(find, str) and find and isinstance(replace, str):
            cs = bool(item.get("case_sensitive", False))
            normalized[find if cs else find.casefold()] = (find, replace, cs)
    if not normalized:
        return text
    ordered = sorted(normalized.values(), key=lambda entry: len(entry[0]), reverse=True)
    if all(not cs for _, _, cs in ordered):
        lookup_ci = {f.casefold(): rep for f, rep, _ in ordered}
        pat = re.compile("|".join(re.escape(f) for f, _, _ in ordered), re.IGNORECASE)
        return pat.sub(lambda m: lookup_ci.get(m.group(0).casefold(), m.group(0)), text)
    out = text
    for find, rep, cs in ordered:
        out = re.compile(re.escape(find), 0 if cs else re.IGNORECASE).sub(lambda _m, r=rep: r, out)
    return out


def _extract_pptx_in_memory(buf: bytearray, streams: list[io.BytesIO]) -> str:
    """Delegate in-memory PPTX parsing (slides, tables & speaker notes) to office_and_code._parse_pptx."""
    from app.platform.documents.markdown import strip_internal_locators
    from app.platform.documents.markdown.office_and_code import _parse_pptx
    from app.platform.documents.policy import KNOWLEDGE_POLICY, ParseRejected

    stream = io.BytesIO(buf)
    streams.append(stream)
    try:
        markdown_text, _meta = _parse_pptx(stream.getvalue(), KNOWLEDGE_POLICY)
    except ParseRejected as exc:
        raise ValueError(str(exc)) from exc
    except zipfile.BadZipFile as exc:
        raise ValueError("Invalid PPTX archive") from exc
    return strip_internal_locators(markdown_text)[:MAX_EXTRACTED_CHARS]


def _extract_pdf_in_memory(buf: bytearray, streams: list[io.BytesIO]) -> str:
    parts: list[str] = []
    try:
        import pypdf  # type: ignore[import-not-found]
        stream = io.BytesIO(buf)
        streams.append(stream)
        parts = [txt for page in pypdf.PdfReader(stream).pages[:40] if (txt := (page.extract_text() or "").strip())]
    except Exception:
        parts = []
    if not parts:
        try:
            import fitz  # type: ignore[import-not-found]
            doc = fitz.open(stream=bytes(buf), filetype="pdf")
            try:
                parts = [t for p in list(doc)[:40] if (t := (p.get_text("text") or "").strip())]
            finally:
                doc.close()
        except Exception:
            parts = []
    if parts:
        return "\n\n".join(parts)[:MAX_EXTRACTED_CHARS]
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]+", " ", _decode_text_bytes(buf)).strip()[:MAX_EXTRACTED_CHARS]


def _extract_docx_in_memory(buf: bytearray, streams: list[io.BytesIO]) -> str:
    parts: list[str] = []
    try:
        import docx  # type: ignore[import-not-found]
        stream = io.BytesIO(buf)
        streams.append(stream)
        document = docx.Document(stream)
        parts.extend(p.text.strip() for p in document.paragraphs if p.text.strip())
        for table in document.tables:
            parts.extend(" | ".join(cells) for row in table.rows if (cells := [c.text.strip() for c in row.cells if c.text.strip()]))
    except Exception:
        parts = []
    if not parts:
        try:
            stream = io.BytesIO(buf)
            streams.append(stream)
            with zipfile.ZipFile(stream, "r") as zf:
                root = ElementTree.fromstring(zf.read("word/document.xml"))
            nodes = [n.text.strip() for n in root.iter() if n.text and n.text.strip()]
            parts = [" ".join(nodes)] if nodes else []
        except Exception:
            parts = []
    return ("\n".join(parts) if parts else _decode_text_bytes(buf))[:MAX_EXTRACTED_CHARS]


def _extract_zip_in_memory(buf: bytearray, streams: list[io.BytesIO]) -> tuple[str, list[str]]:
    from app.domains.project.sources import EphemeralUploadProvider, redact_source

    stream = io.BytesIO(buf)
    streams.append(stream)
    extracted_files: dict[str, str] = {}
    bytes_read = 0
    with zipfile.ZipFile(stream, "r") as zf:
        for info in [i for i in zf.infolist() if not i.is_dir()][:MAX_ZIP_ENTRIES]:
            norm = info.filename.replace("\\", "/").lstrip("/")
            path = PurePosixPath(norm)
            if not norm or ".." in path.parts or any(part in _IGNORED_DIRS for part in path.parts):
                continue
            suffix = path.suffix.lower()
            if suffix in _BINARY_SUFFIXES or info.file_size <= 0 or info.file_size > 250_000 or bytes_read >= MAX_ZIP_READ_BYTES:
                continue
            raw_entry = bytearray(zf.read(info))
            try:
                bytes_read += len(raw_entry)
                excerpt = redact_source(_decode_text_bytes(raw_entry).strip())[:4000]
            finally:
                raw_entry[:] = b"\x00" * len(raw_entry)
                raw_entry.clear()
            if excerpt:
                extracted_files[norm] = excerpt

    provider = EphemeralUploadProvider(extracted_files, allow_excerpts=True)
    listed = provider.list_tree(max_depth=12, limit=MAX_ZIP_ENTRIES)
    tree_sample = [entry["path"] for entry in listed["entries"]][:60] or sorted(extracted_files)[:60]
    priority_chunks: list[str] = []
    other_chunks: list[str] = []
    for norm in sorted(extracted_files):
        p = PurePosixPath(norm)
        block = f"--- FILE: {norm} ---\n{extracted_files[norm]}"
        (priority_chunks if (p.name.lower() in _PRIORITY_NAMES or p.suffix.lower() in (".md", ".txt", ".toml", ".json")) else other_chunks).append(block)
    return "\n\n".join([*priority_chunks, *other_chunks])[:MAX_EXTRACTED_CHARS], tree_sample


def extract_text_from_upload_bytes(
    filename: str, raw_bytes: bytes, *, redaction_rules: Sequence[Mapping[str, Any]] | None = None
) -> tuple[str, list[str], str]:
    """Strictly in-memory parser for PDF/PPTX/DOCX/MD/TXT/ZIP. Zeroes bytearray & closes BytesIO in finally."""
    if not raw_bytes:
        raise ValueError("Uploaded file is empty")
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise ValueError(f"Uploaded file exceeds maximum size ({MAX_UPLOAD_BYTES // (1024 * 1024)}MB)")
    safe_name = PurePosixPath(filename.replace("\\", "/")).name or "upload.txt"
    suffix = PurePosixPath(safe_name).suffix.lower()
    from app.platform.runtime.profile import get_profile_defaults
    if suffix in (".zip", ".tar", ".gz", ".tgz", ".7z", ".rar") and not get_profile_defaults().can_accept_code_archives:
        raise ValueError("CODE_ARCHIVE_LOCAL_ONLY: use local device evidence cards; document uploads remain available")
    buf = bytearray(raw_bytes)
    streams: list[io.BytesIO] = []
    try:
        tree: list[str] = []
        if suffix == ".zip":
            try:
                text, tree = _extract_zip_in_memory(buf, streams)
                kind = "zip"
            except zipfile.BadZipFile as exc:
                raise ValueError("Invalid ZIP archive") from exc
        elif suffix == ".pdf":
            text, kind = _extract_pdf_in_memory(buf, streams), "pdf"
        elif suffix == ".pptx":
            text, kind = _extract_pptx_in_memory(buf, streams), "pptx"
        elif suffix == ".docx":
            text, kind = _extract_docx_in_memory(buf, streams), "docx"
        elif suffix in (".html", ".htm"):
            from app.domains.project.source_ingest import extract_structured_html
            _, text = extract_structured_html(_decode_text_bytes(buf))
            kind = "html"
        elif suffix == ".json":
            from app.domains.project.source_ingest import format_json_resume_to_text
            text, kind = format_json_resume_to_text(_decode_text_bytes(buf)), "json"
        else:
            text = _decode_text_bytes(buf)
            kind = "markdown" if suffix in (".md", ".markdown") else "text"
        clean_text = apply_redaction_rules(_sanitize_pg_text(text)[:MAX_EXTRACTED_CHARS], redaction_rules)
        clean_tree = [apply_redaction_rules(_sanitize_pg_text(p), redaction_rules) for p in tree]
        return clean_text, clean_tree, kind
    finally:
        _zero_and_close(buf, streams)


def _detect_stack(text: str, file_tree: list[str]) -> list[str]:
    low = f"{text}\n{' '.join(file_tree)}".lower()
    found: list[str] = []
    for token, label in _STACK_VOCAB:
        if label in found:
            continue
        pat = rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])" if token.isascii() else re.escape(token)
        if re.search(pat, low):
            found.append(label)
    ext_map = {".py": "Python", ".ts": "TypeScript", ".tsx": "React", ".go": "Go", ".rs": "Rust", ".java": "Java"}
    for path in file_tree:
        if (lbl := ext_map.get(PurePosixPath(path).suffix.lower())) and lbl not in found:
            found.append(lbl)
    return found[:12]


def _infer_project_name(filename: str, text: str, file_tree: list[str], fallback_name: str = "") -> str:
    if fallback_name.strip():
        return fallback_name.strip()[:120]
    for line in text.splitlines()[:40]:
        if (m := re.match(r"^\s*#\s+(.+?)\s*$", line)) and 2 <= len(m.group(1).strip()) <= 80:
            return re.sub(r"[`*#]", "", m.group(1)).strip()[:120]
    if m_pkg := re.search(r'"name"\s*:\s*"([A-Za-z0-9._/@ -]{2,60})"', text):
        return m_pkg.group(1).strip().split("/")[-1][:120]
    if m_toml := re.search(r'(?m)^\s*name\s*=\s*"([A-Za-z0-9._ -]{2,60})"', text):
        return m_toml.group(1).strip()[:120]
    roots = {PurePosixPath(p).parts[0] for p in file_tree if len(PurePosixPath(p).parts) > 1}
    if len(roots) == 1:
        return next(iter(roots))[:120]
    stem = PurePosixPath(filename.replace("\\", "/")).stem
    return (re.sub(r"[_-]+", " ", stem).strip() or "本地解析项目")[:120]


def _extract_sentences(text: str) -> list[str]:
    out: list[str] = []
    for raw_ln in text.splitlines():
        ln = re.sub(r"^\s*[-*•\d.)]+\s*", "", raw_ln).strip()
        if not ln or ln.startswith(("--- FILE:", "```", "{", "}", "[", "]")):
            continue
        for seg in re.split(r"(?<=[。！？!?])\s+|\n+", ln):
            s = re.sub(r"\s+", " ", seg).strip(" #*`")
            if 10 <= len(s) <= 260:
                out.append(s)
    return out


def _distill_dossier(
    *, name: str, text: str, file_tree: list[str], source_kind: str,
    source_filename: str | None = None, file_kind: str = "text",
    role_hint: str | None = None, extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    stack = _detect_stack(text, file_tree)
    sents = _extract_sentences(text)
    metric_re = re.compile(r"(\d+(?:\.\d+)?\s*(?:%|ms|s|秒|倍|x|QPS|TPS|万|k|K|MB|GB)|提升|降低|减少|加速|召回率|准确率|延迟)")
    decision_re = re.compile(r"(选型|架构|权衡|方案|降级|重试|幂等|缓存|分块|重排|异步|隔离|trade-?off|architecture|pipeline|hybrid)", re.I)
    challenge_re = re.compile(r"(瓶颈|故障|挑战|难点|抖动|超时|漂移|冲突|OOM|死锁|幻觉|latency|timeout|bottleneck)", re.I)

    outcomes_list = [s for s in sents if metric_re.search(s)][:4]
    decisions_list = [s for s in sents if decision_re.search(s)][:4]
    challenges_list = [s for s in sents if challenge_re.search(s)][:3]
    highlights = list(dict.fromkeys([*outcomes_list, *decisions_list, *sents[:5]]))[:5]
    if not highlights:
        highlights = [f"围绕 {name} 完成核心模块设计与工程落地" + (f"（技术栈：{', '.join(stack[:4])}）" if stack else "")]
    summary = " ".join(sents[:2])[:360] if sents else f"{name} 项目技术画像（{', '.join(stack[:5]) or '通用工程'}）。"
    stack_str = ", ".join(stack)

    probes = []
    if stack:
        probes.append(f"在「{name}」中，为什么选择 {' + '.join(stack[:2])} 组合？有哪些关键权衡与替代方案？")
    if outcomes_list:
        probes.append(f"针对你在「{name}」提到的指标变化（{outcomes_list[0][:48]}），基线如何测定，收益如何归因？")
    probes.append(f"如果「{name}」遇到流量激增或上游超时，你的降级、限流与数据一致性边界是什么？")
    probes.append(f"在「{name}」中哪部分是你独立主导落地的，最棘手的一次故障是如何定位修复的？")

    ascii_slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:24]
    slug = ascii_slug if len(ascii_slug) >= 3 else f"p-{hashlib.sha1(name.encode('utf-8')).hexdigest()[:10]}"
    memories: list[dict[str, Any]] = [{
        "mtype": "ProjectUnderstanding", "slot_key": f"project:{slug}:overview", "importance": 0.88,
        "content": f"项目「{name}」概述：{summary}" + (f" 核心技术栈：{stack_str}。" if stack_str else ""),
    }]
    if highlights:
        memories.append({"mtype": "ProjectUnderstanding", "slot_key": f"project:{slug}:highlights", "importance": 0.84, "content": f"项目「{name}」核心亮点与指标：" + "；".join(highlights[:3])})
    if decisions_list:
        memories.append({"mtype": "ProjectUnderstanding", "slot_key": f"project:{slug}:decisions", "importance": 0.82, "content": f"项目「{name}」关键架构取舍：" + "；".join(decisions_list[:2])})

    profile = {
        "background": summary, "role": (role_hint or "").strip() or "核心开发与架构负责人",
        "responsibilities": "；".join(highlights[:3])[:1200], "stack": stack_str,
        "decisions": "；".join(decisions_list[:3])[:1200], "challenges": "；".join(challenges_list[:3])[:1200],
        "outcomes": "；".join(outcomes_list[:3])[:1200], "boundaries": "由隐私优先内存扫描生成，待在聊天中补充个人贡献边界。",
    }
    return {
        "name": name, "source_kind": source_kind, "source_filename": source_filename, "file_kind": file_kind,
        "stack": stack, "summary": summary, "profile": profile, "key_highlights": highlights,
        "interview_probes": probes[:5], "file_tree_sample": file_tree[:40], "memories": memories,
        "raw_file_persisted": False, "deep_synthesized": False, "generation_mode": "degraded_no_llm",
        **(extra or {}),
    }


def scan_ephemeral_upload_bytes(
    filename: str, raw_bytes: bytes, *, role_hint: str | None = None,
    llm_adapter: Any = None, workspace_id: int | None = None,
    redaction_rules: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Parse PDF/PPTX/DOCX/MD/TXT/ZIP strictly in RAM, redact NDA text, distill dossier, zero raw bytes."""
    _ = llm_adapter, workspace_id
    text, file_tree, file_kind = extract_text_from_upload_bytes(filename, raw_bytes, redaction_rules=redaction_rules)
    safe_name = apply_redaction_rules(PurePosixPath(filename.replace("\\", "/")).name or "upload.txt", redaction_rules)
    return _distill_dossier(
        name=_infer_project_name(safe_name, text, file_tree), text=text, file_tree=file_tree,
        source_kind="ephemeral_upload", source_filename=safe_name, file_kind=file_kind, role_hint=role_hint,
        extra={"redacted": bool(redaction_rules)},
    )


def validate_external_project_url(url: str) -> dict[str, Any]:
    """Validate external http/https project URL against SSRF/private IP rules and classify provider."""
    from app.domains.project.source_ingest import classify_project_source_url

    return classify_project_source_url(url)


def _strip_html_to_text(raw_html: str) -> str:
    from app.domains.project.source_ingest import extract_structured_html

    _, text = extract_structured_html(raw_html)
    return text[:MAX_EXTRACTED_CHARS]


async def scan_external_project_url(
    url: str, *, role_hint: str | None = None, llm_adapter: Any = None,
    workspace_id: int | None = None, account_id: int | None = None, is_owner: bool = False,
    fetch_remote: bool = True,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Validate and scan GitHub/Gitee/GitLab/GitCode/LinkedIn/CN recruitment/portfolio URL."""
    from app.domains.project.source_ingest import PLATFORM_META, fetch_external_source_bundle

    _ = llm_adapter
    parsed = validate_external_project_url(url)
    provider, owner, repo = parsed["provider"], parsed["owner"], parsed["repo"]
    meta = PLATFORM_META.get(provider, PLATFORM_META["portfolio"])

    if fetch_remote:
        bundle = await fetch_external_source_bundle(
            parsed, transport=transport, workspace_id=workspace_id, account_id=account_id, is_owner=is_owner,
        )
    else:
        bundle = {
            "fetch_status": "offline_skipped", "fetch_mode": "fallback_offline", "text": "", "file_tree": [],
            "stack_hints": [], "name_hint": repo or owner or parsed["host"], "default_branch": parsed.get("branch") or "",
            "extra_meta": {}, "fetch_warning": "已跳过远程联网拉取（离线模式）。",
            "platform_guidance": meta["guidance_zh"], "fallback_actions": list(meta["fallback_actions"]),
            "needs_manual_supplement": True,
        }
    fetched_text = str(bundle.get("text") or "").strip()
    fetch_status = str(bundle.get("fetch_status") or "fetch_failed")
    fetch_mode = str(bundle.get("fetch_mode") or "fallback_offline")
    file_tree = list(bundle.get("file_tree") or [])
    stack_hints = list(bundle.get("stack_hints") or [])
    extra_meta = dict(bundle.get("extra_meta") or {})
    name_hint = str(bundle.get("name_hint") or repo or owner or parsed["host"])
    if not fetched_text:
        fetched_text = (
            f"# {repo}\n来自 {meta['label_zh']} 的项目仓库 {owner}/{repo}（{parsed['url']}），暂未实时拉取到仓库正文，待补充 Token、重新同步或上传源码包。"
            if parsed["category"] == "code_repo" and owner and repo
            else f"# {name_hint}\n来源链接：{parsed['url']}（{meta['label_zh']}）。{bundle.get('fetch_warning') or ''}"
        )
    inferred_name = repo or name_hint or _infer_project_name(parsed["host"], fetched_text, file_tree)
    dossier = _distill_dossier(
        name=inferred_name, text=fetched_text, file_tree=file_tree, source_kind="url_scan",
        file_kind=provider, role_hint=role_hint,
        extra={
            "provider": provider, "platform_label": meta["label_zh"], "category": parsed["category"],
            "owner": owner, "repo": repo, "branch": parsed.get("branch") or bundle.get("default_branch") or "",
            "default_branch": bundle.get("default_branch") or parsed.get("branch") or "", "repo_url": parsed["url"],
            "fetch_mode": fetch_mode, "fetch_status": fetch_status, "fetch_warning": str(bundle.get("fetch_warning") or ""),
            "platform_guidance": str(bundle.get("platform_guidance") or ""),
            "fallback_actions": list(bundle.get("fallback_actions") or []),
            "needs_manual_supplement": bool(bundle.get("needs_manual_supplement", fetch_status != "live")),
            "raw_excerpt": fetched_text[:10000], **extra_meta,
        },
    )
    if stack_hints:
        merged_stack = list(dict.fromkeys([*dossier["stack"], *stack_hints]))[:12]
        dossier["stack"] = merged_stack
        dossier["profile"]["stack"] = ", ".join(merged_stack)
    return dossier


async def enrich_dossier_with_llm(
    dossier: dict[str, Any],
    raw_excerpt: str,
    *,
    workspace_id: int | None = None,
    role_hint: str | None = None,
) -> dict[str, Any]:
    """Optional deep LLM synthesis for ephemeral ZIP/resume uploads or non-repo URLs.

    Gracefully returns the deterministic dossier unchanged if no LLM is configured or on any failure.
    """
    fallback = {**dossier, "deep_synthesized": False, "generation_mode": "degraded_no_llm"}
    excerpt = (raw_excerpt or "").strip()[:10000]
    if len(excerpt) < 80:
        return fallback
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
            return fallback
        sys_prompt = (
            "你是资深技术面试官与架构师。请基于用户提供的项目/简历摘录做深度架构拆解，仅输出合法 JSON："
            '{"summary":"200字以内核心架构与业务价值总结",'
            '"responsibilities":"候选人核心职责与主导决策",'
            '"outcomes":"可量化成果或关键工程指标（未知则注明待补充）",'
            '"key_highlights":["3-5条深度架构亮点或技术取舍"],'
            '"interview_probes":["5道直击原理、边界条件、故障降级与个人贡献的高难面试追问题"],'
            '"stack":["识别出的核心技术栈标签"]}'
        )
        user_prompt = (
            f"项目名：{dossier.get('name')}\n目标岗位：{role_hint or 'AI / 后端工程师'}\n"
            f"目录样本：{', '.join((dossier.get('file_tree_sample') or [])[:30])}\n\n"
            f"原始摘录：\n{excerpt}"
        )
        adapter = AgentAdapter()
        scope = BillingScope(workspace_id, "project:ephemeral_deep_synthesis") if workspace_id else None
        res = await adapter.complete(
            prompt_messages(sys_prompt, user_prompt), cfg={**cfg, "output_limit": 4096},
            timeout=90.0, billing_scope=scope,
        )
        raw_json = (res.content or "").strip() if res.ok else ""
        start_idx = raw_json.find("{")
        if start_idx < 0:
            return fallback
        parsed, _ = json.JSONDecoder().raw_decode(raw_json[start_idx:])
        if not isinstance(parsed, dict):
            return fallback
        updated, profile = dict(dossier), dict(dossier.get("profile") or {})
        if isinstance(parsed.get("summary"), str) and parsed["summary"].strip():
            updated["summary"] = profile["background"] = parsed["summary"].strip()[:1200]
        for key in ("responsibilities", "outcomes"):
            if isinstance(parsed.get(key), str) and parsed[key].strip():
                profile[key] = parsed[key].strip()[:1200]
        for key, limit in (("key_highlights", 5), ("interview_probes", 6)):
            if isinstance(parsed.get(key), list):
                cleaned = [str(x).strip()[:280] for x in parsed[key] if str(x).strip()][:limit]
                if cleaned:
                    updated[key] = cleaned
        if isinstance(parsed.get("stack"), list):
            st = list(dict.fromkeys([*(updated.get("stack") or []), *(str(x).strip()[:40] for x in parsed["stack"] if str(x).strip())]))[:12]
            if st:
                updated["stack"], profile["stack"] = st, ", ".join(st)
        return {**updated, "profile": profile, "deep_synthesized": True, "generation_mode": "llm"}
    except Exception:
        logger.debug("ephemeral_dossier_llm_enrich_failed", exc_info=True)
        return fallback
