# RAG v3 Wave 3 端到端生成层三层闭环评测报告（30 题分层盲测）

- **生成时间**：`2026-12-15T11:52:14.536945+00:00`
- **检索栈（Plan D）**：`Qwen/Qwen3-Embedding-4B` (512d MRL) + `Qwen/Qwen3-Reranker-4B` | `chunker=tiktoken_v3_900_220_40` | `bypass_cache=True`
- **主生成模型（Generator）**：`deepseek-ai/DeepSeek-V3.2` (`family=deepseek`, `llm_calls=30`, `tokens=31318`)
- **异构裁判模型（Judge）**：`Qwen/Qwen2.5-72B-Instruct` (`family=qwen`, `heterogeneous=True`, `llm_calls=30`, `tokens=48041`)
- **样本规模**：30 题（20 可答覆盖精确参数 / 表格备注 / 口语改写 / 否定对比 / 多轮指代 + 10 超纲拒答），`degraded_cases=0`

## 1. 核心生成层三项指标

| 指标 | 实测得分 | 原始统计 | 口径说明 |
| --- | ---: | ---: | --- |
| **Faithfulness（忠实度）** | **100.00%** | `69/69`（Macro `100.00%`） | 原子断言被检索父块直接支撑的比例 |
| **Citation Accuracy（引用准确率）** | **98.53%** | `67/68`（Macro `98.75%`） | 带 `[Sk]` 引用断言可由对应 `[Sk]` 父块原文直接推出（非仅 ID 存在） |
| **Abstention Faithfulness（超纲诚实拒答率）** | **100.00%** | `10/10`（零编造引用 `10/10`） | 10 道超纲题诚实拒答且零编造事实/引用 |
| 可答端到端 Gold Recall@5 | — | `20/20` | 可答 20 题检索阶段命中真实目标文档 |
| 端到端零瑕疵通过率 | — | `29/30` | 30 题中忠实度、引用与拒答全通过题数 |

## 2. 自动三桶错误归因

| 归因桶 | 题数 | 涉及题目 ID | 说明 |
| --- | ---: | --- | --- |
| **① 没召回（检索层）** | 0 | 无 | 目标文档未进入最终召回且非阈值误杀，或超纲题检索阶段泄漏无关文档导致未拒答 |
| **② 召回了但生成脑补或漏用（生成层）** | 1 | `bt-69` | 目标证据已召回（或超纲已拒答），但生成阶段出现脑补断言、引用错配或漏用证据 |
| **③ 拒答误杀（阈值层）** | 0 | 无 | 目标文档已进入候选池却被精排/拒答阈值误杀导致空召回 |

## 3. 分层明细（By Stratum）

| 分层 | 题数 | Gold Recall | Faithfulness | Citation Accuracy | Abstention / 全通过 |
| --- | ---: | ---: | ---: | ---: | ---: |
| `exact_identifier` | 4 | `4/4` | 100.0% (`15/15`) | 100.0% (`15/15`) | `4/4` |
| `multi_turn_anaphora` | 4 | `4/4` | 100.0% (`12/12`) | 91.7% (`11/12`) | `3/4` |
| `negation_and_contrast` | 4 | `4/4` | 100.0% (`13/13`) | 100.0% (`12/12`) | `4/4` |
| `semantic_paraphrase` | 4 | `4/4` | 100.0% (`21/21`) | 100.0% (`21/21`) | `4/4` |
| `table_and_slide_notes` | 4 | `4/4` | 100.0% (`8/8`) | 100.0% (`8/8`) | `4/4` |
| `unanswerable_ood` | 10 | — | — | — | 拒答 `10/10`（检索拒答 `6/10`） |

## 4. 非满分案例逐题诊断

### `bt-69` · `multi_turn_anaphora` · ② 召回了但生成脑补或漏用（生成层）
- **问题**：那它的共享内存和构建内存每百万条大概要占多少？
- **目标文档**：`['blind_pg_hnsw_filter']` | **实际召回**：`['blind_pg_hnsw_filter', 'dev_milvus_ivfpq_docx', 'blind_pg_hnsw_affirmative_distractor']`
- **裁判结论**：`faithfulness=4/4`, `citation=3/4`, `is_refusal=False`, `answered=True` — 生成器的回答基本准确，但第 4 条原子声明的引用不完全支持其内容。
  - 失分断言 #4: 「这种半精度存储方式在节省一半内存的同时，对余弦相似度排序的精度影响几乎可以忽略。」 (`cites=[1, 2]`, `supported=True`, `cite_ok=False`) — S1 中提到半精度存储对余弦排序精度几乎无损，但 S2 中没有具体提到这一点，因此不能仅凭 S2 确认。

## 5. 四维 `rag_lineage` 追溯快照示例

```json
{
  "doc_versions": [
    {
      "document_id": 15,
      "title": "pgvector_hnsw_multitenant",
      "raw_sha256": "6a23819467ee0539d5d50fd1b1f2753a72b1443507d84aef8c5d3d92dc6ef5f8",
      "updated_at": "2026-12-15T11:48:55.670310+00:00"
    },
    {
      "document_id": 16,
      "title": "pgvector_unfiltered_ann",
      "raw_sha256": "04136399fd1ca5744d158499bbdb4ef2e2bf8cbbfa2dfcaa01efe55e4ee4092c",
      "updated_at": "2026-12-15T11:48:55.670310+00:00"
    },
    {
      "document_id": 13,
      "title": "dev_ann_ivfpq_quantization",
      "raw_sha256": "b036919c25a3a1409f16eee4477988996367f2e0a8f108116850974466814a18",
      "updated_at": "2026-12-15T11:48:55.670310+00:00"
    },
    {
      "document_id": 88,
      "title": "case_xp-rag-04",
      "raw_sha256": "5742e693083da49850416dc654fa0f06513903d2762e49789656fd032c902d7b",
      "updated_at": "2026-12-15T11:48:55.670310+00:00"
    }
  ],
  "index_version": {
    "chunker_version": "tiktoken_v3_900_220_40",
    "embedding_model": "Qwen/Qwen3-Embedding-4B",
    "embed_dim": 512,
    "rerank_model": "Qwen/Qwen3-Reranker-4B"
  },
  "prompt_version": "study-chat-prompts-v4",
  "chat_model": "deepseek-ai/DeepSeek-V3.2"
}
```
