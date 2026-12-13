"""Approved D1A product boundary. Historical records and contracts remain readable."""
from fastapi import HTTPException


def require_new_pack(pack_id: str | None) -> None:
    if pack_id and pack_id != "ai-engineering":
        raise HTTPException(409, detail={"code": "PACK_CREATION_FROZEN", "message": "当前仅开放 AI 工程主线；其他行业保留历史读取和导出。"})


def frozen(feature: str) -> None:
    raise HTTPException(409, detail={"code": "FEATURE_FROZEN", "feature": feature, "message": "此能力已冻结；已有记录和配置仍可读取、导出。"})
