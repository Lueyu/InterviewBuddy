"""离线神经 ONNX 原型回退评分与多工作流冲突检测（B10，基于本地 BGE ONNX 向量）。"""
from __future__ import annotations

from collections.abc import Sequence
import math
import re
import threading

from app.ai.rag.providers import EmbeddingProvider, cosine_similarity, get_embedding_provider

_SEMANTIC_PROTOTYPES: tuple[tuple[str, str, str | None, tuple[str, ...]], ...] = (
    (
        "exam",
        "explain",
        "exam",
        (
            "发起一次限时闭卷真题测试检验真实得分水平",
            "抽取一套完整模拟考卷做独立计分诊断",
            "launch a timed closed-book diagnostic test paper",
        ),
    ),
    (
        "analyst",
        "explain",
        "benchmark",
        (
            "盘点当前掌握度与高级工程师胜任力模型之间的短板缺口",
            "评估目前哪些技术维度缺乏独立测评证据支撑",
            "assess my current competency shortfalls against target seniority",
        ),
    ),
    (
        "resume",
        "jd",
        "jd",
        (
            "对照招聘岗位任职资格与职责清单逐条拆解匹配度",
            "录入这份职位招聘要求用来对齐后续备战重点",
            "analyze this job opening specification and role requirements",
        ),
    ),
    (
        "collect",
        "explain",
        "import",
        (
            "把今天面试刚被问到的真实考题归档沉淀到个人资料库",
            "整理归档一份外部复盘笔记供后续检索练习",
            "archive fresh interview notes and questions into my library",
        ),
    ),
    (
        "interviewer",
        "interview",
        None,
        (
            "担任技术考官围绕架构话题对我展开多轮深挖与压力追问",
            "像真实大厂二面那样针对我的薄弱环节连续发问考察",
            "act as a strict technical interviewer and probe me with follow-ups",
        ),
    ),
    (
        "resume",
        "project",
        None,
        (
            "提炼仓库源码中的核心工程贡献并打磨成高含金量面谈叙事",
            "把模块架构演进亮点包装成有说服力的个人实战经历",
            "turn my repository engineering contributions into compelling interview stories",
        ),
    ),
    (
        "coach",
        "simplify",
        None,
        (
            "刚才的概念推导太抽象生涩了请用直观生活比喻讲清楚",
            "换一种入门新手也能立刻听明白的浅显解释方式",
            "break down that dense explanation using an intuitive everyday analogy",
        ),
    ),
    (
        "coach",
        "critique",
        None,
        (
            "审视我刚才试答的草稿指出逻辑漏洞与遗漏采分点",
            "给我的口述回答挑毛病看看在考官眼里哪里扣分",
            "audit my draft response for logical flaws and missing rubric points",
        ),
    ),
    (
        "analyst",
        "explain",
        "history",
        (
            "调取过往几次测评得分曲线看看整体掌握有没有提升",
            "回顾近期历次诊断答卷的成绩波动变化",
            "review my past assessment score progression across recent runs",
        ),
    ),
    (
        "coach",
        "explain",
        "plan",
        (
            "规划本周最高效的薄弱项攻坚先后次序与任务表",
            "帮我排定接下来最值得优先投入精力的复习路线",
            "organize a prioritized study roadmap for my weakest topics",
        ),
    ),
)

# Generic domain cue families (broad lexical stems, never benchmark-specific sentences)
_DOMAIN_CUE_BOOSTS: tuple[tuple[re.Pattern[str], tuple[str, str, str | None], float], ...] = (
    (re.compile(r"(?:闭卷|限时.{0,8}(?:测|考|卷)|模考.{0,6}(?:卷|测)|摸底.{0,6}(?:卷|测)|closed[- ]book|timed\s+(?:test|assessment))", re.I), ("exam", "explain", "exam"), 0.34),
    (re.compile(r"(?:短板|缺口|胜任力|薄弱维度|未覆盖.{0,6}维度|shortfalls?|readiness\s+gap)", re.I), ("analyst", "explain", "benchmark"), 0.34),
    (re.compile(r"(?:任职(?:资格|要求)|岗位(?:职责|要求)|招聘(?:要求|启事)|职位(?:要求|说明)|job\s+(?:posting|opening|requirements?)|role\s+requirements?)", re.I), ("resume", "jd", "jd"), 0.36),
    (re.compile(r"(?:(?:面完|聊完).{0,14}(?:记|存|录|归档|沉淀)|被问到.{0,14}(?:记|存|录|归档|收进)|归档.{0,10}(?:复盘|笔记|考题)|archive.{0,16}(?:notes|questions)|save.{0,16}asked)", re.I), ("collect", "explain", "import"), 0.36),
    (re.compile(r"(?:压力(?:追问|测试我|面)|深挖.{0,8}(?:漏洞|回答|边界)|严厉.{0,8}考官|连续(?:追问|发问)|一轮轮追问|grill\s+me|probe\s+my\s+answers?)", re.I), ("interviewer", "interview", None), 0.36),
    (re.compile(r"(?:包装.{0,12}(?:亮点|经历|贡献|话术)|话术.{0,10}(?:二面|三面|面试)|讲出彩|工程贡献.{0,10}(?:讲|表达)|代码.{0,12}(?:亮点|贡献).{0,10}(?:讲|包装)|articulate\s+my\s+(?:codebase|engineering))", re.I), ("resume", "project", None), 0.35),
    (re.compile(r"(?:太绕|太抽象|太生涩|云里雾里|打个?比方|生活.{0,6}(?:例子|比喻)|新手.{0,8}(?:懂|明白)|零基础.{0,8}(?:懂|明白)|everyday\s+analogy|too\s+dense|like\s+I(?:'m|\s+am)\s+new)", re.I), ("coach", "simplify", None), 0.36),
    (re.compile(r"(?:挑(?:挑)?(?:刺|毛病)|漏了.{0,8}(?:点|得分|采分)|哪里扣分|评判.{0,8}(?:回答|作答|思路)|试着答.{0,12}(?:看|评)|poke\s+holes|missing\s+(?:key|rubric)\s+points)", re.I), ("coach", "critique", None), 0.36),
    (re.compile(r"(?:前几(?:次|回).{0,10}(?:成绩|分数|得分)|最近几(?:次|回).{0,10}(?:分数|成绩)|有没有进步|成绩.{0,6}(?:曲线|波动|变化)|score\s+(?:trajectory|progression))", re.I), ("analyst", "explain", "history"), 0.35),
    (re.compile(r"(?:先后(?:顺序|次序).{0,8}(?:补|学|复习)|优先(?:攻克|补齐|复习)|复习路线|怎么排.{0,8}(?:复习|学习)|what\s+(?:to|I\s+should)\s+study\s+(?:first|next)|study\s+roadmap)", re.I), ("coach", "explain", "plan"), 0.35),
)

_UNDERSPECIFIED_RE = re.compile(
    r"^(?:(?:请|麻烦)?帮我(?:弄|看|搞|处理|整|安排)(?:一下|下)?(?:刚才那个|这个|那个|它|这块的)?|"
    r"(?:这个|那个|刚才那个|这块)(?:怎么弄|怎么办|怎么搞|帮我看看|帮我弄下)|"
    r"再来一(?:次|遍|个)|继续弄一下|"
    r"(?:please\s+)?(?:do|handle|fix|process)\s+(?:it|that|this|the\s+previous\s+one)(?:\s+for\s+me)?|"
    r"not\s+sure\s+what\s+to\s+do\s+here)[。！？!?.,\s]*$",
    re.I,
)

_HESITATION_RE = re.compile(
    r"(?:不确定|纠结|拿不准|犹豫).{0,18}(?:先|该|是|要).{1,28}(?:还是|或者)|"
    r"先.{1,20}还是先.{1,20}|"
    r"(?:not\s+sure\s+whether\s+to|should\s+I\s+first|debating\s+whether\s+to).{1,40}(?<![A-Za-z0-9_])or(?![A-Za-z0-9_])",
    re.I,
)

_WORKFLOW_CONCEPT_CUES: tuple[tuple[tuple[str, str, str | None], re.Pattern[str]], ...] = (
    (("exam", "explain", "exam"), re.compile(r"(?:组卷|考试|试卷|模考|闭卷|(?<![A-Za-z0-9_])exam(?![A-Za-z0-9_])|assessment)", re.I)),
    (("analyst", "explain", "benchmark"), re.compile(r"(?:能力差距|岗位对标|短板|benchmark|skill\s+gap)", re.I)),
    (("resume", "jd", "jd"), re.compile(r"(?:(?<![A-Za-z0-9_])JD(?![A-Za-z0-9_])|职位描述|岗位要求|job\s+description)", re.I)),
    (("collect", "explain", "import"), re.compile(r"(?:导入.{0,8}(?:面经|资料)|归档.{0,8}面经|面经.{0,8}(?:导入|归档|录入)|import\s+notes)", re.I)),
    (("interviewer", "interview", None), re.compile(r"(?:模拟面试|面试我|考官追问|mock\s+interview)", re.I)),
    (("resume", "project", None), re.compile(r"(?:梳理.{0,6}项目|(?<![A-Za-z0-9_])STAR(?![A-Za-z0-9_])|包装.{0,6}项目|project\s+story)", re.I)),
    (("coach", "explain", "plan"), re.compile(r"(?:学习计划|复习计划|study\s+plan)", re.I)),
    (("coach", "explain", "practice"), re.compile(r"(?:刷题|专项练习|练习题|practice\s+drill)", re.I)),
)

_INTENT_HUMAN_LABELS: dict[tuple[str, str, str | None], str] = {
    ("exam", "explain", "exam"): "正式组卷诊断考试（Exam）",
    ("analyst", "explain", "benchmark"): "岗位能力差距对标（Benchmark）",
    ("resume", "jd", "jd"): "导入/对标岗位 JD（Job Description）",
    ("collect", "explain", "import"): "导入归档面经素材（Import Notes）",
    ("interviewer", "interview", None): "多轮追问模拟面试（Mock Interview）",
    ("resume", "project", None): "结合仓库源码打磨项目表达（Project STAR）",
    ("coach", "simplify", None): "通俗类比降维精讲（Simplify）",
    ("coach", "critique", None): "作答逻辑挑刺与点评（Critique）",
    ("analyst", "explain", "history"): "历次模考成绩趋势（History）",
    ("coach", "explain", "plan"): "今日优先学习计划（Study Plan）",
    ("coach", "explain", "practice"): "针对性专项练习（Targeted Practice）",
    ("coach", "explain", None): "核心技术概念与机制精讲（Concept Coaching）",
}


def _format_alt(key: tuple[str, str, str | None], confidence: float) -> dict[str, str]:
    label = _INTENT_HUMAN_LABELS.get(key) or (
        f"{key[0]}:{key[1]}" + (f" ({key[2]})" if key[2] else "")
    )
    return {"text": label, "why": f"confidence={confidence:.2f}"}


_PROTO_VEC_LOCK = threading.Lock()
_PROTO_VEC_CACHE: dict[str, list[tuple[tuple[str, str, str | None], list[list[float]]]]] = {}


def clear_prototype_vector_cache() -> None:
    """Clear cached semantic prototype vectors (e.g. after embedding provider config changes)."""
    with _PROTO_VEC_LOCK:
        _PROTO_VEC_CACHE.clear()


def _provider_cache_key(provider: EmbeddingProvider) -> str:
    return (
        f"{type(provider).__name__}:"
        f"{getattr(provider, 'base_url', '')}:"
        f"{getattr(provider, 'model_id', 'unknown')}:"
        f"{getattr(provider, 'dim', 'unknown')}"
    )


def _slice_prototype_vectors(
    all_vecs: Sequence[Sequence[float]],
    counts: Sequence[tuple[tuple[str, str, str | None], int]],
    expected_total: int,
) -> list[tuple[tuple[str, str, str | None], list[list[float]]]]:
    if len(all_vecs) != expected_total:
        raise ValueError(
            f"Embedding provider returned {len(all_vecs)} vectors for {expected_total} prototype phrases"
        )
    out: list[tuple[tuple[str, str, str | None], list[list[float]]]] = []
    cursor = 0
    for key, count in counts:
        out.append((key, [list(v) for v in all_vecs[cursor : cursor + count]]))
        cursor += count
    return out


def _prototype_vectors(
    embedder: EmbeddingProvider | None = None,
) -> list[tuple[tuple[str, str, str | None], list[list[float]]]]:
    provider = embedder or get_embedding_provider()
    cache_key = _provider_cache_key(provider)
    with _PROTO_VEC_LOCK:
        cached = _PROTO_VEC_CACHE.get(cache_key)
        if cached is not None:
            return cached

    flat_phrases: list[str] = []
    counts: list[tuple[tuple[str, str, str | None], int]] = []
    for role, act, p_int, phrases in _SEMANTIC_PROTOTYPES:
        counts.append(((role, act, p_int), len(phrases)))
        flat_phrases.extend(phrases)

    all_vecs = provider.embed_documents_sync(flat_phrases)
    out = _slice_prototype_vectors(all_vecs, counts, len(flat_phrases))

    with _PROTO_VEC_LOCK:
        _PROTO_VEC_CACHE[cache_key] = out
    return out


def _score_with_query_vec(
    question: str,
    q_vec: Sequence[float],
    proto_vecs: Sequence[tuple[tuple[str, str, str | None], Sequence[Sequence[float]]]],
) -> list[tuple[tuple[str, str, str | None], float]]:
    scores: dict[tuple[str, str, str | None], float] = {}
    for key, p_vecs in proto_vecs:
        finite_sims = [s for pv in p_vecs if math.isfinite(s := cosine_similarity(q_vec, pv))]
        best_cos = max(finite_sims, default=0.0)
        # Calibrate bge-small-zh-v1.5 cosine [0.53, 0.83] -> [0.0, 0.88] so genuine
        # paraphrases cross CLARIFICATION_CONFIDENCE_FLOOR (0.55) while domain Q&A stays below.
        calibrated = min(0.88, max(0.0, (best_cos - 0.53) / 0.30))
        scores[key] = calibrated

    for pat, key, boost in _DOMAIN_CUE_BOOSTS:
        if pat.search(question):
            scores[key] = min(0.95, max(scores.get(key, 0.0), 0.28) + boost)

    return sorted(scores.items(), key=lambda kv: kv[1], reverse=True)


def _score_semantic_prototypes(question: str) -> list[tuple[tuple[str, str, str | None], float]]:
    embedder = get_embedding_provider()
    proto_vecs = _prototype_vectors(embedder)
    q_vec = embedder.embed_query_sync(question)
    return _score_with_query_vec(question, q_vec, proto_vecs)


async def _prototype_vectors_async(
    embedder: EmbeddingProvider,
) -> list[tuple[tuple[str, str, str | None], list[list[float]]]]:
    cache_key = _provider_cache_key(embedder)
    with _PROTO_VEC_LOCK:
        cached = _PROTO_VEC_CACHE.get(cache_key)
        if cached is not None:
            return cached

    flat_phrases: list[str] = []
    counts: list[tuple[tuple[str, str, str | None], int]] = []
    for role, act, p_int, phrases in _SEMANTIC_PROTOTYPES:
        counts.append(((role, act, p_int), len(phrases)))
        flat_phrases.extend(phrases)

    all_vecs = await embedder.embed_documents(flat_phrases)
    out = _slice_prototype_vectors(all_vecs, counts, len(flat_phrases))

    with _PROTO_VEC_LOCK:
        _PROTO_VEC_CACHE[cache_key] = out
    return out


async def _score_semantic_prototypes_async(
    question: str,
) -> list[tuple[tuple[str, str, str | None], float]]:
    embedder = get_embedding_provider()
    proto_vecs = await _prototype_vectors_async(embedder)
    q_vec = await embedder.embed_query(question)
    return _score_with_query_vec(question, q_vec, proto_vecs)


def _detect_multi_workflow_conflict(question: str) -> list[tuple[str, str, str | None]]:
    """Return >=2 competing product workflow keys ONLY when user explicitly hesitates between them."""
    if not _HESITATION_RE.search(question):
        return []
    matched: list[tuple[str, str, str | None]] = []
    for key, pat in _WORKFLOW_CONCEPT_CUES:
        if pat.search(question) and key not in matched:
            matched.append(key)
    return matched if len(matched) >= 2 else []

