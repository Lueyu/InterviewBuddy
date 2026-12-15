"""<IB_HOME> path resolver, config.toml, device.yaml policy I/O, and device.sqlite WAL store."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import sys
import tomllib
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

_SECRET_CFG_KEY_RE = re.compile(r"(api[_-]?key|secret|password|token|credential)", re.I)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def resolve_ib_home(ib_home: Path | str | None = None) -> Path:
    """Resolve `<IB_HOME>` per OS convention, overridable via `IB_HOME` env var."""
    if ib_home is not None:
        return Path(ib_home).expanduser().resolve()
    env_override = (os.environ.get("IB_HOME") or "").strip()
    if env_override:
        return Path(env_override).expanduser().resolve()
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        return (base / "InterviewBuddy").resolve()
    if sys.platform == "darwin":
        return (Path.home() / "Library" / "Application Support" / "InterviewBuddy").resolve()
    xdg = (os.environ.get("XDG_DATA_HOME") or "").strip()
    base = Path(xdg) if xdg else (Path.home() / ".local" / "share")
    return (base / "interviewbuddy").resolve()


def repo_index_path(ib_home: Path, repo_root: Path, *, wss: bool = False) -> Path:
    """A checkout owns its cache even when another checkout has the same folder name."""
    identity = hashlib.sha256(os.fsencode(repo_root.resolve())).hexdigest()[:32]
    return ib_home / "index" / f"{'wss' if wss else 'repo'}_{identity}.sqlite"


def ensure_ib_layout(ib_home: Path | str | None = None) -> Path:
    root = resolve_ib_home(ib_home)
    for sub in ("repos", "index", "library-index", "profile", "logs", "scratch"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    return root


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid4().hex[:8]}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _validate_no_secrets_in_config(data: Mapping[str, Any]) -> None:
    for k, v in data.items():
        if _SECRET_CFG_KEY_RE.search(str(k)) and v not in (None, "", False):
            raise ValueError(f"config.toml must never store secrets (key={k!r})")
        if isinstance(v, Mapping):
            _validate_no_secrets_in_config(v)


def _toml_value(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        return repr(val)
    if isinstance(val, str):
        return json.dumps(val, ensure_ascii=False)
    if isinstance(val, (list, tuple)):
        return "[" + ", ".join(_toml_value(x) for x in val) + "]"
    raise TypeError(f"Unsupported TOML value: {type(val)!r}")


def _dump_toml(data: Mapping[str, Any]) -> str:
    lines: list[str] = []
    tables: list[tuple[str, Mapping[str, Any]]] = []
    for k, v in data.items():
        if v is None:
            continue
        if isinstance(v, Mapping):
            tables.append((str(k), v))
        else:
            lines.append(f"{k} = {_toml_value(v)}")
    for tbl_key, tbl in tables:
        if lines:
            lines.append("")
        lines.append(f"[{tbl_key}]")
        for sub_k, sub_v in tbl.items():
            if sub_v is not None:
                lines.append(f"{sub_k} = {_toml_value(sub_v)}")
    return "\n".join(lines) + ("\n" if lines else "")


def load_config(ib_home: Path | str | None = None) -> dict[str, Any]:
    root = resolve_ib_home(ib_home)
    cfg_path = root / "config.toml"
    if not cfg_path.is_file():
        return {"server_url": "", "device_id": None, "device_name": "", "byok_sync_enabled": False, "plan_b_cloud_relay": False}
    raw = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    return dict(raw)


def save_config(ib_home: Path | str | None, data: Mapping[str, Any]) -> Path:
    _validate_no_secrets_in_config(data)
    root = ensure_ib_layout(ib_home)
    cfg_path = root / "config.toml"
    _atomic_write_text(cfg_path, _dump_toml(data))
    return cfg_path


def default_device_policy() -> dict[str, Any]:
    return {
        "version": 1,
        "policy_mode": "workspace",
        "repos": {},
        "trusted_public_hosts": [],
        "trusted_private_hosts": [],
        "libraries": {},
        "approvals": {
            "project.scan": "first_confirm",
            "project.refresh_card": "first_confirm",
            "project.deep_dive": "first_confirm",
            "project.git_digest": "auto",
            "sandbox.verify_code": "auto",
            "sandbox.run_repo_tests": "always_confirm",
            "profile.pull": "always_confirm",
            "source.import_url": "first_confirm",
            "knowledge.search": "auto",
        },
    }


def _parse_yaml_scalar(token: str) -> Any:
    s = token.strip()
    if s in ("true", "True"):
        return True
    if s in ("false", "False"):
        return False
    if s in ("null", "None", "~", ""):
        return None
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        if s.startswith('"'):
            try:
                return json.loads(s)
            except json.JSONDecodeError:
                return s[1:-1]
        return s[1:-1]
    if s.startswith("[") and s.endswith("]") or (s.startswith("{") and s.endswith("}")):
        try:
            return json.loads(s)
        except json.JSONDecodeError:
            pass
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    if re.fullmatch(r"-?\d+\.\d+", s):
        return float(s)
    return s


def _strip_yaml_comment(line: str) -> str:
    in_s = False
    in_d = False
    for idx, ch in enumerate(line):
        if ch == "'" and not in_d:
            in_s = not in_s
        elif ch == '"' and not in_s:
            in_d = not in_d
        elif ch == "#" and not in_s and not in_d and (idx == 0 or line[idx - 1].isspace()):
            return line[:idx].rstrip()
    return line.rstrip()


def _parse_simple_yaml(text: str) -> dict[str, Any]:
    stripped = text.strip()
    if not stripped:
        return {}
    if stripped.startswith("{"):
        loaded = json.loads(stripped)
        return dict(loaded) if isinstance(loaded, dict) else {}
    tokens: list[tuple[int, str]] = []
    for raw_ln in text.splitlines():
        cleaned = _strip_yaml_comment(raw_ln)
        if not cleaned.strip():
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        tokens.append((indent, cleaned.strip()))

    def _parse_block(idx: int, min_indent: int) -> tuple[Any, int]:
        if idx >= len(tokens):
            return {}, idx
        if tokens[idx][1].startswith("- "):
            arr: list[Any] = []
            list_indent = tokens[idx][0]
            while idx < len(tokens) and tokens[idx][0] == list_indent and tokens[idx][1].startswith("- "):
                item_txt = tokens[idx][1][2:].strip()
                arr.append(_parse_yaml_scalar(item_txt))
                idx += 1
            return arr, idx
        mapping: dict[str, Any] = {}
        map_indent = tokens[idx][0]
        while idx < len(tokens) and tokens[idx][0] >= min_indent:
            cur_indent, content = tokens[idx]
            if cur_indent < map_indent:
                break
            if content.startswith("- "):
                break
            if ":" not in content:
                idx += 1
                continue
            key_raw, rest = content.split(":", 1)
            key = str(_parse_yaml_scalar(key_raw.strip()))
            rest = rest.strip()
            idx += 1
            if rest:
                mapping[key] = _parse_yaml_scalar(rest)
            elif idx < len(tokens) and tokens[idx][0] > cur_indent:
                child, idx = _parse_block(idx, tokens[idx][0])
                mapping[key] = child
            else:
                mapping[key] = {}
        return mapping, idx

    parsed, _ = _parse_block(0, 0)
    return parsed if isinstance(parsed, dict) else {}


def _dump_yaml(obj: Any, indent: int = 0) -> list[str]:
    pad = " " * indent
    if isinstance(obj, Mapping):
        if not obj:
            return []
        out: list[str] = []
        for k, v in obj.items():
            key_str = str(k)
            if isinstance(v, Mapping):
                if not v:
                    out.append(f"{pad}{key_str}: {{}}")
                else:
                    out.append(f"{pad}{key_str}:")
                    out.extend(_dump_yaml(v, indent + 2))
            elif isinstance(v, (list, tuple)):
                if not v:
                    out.append(f"{pad}{key_str}: []")
                elif all(not isinstance(it, (Mapping, list, tuple)) for it in v):
                    out.append(f"{pad}{key_str}: {json.dumps(list(v), ensure_ascii=False)}")
                else:
                    out.append(f"{pad}{key_str}:")
                    for it in v:
                        out.append(f"{pad}  - {json.dumps(it, ensure_ascii=False)}")
            elif isinstance(v, bool):
                out.append(f"{pad}{key_str}: {'true' if v else 'false'}")
            elif v is None:
                out.append(f"{pad}{key_str}: null")
            elif isinstance(v, (int, float)):
                out.append(f"{pad}{key_str}: {v}")
            else:
                out.append(f"{pad}{key_str}: {json.dumps(str(v), ensure_ascii=False)}")
        return out
    return [f"{pad}{json.dumps(obj, ensure_ascii=False)}"]


def load_device_policy(ib_home: Path | str | None = None) -> dict[str, Any]:
    root = resolve_ib_home(ib_home)
    yaml_path = root / "device.yaml"
    defaults = default_device_policy()
    if not yaml_path.is_file():
        return defaults
    parsed = _parse_simple_yaml(yaml_path.read_text(encoding="utf-8"))
    merged = {**defaults, **parsed}
    merged["approvals"] = {**defaults["approvals"], **(parsed.get("approvals") or {})}
    merged["repos"] = dict(parsed.get("repos") or {})
    merged["libraries"] = dict(parsed.get("libraries") or {})
    merged["trusted_public_hosts"] = list(parsed.get("trusted_public_hosts") or [])
    merged["trusted_private_hosts"] = list(parsed.get("trusted_private_hosts") or [])
    return merged


def save_device_policy(ib_home: Path | str | None, policy: Mapping[str, Any]) -> Path:
    root = ensure_ib_layout(ib_home)
    yaml_path = root / "device.yaml"
    _atomic_write_text(yaml_path, "\n".join(_dump_yaml(policy)) + "\n")
    return yaml_path


class DeviceStateDB:
    """SQLite WAL state database (`device.sqlite`) for task mirror, repos, approvals & job logs."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS task_mirror (
                    task_id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    params_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    fencing_token INTEGER NOT NULL DEFAULT 0,
                    lease_token TEXT,
                    lease_until TEXT,
                    result_json TEXT,
                    error_message TEXT,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS repo_registry (
                    alias TEXT PRIMARY KEY,
                    local_path TEXT NOT NULL,
                    repo_url TEXT NOT NULL DEFAULT '',
                    allow_excerpts INTEGER NOT NULL DEFAULT 0,
                    last_commit_sha TEXT NOT NULL DEFAULT '',
                    last_card_id TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS approval_records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    scope_key TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    decided_at TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS ix_approval_records_lookup
                    ON approval_records(kind, scope_key, decision);
                CREATE TABLE IF NOT EXISTS job_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    level TEXT NOT NULL,
                    message TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )
            conn.commit()

    def upsert_task_mirror(self, task: Mapping[str, Any]) -> None:
        now = _utc_now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO task_mirror(task_id, kind, params_json, status, fencing_token, lease_token, lease_until, result_json, error_message, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    status=excluded.status,
                    fencing_token=excluded.fencing_token,
                    lease_token=excluded.lease_token,
                    lease_until=excluded.lease_until,
                    result_json=COALESCE(excluded.result_json, task_mirror.result_json),
                    error_message=COALESCE(excluded.error_message, task_mirror.error_message),
                    updated_at=excluded.updated_at
                """,
                (
                    str(task["id"]),
                    str(task["kind"]),
                    json.dumps(task.get("params") or {}, ensure_ascii=False),
                    str(task.get("status") or "queued"),
                    int(task.get("fencing_token") or 0),
                    task.get("lease_token"),
                    task.get("lease_until"),
                    json.dumps(task["result"], ensure_ascii=False) if task.get("result") is not None else None,
                    task.get("error_message"),
                    now,
                ),
            )
            conn.commit()

    def get_task_mirror(self, task_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM task_mirror WHERE task_id = ?", (task_id,)).fetchone()
        if row is None:
            return None
        return {
            "id": row["task_id"],
            "kind": row["kind"],
            "params": json.loads(row["params_json"]),
            "status": row["status"],
            "fencing_token": row["fencing_token"],
            "lease_token": row["lease_token"],
            "lease_until": row["lease_until"],
            "result": json.loads(row["result_json"]) if row["result_json"] else None,
            "error_message": row["error_message"],
            "updated_at": row["updated_at"],
        }

    def list_task_mirrors(self, *, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM task_mirror WHERE status = ? ORDER BY updated_at DESC LIMIT ?", (status, limit)
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM task_mirror ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
        return [
            {
                "id": r["task_id"],
                "kind": r["kind"],
                "params": json.loads(r["params_json"]),
                "status": r["status"],
                "fencing_token": r["fencing_token"],
                "lease_token": r["lease_token"],
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]

    def register_repo(
        self,
        alias: str,
        local_path: str | Path,
        *,
        repo_url: str = "",
        allow_excerpts: bool = False,
        last_commit_sha: str = "",
        last_card_id: str = "",
    ) -> None:
        now = _utc_now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO repo_registry(alias, local_path, repo_url, allow_excerpts, last_commit_sha, last_card_id, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(alias) DO UPDATE SET
                    local_path=excluded.local_path,
                    repo_url=COALESCE(NULLIF(excluded.repo_url, ''), repo_registry.repo_url),
                    allow_excerpts=excluded.allow_excerpts,
                    last_commit_sha=COALESCE(NULLIF(excluded.last_commit_sha, ''), repo_registry.last_commit_sha),
                    last_card_id=COALESCE(NULLIF(excluded.last_card_id, ''), repo_registry.last_card_id),
                    updated_at=excluded.updated_at
                """,
                (alias, str(Path(local_path).resolve()), repo_url, int(bool(allow_excerpts)), last_commit_sha, last_card_id, now),
            )
            conn.commit()

    def get_repo(self, alias: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM repo_registry WHERE alias = ?", (alias,)).fetchone()
        if row is None:
            return None
        return {
            "alias": row["alias"],
            "local_path": row["local_path"],
            "repo_url": row["repo_url"],
            "allow_excerpts": bool(row["allow_excerpts"]),
            "last_commit_sha": row["last_commit_sha"],
            "last_card_id": row["last_card_id"],
            "updated_at": row["updated_at"],
        }

    def list_repos(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM repo_registry ORDER BY alias ASC").fetchall()
        return [
            {
                "alias": r["alias"],
                "local_path": r["local_path"],
                "repo_url": r["repo_url"],
                "allow_excerpts": bool(r["allow_excerpts"]),
                "last_commit_sha": r["last_commit_sha"],
            }
            for r in rows
        ]

    def record_approval(self, task_id: str, kind: str, scope_key: str, *, decision: str, note: str = "") -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO approval_records(task_id, kind, scope_key, decision, decided_at, note) VALUES (?, ?, ?, ?, ?, ?)",
                (task_id, kind, scope_key, decision, _utc_now(), note),
            )
            conn.commit()

    def has_approval(self, kind: str, scope_key: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM approval_records WHERE kind = ? AND scope_key = ? AND decision = 'approved' LIMIT 1",
                (kind, scope_key),
            ).fetchone()
        return row is not None

    def has_task_approval(self, task_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT decision FROM approval_records WHERE task_id = ? ORDER BY id DESC LIMIT 1",
                (task_id,),
            ).fetchone()
        return row is not None and row["decision"] == "approved"

    def append_job_log(self, task_id: str, level: str, message: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO job_logs(task_id, level, message, created_at) VALUES (?, ?, ?, ?)",
                (task_id, level, message[:2000], _utc_now()),
            )
            conn.commit()

    def list_job_logs(self, task_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, task_id, level, message, created_at FROM job_logs WHERE task_id = ? ORDER BY id ASC",
                (task_id,),
            ).fetchall()
        return [dict(r) for r in rows]


__all__ = [
    "DeviceStateDB",
    "default_device_policy",
    "ensure_ib_layout",
    "load_config",
    "load_device_policy",
    "resolve_ib_home",
    "save_config",
    "save_device_policy",
]
