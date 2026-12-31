"""Fast deterministic gate skipping remote vector/rerank memory recall on trivial short replies."""
from __future__ import annotations

import re

_TRIVIAL_ACK_SET: frozenset[str] = frozenset({
    "不会", "不知道", "不清楚", "忘了", "不记得", "没思路", "跳过",
    "不懂", "没懂", "没听懂", "没看懂",
    "可以", "好的", "好", "好的谢谢", "嗯", "嗯嗯", "行", "行吧", "没问题",
    "同意", "批准", "确认", "确认更新", "确认修改", "继续", "接着讲",
    "下一个", "下一题", "懂了", "明白了", "清楚了", "收到", "谢谢", "感谢",
    "ok", "okay", "yes", "yep", "yeah", "no", "nope", "sure",
    "continue", "next", "skip", "pass", "got it", "understood", "thanks", "thank you",
})

_PUNCT_EDGE_RE = re.compile(r"^[\s，。！？、,.!?;；:~～]+|[\s，。！？、,.!?;；:~～]+$")
_MULTI_CHOICE_RE = re.compile(r"^(?:选\s*)?[A-Fa-f]{1,5}$")
_NUMBERED_SHORT_ANSWER_RE = re.compile(
    r"^[1-9]\s*[.、)）]\s*\S+(?:\s+[1-9]\s*[.、)）]\s*\S+)*$"
)
_QUERY_OR_TECH_ANCHOR_RE = re.compile(
    r"[?？]|为什么|为何|怎么|如何|什么是|啥是|哪里|哪个|"
    r"项目|简历|代码|源码|记忆|设置|配置|模型|题库|计划|面试|考试|讲义|反馈|报错|延迟|缓存|"
    r"(?<![A-Za-z0-9_])(?:why|how|what|where|which|project|resume|code|memory|rag|llm|sql|api|ttl|kv|mcp)(?![A-Za-z0-9_])",
    re.I,
)


def should_skip_semantic_memory_recall(query: str | None) -> bool:
    """Return True when `query` is a trivial short ack/choice/quiz answer that needs no semantic recall.

    Layer 1 always-on Core memories remain untouched; this only avoids burning 1-12s on remote
    embedding/rerank calls for replies like "不会", "可以", "确认更新", "AD", or "1.不会 2.变成5gb".
    """
    raw = (query or "").strip()
    if not raw:
        return True
    cleaned = _PUNCT_EDGE_RE.sub("", raw).strip()
    if not cleaned:
        return True
    lowered = re.sub(r"\s+", " ", cleaned.lower())
    if lowered in _TRIVIAL_ACK_SET:
        return True
    if _MULTI_CHOICE_RE.fullmatch(cleaned):
        return True
    if len(cleaned) <= 20 and _NUMBERED_SHORT_ANSWER_RE.fullmatch(cleaned):
        if not _QUERY_OR_TECH_ANCHOR_RE.search(cleaned):
            return True
    return False
