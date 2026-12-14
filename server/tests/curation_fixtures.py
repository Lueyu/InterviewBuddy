"""Model-boundary fixtures for database and curation contract tests only."""
import json
from types import SimpleNamespace

from app.domains.bank import autonomous_curation as curation


def inject_curation_reply(monkeypatch, *, actions=(), error=None):
    calls = []

    async def isolated_config(*args, **kwargs):
        return {"model": "fixture", "provider": "fixture", "api_key": "test"}

    async def respond(messages, schema, *, billing_scope, **kwargs):
        if error:
            raise error
        assert kwargs["stream"] is True and 0 < kwargs["timeout"] <= kwargs["total_timeout"]
        payload = json.loads(messages[-1]["content"])
        calls.append((payload, billing_scope))
        votes = actions if len(calls) == 1 else ()
        rows = []
        for i, q in enumerate(payload["questions"]):
            mode = votes[i] if votes else "ADMIT"
            rows.append(dict(
                index=q["index"], ai_action=mode, skill_key="rag", confidence=0.8, rationale="测试数据",
                adapted_title="在混合检索项目中如何平衡召回率和延迟？" if mode == "ADAPT" else None,
                matched_project_name="HybridRAG Engine" if mode == "ADAPT" else None,
                answer_points=["检查召回率", "比较尾延迟"] if mode != "SKIP" else [],
            ))
        return SimpleNamespace(ok=True, parsed=schema(decisions=rows))

    monkeypatch.setattr(curation, "resolve_effective_llm_config", isolated_config)
    monkeypatch.setattr(curation.default_llm_adapter, "complete_structured", respond)
    return calls
