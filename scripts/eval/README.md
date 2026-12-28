# InterviewBuddy 全栈评测与仿真中心 (`scripts/eval/`)

所有全栈离线门禁、Tier-1 80 题北极星四阶实测（48 DEV / 32 SHA-256 锁定 BLIND）、12 域 309 端到端场景、100% 前端真实点击闭环、轨道二视觉审计、Tier-3 跨行业 Pack 泛化门禁，以及 50 正交动态非合作 Persona 用户仿真与归纳式 Error Analysis，全部统一归拢在本目录中。

## 目录结构

```text
scripts/eval/
├── README.md                  # 本目录导航与维护说明
├── __init__.py                # 共享常量、12 域、8 套 Profile、红线与停止码
├── eval_cli.py                # 唯一 CLI 入口 (smoke / full / recheck / judge / finalize / upload / analyze)
├── core/                      # [核心层] 运行配置、预算熔断、场景模型、Class A 硬断言、L1 25 项离线门禁
│   ├── config.py
│   ├── budget.py
│   ├── scenarios.py
│   ├── assertions.py
│   └── l1_runner.py
├── catalogs/                  # [用例数据层] 全部静态场景、北极星评测集与动态画像集中管理
│   ├── domains/               # 12 个业务域 × 309 个场景 (一域一 JSON)
│   ├── northstar/             # Tier-1 80 题四阶北极星评测集 (48 DEV + 32 SHA-256 锁定 BLIND)
│   └── personas/              # 50 个正交动态非合作仿真画像 (45 正交 5×3×3 + 5 渐进对抗/边缘)
│       └── personas_50.json
├── runners/                   # [执行引擎层] L2 接口/对话 + 50 动态画像 + L3 Playwright 真浏览器
│   ├── l2_simulator.py        # L2 调度与固定剧本多轮 SSE 执行
│   ├── executors/             # 模块化后端 API / IDOR / Harness / 红队 / 并发 / 多媒体执行器
│   ├── persona_sim/           # 50 动态非合作 Persona 仿真与 Sim2Real 校准
│   │   ├── schema.py          #   PersonaSpec 与正交矩阵校验
│   │   ├── dynamic_runner.py  #   结构化 JSON 多轮交互、盘中 HITL、写清理与 stop_reason
│   │   └── sim2real.py        #   拟真度审计 & 真实反馈抓拍蒸馏画像
│   └── browser/               # L3 Playwright 双视口 (1440/390) 点击闭环 + 视觉审计 + 浏览器画像探针
│       ├── l3_playwright.py
│       ├── l3_browser.mjs
│       ├── l3_persona_driver.mjs
│       └── flows/             #   100% 前端页面点击流与视觉排版探针
├── judging/                   # [评判与报告层] Stage B 跨家族分流、聚类工单、归纳式 Error Analysis、中文报告
│   ├── stage_b_judge.py
│   ├── clustering.py
│   ├── error_analysis.py
│   └── report_zh.py
└── tests/                     # [引擎自检单测] 锁死路由覆盖率、正交矩阵、北极星闭环与跨行业 Pack 泛化
    ├── test_eval_cli.py
    ├── test_comprehensive_eval_suite.py
    ├── test_northstar_eval.py
    ├── test_tier3_pack_generalization.py
    └── test_persona_sim.py
```

## 8 套按需 Profile

| Profile | 内容 | 单模型 Jobs | 预算熔断上限 |
|---|---|---:|---:|
| `quick` | 日常冒烟 | 59 | ¥10 |
| `harness` | Agent Harness 8 子系统 + 6 组熔断双向校准 | 79 | ¥35 |
| `ui` | 前端 E2E + 24 场景轨道二双主题视觉精雕审计 | 58 | ¥25 |
| `e2e` | 100% 前端路由/子 Tab 真实点击闭环 | 68 | ¥25 |
| `security` | 认证 + 9 资源 IDOR 越权 + 24 安全红队 | 58 | ¥30 |
| `ai-quality` | 对话、RAG 定量金标、评分单调性、记忆与路由 | 104 | ¥80 |
| `persona-sim` | 50 正交动态非合作仿真用户 × k=3 (`Pass^3`) | 150 | ¥120 |
| `full` | 12 域 309 场景全栈总检 | 341 | ¥200 |

## 常用维护命令

```bash
# 运行全部评测引擎自检单测（零外部调用，约 2 秒）
python -m pytest scripts/eval/tests -v --tb=short

# 按需运行某一 Profile（示例：50 动态画像 / 前端点击闭环 / Harness 校准）
python scripts/eval/eval_cli.py full --profile persona-sim --target local
python scripts/eval/eval_cli.py full --profile e2e --target ecs
python scripts/eval/eval_cli.py full --profile harness --target ecs

# 对已有批次执行归纳式 Error Analysis，或从真实反馈抓拍蒸馏接地画像
python scripts/eval/eval_cli.py analyze --run-dir .agent-runs/<run_id>
python scripts/eval/eval_cli.py analyze --target ecs --seed-from-snapshots
```
