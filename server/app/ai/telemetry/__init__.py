"""AI 可观测性底座：OpenTelemetry GenAI Span 追踪、Prometheus 指标、四层脱敏诊断、告警与开发遥测分析。"""

__all__ = [
    "BATTLE_SPAN_NAMES",
    "alerts",
    "analytics",
    "chat_span_builders",
    "chat_trace",
    "diagnostics",
    "http_middleware",
    "metrics",
    "persist_chat_otel_trace",
    "push_trace_otlp_http",
    "record_battle_spans",
    "record_rag_pipeline_spans",
    "tracing",
]


def __getattr__(name: str):
    if name in ("BATTLE_SPAN_NAMES", "push_trace_otlp_http"):
        from app.ai.telemetry import tracing

        return getattr(tracing, name)
    if name == "chat_span_builders":
        from app.ai.telemetry import chat_span_builders

        return chat_span_builders
    if name == "chat_trace":
        from app.ai.telemetry import chat_trace

        return chat_trace
    if name == "persist_chat_otel_trace":
        from app.ai.telemetry.chat_trace import persist_chat_otel_trace

        return persist_chat_otel_trace
    if name in ("record_battle_spans", "record_rag_pipeline_spans"):
        from app.ai.telemetry import chat_span_builders

        return getattr(chat_span_builders, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
