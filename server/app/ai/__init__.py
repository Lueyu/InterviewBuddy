"""AI Agent 核心引擎底座：编排控制面（harness）、混合检索（rag）、双层记忆（memory）、模型网关（llm）、评估（eval）与遥测（telemetry）。

依赖边界：仅允许向下依赖 `app.platform`、`app.models`、`app.config`、`app.db`；严禁反向导入 `app.domains`、`app.api` 或 `app.entrypoints`。
"""

__all__ = ["eval", "harness", "llm", "memory", "primitives", "rag", "telemetry"]
