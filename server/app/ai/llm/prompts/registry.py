"""Prompt 与工具 Schema 注册表引擎、运行时指纹匹配与清单对比 CLI（D4）。"""
from __future__ import annotations

from app.ai.llm.prompts.fingerprint import _extract_system_contents
import argparse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import importlib
import json
from pathlib import Path
import sys
import threading
from typing import Any

from app.ai.llm.prompts.fingerprint import (
    MANIFEST_SCHEMA_VERSION,
    canonical_sha256,
    messages_system_sha256,
    tools_schema_sha256,
)

@dataclass(frozen=True)
class PromptBundleSpec:
    bundle_id: str
    bundle_version: str
    category: str
    description: str
    eval_gates: tuple[str, ...]
    resolve_prompts: Callable[[], dict[str, Any]]
    resolve_tools: Callable[[], Sequence[Mapping[str, Any]] | None] | None = None
    match_prefixes: Callable[[], Sequence[str]] | None = None
    match_markers: Callable[[], Sequence[str]] | None = None


@dataclass(frozen=True)
class PromptCallFingerprint:
    bundle_id: str
    bundle_version: str
    prompt_sha256: str | None
    tool_schema_sha256: str | None


@dataclass(frozen=True)
class _RuntimeIndex:
    by_prompt_sha256: dict[str, tuple[str, str]]
    by_tool_sha256: dict[str, tuple[str, str]]
    prefixes: tuple[tuple[str, str, str], ...]
    markers: tuple[tuple[str, str, str], ...]


class PromptRegistry:
    """Registry of production prompt & tool schema bundles with cached fingerprint index."""

    def __init__(self, *, catalog_module: str | None = None) -> None:
        self._lock = threading.RLock()
        self._specs: dict[str, PromptBundleSpec] = {}
        self._by_version: dict[str, PromptBundleSpec] = {}
        self._index: _RuntimeIndex | None = None
        self._catalog_module = catalog_module
        self._bootstrapped = catalog_module is None

    def _ensure_bootstrapped(self) -> None:
        if self._bootstrapped:
            return
        with self._lock:
            if self._bootstrapped:
                return
            self._bootstrapped = True
            if self._catalog_module:
                try:
                    mod = importlib.import_module(self._catalog_module)
                    mod.register_default_prompts(self)
                except ModuleNotFoundError:
                    pass

    def register(self, spec: PromptBundleSpec) -> PromptBundleSpec:
        with self._lock:
            if spec.bundle_id in self._specs:
                raise ValueError(f"Duplicate bundle_id: {spec.bundle_id}")
            if spec.bundle_version in self._by_version:
                raise ValueError(f"Duplicate bundle_version: {spec.bundle_version}")
            self._specs[spec.bundle_id] = spec
            self._by_version[spec.bundle_version] = spec
            self._index = None
            return spec

    def get(self, key: str) -> PromptBundleSpec | None:
        self._ensure_bootstrapped()
        with self._lock:
            return self._specs.get(key) or self._by_version.get(key)

    def list_specs(self) -> list[PromptBundleSpec]:
        self._ensure_bootstrapped()
        with self._lock:
            return [self._specs[k] for k in sorted(self._specs)]

    def invalidate_cache(self) -> None:
        with self._lock:
            self._index = None

    def _build_index(self) -> _RuntimeIndex:
        with self._lock:
            if self._index is not None:
                return self._index

            by_prompt_sha256: dict[str, tuple[str, str]] = {}
            by_tool_sha256: dict[str, tuple[str, str]] = {}
            prefixes: list[tuple[str, str, str]] = []
            markers: list[tuple[str, str, str]] = []

            for spec in self.list_specs():
                identity = (spec.bundle_id, spec.bundle_version)
                prompts = spec.resolve_prompts()
                for val in prompts.values():
                    if isinstance(val, str) and val:
                        h = canonical_sha256([val])
                        by_prompt_sha256.setdefault(h, identity)
                if spec.resolve_tools is not None:
                    tools = spec.resolve_tools()
                    t_hash = tools_schema_sha256(tools)
                    if t_hash is not None:
                        by_tool_sha256.setdefault(t_hash, identity)
                if spec.match_prefixes is not None:
                    for pfx in spec.match_prefixes():
                        if isinstance(pfx, str) and pfx:
                            prefixes.append((pfx, spec.bundle_id, spec.bundle_version))
                if spec.match_markers is not None:
                    for mrk in spec.match_markers():
                        if isinstance(mrk, str) and mrk:
                            markers.append((mrk, spec.bundle_id, spec.bundle_version))

            # Longest prefix / marker wins for deterministic disambiguation.
            prefixes.sort(key=lambda item: (-len(item[0]), item[1]))
            markers.sort(key=lambda item: (-len(item[0]), item[1]))

            self._index = _RuntimeIndex(
                by_prompt_sha256=by_prompt_sha256,
                by_tool_sha256=by_tool_sha256,
                prefixes=tuple(prefixes),
                markers=tuple(markers),
            )
            return self._index

    def resolve_bundle_snapshot(self, spec: PromptBundleSpec) -> dict[str, Any]:
        prompts = spec.resolve_prompts()
        prompt_hashes = {key: canonical_sha256(prompts[key]) for key in sorted(prompts)}
        tools = spec.resolve_tools() if spec.resolve_tools is not None else None
        tool_hash = tools_schema_sha256(tools)
        bundle_sha256 = canonical_sha256(
            {
                "prompt_hashes": prompt_hashes,
                "tool_schema_sha256": tool_hash,
            }
        )
        return {
            "bundle_id": spec.bundle_id,
            "bundle_version": spec.bundle_version,
            "category": spec.category,
            "description": spec.description,
            "eval_gates": list(spec.eval_gates),
            "bundle_sha256": bundle_sha256,
            "prompt_hashes": prompt_hashes,
            "tool_schema_sha256": tool_hash,
        }

    def snapshot(self) -> dict[str, Any]:
        self._ensure_bootstrapped()
        bundles = [self.resolve_bundle_snapshot(spec) for spec in self.list_specs()]
        return {
            "schema_version": MANIFEST_SCHEMA_VERSION,
            "bundle_count": len(bundles),
            "manifest_sha256": canonical_sha256(bundles),
            "bundles": bundles,
        }

    def resolve_call_fingerprint(
        self,
        messages: Sequence[Mapping[str, Any]] | None,
        tools: Sequence[Mapping[str, Any]] | None = None,
        *,
        explicit_bundle: str | None = None,
        span_name: str | None = None,
    ) -> PromptCallFingerprint:
        del span_name  # Reserved for future span-level diagnostics without guessing bundle identity.
        prompt_sha256 = messages_system_sha256(messages)
        tool_sha256 = tools_schema_sha256(tools)

        # 1. Explicit caller bundle override (by bundle_id or bundle_version).
        if isinstance(explicit_bundle, str) and explicit_bundle.strip():
            clean = explicit_bundle.strip()
            spec = self.get(clean)
            if spec is not None:
                return PromptCallFingerprint(spec.bundle_id, spec.bundle_version, prompt_sha256, tool_sha256)
            return PromptCallFingerprint(clean, clean, prompt_sha256, tool_sha256)

        idx = self._build_index()

        # 2. Exact system prompt SHA-256 match (whole list or individual system messages).
        if prompt_sha256 is not None:
            matched = idx.by_prompt_sha256.get(prompt_sha256)
            if matched is not None:
                return PromptCallFingerprint(matched[0], matched[1], prompt_sha256, tool_sha256)
            system_texts = _extract_system_contents(messages)
            if len(system_texts) > 1:
                for text in system_texts:
                    matched = idx.by_prompt_sha256.get(canonical_sha256([text]))
                    if matched is not None:
                        return PromptCallFingerprint(matched[0], matched[1], prompt_sha256, tool_sha256)

            # 2b. Prefix & marker matching for dynamic composite system prompts.
            joined = "\n".join(system_texts)
            for pfx, bid, bver in idx.prefixes:
                if joined.startswith(pfx) or any(text.startswith(pfx) for text in system_texts):
                    return PromptCallFingerprint(bid, bver, prompt_sha256, tool_sha256)
            for mrk, bid, bver in idx.markers:
                if mrk in joined:
                    return PromptCallFingerprint(bid, bver, prompt_sha256, tool_sha256)

        # 3. Registered tool schema SHA-256 match.
        if tool_sha256 is not None:
            matched_tool = idx.by_tool_sha256.get(tool_sha256)
            if matched_tool is not None:
                return PromptCallFingerprint(matched_tool[0], matched_tool[1], prompt_sha256, tool_sha256)

        # 4. Fallback for unregistered / ad-hoc prompts.
        return PromptCallFingerprint("unregistered", "unregistered", prompt_sha256, tool_sha256)


PROMPT_REGISTRY = PromptRegistry(catalog_module="app.entrypoints.prompt_catalog")

def resolve_call_fingerprint(
    messages: Sequence[Mapping[str, Any]] | None,
    tools: Sequence[Mapping[str, Any]] | None = None,
    *,
    explicit_bundle: str | None = None,
    span_name: str | None = None,
) -> PromptCallFingerprint:
    """Resolve runtime prompt & tool schema fingerprint against `PROMPT_REGISTRY`."""
    return PROMPT_REGISTRY.resolve_call_fingerprint(
        messages,
        tools,
        explicit_bundle=explicit_bundle,
        span_name=span_name,
    )


def resolve_effective_prompt(
    bundle_id: str,
    default_text: str,
    *,
    workspace_id: int | None = None,
    is_developer_or_owner: bool = False,
    session_key: str | int | None = None,
) -> str:
    """Tier 1 centralized prompt hook: apply active RSI override (pinned per session when session_key given)."""
    try:
        from app.ai.rsi.overrides import resolve_prompt_override

        text, _ = resolve_prompt_override(
            bundle_id,
            default_text,
            workspace_id=workspace_id,
            is_developer_or_owner=is_developer_or_owner,
            session_key=session_key,
        )
        return text
    except Exception:
        return default_text


def diff_manifests(base: Mapping[str, Any], head: Mapping[str, Any]) -> dict[str, Any]:
    """Compare two prompt registry manifests and return changed bundles & required eval gates."""
    base_map = {b["bundle_id"]: b for b in base.get("bundles") or []}
    head_map = {b["bundle_id"]: b for b in head.get("bundles") or []}

    added: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    changed: list[dict[str, Any]] = []
    gates: set[str] = set()

    for bid in sorted(set(head_map) - set(base_map)):
        item = head_map[bid]
        item_gates = list(item.get("eval_gates") or [])
        gates.update(item_gates)
        added.append(
            {
                "bundle_id": bid,
                "bundle_version": item.get("bundle_version"),
                "bundle_sha256": item.get("bundle_sha256"),
                "eval_gates": item_gates,
            }
        )

    for bid in sorted(set(base_map) - set(head_map)):
        item = base_map[bid]
        item_gates = list(item.get("eval_gates") or [])
        gates.update(item_gates)
        removed.append(
            {
                "bundle_id": bid,
                "bundle_version": item.get("bundle_version"),
                "bundle_sha256": item.get("bundle_sha256"),
                "eval_gates": item_gates,
            }
        )

    for bid in sorted(set(base_map) & set(head_map)):
        b_item = base_map[bid]
        h_item = head_map[bid]
        b_prompts = b_item.get("prompt_hashes") or {}
        h_prompts = h_item.get("prompt_hashes") or {}
        b_tool = b_item.get("tool_schema_sha256")
        h_tool = h_item.get("tool_schema_sha256")

        added_keys = sorted(set(h_prompts) - set(b_prompts))
        removed_keys = sorted(set(b_prompts) - set(h_prompts))
        modified_keys = sorted(k for k in (set(b_prompts) & set(h_prompts)) if b_prompts[k] != h_prompts[k])
        changed_prompts = sorted(set(added_keys) | set(removed_keys) | set(modified_keys))
        tool_changed = b_tool != h_tool
        version_changed = b_item.get("bundle_version") != h_item.get("bundle_version")
        sha_changed = b_item.get("bundle_sha256") != h_item.get("bundle_sha256")

        if changed_prompts or tool_changed or version_changed or sha_changed:
            item_gates = sorted(set(b_item.get("eval_gates") or []) | set(h_item.get("eval_gates") or []))
            gates.update(item_gates)
            changed.append(
                {
                    "bundle_id": bid,
                    "base_version": b_item.get("bundle_version"),
                    "head_version": h_item.get("bundle_version"),
                    "base_bundle_sha256": b_item.get("bundle_sha256"),
                    "head_bundle_sha256": h_item.get("bundle_sha256"),
                    "changed_prompts": changed_prompts,
                    "added_prompts": added_keys,
                    "removed_prompts": removed_keys,
                    "tool_schema_changed": tool_changed,
                    "eval_gates": item_gates,
                }
            )

    return {
        "has_changes": bool(added or removed or changed),
        "base_manifest_sha256": base.get("manifest_sha256"),
        "head_manifest_sha256": head.get("manifest_sha256"),
        "added": added,
        "removed": removed,
        "changed": changed,
        "required_eval_gates": sorted(gates),
    }


def _cli(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.ai.llm.prompts.registry",
        description="Snapshot or diff the InterviewBuddy Prompt & Tool Schema Registry.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    snap_p = sub.add_parser("snapshot", help="Write deterministic JSON manifest of all registered bundles.")
    snap_p.add_argument("--out", type=Path, default=None, help="Optional output file path.")

    diff_p = sub.add_parser("diff", help="Diff base manifest against head manifest or live registry.")
    diff_p.add_argument("--base", type=Path, required=True, help="Base manifest JSON path.")
    diff_p.add_argument("--head", type=Path, default=None, help="Head manifest JSON path (defaults to live registry).")

    args = parser.parse_args(argv)
    if args.command == "snapshot":
        manifest = PROMPT_REGISTRY.snapshot()
        rendered = json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
        if args.out is not None:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(rendered, encoding="utf-8")
            print(
                json.dumps(
                    {
                        "out": str(args.out),
                        "bundle_count": manifest["bundle_count"],
                        "manifest_sha256": manifest["manifest_sha256"],
                    },
                    ensure_ascii=False,
                )
            )
        else:
            sys.stdout.write(rendered)
        return 0

    if args.command == "diff":
        base = json.loads(args.base.read_text(encoding="utf-8"))
        head = json.loads(args.head.read_text(encoding="utf-8")) if args.head is not None else PROMPT_REGISTRY.snapshot()
        result = diff_manifests(base, head)
        sys.stdout.write(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(_cli())
