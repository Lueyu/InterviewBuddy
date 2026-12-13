"""CLI 与后台进程装配入口层：统一后台 Worker、告警 Worker、Prompt/工具/考试钩子装配与初始化种子。

依赖边界：与 `app.api` 同属顶层入口层，可按需装配 `app.domains`、`app.ai`、`app.platform` 与基础设施。
"""

__all__ = ["agent_tools_catalog", "capability_plugins", "exam_hooks_catalog", "personal_startup", "prompt_catalog", "seed", "showcase", "workers"]
