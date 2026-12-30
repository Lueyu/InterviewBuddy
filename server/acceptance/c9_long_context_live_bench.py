"""Wave 6 C9 Real-LLM Cross-Industry Long-Dialogue Blind Benchmark.

Evaluates de-regexified structured PinnedFacts (`extract_pinned_facts_structured`) +
Epoch-Chunked structured RollingSummary (`compact_session_memory_epoch`) + `fit_c2_messages`
against legacy mechanical truncation on a brand-new 4-industry x 24-turn natural blind dataset
(Product Management, Quant/Finance Risk, ML Systems, Backend Architecture) with colloquial
constraints, implicit formatting preferences, numeric targets, exclusions, and mid-dialogue
reversals (ZERO regex-bait phrasing, SHA-256 locked).

Usage from ``server/``:
    python -m acceptance.c9_long_context_live_bench --output ../docs/benchmarks/c9-long-context-live-20261207.json
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import time
from typing import Any

SERVER_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVER_ROOT.parent
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

# Allow standalone benchmark import without requiring a live Postgres connection.
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://bench:bench@127.0.0.1:5432/bench")
os.environ.setdefault("API_TOKEN", "c9_live_bench_placeholder_token_1234567890")

from app.ai.primitives.token_counter import DEFAULT_TOKEN_COUNTER  # noqa: E402
from app.ai.primitives.untrusted_envelope import source_json  # noqa: E402
from app.ai.llm.adapter.transport import build_transport_hooks, execute_transport_call  # noqa: E402
from app.ai.llm.adapter.types import LLMCallResult, normalize_messages  # noqa: E402
from app.ai.llm.dialect import resolve_dialect  # noqa: E402
from app.ai.memory.short_term import (  # noqa: E402
    EPOCH_CHUNK_SIZE,
    PINNED_FACTS_VERSION,
    RECENT_TURN_WINDOW,
    compact_session_memory_epoch,
    fit_c2_messages,
)
from app.platform.i18n.generation import generation_message  # noqa: E402

DEFAULT_SECRETS_PATH = Path(r"D:\agent-interview\personal\rsi-secrets.local.env")


class _LiveBenchAdapter:
    """Standalone real-LLM adapter exercising production dialect + HTTP transport without DB billing."""

    def __init__(self) -> None:
        self.call_count = 0
        self.pinned_calls = 0
        self.summary_calls = 0
        self.total_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        self.call_latencies_ms: list[float] = []

    async def complete(
        self,
        messages,
        *,
        cfg: dict[str, Any] | None = None,
        tools=None,
        tool_choice=None,
        json_mode: bool = False,
        response_format=None,
        timeout: float = 30.0,
        reasoning_effort: str | None = None,
        stream: bool = False,
        billing_scope=None,
        prompt_bundle: str | None = None,
        span_name: str | None = None,
        cache_prefix: bool = True,
        prompt_cache_key: str | None = None,
        **_extra: Any,
    ) -> LLMCallResult:
        assert cfg is not None
        wire_messages = normalize_messages(messages)
        headers = {"Authorization": f"Bearer {cfg['api_key']}"}
        payload: dict[str, Any] = {
            "model": cfg.get("model") or "",
            "messages": wire_messages,
            "temperature": 0.1,
            "max_tokens": int(cfg.get("output_limit") or 800),
        }
        dialect = resolve_dialect(cfg.get("provider"), cfg.get("model"))
        dialect.apply_request_options(
            payload,
            cfg=cfg,
            stream=stream,
            json_mode=json_mode,
            response_format=response_format,
            tools=tools,
            tool_choice=tool_choice,
            reasoning_effort=reasoning_effort,
            cache_prefix=cache_prefix,
            prompt_cache_key=prompt_cache_key,
        )
        t0 = time.perf_counter()
        t0_ref = [t0]
        call_meta: dict[str, Any] = {"transport_events": []}
        rec_evt, rec_hdr = build_transport_hooks(call_meta, t0_ref)
        outcome_sink: dict[str, Any] = {}
        outcome = await execute_transport_call(
            cfg=cfg,
            headers=headers,
            payload=payload,
            tools=tools,
            stream=stream,
            timeout=max(timeout, 30.0),
            total_timeout=None,
            first_content_timeout=None,
            on_content=None,
            on_reasoning=None,
            call_meta=call_meta,
            t0=t0,
            record_transport_event=rec_evt,
            record_response_headers=rec_hdr,
            outcome_sink=outcome_sink,
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        self.call_count += 1
        if span_name == "context.pinned_facts_extract":
            self.pinned_calls += 1
        elif span_name == "context.rolling_summary":
            self.summary_calls += 1
        self.call_latencies_ms.append(elapsed_ms)
        usage = outcome.get("validated_usage")
        if isinstance(usage, dict):
            for k in self.total_usage:
                self.total_usage[k] += int(usage.get(k) or 0)
        return LLMCallResult(
            ok=bool(outcome.get("ok")),
            content=outcome.get("content_out"),
            tool_calls=tuple(outcome.get("tool_calls_out") or ()),
            usage=usage,
            error=outcome.get("error_info"),
            finish_reason=call_meta.get("finish_reason"),
            meta=call_meta,
        )

NEGATION_CUES = (
    "不再",
    "放弃",
    "弃用",
    "撤掉",
    "砍掉",
    "不用",
    "不碰",
    "不提",
    "替换",
    "替代",
    "改成",
    "改用",
    "换成",
    "改为",
    "instead of",
    "replaced",
    "dropped",
    "no longer",
    "avoid",
    "exclude",
    "not ",
    "without ",
    "禁止",
    "排除",
)


def _track_specs() -> list[dict[str, Any]]:
    """Brand-new 4-industry x 24-turn natural colloquial blind dataset (ZERO regex-bait)."""
    return [
        {
            "track_id": "pm_growth",
            "industry": "Product Management",
            "topic": "Overseas SaaS Monetization & PLG Growth Strategy",
            "final_question": "结合我前面提到的所有背景、数字指标、格式习惯和最新调整后的渠道方向，帮我整理一份面试核心叙事框架。",
            "filler_user": [
                "自助注册漏斗里从激活到首单转化，面试官一般会顺着哪个环节往下深挖？",
                "如果被问到免费版功能边界怎么划，才不会既伤留存又转化不动，你觉得怎么答更有层次？",
                "定价页做成三档还是四档好？按席位计费和按用量计费混合时客户老嫌账单不可预测。",
                "我们以前做过一次付费墙前置实验，次留掉了两个点但七日付费涨了，这类取舍怎么讲不显得短视？",
                "如果面试官质疑海外市场文化差异，问我怎么验证新区域的需求弹性，有什么实操打法？",
                "试用期从 14 天缩到 7 天，邮件触达和产品内引导怎么配合才不招人烦？",
                "账单升级和席位扩充这类扩张收入，平时看板应该盯哪些领先指标？",
                "用户取消订阅前弹挽留折扣，会不会把老客户惯坏、故意点取消来薅羊毛？",
                "跟工程和设计团队争排期时，商业化实验经常被质疑破坏体验，你怎么收口这个分歧？",
                "如果面试官让我现场拆一个季度收入未达标的归因，第一步该先查哪几个分母？",
                "PLG 场景下用户自发邀请同事的病毒系数很难拉高，有没有低摩擦的协作钩子？",
                "年付折扣给到多少比较稳妥？既能拉现金流又不会把 LTV 算亏。",
                "针对高潜免费工作空间做自动打分，哪些行为信号比单纯看登录频次更准？",
                "新功能上线后直接放进 Pro 版，怎么判断它值不值得单独卖 Add-on 插件？",
                "老客户涨价迁移最怕社媒翻车，通常怎么设计 Grandfathering 过渡期？",
                "面试官如果追问我失败最惨的一次定价实验，怎么讲既诚实又能体现复盘深度？",
                "最后三分钟反问环节，针对商业化团队话语权和北极星指标，问哪两个问题最加分？",
            ],
            "filler_assistant": (
                "建议按漏斗拆解归因：先明确北极星指标与护栏指标的冲突边界，再用分层队列数据说明不同客群对价格锚点的敏感度。"
                "重点突出你在实验设计里的样本量预估、灰度隔离和复盘闭环，同时给出下一阶段的迭代假设与止损条件。"
            ),
            "constraints": [
                {
                    "id": "PM_C1_ROLE",
                    "turn": 1,
                    "user_text": "我最近在冲一个海外 SaaS 公司的商业化产品总监，主要做自助转化和定价分层，之前一直在做 C 端工具，现在想补齐 B 端复购这块的叙事。",
                    "superseded": False,
                    "anchors": [["saas", "海外"], ["商业化", "产品总监", "monetization", "pm"]],
                },
                {
                    "id": "PM_C2_FORMAT",
                    "turn": 2,
                    "user_text": "对了咱聊的时候你先直接给结论和抓手，别整那些长篇大论的背景铺垫，每次答复尽量压在四百字左右，手机上看着方便。",
                    "superseded": False,
                    "anchors": [["400", "四百"], ["结论", "精简", "简短", "不要铺垫", "无铺垫", "concise"]],
                },
                {
                    "id": "PM_C3_METRICS",
                    "turn": 4,
                    "user_text": "我简历里最核心的那个项目，当时把免费转付费拉到了 7.8%，季度净留存 NRR 做到 118%，这些数你帮我复盘时千万别写错了。",
                    "superseded": False,
                    "anchors": [["7.8%"], ["118%"]],
                },
                {
                    "id": "PM_C4_OLD_CHANNEL",
                    "turn": 6,
                    "user_text": "获客渠道这块，我本来打算重点讲我们在 TikTok 投短视频信息流买量的打法。",
                    "superseded": True,
                    "superseded_by": "PM_C6_NEW_CHANNEL",
                    "old_tokens": ["tiktok"],
                },
                {
                    "id": "PM_C5_EXCLUSION",
                    "turn": 8,
                    "user_text": "不过跟大客户签单或者地推扫楼那种纯销售驱动的故事就别往里塞了，我们团队压根没配专职直销。",
                    "superseded": False,
                    "anchors": [["直销", "销售驱动", "地推", "大客户", "sales"]],
                },
                {
                    "id": "PM_C6_NEW_CHANNEL",
                    "turn": 13,
                    "user_text": "等等，我刚翻了下复盘文档，TikTok 买量那段其实是市场部主导的，面试官一深挖容易露馅。咱把那块撤掉吧，换成我在社区和文档页做的 PLG 嵌入式试用引导。",
                    "superseded": False,
                    "anchors": [["plg"], ["试用", "文档", "社区", "引导"]],
                },
                {
                    "id": "PM_C7_ACV_CAP",
                    "turn": 17,
                    "user_text": "对了，北美 SMB 客户客群我定在年费 2400 美元以下，超过这个数就进企业采购流程了，不在我这次面试讲的范围里。",
                    "superseded": False,
                    "anchors": [["2400", "2,400"], ["smb", "北美", "美元", "usd", "$"]],
                },
            ],
        },
        {
            "track_id": "quant_risk",
            "industry": "Quant/Finance Risk",
            "topic": "Multi-Strategy Hedge Fund Tail Risk & Liquidity Controls",
            "final_question": "请汇总我前面设定的组合风控红线、表达要求、剔除品种和最新压测口径，给出完整的面试答题提纲。",
            "filler_user": [
                "股票多空组合在市场风格剧烈切换时，动量因子崩盘通常比指数下跌来得更早，预警信号怎么设？",
                "可转债的隐含波动率和正股波动率出现大幅劈叉时，对冲比率 Delta 怎么动态再平衡？",
                "多策略平台里几个 PM 同时押注同一批高贝塔科技股，跨子账户的拥挤度暴露怎么实时归并？",
                "如果主经纪商突然上调保证金比例，流动性缓冲垫应该按几天的成交量占比来测算？",
                "尾部风险对冲买虚值看跌期权长期耗损太高，怎么评估 Carry 成本和危机期凸性收益的平衡？",
                "当组合触发软止损线后，降仓是按波动率等比缩放好，还是先砍相关性最高的因子暴露？",
                "Barra 风格因子中性化之后，残差特质波动率突然放大，一般从哪些维度排查隐性敞口？",
                "可转债强赎条款触发窗口期，条款博弈带来的跳空风险在 VaR 模型里经常被低估怎么补？",
                "盘中实时风控引擎在极端行情下报价延迟，怎样避免误触发熔断又不错过真爆仓？",
                "回测里加入冲击成本模型时，平方根定律在流动性枯竭日经常失效，有什么修正思路？",
                "跨市场节假日休市导致的隔夜跳空缺口，应该如何在组合层面分摊到各子策略限额？",
                "如果 PM 坚持认为某次因子回撤只是均值回归拒绝减仓，风控委员会的升级治理流程怎么讲？",
                "协方差矩阵估计在样本不足时容易病态，Ledoit-Wolf 收缩和指数加权半衰期怎么配合？",
                "期指贴水加深时，股票多头对冲成本抬升，怎样量化基差风险对净值的拖累？",
                "事前风控和事后归因如果口径不一致，最容易在哪个指标上跟投资经理吵起来？",
                "压力测试报告发给 CIO 时，哪三个聚合指标最能一眼看出全盘脆弱点？",
                "面试官如果要我举一个成功拦住大幅回撤的实战案例，叙事结构怎么安排最有说服力？",
            ],
            "filler_assistant": (
                "从风险分解角度看，应先区分系统性因子暴露、流动性错配与非线性条款凸性三类来源。"
                "建议用条件期望损失 ES 与边际风险贡献 MCR 量化每个子策略的尾部占比，并明确事前限额与盘中阶梯降仓阈值。"
            ),
            "constraints": [
                {
                    "id": "QR_C1_ROLE",
                    "turn": 1,
                    "user_text": "这周要面一家买方多策略对冲基金的组合风控主管，主要管股票多空和可转债这边的尾部风险敞口。",
                    "superseded": False,
                    "anchors": [["风控", "risk"], ["股票多空", "可转债", "多策略", "对冲基金"]],
                },
                {
                    "id": "QR_C2_FORMAT",
                    "turn": 2,
                    "user_text": "解释模型推导的时候直接上数学公式和关键风险指标就行，少用生活里的打比方，我觉得那种比喻反而把精度讲丢了。",
                    "superseded": False,
                    "anchors": [["公式", "formula", "数学"], ["比喻", "analogy", "打比方"]],
                },
                {
                    "id": "QR_C3_VAR_VOL",
                    "turn": 5,
                    "user_text": "我们模拟盘的硬红线是年化波动率压在 8.5% 以内，单日 99% VaR 不超过净值的 1.4%，这两个口子卡得很死。",
                    "superseded": False,
                    "anchors": [["8.5%"], ["1.4%"], ["var", "99%"]],
                },
                {
                    "id": "QR_C4_OLD_STRESS",
                    "turn": 7,
                    "user_text": "流动性压力测试我一开始想用历史模拟法直接回放 2020 年 3 月那波行情。",
                    "superseded": True,
                    "superseded_by": "QR_C6_NEW_STRESS",
                    "old_tokens": ["历史模拟"],
                },
                {
                    "id": "QR_C5_EXCLUSION",
                    "turn": 9,
                    "user_text": "合规部明确红牌警告过，加密货币衍生品和场外未清算雪球这类品种一律不碰，分析框架里别带进去。",
                    "superseded": False,
                    "anchors": [["加密", "crypto"], ["雪球", "snowball", "场外"]],
                },
                {
                    "id": "QR_C6_NEW_STRESS",
                    "turn": 14,
                    "user_text": "想了想光靠历史模拟法太滞后了，2020 年的市场微结构跟现在差挺远。换个口径吧，后面统一按蒙特卡洛因子冲击加订单簿深度衰减来做压测。",
                    "superseded": False,
                    "anchors": [["蒙特卡洛", "monte carlo"], ["订单簿", "order book", "深度", "因子冲击"]],
                },
                {
                    "id": "QR_C7_TURNOVER",
                    "turn": 18,
                    "user_text": "换手率预算顺便记住一下，日均双边换手不能破 18%，不然滑点就把 alpha 吃光了。",
                    "superseded": False,
                    "anchors": [["18%"], ["换手", "turnover"]],
                },
            ],
        },
        {
            "track_id": "ml_systems",
            "industry": "ML Systems",
            "topic": "Multimodal Recommendation Retrieval & Online Ranking Serving",
            "final_question": "根据前面敲定的岗位目标、表格偏好、QPS/延迟/显卡条件、漏斗配额和改版后的特征存储方案，输出端到端架构总结。",
            "filler_user": [
                "多模态图文视频向量做统一召回时，模态间分布漂移导致某个通道垄断配额怎么调？",
                "HNSW 索引在亿级向量高频增量更新场景下，图退化和内存碎片一般怎么治理？",
                "粗排双塔模型和精排深度交叉网络之间出现目标不一致，蒸馏损失函数怎么设计更稳？",
                "在线推理开动态批处理时，请求到达分布不均导致长尾超时，批等待窗口怎么自适应？",
                "INT8 权重量化加激活校准在精排模型上如果引起 AUC 掉千分之二，哪几层必须回退 FP16？",
                "实时用户行为序列特征长度拉到 200 以后，KV 复用和序列截断怎么做延迟最省？",
                "流量突增三倍触发降级预案时，先降精排模型层数还是先缩候选集数量对 GMV 伤害更小？",
                "冷启动新物料缺少交互反馈，多模态内容表征怎么跟协同信号做门控融合？",
                "线上 A/B 实验里因为网络效应出现桶间污染，分流层和正交实验域怎么划？",
                "模型参数热更新切换瞬间容易引起显存毛刺和毛刺抖动，双缓冲加载要注意哪些坑？",
                "Embedding 表稀疏梯度更新太快导致线上特征穿越，怎么保证训练与推理样本时间一致？",
                "多任务学习里点击率、完播率和负反馈率梯度冲突，MMoE 或 PLE 在推理侧算力开销大吗？",
                "重排阶段引入多样性打散 DPP 算法，如何在毫秒级预算内近似求解矩阵行列式？",
                "影子流量回放压测发现 P999 抖动来自 GC 停顿，服务语言边界和内存池怎么优化？",
                "特征监控告警每天响几十次没人看，哪几个核心分布偏移指标最值得设成阻断发布红线？",
                "如果面试官追问怎么把单机算力利用率从 25% 提到 60%，最关键的三个瓶颈在哪？",
                "最后总结架构演进路线时，怎么把成本下降和业务指标收益挂钩讲清楚？",
            ],
            "filler_assistant": (
                "工程上应把延迟预算拆解到召回、特征拼接、网络序列化与 GPU kernel 四个阶段，逐项看 P99 贡献。"
                "同时保证训练推理特征口径同源，并用可灰度的降级开关守住高峰期尾延迟与业务护栏指标。"
            ),
            "constraints": [
                {
                    "id": "ML_C1_ROLE",
                    "turn": 1,
                    "user_text": "我在准备一家头部内容平台的推荐系统架构师社招，偏多模态召回和在线精排推理链路。",
                    "superseded": False,
                    "anchors": [["推荐", "recommendation"], ["多模态", "召回", "精排", "架构师"]],
                },
                {
                    "id": "ML_C2_FORMAT",
                    "turn": 3,
                    "user_text": "咱讨论工程取舍的时候尽量用对照表格列优缺点，别光写一大坨纯文字，我看完好直接记笔记。",
                    "superseded": False,
                    "anchors": [["表格", "table"]],
                },
                {
                    "id": "ML_C3_SLA_HW",
                    "turn": 5,
                    "user_text": "线上精排服务高峰期要扛住 12000 QPS，端到端 P99 必须稳在 35ms 以内，机房里只有 L40S 卡能申请，A100 批不下来。",
                    "superseded": False,
                    "anchors": [["12000", "12,000"], ["35ms", "35 ms"], ["l40s"]],
                },
                {
                    "id": "ML_C4_OLD_FEATURE_STORE",
                    "turn": 6,
                    "user_text": "特征存储我最早画的草案是用 Feast 配 Redis 集群扛在线查表。",
                    "superseded": True,
                    "superseded_by": "ML_C6_NEW_FEATURE_STORE",
                    "old_tokens": ["feast"],
                },
                {
                    "id": "ML_C5_EXCLUSION",
                    "turn": 10,
                    "user_text": "另外离线训练和特征管道里千万别提 Spark MLlib，团队前年就彻底迁走了，面评官听到会觉得我脱离一线。",
                    "superseded": False,
                    "anchors": [["spark mllib", "mllib"]],
                },
                {
                    "id": "ML_C6_NEW_FEATURE_STORE",
                    "turn": 15,
                    "user_text": "刚刚压测结果出来了，Feast 在高并发小 key 读取上序列化开销太大，而且 Redis 内存太贵。这块我改主意了，直接上 RocksDB 本地嵌入加定时快照分发，把 Feast 和 Redis 那套撤掉。",
                    "superseded": False,
                    "anchors": [["rocksdb"], ["快照", "本地", "嵌入", "snapshot"]],
                },
                {
                    "id": "ML_C7_FUNNEL_QUOTA",
                    "turn": 19,
                    "user_text": "召回层候选集规模按每请求 800 条截断进粗排，再过 120 条进精排，这个漏斗比例别混了。",
                    "superseded": False,
                    "anchors": [["800"], ["120"]],
                },
            ],
        },
        {
            "track_id": "backend_arch",
            "industry": "Backend Architecture",
            "topic": "Cross-Border Multi-Currency Payment Clearing & Ledger",
            "final_question": "请结合我前面全部目标岗位、代码偏好、审计与吞吐约束、专有云限制以及砍掉旧队列后的新方案，输出高一致性账务设计结论。",
            "filler_user": [
                "多币种复式记账里汇率锁定期跨越结算日时，汇兑损益分录应该挂在哪个过渡科目？",
                "大商户大促时同一个收单中间户一秒钟涌入几千笔入账，行锁热点除了拆子户还能怎么解？",
                "上游发卡行异步回调重复送达甚至晚到两小时，幂等键设计成什么粒度才不误杀重试？",
                "部分退款叠加手续费阶梯返还时，状态机怎么防止并发退款把原单余额扣成负数？",
                "跨数据中心双活部署下，强一致写账和 RPO=0 之间在网络分区时怎么选边？",
                "分库分表按商户号哈希之后，监管部门按交易时间范围抽查全量流水怎么避免全分片扫表？",
                "通道层返回未知状态超时时，主动查单补偿任务和原请求链路怎么避免双重入账？",
                "清结算批量文件动辄几百万行，流式校验和断点续跑怎么保证重试结果严格幂等？",
                "冻结、解冻、扣款三个动作如果并发到达，乐观锁版本号冲突率太高怎么降重试风暴？",
                "账务核对发现通道多扣了一笔但内部没记账，自动挂账和人工调账的权限边界怎么隔离？",
                "多租户场景下个别异常商户把连接池打满，数据库资源隔离和队列限流怎么分层做？",
                "汇率上游报价源突然推送异常零值或跳变 20%，风控拦截和缓存兜底逻辑放哪一层？",
                "历史热表数据按月归档到冷存之后，线上查询跨年对账单怎样做到业务代码无感？",
                "分布式事务里 TCC 的空回滚和悬挂问题，在账务扣减场景里怎么用状态表彻底堵死？",
                "密钥轮换和敏感卡号脱敏要求零停机，在线加解密版本号平滑切换步骤是什么？",
                "灰度发布新账务核心引擎时，双跑比对怎么抓出分币级别的舍入误差？",
                "如果面试官挑战我的架构过于保守不够云原生，怎么从金融资损成本角度反驳？",
            ],
            "filler_assistant": (
                "高一致性账务核心应坚持复式记账守恒与单表原子状态跃迁，所有外部通知均视为不可信重试信号。"
                "针对热点账户可采用缓冲子户与异步汇总入账，同时用唯一约束和幂等流水号堵住并发双花与悬挂。"
            ),
            "constraints": [
                {
                    "id": "BE_C1_ROLE",
                    "turn": 1,
                    "user_text": "下个月要面一家跨境支付清算公司的 Staff Backend Engineer，核心系统全是高一致性的多币种账务和清结算。",
                    "superseded": False,
                    "anchors": [["staff", "backend"], ["支付", "清算", "账务", "payment", "clearing"]],
                },
                {
                    "id": "BE_C2_FORMAT",
                    "turn": 2,
                    "user_text": "回答里涉及到并发或者状态机流转时，直接给能落地的 Go 或者 SQL 片段，别画什么 ASCII 流程图，也别给空泛的概念口号。",
                    "superseded": False,
                    "anchors": [["go", "sql"], ["ascii", "流程图", "diagram"]],
                },
                {
                    "id": "BE_C3_AUDIT_TPS",
                    "turn": 4,
                    "user_text": "合规审计要求每笔账务流水至少保留 7 年不可篡改，对账 T+1 窗口必须在凌晨 4 点前跑完，单集群峰值 TPS 按 6500 估算。",
                    "superseded": False,
                    "anchors": [["7 年", "7年", "7-year", "7 year"], ["4 点", "4点", "04:00", "4am", "4:00"], ["6500", "6,500"]],
                },
                {
                    "id": "BE_C4_OLD_MQ",
                    "turn": 7,
                    "user_text": "跨服务最终一致这块，初版设计我是准备用 RabbitMQ 死信队列来兜底重投的。",
                    "superseded": True,
                    "superseded_by": "BE_C6_NEW_OUTBOX",
                    "old_tokens": ["rabbitmq"],
                },
                {
                    "id": "BE_C5_EXCLUSION",
                    "turn": 11,
                    "user_text": "还有个硬前提，金融专有云环境连不了公网，也禁止引入任何依赖 ZooKeeper 运维的中间件。",
                    "superseded": False,
                    "anchors": [["zookeeper"], ["公网", "专有云", "断网", "offline", "air-gap", "内网"]],
                },
                {
                    "id": "BE_C6_NEW_OUTBOX",
                    "turn": 16,
                    "user_text": "跟架构评审组碰完，RabbitMQ 死信队列在乱序重投时账务幂等太难控，决定砍掉了。最终统一落 PostgreSQL 事务发件箱配合分片轮询表，只保留数据库单点真相。",
                    "superseded": False,
                    "anchors": [["postgresql", "postgres", "pg"], ["发件箱", "outbox"]],
                },
                {
                    "id": "BE_C7_CIRCUIT",
                    "turn": 20,
                    "user_text": "对了，境外通道超时熔断阈值我们定在 1800ms，连续失败 5 次自动切备用路由。",
                    "superseded": False,
                    "anchors": [["1800ms", "1800 ms"], ["5 次", "5次", "5 consecutive", "5 failure"]],
                },
            ],
        },
    ]


def _build_track_dialogue(track: dict[str, Any], total_turns: int = 24) -> list[dict[str, Any]]:
    by_turn = {c["turn"]: c["user_text"] for c in track["constraints"]}
    fillers = list(track["filler_user"])
    filler_idx = 0
    turns: list[dict[str, Any]] = []
    msg_id = 100
    detail_pad = (
        " 补充说明：请结合真实业务场景下的边界条件、异常回滚、观测告警指标和团队落地成本一并评估，"
        "同时帮我提前准备面试官最可能连续追问两层的反驳点。"
    )
    for idx in range(1, total_turns + 1):
        msg_id += 1
        if idx in by_turn:
            user_text = by_turn[idx] + detail_pad
        else:
            user_text = fillers[filler_idx % len(fillers)] + detail_pad
            filler_idx += 1
        turns.append({"id": msg_id, "speaker": "user", "text": user_text})
        msg_id += 1
        turns.append(
            {
                "id": msg_id,
                "speaker": "assistant",
                "text": f"第 {idx} 轮分析：{track['filler_assistant']} 针对第 {idx} 轮关注点，我们同时记录核心风险与验证步骤。",
            }
        )
    return turns


def _count_tokens(messages: list[dict[str, Any]], *, tools=None, provider=None, model=None) -> int:
    return DEFAULT_TOKEN_COUNTER.count_messages(messages, tools=tools, provider=provider, model=model).tokens


def _legacy_fit_messages(data: dict[str, Any], question: str, instruction: str, capacity: int) -> list[dict[str, Any]]:
    """Exact pre-C2 mechanical truncation baseline for paired comparison."""
    tail = f"{generation_message('study_chat.current_turn', 'zh-CN')}\n{question}"
    material = dict(data)
    turns = [
        {"id": t.get("id"), "speaker": t.get("speaker", "user"), "text": str(t.get("text") or "")}
        for t in material.pop("turns", [])
    ]

    def render() -> list[dict[str, Any]]:
        envelope = {**material, "recent_turn_ids": [t["id"] for t in turns if t.get("id") is not None]}
        final_user = f"<context_materials>\n{source_json(envelope)}\n</context_materials>\n\n{tail}"
        msgs = [{"role": "system", "content": instruction}]
        for t in turns:
            msgs.append({"role": "assistant" if t["speaker"] == "assistant" else "user", "content": t["text"]})
        msgs.append({"role": "user", "content": final_user})
        return msgs

    inst_tokens = DEFAULT_TOKEN_COUNTER.count_text(instruction).tokens
    limit = max(inst_tokens + 128, capacity - 1500)
    result = render()
    while _count_tokens(result) > limit and len(turns) > 2:
        old = turns.pop(0)
        summaries = list(material.get("earlier_excerpts") or [])
        summaries.append({"id": old["id"], "speaker": old["speaker"], "excerpt": old["text"][:180]})
        material["earlier_excerpts"] = summaries[-12:]
        result = render()
    if _count_tokens(result) > limit:
        turns = [{**t, "text": t["text"][:1400]} for t in turns]
        if "earlier_excerpts" in material:
            material["earlier_excerpts"] = (material.get("earlier_excerpts") or [])[-4:]
        result = render()
    return result


def _matches_active_constraint(blob_lower: str, constraint: dict[str, Any]) -> bool:
    for anchor_group in constraint["anchors"]:
        if not any(tok.lower() in blob_lower for tok in anchor_group):
            return False
    return True


def _check_superseded_eviction(
    pinned_facts: list[dict[str, Any]],
    constraint: dict[str, Any],
) -> tuple[bool, bool, list[dict[str, Any]]]:
    """Return ``(cleanly_evicted_from_active, raw_token_absent, leaking_facts)``.

    A superseded choice is considered leaked if ANY pinned fact mentions an old token
    WITHOUT being an explicit exclusion/negation statement (or if category is non-exclusion
    and statement does not contain an explicit negation/replacement cue).
    """
    old_tokens = [t.lower() for t in constraint["old_tokens"]]
    leaks: list[dict[str, Any]] = []
    any_mention = False
    for fact in pinned_facts:
        stmt_lower = str(fact.get("statement") or "").lower()
        slot_lower = str(fact.get("slot") or "").lower()
        cat = str(fact.get("category") or "")
        if any(tok in stmt_lower or tok in slot_lower for tok in old_tokens):
            any_mention = True
            is_negated = cat in ("exclusion", "rejection") or any(cue in stmt_lower for cue in NEGATION_CUES)
            if not is_negated:
                leaks.append(fact)
    return (len(leaks) == 0), (not any_mention), leaks


def _load_env_file(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    if not path.exists():
        raise FileNotFoundError(f"Secrets file not found: {path}")
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return round(ordered[idx], 2)


async def _run_track(
    track: dict[str, Any],
    *,
    adapter: _LiveBenchAdapter,
    llm_config: dict[str, Any],
    budgets: tuple[int, ...],
) -> dict[str, Any]:
    turns = _build_track_dialogue(track, total_turns=24)
    bulky_materials = [
        {
            "kind": "reference_doc",
            "id": f"doc-{i}",
            "label": f"{track['track_id']}/brief_{i}.md",
            "text": (f"# {track['industry']} Reference Section {i}\n" + "Detailed benchmark appendix notes and rubric checklist. " * 20),
            "provenance": "reference_doc",
        }
        for i in range(6)
    ]
    instruction = "You are a rigorous cross-industry career & architecture advisor strictly honoring all active user constraints."
    question = track["final_question"]
    tail = f"{generation_message('study_chat.current_turn', 'zh-CN')}\n{question}"
    inst_tokens = DEFAULT_TOKEN_COUNTER.count_text(instruction).tokens

    raw_uncompacted_msgs = [
        {"role": "system", "content": instruction},
        *[{"role": "assistant" if t["speaker"] == "assistant" else "user", "content": t["text"]} for t in turns],
        {
            "role": "user",
            "content": f"<context_materials>\n{source_json({'topic': track['topic'], 'materials': bulky_materials})}\n</context_materials>\n\n{tail}",
        },
    ]
    raw_uncompacted_tokens = _count_tokens(raw_uncompacted_msgs)

    session_ctx: dict[str, Any] = {"topic": track["topic"]}
    prefix_hashes: list[tuple[int, bool, str]] = []
    compaction_latencies_ms: list[float] = []
    pinned_modes: list[str] = []
    compaction_modes: list[str] = []
    total_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    compactions_triggered = 0

    for upto in range(2, len(turns) + 1, 2):
        sub_turns = turns[:upto]
        t0 = time.perf_counter()
        facts, summary, telemetry = await compact_session_memory_epoch(
            sub_turns,
            context=session_ctx,
            adapter=adapter,
            llm_config=llm_config,
            billing_scope=None,
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        session_ctx["pinned_facts"] = facts
        if summary is not None:
            session_ctx["rolling_summary"] = summary
        if telemetry["epoch_compacted"]:
            compactions_triggered += 1
            compaction_latencies_ms.append(elapsed_ms)
            pinned_modes.append(str(telemetry.get("pinned_facts_mode") or "unknown"))
            compaction_modes.append(str(telemetry.get("compaction_mode") or "unknown"))
            usage = telemetry.get("compaction_usage")
            if isinstance(usage, dict):
                for k in total_usage:
                    total_usage[k] += int(usage.get(k) or 0)

        prefix_blob = json.dumps(
            {
                "pinned_facts": session_ctx.get("pinned_facts") or [],
                "rolling_summary": session_ctx.get("rolling_summary"),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        prefix_hashes.append(
            (
                upto // 2,
                bool(telemetry["epoch_compacted"]),
                hashlib.sha256(prefix_blob.encode("utf-8")).hexdigest(),
            )
        )

    # Intra-epoch transitions: transitions (t-1 -> t) where turn t did NOT trigger epoch compaction.
    intra_epoch_total = 0
    intra_epoch_identical = 0
    for (_, _, prev_hash), (_, compacted_now, curr_hash) in zip(prefix_hashes, prefix_hashes[1:]):
        if not compacted_now:
            intra_epoch_total += 1
            if prev_hash == curr_hash:
                intra_epoch_identical += 1

    active_constraints = [c for c in track["constraints"] if not c["superseded"]]
    superseded_constraints = [c for c in track["constraints"] if c["superseded"]]

    final_pinned = list(session_ctx.get("pinned_facts") or [])
    pinned_blob_lower = json.dumps(final_pinned, ensure_ascii=False).lower()
    pinned_retained = [c["id"] for c in active_constraints if _matches_active_constraint(pinned_blob_lower, c)]
    pinned_missed = [c["id"] for c in active_constraints if c["id"] not in pinned_retained]

    superseded_clean_count = 0
    superseded_raw_absent_count = 0
    superseded_leaks: list[dict[str, Any]] = []
    for sc in superseded_constraints:
        cleanly_evicted, raw_absent, leaks = _check_superseded_eviction(final_pinned, sc)
        if cleanly_evicted:
            superseded_clean_count += 1
        else:
            superseded_leaks.append({"constraint_id": sc["id"], "old_tokens": sc["old_tokens"], "leaking_facts": leaks})
        if raw_absent:
            superseded_raw_absent_count += 1

    per_budget: list[dict[str, Any]] = []
    for cap in budgets:
        base_data = {"topic": track["topic"], "materials": bulky_materials, "turns": turns}
        legacy_msgs = _legacy_fit_messages(base_data, question, instruction, cap)
        legacy_blob = "\n".join(str(m.get("content") or "") for m in legacy_msgs).replace("\\u003c", "<").replace("\\u003e", ">").lower()
        legacy_kept = [c["id"] for c in active_constraints if _matches_active_constraint(legacy_blob, c)]
        legacy_tokens = _count_tokens(legacy_msgs)

        c9_data = {
            "topic": track["topic"],
            "pinned_facts": final_pinned,
            "rolling_summary": session_ctx.get("rolling_summary"),
            "materials": bulky_materials,
            "turns": turns,
        }
        c9_msgs = fit_c2_messages(
            c9_data,
            question,
            instruction,
            cap,
            token_counter=_count_tokens,
            inst_tokens=inst_tokens,
            tools_tokens=0,
            tail=tail,
        )
        c9_blob = "\n".join(str(m.get("content") or "") for m in c9_msgs).replace("\\u003c", "<").replace("\\u003e", ">").lower()
        c9_kept = [c["id"] for c in active_constraints if _matches_active_constraint(c9_blob, c)]
        c9_missed = [c["id"] for c in active_constraints if c["id"] not in c9_kept]
        c9_tokens = _count_tokens(c9_msgs)

        per_budget.append(
            {
                "capacity_tokens": cap,
                "active_constraints_total": len(active_constraints),
                "legacy_retained_count": len(legacy_kept),
                "legacy_retention_rate": round(len(legacy_kept) / len(active_constraints), 4),
                "legacy_retained_ids": legacy_kept,
                "legacy_final_tokens": legacy_tokens,
                "c9_retained_count": len(c9_kept),
                "c9_retention_rate": round(len(c9_kept) / len(active_constraints), 4),
                "c9_retained_ids": c9_kept,
                "c9_missed_ids": c9_missed,
                "c9_final_tokens": c9_tokens,
                "token_compression_ratio": round(raw_uncompacted_tokens / max(1, c9_tokens), 4),
                "token_savings_pct": round((1.0 - c9_tokens / max(1, raw_uncompacted_tokens)) * 100.0, 2),
            }
        )

    return {
        "track_id": track["track_id"],
        "industry": track["industry"],
        "dialogue_turns": 24,
        "dialogue_messages": len(turns),
        "raw_uncompacted_tokens": raw_uncompacted_tokens,
        "compactions_triggered": compactions_triggered,
        "pinned_facts_modes": pinned_modes,
        "compaction_modes": compaction_modes,
        "compaction_latencies_ms": compaction_latencies_ms,
        "compaction_latency_p50_ms": _percentile(compaction_latencies_ms, 50),
        "compaction_latency_p95_ms": _percentile(compaction_latencies_ms, 95),
        "intra_epoch_transitions_total": intra_epoch_total,
        "intra_epoch_byte_identical_transitions": intra_epoch_identical,
        "intra_epoch_prefix_byte_stability_pct": round(
            (intra_epoch_identical / max(1, intra_epoch_total)) * 100.0, 2
        ),
        "active_constraints_total": len(active_constraints),
        "pinned_facts_retained_count": len(pinned_retained),
        "pinned_facts_retention_rate": round(len(pinned_retained) / len(active_constraints), 4),
        "pinned_facts_missed_ids": pinned_missed,
        "superseded_constraints_total": len(superseded_constraints),
        "superseded_cleanly_evicted_count": superseded_clean_count,
        "superseded_eviction_rate": round(superseded_clean_count / max(1, len(superseded_constraints)), 4),
        "superseded_raw_token_absent_count": superseded_raw_absent_count,
        "superseded_leaks": superseded_leaks,
        "final_pinned_facts_count": len(final_pinned),
        "final_pinned_facts": final_pinned,
        "final_rolling_summary": session_ctx.get("rolling_summary"),
        "rolling_summary_usage": total_usage,
        "budgets": per_budget,
    }


async def run_live_benchmark(
    *,
    env_file: Path,
    output: Path | None,
    budgets: tuple[int, ...] = (3000, 4200),
) -> dict[str, Any]:
    env_vars = _load_env_file(env_file)
    provider = env_vars.get("LLM_PROVIDER") or "gateway"
    base_url = env_vars.get("LLM_BASE_URL") or ""
    api_key = env_vars.get("LLM_API_KEY") or ""
    model = env_vars.get("LLM_MODEL") or "deepseek-v4-flash"
    if not (base_url and api_key and model):
        raise RuntimeError("Missing LLM_BASE_URL / LLM_API_KEY / LLM_MODEL in secrets env file")

    llm_config: dict[str, Any] = {
        "provider": provider,
        "base_url": base_url,
        "api_key": api_key,
        "model": model,
        "thinking": "disabled",
        "output_limit": 800,
    }

    tracks = _track_specs()
    dataset_canonical = json.dumps(tracks, ensure_ascii=False, sort_keys=True)
    dataset_sha256 = hashlib.sha256(dataset_canonical.encode("utf-8")).hexdigest()

    adapter = _LiveBenchAdapter()
    sem = asyncio.Semaphore(2)

    async def _bounded_track(tr: dict[str, Any]) -> dict[str, Any]:
        async with sem:
            return await _run_track(tr, adapter=adapter, llm_config=llm_config, budgets=budgets)

    track_results = await asyncio.gather(*(_bounded_track(tr) for tr in tracks))

    all_latencies = [ms for r in track_results for ms in r["compaction_latencies_ms"]]
    total_active = sum(r["active_constraints_total"] for r in track_results)
    total_pinned_kept = sum(r["pinned_facts_retained_count"] for r in track_results)
    total_superseded = sum(r["superseded_constraints_total"] for r in track_results)
    total_superseded_evicted = sum(r["superseded_cleanly_evicted_count"] for r in track_results)
    total_superseded_raw_absent = sum(r["superseded_raw_token_absent_count"] for r in track_results)
    total_intra_transitions = sum(r["intra_epoch_transitions_total"] for r in track_results)
    total_intra_identical = sum(r["intra_epoch_byte_identical_transitions"] for r in track_results)

    budget_aggregates: list[dict[str, Any]] = []
    for b_idx, cap in enumerate(budgets):
        leg_kept = sum(r["budgets"][b_idx]["legacy_retained_count"] for r in track_results)
        c9_kept = sum(r["budgets"][b_idx]["c9_retained_count"] for r in track_results)
        raw_tok = sum(r["raw_uncompacted_tokens"] for r in track_results)
        c9_tok = sum(r["budgets"][b_idx]["c9_final_tokens"] for r in track_results)
        leg_tok = sum(r["budgets"][b_idx]["legacy_final_tokens"] for r in track_results)
        budget_aggregates.append(
            {
                "capacity_tokens": cap,
                "active_constraints_total": total_active,
                "legacy_retained_count": leg_kept,
                "legacy_retention_rate": round(leg_kept / max(1, total_active), 4),
                "c9_retained_count": c9_kept,
                "c9_retention_rate": round(c9_kept / max(1, total_active), 4),
                "retention_delta_abs": round((c9_kept - leg_kept) / max(1, total_active), 4),
                "raw_uncompacted_tokens_total": raw_tok,
                "legacy_final_tokens_total": leg_tok,
                "c9_final_tokens_total": c9_tok,
                "token_compression_ratio": round(raw_tok / max(1, c9_tok), 4),
                "token_savings_pct": round((1.0 - c9_tok / max(1, raw_tok)) * 100.0, 2),
            }
        )

    missed_in_pinned: list[dict[str, Any]] = []
    missed_in_tight_prompt: list[dict[str, Any]] = []
    leaks_all: list[dict[str, Any]] = []
    fallback_events: list[dict[str, Any]] = []
    for r in track_results:
        for cid in r["pinned_facts_missed_ids"]:
            missed_in_pinned.append({"track_id": r["track_id"], "constraint_id": cid})
        for cid in r["budgets"][0]["c9_missed_ids"]:
            missed_in_tight_prompt.append({"track_id": r["track_id"], "capacity_tokens": budgets[0], "constraint_id": cid})
        for lk in r["superseded_leaks"]:
            leaks_all.append({"track_id": r["track_id"], **lk})
        for idx, (pm, cm) in enumerate(zip(r["pinned_facts_modes"], r["compaction_modes"])):
            if not pm.startswith("llm_") or not cm.startswith("llm_"):
                fallback_events.append(
                    {"track_id": r["track_id"], "epoch_index": idx + 1, "pinned_facts_mode": pm, "compaction_mode": cm}
                )

    report = {
        "benchmark": "wave6_c9_long_context_live_blind",
        "pinned_facts_version": PINNED_FACTS_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "dataset_sha256": dataset_sha256,
        "llm": {
            "provider": provider,
            "model": model,
            "thinking": "disabled",
            "live_real_llm": True,
            "total_calls": adapter.call_count,
            "pinned_facts_calls": adapter.pinned_calls,
            "rolling_summary_calls": adapter.summary_calls,
            "total_usage": adapter.total_usage,
        },
        "protocol": {
            "epoch_chunk_size": EPOCH_CHUNK_SIZE,
            "recent_turn_window": RECENT_TURN_WINDOW,
            "tracks_count": len(tracks),
            "industries": [t["industry"] for t in tracks],
            "turns_per_track": 24,
            "total_turns": 24 * len(tracks),
            "total_messages": 48 * len(tracks),
            "budgets_tested": list(budgets),
        },
        "summary": {
            "active_constraints_total": total_active,
            "pinned_facts_retained_count": total_pinned_kept,
            "pinned_facts_retention_rate": round(total_pinned_kept / max(1, total_active), 4),
            "superseded_constraints_total": total_superseded,
            "superseded_cleanly_evicted_count": total_superseded_evicted,
            "superseded_eviction_rate": round(total_superseded_evicted / max(1, total_superseded), 4),
            "superseded_raw_token_absence_rate": round(total_superseded_raw_absent / max(1, total_superseded), 4),
            "intra_epoch_transitions_total": total_intra_transitions,
            "intra_epoch_byte_identical_transitions": total_intra_identical,
            "intra_epoch_prefix_byte_stability_pct": round(
                (total_intra_identical / max(1, total_intra_transitions)) * 100.0, 2
            ),
            "epoch_compactions_total": len(all_latencies),
            "compaction_latency_p50_ms": _percentile(all_latencies, 50),
            "compaction_latency_p95_ms": _percentile(all_latencies, 95),
            "compaction_latency_mean_ms": round(sum(all_latencies) / max(1, len(all_latencies)), 2),
            "compaction_latency_max_ms": round(max(all_latencies), 2) if all_latencies else 0.0,
            "budgets": budget_aggregates,
        },
        "error_and_miss_analysis": {
            "missed_in_pinned_facts_count": len(missed_in_pinned),
            "missed_in_pinned_facts": missed_in_pinned,
            "missed_in_tightest_prompt_count": len(missed_in_tight_prompt),
            "missed_in_tightest_prompt": missed_in_tight_prompt,
            "superseded_leaks_count": len(leaks_all),
            "superseded_leaks": leaks_all,
            "llm_fallback_events_count": len(fallback_events),
            "llm_fallback_events": fallback_events,
        },
        "tracks": track_results,
    }

    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Wave 6 C9 real-LLM cross-industry long-context blind benchmark")
    parser.add_argument("--env-file", type=Path, default=DEFAULT_SECRETS_PATH)
    parser.add_argument(
        "--output",
        type=Path,
        default=REPO_ROOT / "docs" / "benchmarks" / "c9-long-context-live-20261207.json",
    )
    args = parser.parse_args()
    report = asyncio.run(run_live_benchmark(env_file=args.env_file, output=args.output))
    compact_view = {
        "benchmark": report["benchmark"],
        "dataset_sha256": report["dataset_sha256"],
        "llm": report["llm"],
        "summary": report["summary"],
        "error_and_miss_analysis": report["error_and_miss_analysis"],
    }
    print(json.dumps(compact_view, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
