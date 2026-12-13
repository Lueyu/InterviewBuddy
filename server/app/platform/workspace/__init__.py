"""工作空间生命周期与租户数据可见性底座：幂等初始化、跨环境迁移、作者层存储与可见性 SQL 谓词。"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.platform.workspace.authored_store import (
        AuthoredDoc,
        AuthoredSecretRejectedError,
        AuthoredStore,
        AuthoredVersionConflictError,
        DbDocumentStore,
        LocalFileStore,
        get_authored_store,
    )

_AUTHORED_EXPORTS = frozenset({
    "AuthoredDoc",
    "AuthoredSecretRejectedError",
    "AuthoredStore",
    "AuthoredVersionConflictError",
    "DbDocumentStore",
    "LocalFileStore",
    "get_authored_store",
})


def __getattr__(name: str) -> Any:
    if name in _AUTHORED_EXPORTS:
        from app.platform.workspace import authored_store

        return getattr(authored_store, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "AuthoredDoc",
    "AuthoredSecretRejectedError",
    "AuthoredStore",
    "AuthoredVersionConflictError",
    "DbDocumentStore",
    "LocalFileStore",
    "authored_store",
    "get_authored_store",
    "seed_paths",
    "setup",
    "visibility",
]
