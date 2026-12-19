"""RAG 检索模式上下文与结构化 Markdown/代码行号切块工具。"""
from __future__ import annotations

import ast
from collections import OrderedDict
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
import contextvars
from dataclasses import dataclass
import re
from typing import Any, Literal

from app.ai.rag.knowledge_indexer import build_small_to_big_chunks
from app.ai.rag.knowledge_indexer.tokenizer import CHUNKER_VERSION

RetrievalMode = Literal["lexical", "bm25_only", "chunked_bm25", "dense_only", "hybrid_rrf", "hybrid_rrf_rerank"]
DEFAULT_RETRIEVAL_MODE: RetrievalMode = "hybrid_rrf_rerank"
_RETRIEVAL_MODE_VAR: contextvars.ContextVar[RetrievalMode] = contextvars.ContextVar(
    "interviewbuddy_retrieval_mode", default=DEFAULT_RETRIEVAL_MODE
)

# Okapi BM25 standard hyperparameters (Robertson & Zaragoza)
BM25_K1 = 1.2
BM25_B = 0.75

# RRF & Candidate Pool Budgets (weighted RRF calibrated on golden-v3 DEV split)
RRF_K = 20
RRF_BM25_WEIGHT = 0.35
RRF_DENSE_WEIGHT = 0.65
RRF_DYNAMIC_QUERY_WEIGHTING = False
BM25_CANDIDATE_LIMIT = 200
DENSE_CANDIDATE_LIMIT = 100
RERANK_POOL_LIMIT = 12
RERANK_ALL_SCOPE_POOL_LIMIT = 16
RERANK_ALL_SCOPE_MAX_PER_KIND = 8
MAX_CHILDREN_PER_DOC_IN_POOL = 2
MAX_PARENTS_PER_DOC = 3
RERANK_HOT_TIMEOUT_SECONDS = 2.5
RERANK_HOT_WALL_BUDGET_SECONDS = 3.0

# Dev-calibrated Cross-Encoder Sigmoid thresholds (calibrated on golden-v3 DEV split for Qwen3-Reranker-4B)
MIN_CE_ANSWERABLE_SCORE = 0.50
MIN_CE_KEEP_SCORE = 0.05
RELATIVE_CE_KEEP_RATIO = 0.005

# Independent dev-calibrated thresholds when Cross-Encoder reranking is unavailable (`rerank_unavailable`)
DEGRADED_RRF_ANSWERABLE_SCORE = 0.022
DEGRADED_RRF_MIN_DENSE_SIM = 0.44
DEGRADED_RRF_KEEP_RATIO = 0.45
DEGRADED_BM25_ANSWERABLE_SCORE = 2.2
DEGRADED_BM25_KEEP_RATIO = 0.45
DEGRADED_BM25_MIN_TERM_COVERAGE = 0.22

_VEC_COL_CACHE: dict[tuple[str, str], bool] = {}
_SYNC_FINGERPRINT_CACHE: OrderedDict[tuple[str, int, bool], tuple[tuple[Any, ...], int]] = OrderedDict()
_MAX_SYNC_CACHE_ENTRIES = 128

_LIBRARY_WRAPPER_NOISE_RE = re.compile(
    r"(?:帮我|请你|请|麻烦)?(?:看下|看看|查一下|找一下|综合|结合|整理|汇总|列出|说说|讲讲)?\s*"
    r"(?:我的|当前)?(?:知识库|资料库|题库|面经(?:套题)?|素材库|材料库|学习资料|复习资料)(?:和|与|、|及)?(?:面经|学习资料|题库|资料库)*"
    r"(?:里(?:面|都)?|中(?:都)?)?(?:所有|全部)?(?:都有哪些|有哪些|有什么|关于|围绕|和|与|跟)?|"
    r"(?:相关的?|有关的?)?(?:面试题|题目|套题|笔记|内容|资料)|"
    r"\b(?:what|which|list|show\s+me)\b|\b(?:interview\s+)?questions?\s+are\s+in\s+(?:my|the)\s+(?:question\s+bank|library)\b|"
    r"\bfrom\s+(?:my|the)\s+(?:question\s+bank|library)\b",
    re.IGNORECASE,
)


def _clean_library_query_focus(raw_query: str, terms: Sequence[str] = ()) -> str:
    stripped = _LIBRARY_WRAPPER_NOISE_RE.sub(" ", raw_query or "")
    stripped = re.sub(r"[?？,，。；;!！]+", " ", stripped)
    stripped = re.sub(r"\s+", " ", stripped).strip()
    if len(stripped) >= 2:
        return stripped
    if terms:
        return " ".join(terms)
    return (raw_query or "").strip()

_CODE_DEF_BOUNDARY_RE = re.compile(
    r"^(?:export\s+(?:default\s+)?)?(?:async\s+)?(?:function|class|interface|type|func|fn|struct|impl)\s+\w+",
)


def current_retrieval_mode() -> RetrievalMode:
    return _RETRIEVAL_MODE_VAR.get()


@contextmanager
def using_retrieval_mode(mode: RetrievalMode) -> Iterator[None]:
    tok = _RETRIEVAL_MODE_VAR.set(mode)
    try:
        yield
    finally:
        _RETRIEVAL_MODE_VAR.reset(tok)


@dataclass(slots=True)
class LegacyChunkView:
    chunk_index: int
    contextual_header: str
    title: str
    chunk_text: str


def chunk_markdown_document(
    doc_title: str,
    markdown_body: str,
    *,
    kind_label: str = "知识库文档",
    skill_or_topic: str = "",
    max_chars: int = 450,
) -> list[LegacyChunkView]:
    """Adapter around Small-to-Big chunker preserving `LegacyChunkView` shape for unit tests."""
    _, children = build_small_to_big_chunks(
        doc_title=doc_title,
        markdown_text=markdown_body,
        child_target_chars=max(180, max_chars - 120),
        child_overlap_chars=45,
    )
    out: list[LegacyChunkView] = []
    for c in children:
        sec_match = re.search(r"章节:\s*([^\|\]]+)", c.contextual_header)
        sec_val = sec_match.group(1).strip() if sec_match else doc_title
        topic_seg = f" | 领域: {skill_or_topic}" if skill_or_topic else ""
        header = f"[来源: {kind_label} | 文档: {doc_title}{topic_seg} | 章节: {sec_val}]"
        txt = f"{header}\n{c.raw_body}"
        out.append(
            LegacyChunkView(
                chunk_index=c.chunk_index,
                contextual_header=header,
                title=c.title,
                chunk_text=txt[: max_chars + 190],
            )
        )
    return out


def _ast_python_spans(content: str, total_lines: int) -> list[tuple[int, int, str]]:
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return []
    raw_units: list[tuple[int, int, str]] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            start = min([node.lineno, *[d.lineno for d in node.decorator_list]])
            end = getattr(node, "end_lineno", node.lineno) or node.lineno
            methods = [n for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            if methods and (end - start) > 60:
                first_m_start = min([methods[0].lineno, *[d.lineno for d in methods[0].decorator_list]])
                if first_m_start > start:
                    raw_units.append((start, first_m_start - 1, f"class {node.name}"))
                for m_node in methods:
                    m_start = min([m_node.lineno, *[d.lineno for d in m_node.decorator_list]])
                    m_end = getattr(m_node, "end_lineno", m_node.lineno) or m_node.lineno
                    raw_units.append((m_start, m_end, f"class {node.name}.{m_node.name}"))
            else:
                raw_units.append((start, end, f"class {node.name}"))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            start = min([node.lineno, *[d.lineno for d in node.decorator_list]])
            end = getattr(node, "end_lineno", node.lineno) or node.lineno
            raw_units.append((start, end, f"def {node.name}"))
    if not raw_units:
        return []
    raw_units.sort(key=lambda item: (item[0], item[1]))
    covered: list[tuple[int, int, str]] = []
    cursor = 1
    for start, end, sym in raw_units:
        if start > cursor:
            covered.append((cursor, start - 1, "module_header"))
        covered.append((max(cursor, start), end, sym))
        cursor = max(cursor, end + 1)
    if cursor <= total_lines:
        covered.append((cursor, total_lines, "module_tail"))
    return covered


def _brace_language_spans(lines: Sequence[str]) -> list[tuple[int, int, str]]:
    starts: list[tuple[int, str]] = []
    for idx, line in enumerate(lines, start=1):
        m = _CODE_DEF_BOUNDARY_RE.match(line)
        if m:
            starts.append((idx, m.group(0).strip()[:60]))
    if not starts:
        return []
    spans: list[tuple[int, int, str]] = []
    if starts[0][0] > 1:
        spans.append((1, starts[0][0] - 1, "module_header"))
    for i, (st, sym) in enumerate(starts):
        end = (starts[i + 1][0] - 1) if i + 1 < len(starts) else len(lines)
        if end >= st:
            spans.append((st, end, sym))
    return spans


def chunk_source_line_ranges(
    path: str,
    content: str,
    *,
    limit: int = 8000,
    on_line_too_large: Callable[[int, str], None] | None = None,
) -> list[dict[str, Any]]:
    """Split source file into AST function/class-aligned line-numbered chunks within `limit` chars."""
    lines = content.splitlines()
    if not lines:
        return []
    formatted_lines: list[str] = []
    line_costs: list[int] = []
    for n, line in enumerate(lines, start=1):
        if len(line) + 20 > limit:
            if on_line_too_large is not None:
                on_line_too_large(n, line)
            raise ValueError(f"Line {n} exceeds source chunk limit {limit}")
        entry = f"{n}: {line}"
        formatted_lines.append(entry)
        line_costs.append(len(entry) + 1)

    spans: list[tuple[int, int, str]] = []
    if (path or "").endswith(".py"):
        spans = _ast_python_spans(content, len(lines))
    elif (path or "").endswith((".ts", ".tsx", ".js", ".jsx", ".go", ".rs")):
        spans = _brace_language_spans(lines)
    if not spans:
        spans = [(1, len(lines), "module")]

    chunks: list[dict[str, Any]] = []
    cur_start: int | None = None
    cur_end = 0
    cur_size = 0
    cur_symbols: list[str] = []

    def _flush() -> None:
        nonlocal cur_start, cur_end, cur_size, cur_symbols
        if cur_start is None or cur_end < cur_start:
            return
        chunks.append(
            {
                "start_line": cur_start,
                "end_line": cur_end,
                "content": "\n".join(formatted_lines[cur_start - 1 : cur_end]),
                "symbols": list(dict.fromkeys(cur_symbols)),
            }
        )
        cur_start = None
        cur_end = 0
        cur_size = 0
        cur_symbols = []

    for sp_start, sp_end, sym in spans:
        unit_cost = sum(line_costs[sp_start - 1 : sp_end])
        if unit_cost <= limit:
            if cur_start is not None and cur_size + unit_cost > limit:
                _flush()
            if cur_start is None:
                cur_start = sp_start
            cur_end = sp_end
            cur_size += unit_cost
            cur_symbols.append(sym)
        else:
            _flush()
            sub_start = sp_start
            sub_size = 0
            for ln in range(sp_start, sp_end + 1):
                c = line_costs[ln - 1]
                if ln > sub_start and sub_size + c > limit:
                    chunks.append(
                        {
                            "start_line": sub_start,
                            "end_line": ln - 1,
                            "content": "\n".join(formatted_lines[sub_start - 1 : ln - 1]),
                            "symbols": [sym],
                        }
                    )
                    sub_start = ln
                    sub_size = 0
                sub_size += c
            if sub_start <= sp_end:
                chunks.append(
                    {
                        "start_line": sub_start,
                        "end_line": sp_end,
                        "content": "\n".join(formatted_lines[sub_start - 1 : sp_end]),
                        "symbols": [sym],
                    }
                )
    _flush()
    return chunks
