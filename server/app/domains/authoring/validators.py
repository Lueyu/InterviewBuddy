"""Fail-closed declarative validators & structured self-correction errors for Creation Mode (§18)."""
from __future__ import annotations

import json
import re
import tempfile
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Any

import yaml
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, ValidationError

from app.ai.harness.contracts.specs import SkillIndexEntry
from app.ai.harness.registry.skills import parse_skill_markdown
from app.ai.packs.loader import load_pack_dir
from app.ai.packs.schema import LoadedPack, PackManifest, PackValidationError
from app.platform.workspace.authored_store import (
    ALLOWED_AUTHORED_EXTENSIONS,
    MAX_AUTHORED_PATH_LEN,
    AuthoredSecretRejectedError,
    ensure_no_authored_secrets,
    validate_authored_path,
)
from app.platform.workspace.authored_store import FORBIDDEN_EXECUTABLE_EXTENSIONS as _STORE_FORBIDDEN_EXTS

ALLOWED_DECLARATIVE_EXTENSIONS: frozenset[str] = ALLOWED_AUTHORED_EXTENSIONS
FORBIDDEN_EXECUTABLE_EXTENSIONS: frozenset[str] = _STORE_FORBIDDEN_EXTS | frozenset({
    ".pyc", ".pyo", ".bash", ".zsh", ".fish", ".jsx", ".tsx", ".dylib", ".jar", ".wasm", ".rb", ".pl", ".php",
})
MAX_AUTHORED_CONTENT_BYTES = 128 * 1024
SAFE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_FRONTMATTER_RE = re.compile(r"^---\r?\n([\s\S]*?)\r?\n---\r?\n?([\s\S]*)$")
_COMMAND_RE = re.compile(r"^/[a-z0-9][a-z0-9_-]{0,63}$")

_SKILL_EXPECTED_SCHEMA: dict[str, Any] = {
    "file_path": "skills/<name>.md",
    "frontmatter": {"name": "^[a-z0-9][a-z0-9_-]{0,63}$ (required)", "title": "string (optional)", "description": "1-300 chars (required)", "command": "/<name> (optional)", "tags": ["string (optional)"]},
    "body": "Non-empty Markdown instruction body after closing ---",
}
_PROFILE_DOC_EXPECTED_SCHEMA: dict[str, Any] = {
    "file_path": "relative path with .md/.yaml/.yml/.json/.txt (no traversal or executable extensions)",
    "content": "declarative UTF-8 text without raw secrets",
}
_CHUNK_BYTES = 3000


class SkillItemModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    file_path: str
    title: str
    description: str
    command: str | None = None
    tags: list[str] = Field(default_factory=list)
    version: int = 1
    source: str = "authored"


class SkillWriteArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, max_length=128)
    file_path: str | None = Field(default=None, max_length=260, validation_alias=AliasChoices("file_path", "path"))
    content: str = Field(min_length=1, max_length=200_000)
    expected_version: int | None = Field(default=None, ge=0)


class PackItemModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    file_path: str
    name_zh: str
    name_en: str
    industry_key: str
    pack_skills: list[str] = Field(default_factory=list)
    allowed_tools: list[str] = Field(default_factory=list)
    version: int = 1
    source: str = "authored"


class PackWriteArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pack_id: str | None = Field(default=None, max_length=128, validation_alias=AliasChoices("pack_id", "id"))
    file_path: str | None = Field(default=None, max_length=260, validation_alias=AliasChoices("file_path", "path"))
    content: str | None = Field(default=None, max_length=200_000)
    manifest: dict[str, Any] | None = Field(default=None)
    files: dict[str, str] | None = Field(default=None)
    expected_version: int | None = Field(default=None, ge=0)


class ProfileDocItemModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_path: str
    version: int = 1
    content_sha256: str = ""
    content: str = ""


class ProfileDocWriteArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_path: str = Field(min_length=1, max_length=260, validation_alias=AliasChoices("file_path", "path"))
    content: str = Field(min_length=1, max_length=200_000)
    expected_version: int | None = Field(default=None, ge=0)


class AuthoringValidationError(ValueError):
    """Structured fail-closed validation error enabling deterministic Agent self-correction."""

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        expected_schema: dict[str, Any] | None = None,
        suggestions: list[str] | tuple[str, ...] = (),
    ) -> None:
        self.error_code = error_code
        self.message = message
        self.expected_schema = expected_schema
        self.suggestions = [str(s) for s in suggestions if str(s)]
        super().__init__(message)

    def to_error_dict(self) -> dict[str, Any]:
        return {
            "ok": False,
            "status": "error",
            "error_code": self.error_code,
            "message": self.message,
            "expected_schema": self.expected_schema,
            "suggestions": list(self.suggestions),
        }


def _fail(code: str, message: str, schema: dict[str, Any] | None, *suggestions: str) -> AuthoringValidationError:
    return AuthoringValidationError(code, message, expected_schema=schema, suggestions=suggestions)


def validate_no_secrets(text: str, *, label: str = "content") -> None:
    if not isinstance(text, str):
        raise _fail("INVALID_AUTHORED_CONTENT", f"{label} 必须是文本字符串。", {"content": "UTF-8 string"}, "请传入 UTF-8 字符串内容。")
    encoded_len = len(text.encode("utf-8"))
    if encoded_len > MAX_AUTHORED_CONTENT_BYTES:
        raise _fail("CONTENT_TOO_LARGE", f"{label} 超出体积上限（{encoded_len} > {MAX_AUTHORED_CONTENT_BYTES} 字节）。", {"max_bytes": MAX_AUTHORED_CONTENT_BYTES}, "精简指令或拆分为多个声明式文件（每份 <= 128 KB）。")
    try:
        ensure_no_authored_secrets(text)
    except AuthoredSecretRejectedError as exc:
        raise _fail(
            "RAW_SECRET_REJECTED",
            f"{label} 包含明文密钥或私钥（{', '.join(exc.kinds)}），严禁写入声明式作者层。",
            {"secrets": "forbidden (configure API keys/tokens only via /settings)"},
            "移除所有 API Key、PAT Token 或 PEM 私钥内容后重试。",
            "如需配置模型或仓库密钥，请引导用户通过 /settings 安全表单保存。",
        ) from exc


def validate_declarative_path(
    raw_path: str,
    *,
    allowed_extensions: frozenset[str] = ALLOWED_DECLARATIVE_EXTENSIONS,
) -> str:
    """Validate relative declarative path against traversal, absolute paths, dotfiles, and executables."""
    if not isinstance(raw_path, str):
        raise _fail("INVALID_AUTHORED_PATH", "文件路径必须为非空字符串。", _PROFILE_DOC_EXPECTED_SCHEMA, "传入相对路径，例如 skills/my-skill.md 或 agent.md。")
    if "\x00" in raw_path or "\\" in raw_path:
        raise _fail("INVALID_AUTHORED_PATH", f"路径包含非法字符（反斜杠或空字节）：{raw_path!r}", _PROFILE_DOC_EXPECTED_SCHEMA, "使用正斜杠 `/` 相对路径，禁止反斜杠或控制字符。")
    trimmed = raw_path.strip()
    if not trimmed or trimmed.startswith("/") or (len(trimmed) >= 2 and trimmed[1] == ":"):
        raise _fail("INVALID_AUTHORED_PATH", f"禁止绝对路径或盘符路径：{raw_path!r}", _PROFILE_DOC_EXPECTED_SCHEMA, "使用工作区相对路径，例如 skills/custom.md 或 agent.md。")
    parts = trimmed.split("/")
    if any(p in ("", ".", "..") or p.startswith(".") for p in parts):
        raise _fail("INVALID_AUTHORED_PATH", f"路径存在越权遍历或隐藏目录/文件段：{raw_path!r}", _PROFILE_DOC_EXPECTED_SCHEMA, "移除 `..`、`.` 及以 `.` 开头的隐藏段，仅使用工作区相对安全路径。")
    norm = "/".join(parts)
    if len(norm) > MAX_AUTHORED_PATH_LEN:
        raise _fail("INVALID_AUTHORED_PATH", f"路径长度超出 {MAX_AUTHORED_PATH_LEN} 字符限制。", _PROFILE_DOC_EXPECTED_SCHEMA, "缩短文件名或目录深度。")
    suffix = PurePosixPath(norm).suffix.lower()
    if suffix in FORBIDDEN_EXECUTABLE_EXTENSIONS:
        raise _fail("EXECUTABLE_EXTENSION_REJECTED", f"创造模式仅允许声明式文件，禁止写入可执行或脚本扩展名 {suffix!r}（{norm!r}）。", {"allowed_extensions": sorted(allowed_extensions)}, "请改用声明式格式：.md（技能/说明）、.json（Pack 配置）或 .yaml/.yml/.txt。")
    if suffix not in allowed_extensions:
        raise _fail("UNSUPPORTED_FILE_EXTENSION", f"不支持的文件扩展名 {suffix!r}（{norm!r}）。", {"allowed_extensions": sorted(allowed_extensions)}, f"请使用允许的声明式扩展名：{', '.join(sorted(allowed_extensions))}")
    try:
        return validate_authored_path(norm)
    except ValueError as exc:
        raise _fail("INVALID_AUTHORED_PATH", f"文件路径不合法：{exc}", _PROFILE_DOC_EXPECTED_SCHEMA, "请使用包含有效文件名的相对声明式路径。") from exc


def validate_skill_markdown(
    content: str,
    *,
    expected_name: str | None = None,
    file_path: str | None = None,
    plugin_id: str = "authoring",
    pack_id: str | None = None,
) -> tuple[str, str, SkillIndexEntry]:
    """Strictly validate YAML frontmatter + Markdown body and parse into `SkillIndexEntry`."""
    validate_no_secrets(content, label="skill content")
    norm_path: str | None = None
    if file_path is not None and str(file_path).strip():
        norm_path = validate_declarative_path(str(file_path), allowed_extensions=frozenset({".md"}))
        if "/" not in norm_path:
            norm_path = f"skills/{norm_path}"
        if not norm_path.startswith("skills/") or norm_path.count("/") != 1:
            raise _fail("INVALID_AUTHORED_PATH", f"技能文件必须位于 skills/<name>.md（收到：{norm_path!r}）。", _SKILL_EXPECTED_SCHEMA, "将 file_path 设为 skills/<name>.md，或仅传 name 参数自动映射。")

    clean_expected: str | None = None
    if expected_name is not None:
        clean_expected = expected_name.strip().lstrip("/").lower()
        if not SAFE_ID_RE.match(clean_expected):
            raise _fail("INVALID_SKILL_FRONTMATTER", f"技能名称格式非法：{expected_name!r}", _SKILL_EXPECTED_SCHEMA, "name 仅支持小写字母、数字、连字符和下划线（如 bytedance-agent）。")

    match = _FRONTMATTER_RE.match(content)
    if not match:
        raise _fail("INVALID_SKILL_FRONTMATTER", "技能 Markdown 必须以合法的 YAML Frontmatter（--- ... ---）开头。", _SKILL_EXPECTED_SCHEMA, "在文件顶部添加 `---\\nname: my-skill\\ndescription: 简短说明\\n---` 及正文指令。")
    raw_yaml, body = match.group(1), match.group(2)
    try:
        meta = yaml.safe_load(raw_yaml)
    except yaml.YAMLError as exc:
        raise _fail("INVALID_SKILL_FRONTMATTER", f"YAML Frontmatter 解析失败：{exc}", _SKILL_EXPECTED_SCHEMA, "检查 YAML 缩进、引号与冒号语法。") from exc
    if not isinstance(meta, dict):
        raise _fail("INVALID_SKILL_FRONTMATTER", "YAML Frontmatter 必须为键值对映射（mapping）。", _SKILL_EXPECTED_SCHEMA, "确保 Frontmatter 中包含 name 与 description 字段。")

    fm_name_raw = meta.get("name")
    if not isinstance(fm_name_raw, str) or not SAFE_ID_RE.match(fm_name_raw.strip()):
        raise _fail("INVALID_SKILL_FRONTMATTER", f"Frontmatter `name` 缺失或不符合安全标识规范（收到：{fm_name_raw!r}）。", _SKILL_EXPECTED_SCHEMA, "设置 `name` 为小写字母/数字/连字符标识，例如 `name: bytedance-agent`。")
    fm_name = fm_name_raw.strip()
    if clean_expected is not None and fm_name != clean_expected:
        raise _fail("INVALID_SKILL_FRONTMATTER", f"Frontmatter name ({fm_name!r}) 与参数 name ({clean_expected!r}) 不一致。", _SKILL_EXPECTED_SCHEMA, f"保持参数 name 与 Frontmatter name 一致（均为 {fm_name!r}）。")
    if norm_path is None:
        norm_path = f"skills/{fm_name}.md"
    elif PurePosixPath(norm_path).stem != fm_name:
        stem = PurePosixPath(norm_path).stem
        raise _fail("INVALID_SKILL_FRONTMATTER", f"文件名 {norm_path!r} 与 Frontmatter name {fm_name!r} 不匹配。", _SKILL_EXPECTED_SCHEMA, f"将路径改为 skills/{fm_name}.md 或将 Frontmatter name 改为 {stem!r}。")

    desc_raw = meta.get("description")
    if not isinstance(desc_raw, str) or not desc_raw.strip() or len(desc_raw.strip()) > 300:
        raise _fail("INVALID_SKILL_FRONTMATTER", "Frontmatter 必须包含非空 `description` 字段（1-300 字符）。", _SKILL_EXPECTED_SCHEMA, "在 Frontmatter 中添加简洁的 `description: ...` 供技能索引展示。")
    if "title" in meta and (not isinstance(meta["title"], str) or not meta["title"].strip() or len(meta["title"].strip()) > 160):
        raise _fail("INVALID_SKILL_FRONTMATTER", "Frontmatter `title` 若提供必须为 1-160 字符的非空字符串。", _SKILL_EXPECTED_SCHEMA, "修正或移除无效的 `title` 字段。")
    if "command" in meta and (not isinstance(meta["command"], str) or not _COMMAND_RE.match(meta["command"].strip())):
        raise _fail("INVALID_SKILL_FRONTMATTER", f"Frontmatter `command` 格式非法：{meta['command']!r}，必须形如 `/<name>`。", _SKILL_EXPECTED_SCHEMA, f"设置 `command: /{fm_name}`。")
    if "tags" in meta and (not isinstance(meta["tags"], list) or not all(isinstance(t, str) and t.strip() for t in meta["tags"])):
        raise _fail("INVALID_SKILL_FRONTMATTER", "Frontmatter `tags` 必须为非空字符串列表。", _SKILL_EXPECTED_SCHEMA, "例如 `tags: [agent, interview]`。")
    if not body.strip():
        raise _fail("INVALID_SKILL_FRONTMATTER", "技能 Markdown 正文不能为空，需包含可执行教学/面试指令。", _SKILL_EXPECTED_SCHEMA, "在 `---` 结束行之后编写清晰的技能执行步骤与约束。")

    with tempfile.TemporaryDirectory() as td:
        tmp_md = Path(td) / f"{fm_name}.md"
        tmp_md.write_text(content, encoding="utf-8")
        try:
            entry = parse_skill_markdown(tmp_md, plugin_id=plugin_id, pack_id=pack_id)
        except Exception as exc:
            raise _fail("INVALID_SKILL_FRONTMATTER", f"技能 Markdown 解析失败：{exc}", _SKILL_EXPECTED_SCHEMA, "确认 YAML Frontmatter 与 Markdown 正文格式正确。") from exc
    return norm_path, fm_name, entry


def _default_pack_support_files(manifest: PackManifest) -> dict[str, str]:
    track_ids = [t.id for t in manifest.tracks] or ["core"]
    dom_key = f"{manifest.id.replace('-', '_')}_core"
    return {
        "competencies.json": json.dumps({"version": "1.0.0", "domains": [{"key": dom_key, "name_zh": manifest.name_zh, "name_en": manifest.name_en, "description_zh": manifest.description_zh or manifest.name_zh, "description_en": manifest.description_en or manifest.name_en, "dimensions": list(manifest.project_dimensions or ["核心机制", "实战权衡"]), "track_ids": track_ids}]}, ensure_ascii=False, indent=2),
        "rubrics/core_rubrics.json": json.dumps({"version": "1.0.0", "rubrics": [{"id": f"{manifest.id}-rubric-v1", "name_zh": f"{manifest.name_zh} 评分标准", "name_en": f"{manifest.name_en} Rubric", "tracks": track_ids, "rubric_zh": "必须结合真实证据、关键约束与量化取舍作答，严禁空洞套话。", "rubric_en": "Ground every answer in concrete evidence, boundaries, and trade-offs."}]}, ensure_ascii=False, indent=2),
        f"grill_trees/{manifest.id}_default_tree.json": json.dumps({"id": f"{manifest.id}_default_tree", "target": "project", "track_hints": track_ids, "label_zh": f"{manifest.name_zh} 追问树", "label_en": f"{manifest.name_en} Grill Tree", "stages": [{"id": "scope", "label_zh": "1. 问题边界", "label_en": "1. Scope", "hint_zh": "明确目标与约束", "hint_en": "Clarify scope"}, {"id": "tradeoff", "label_zh": "2. 架构与取舍", "label_en": "2. Trade-offs", "hint_zh": "深挖核心权衡", "hint_en": "Probe key trade-offs"}], "rubric_zh": manifest.system_prompt_zh or "追问核心机制、异常边界与个人贡献。", "rubric_en": manifest.system_prompt_en or "Probe mechanisms, failure modes, and personal ownership."}, ensure_ascii=False, indent=2),
        "starter_bank.json": json.dumps({"version": "1.0.0", "questions": [{"id": f"{manifest.id}-q1", "title": f"{manifest.name_zh} 核心方案设计与取舍", "qtype": "open", "difficulty": 3, "domain": dom_key, "tracks": track_ids}]}, ensure_ascii=False, indent=2),
    }


def validate_pack_payload(
    *,
    pack_id: str | None = None,
    file_path: str | None = None,
    content: str | None = None,
    manifest: Mapping[str, Any] | None = None,
    files: Mapping[str, str] | None = None,
    existing_files: Mapping[str, str] | None = None,
    is_update: bool = False,
) -> tuple[str, dict[str, str], str, LoadedPack]:
    """Validate declarative Pack manifest & bundle files fail-closed via `PackManifest` and `load_pack_dir`."""
    schema_hint = {
        "pack_id": "lowercase slug ^[a-z0-9][a-z0-9_-]{1,63}$",
        "manifest": PackManifest.model_json_schema(),
        "files": {"skills/<name>.md": "optional skill markdown", "competencies.json": "optional JSON"},
    }
    inferred_id = (pack_id or "").strip() or None
    if file_path is not None and str(file_path).strip():
        norm_fp = validate_declarative_path(str(file_path), allowed_extensions=frozenset({".json"}))
        parts = norm_fp.split("/")
        if len(parts) < 3 or parts[0] != "packs" or parts[-1] != "pack.json":
            raise _fail("INVALID_AUTHORED_PATH", f"Pack 清单路径必须为 packs/<pack_id>/pack.json（收到：{norm_fp!r}）。", schema_hint, "将 file_path 设为 packs/<pack_id>/pack.json，或仅传 pack_id。")
        if inferred_id is not None and inferred_id != parts[1]:
            raise _fail("INVALID_PACK_MANIFEST", f"pack_id ({inferred_id!r}) 与文件路径 ({norm_fp!r}) 不一致。", schema_hint, f"保持 pack_id 与目录名一致（{parts[1]!r}）。")
        inferred_id = parts[1]
    if inferred_id is not None and (not SAFE_ID_RE.match(inferred_id) or len(inferred_id) < 2):
        raise _fail("INVALID_PACK_MANIFEST", f"pack_id 格式非法：{inferred_id!r}", schema_hint, "pack_id 需为 2-64 位小写字母/数字/连字符/下划线标识（如 bytedance-ai）。")

    cleaned_files: dict[str, str] = {}
    for raw_rel, rel_val in (files or {}).items():
        norm_rel = validate_declarative_path(str(raw_rel))
        validate_no_secrets(rel_val, label=f"pack file {norm_rel}")
        if norm_rel.endswith(".json"):
            try:
                json.loads(rel_val)
            except json.JSONDecodeError as exc:
                raise _fail("INVALID_PACK_MANIFEST", f"Pack 文件 {norm_rel!r} JSON 格式错误：{exc}", schema_hint, f"修复 {norm_rel} 的 JSON 语法错误后重试。") from exc
        cleaned_files[norm_rel] = rel_val

    manifest_raw: dict[str, Any] | None = None
    explicit_pack_json: str | None = None
    if content is not None:
        validate_no_secrets(content, label="pack.json")
        try:
            parsed_content = json.loads(content)
        except json.JSONDecodeError as exc:
            raise _fail("INVALID_PACK_MANIFEST", f"pack.json JSON 解析失败：{exc}", schema_hint, "检查 pack.json 的引号、逗号与括号闭合，确保为合法 JSON 对象。") from exc
        if not isinstance(parsed_content, dict):
            raise _fail("INVALID_PACK_MANIFEST", "pack.json 根节点必须为 JSON 对象。", schema_hint, "传入符合 PackManifest 结构的 JSON 对象。")
        manifest_raw, explicit_pack_json = parsed_content, content
    if manifest is not None:
        manifest_raw = dict(manifest)
        validate_no_secrets(json.dumps(manifest_raw, ensure_ascii=False), label="pack manifest")
        explicit_pack_json = json.dumps(manifest_raw, ensure_ascii=False, indent=2)
    elif manifest_raw is None and "pack.json" in cleaned_files:
        parsed_f = json.loads(cleaned_files["pack.json"])
        if not isinstance(parsed_f, dict):
            raise _fail("INVALID_PACK_MANIFEST", "files['pack.json'] 必须为 JSON 对象。", schema_hint, "确保 pack.json 根节点为 JSON 对象。")
        manifest_raw, explicit_pack_json = parsed_f, cleaned_files["pack.json"]
    elif manifest_raw is None and existing_files and "pack.json" in existing_files:
        manifest_raw, explicit_pack_json = json.loads(existing_files["pack.json"]), existing_files["pack.json"]
    if manifest_raw is None:
        raise _fail("INVALID_PACK_MANIFEST", "缺少 Pack 清单（需提供 manifest、content 或 files['pack.json']）。", schema_hint, "传入 manifest 对象或合法的 pack.json content 字符串。")

    try:
        validated_manifest = PackManifest.model_validate(manifest_raw)
    except ValidationError as exc:
        raise _fail("INVALID_PACK_MANIFEST", f"PackManifest 校验失败：{exc.errors()[0].get('msg', str(exc))}", schema_hint, "检查必填字段（id, name_zh, name_en, industry_key）以及 allowed_tools 仅限 Tier-A 工具名。", "PackManifest 禁止未声明的额外字段（extra='forbid'）。") from exc
    resolved_id = validated_manifest.id
    if inferred_id is not None and inferred_id != resolved_id:
        raise _fail("INVALID_PACK_MANIFEST", f"参数 pack_id ({inferred_id!r}) 与 manifest.id ({resolved_id!r}) 不一致。", schema_hint, f"保持 pack_id 与 manifest.id 一致（{resolved_id!r}）。")

    for rel_path, body in cleaned_files.items():
        if rel_path.startswith("skills/") and rel_path.endswith(".md"):
            validate_skill_markdown(body, expected_name=PurePosixPath(rel_path).stem, file_path=rel_path, plugin_id=f"pack:{resolved_id}", pack_id=resolved_id)

    bundle_rel: dict[str, str] = {}
    prefix = f"packs/{resolved_id}/"
    for k, v in (existing_files or {}).items():
        bundle_rel[k[len(prefix) :] if k.startswith(prefix) else k] = v
    bundle_rel.update(cleaned_files)
    if explicit_pack_json is not None:
        bundle_rel["pack.json"] = explicit_pack_json
    if not is_update:
        defaults = _default_pack_support_files(validated_manifest)
        bundle_rel.setdefault("competencies.json", defaults["competencies.json"])
        if not any(p.startswith("rubrics/") and p.endswith(".json") for p in bundle_rel):
            bundle_rel["rubrics/core_rubrics.json"] = defaults["rubrics/core_rubrics.json"]
        if not any(p.startswith("grill_trees/") and p.endswith(".json") for p in bundle_rel):
            for k, v in defaults.items():
                if k.startswith("grill_trees/"):
                    bundle_rel[k] = v
        bundle_rel.setdefault("starter_bank.json", defaults["starter_bank.json"])

    with tempfile.TemporaryDirectory() as td:
        pack_dir = Path(td) / resolved_id
        pack_dir.mkdir(parents=True, exist_ok=True)
        for rel, body in bundle_rel.items():
            t = pack_dir / rel
            t.parent.mkdir(parents=True, exist_ok=True)
            t.write_text(body, encoding="utf-8")
        try:
            loaded = load_pack_dir(pack_dir)
        except PackValidationError as exc:
            raise _fail("INVALID_PACK_MANIFEST", f"Pack 包完整性校验失败：{exc}", schema_hint, "若声明了 pack_skills，请在 files 中同步提供对应的 skills/<skill>.md。", "确保 competencies.json、rubrics/*.json、grill_trees/*.json 与 starter_bank.json 均符合 Schema。") from exc

    return resolved_id, {f"packs/{resolved_id}/{rel}": body for rel, body in bundle_rel.items()}, bundle_rel["pack.json"], loaded


def validate_profile_doc_payload(*, file_path: str, content: str) -> tuple[str, str]:
    """Validate declarative workspace profile document path, content syntax, and secret hygiene."""
    norm_path = validate_declarative_path(file_path, allowed_extensions=ALLOWED_DECLARATIVE_EXTENSIONS)
    validate_no_secrets(content, label=norm_path)
    if not content.strip():
        raise _fail("INVALID_AUTHORED_CONTENT", f"声明式文档 {norm_path!r} 内容不能为空。", _PROFILE_DOC_EXPECTED_SCHEMA, "写入非空的声明式内容后再提交审批。")
    if norm_path.lower() == "agent.md":
        if norm_path != "agent.md":
            raise _fail(
                "INVALID_AUTHORED_PATH",
                f"工作区指令文件名必须为小写 `agent.md`（收到：{norm_path!r}）。",
                {"file_path": "agent.md"},
                "将 file_path 规范为小写 `agent.md` 后重试。",
            )
        from app.domains.learning.agent_md_sections import (
            MAX_AGENT_MD_COMBINED_CHARS,
            validate_raw_agent_md_content,
        )

        try:
            checked = validate_raw_agent_md_content(content)
            content = checked["content"]
        except ValueError as exc:
            msg = str(exc)
            is_len = f"{MAX_AGENT_MD_COMBINED_CHARS}" in msg
            code = "AGENT_MD_TOO_LONG" if is_len else "AGENT_MD_RUBRIC_DOWNGRADE_FORBIDDEN"
            suggestion = (
                f"精简 agent.md 至 {MAX_AGENT_MD_COMBINED_CHARS} 字符以内，或把多步骤流程移入 skills/<name>.md。"
                if is_len
                else "保留 `## 对外考场标尺` 的岗位专业深度，仅把表达/讲解偏好写入 `## 对内讲解风格`。"
            )
            raise _fail(code, msg, {"file_path": "agent.md", "max_chars": MAX_AGENT_MD_COMBINED_CHARS}, suggestion) from exc
    suffix = PurePosixPath(norm_path).suffix.lower()
    if suffix == ".json":
        try:
            json.loads(content)
        except json.JSONDecodeError as exc:
            raise _fail("INVALID_PROFILE_DOC_SYNTAX", f"{norm_path!r} JSON 格式错误：{exc}", {"file_path": norm_path, "content": "valid JSON"}, "修复 JSON 语法错误后重试。") from exc
    elif suffix in (".yaml", ".yml"):
        try:
            yaml.safe_load(content)
        except yaml.YAMLError as exc:
            raise _fail("INVALID_PROFILE_DOC_SYNTAX", f"{norm_path!r} YAML 格式错误：{exc}", {"file_path": norm_path, "content": "valid YAML"}, "检查 YAML 缩进与语法后重试。") from exc
    return norm_path, content


def build_file_diff_preview(
    *,
    file_path: str,
    resource_kind: str,
    op: str,
    before_content: str | None,
    after_content: str,
    before_version: int | None = None,
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """Build both summary diff_fields and structured file_diff payload for PolicyDecisionCard."""
    after_version = (before_version or 0) + 1
    before_summary = "（新建文件）" if before_content is None else f"v{before_version or 1} ({len(before_content)} chars)"
    diff_fields = [{"label": file_path, "before": before_summary, "after": f"v{after_version} ({len(after_content)} chars)"}]
    file_diff = {
        "file_path": file_path,
        "resource_kind": resource_kind,
        "op": op,
        "before": before_content,
        "after": after_content,
        "before_version": before_version,
        "after_version": after_version,
    }
    return diff_fields, file_diff


def chunk_text(text: str) -> dict[str, Any]:
    """Split large authored snapshots into <=3KB UTF-8 chunks so ConfigAuditLog redactor preserves full undo."""
    if len(text.encode("utf-8")) <= _CHUNK_BYTES:
        return {"content": text}
    chunks, cur, cur_bytes = [], [], 0
    for ch in text:
        cb = len(ch.encode("utf-8"))
        if cur and cur_bytes + cb > _CHUNK_BYTES:
            chunks.append("".join(cur))
            cur, cur_bytes = [ch], cb
        else:
            cur.append(ch)
            cur_bytes += cb
    if cur:
        chunks.append("".join(cur))
    return {"content_chunks": chunks}


def unchunk_text(data: dict[str, Any]) -> str | None:
    if isinstance(data.get("content"), str):
        return data["content"]
    if isinstance(data.get("content_chunks"), list):
        return "".join(str(c) for c in data["content_chunks"])
    return None


def check_doc_op_preconditions(
    existing: Any,
    *,
    op_name: str,
    kind: str,
    path_label: str,
    id_hint: dict[str, Any],
    expected_version: int | None = None,
) -> dict[str, Any] | None:
    if op_name == "create" and existing is not None:
        return _fail("AUTHORED_DOC_ALREADY_EXISTS", f"工作区 {kind} {path_label!r} 已存在（v{existing.version}）。", {"op": "update", **id_hint}, f"请改用 op='update' 修改 {path_label!r}。").to_error_dict()
    if op_name == "update" and existing is None:
        return _fail("AUTHORED_DOC_NOT_FOUND", f"未找到可更新的工作区 {kind} {path_label!r}。", {"op": "create", **id_hint}, f"请先使用 op='create' 创建 {path_label!r}。").to_error_dict()
    if op_name == "update" and expected_version is not None and existing is not None and existing.version != expected_version:
        return _fail("AUTHORED_VERSION_CONFLICT", f"{path_label!r} 版本冲突：期望 v{expected_version}，当前 v{existing.version}。", {"expected_version": existing.version}, "先调用 get_resource 获取最新版本号后再提交更新。").to_error_dict()
    return None


def build_prep_result(
    *, kind: str, op_name: str, title_id: str, summary: str, file_path: str,
    before_content: str | None, after_content: str, before_version: int | None,
) -> dict[str, Any]:
    diff_fields, file_diff = build_file_diff_preview(
        file_path=file_path, resource_kind=kind, op=op_name,
        before_content=before_content, after_content=after_content, before_version=before_version,
    )
    return {
        "ok": True,
        "title": f"{kind}.{op_name} · {title_id}",
        "summary": summary,
        "file_path": file_path,
        "file_diff": file_diff,
        "diff_fields": diff_fields,
        "extra_meta": {"file_path": file_path, "file_diff": file_diff, "authored_kind": kind, "authored_op": op_name},
    }


__all__ = [
    "ALLOWED_DECLARATIVE_EXTENSIONS",
    "AuthoringValidationError",
    "FORBIDDEN_EXECUTABLE_EXTENSIONS",
    "MAX_AUTHORED_CONTENT_BYTES",
    "PackItemModel",
    "PackWriteArgs",
    "ProfileDocItemModel",
    "ProfileDocWriteArgs",
    "SAFE_ID_RE",
    "SkillItemModel",
    "SkillWriteArgs",
    "build_file_diff_preview",
    "build_prep_result",
    "check_doc_op_preconditions",
    "chunk_text",
    "unchunk_text",
    "validate_declarative_path",
    "validate_no_secrets",
    "validate_pack_payload",
    "validate_profile_doc_payload",
    "validate_skill_markdown",
]
