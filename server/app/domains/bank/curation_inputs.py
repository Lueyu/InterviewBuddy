"""Bounded, ephemeral sources for interview-note curation."""
from pathlib import Path

from app.ai.llm.adapter import model_supports_vision
from app.ai.llm.billing import BillingScope
from app.domains.ingest.router import classify_ingest_url
from app.domains.project.source_ingest import detect_blocked_page, extract_structured_html, safe_fetch_external_url
from app.domains.study.import_extract import extract_questions_via_vision
from app.platform.documents.policy import KNOWLEDGE_POLICY
from app.platform.documents.text_extract import MAX_FILE_BYTES, MAX_TEXT_CHARS, extract_many_async
from app.platform.security.outbound import ModelOutboundPolicy, PinnedModelTransport

MAX_FILES = 12
MAX_BATCH_BYTES = 24 * 1024 * 1024
IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".webp"}
DOCUMENT_TYPES = {".txt", ".md", ".markdown", ".pdf", ".docx"}


class CurationError(ValueError):
    """Only fixed, safe messages may reach the task surface."""


async def _read_article(url: str) -> str:
    try:
        route = classify_ingest_url(url)
    except ValueError:
        raise CurationError("面经链接无效，请粘贴公开文章的完整地址或正文。") from None
    if route.link_type != "static_webpage" or not route.endpoint or route.host.endswith(".githubusercontent.com"):
        raise CurationError("面经仅支持公开文章。请粘贴面经正文，代码仓库请在项目页连接本地设备后导入。")
    # Never follow a redirect into a different ingestion route (repository or login wall).
    transport = PinnedModelTransport(route.endpoint, ModelOutboundPolicy(frozenset()))
    result = await safe_fetch_external_url(route.url, max_redirects=0, transport=transport)
    if not result.ok or not result.content_type.startswith(("text/html", "text/plain", "text/markdown")):
        raise CurationError("未能读取面经网页，请粘贴正文或上传文档。")
    text = extract_structured_html(result.body)[1] if "html" in result.content_type else result.body
    blocked, _ = detect_blocked_page(result.status_code, result.final_url, result.body, text, route.provider)
    if blocked or not text.strip():
        raise CurationError("网页无法直接读取，请粘贴正文或上传截图。")
    return text


async def read_sources(pasted: str, url: str | None, files: list, cfg: dict, scope: BillingScope) -> list[str]:
    if len(files) > MAX_FILES or sum(len(raw) for _, raw in files) > MAX_BATCH_BYTES:
        raise CurationError("每次最多上传 12 个文件，总大小不超过 24 MB。")
    docs, images = [], []
    for name, raw in files:
        suffix = Path(name).suffix.lower()
        if suffix not in IMAGE_TYPES | DOCUMENT_TYPES:
            raise CurationError("仅支持文本、Markdown、PDF、DOCX、PNG、JPEG 和 WebP 面经。")
        if not raw or len(raw) > MAX_FILE_BYTES:
            raise CurationError("文件为空或超过单文件 12 MB 限制。")
        (images if suffix in IMAGE_TYPES else docs).append((name, bytes(raw)))
    texts = [pasted.strip()] if pasted.strip() else []
    if url and url.strip():
        texts.append(await _read_article(url.strip()))
    if docs:
        parsed = await extract_many_async(docs, policy=KNOWLEDGE_POLICY)
        if len(parsed.ok_files) != len(docs) or any(not f.text.strip() or f.warning for f in parsed.files):
            raise CurationError("有文档未能完整读取，请检查文件或改用粘贴原文。")
        texts.extend(f.text for f in parsed.ok_files)
    if images:
        if not model_supports_vision(cfg):
            raise CurationError("面经截图需要支持视觉的模型，请更换模型或粘贴文字。")
        questions, meta = await extract_questions_via_vision(images, cfg=cfg, billing_scope=scope)
        if not questions or len(meta) != len(images) or any(m.get("error") for m in meta):
            raise CurationError("截图中没有可确认的面试题或有图片未能完整识别，请检查后重试。")
        texts.append("\n".join(f"{i}. {item['title']}" for i, item in enumerate(questions, 1)))
    if sum(len(text) for text in texts) > MAX_TEXT_CHARS:
        raise CurationError("面经内容超过 6 万字，请分批导入。")
    return texts
