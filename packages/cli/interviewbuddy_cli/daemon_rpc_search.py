"""Live grep, text search, fast search, and symbol slice Edge RPC mixin."""
from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any

from codekit import LocalRepoSourceProvider
from codekit.fast_repo import fast_grep_repo
from codekit.sources import MAX_FILE_READ_BYTES

from interviewbuddy_cli.daemon_lifecycle import _daemon_attr
from interviewbuddy_cli.privacy_guard import (
    PRIVACY_BLOCKLIST_ERROR_CODE,
    check_privacy_blocklist,
    scrub_outbound_payload,
)


def _filter_search_matches_sync(
    repo_root: Path,
    raw_matches: list[Any],
    *,
    blocklist_fn: Any,
    scrub_fn: Any,
    home_dir: Path | None,
) -> list[dict[str, Any]]:
    matches: list[dict[str, Any]] = []
    for item in raw_matches:
        rel = str(item.get("path") or "")
        if not rel:
            continue
        full = (repo_root / rel).resolve(strict=False)
        if repo_root not in full.parents and full != repo_root:
            continue
        if not blocklist_fn(full, home_dir=home_dir).allowed:
            continue
        ln = max(1, int(item.get("line") or 1))
        matches.append(
            {
                "path": rel,
                "line": ln,
                "citation": f"{rel}:{ln}",
                "excerpt": scrub_fn(str(item.get("excerpt") or "")[:240]),
            }
        )
    return matches


def _read_symbol_slice_sync(
    repo_root: Path,
    target_file: Path | None,
    rel_norm: str | None,
    symbol: str | None,
    start_line: int,
    end_line: int,
    *,
    check_symlink_and_size: bool,
    blocklist_fn: Any,
    scrub_fn: Any,
    home_dir: Path | None,
) -> dict[str, Any]:
    if check_symlink_and_size:
        assert rel_norm is not None
        raw_cand = repo_root / rel_norm
        resolved_hit = raw_cand.resolve(strict=False)
        if raw_cand.is_symlink() or repo_root not in resolved_hit.parents or not resolved_hit.is_file():
            return {"_rpc_error": True, "error_code": "FILE_NOT_FOUND", "message": f"File not found: {rel_norm}"}
        chk = blocklist_fn(resolved_hit, home_dir=home_dir)
        if not chk.allowed:
            return {"_rpc_error": True, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk.reason}
        try:
            if resolved_hit.stat().st_size > MAX_FILE_READ_BYTES:
                return {"_rpc_error": True, "error_code": "FILE_TOO_LARGE", "message": f"File exceeds read limit: {rel_norm}"}
        except OSError:
            return {"_rpc_error": True, "error_code": "FILE_NOT_FOUND", "message": f"File not found: {rel_norm}"}
        read_path = resolved_hit
        out_rel = rel_norm
    else:
        if target_file is None or not target_file.is_file() or repo_root not in target_file.parents:
            return {"_rpc_error": True, "error_code": "FILE_NOT_FOUND", "message": f"File not found: {rel_norm}"}
        chk = blocklist_fn(target_file, home_dir=home_dir)
        if not chk.allowed:
            return {"_rpc_error": True, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk.reason}
        read_path = target_file
        out_rel = target_file.relative_to(repo_root).as_posix()

    lines = read_path.read_text(encoding="utf-8", errors="replace").splitlines()
    total = len(lines)
    lo = max(1, min(start_line, max(1, total)))
    hi = max(lo, min(end_line, total, lo + 149))
    content = scrub_fn("\n".join(lines[lo - 1 : hi]))
    return {
        "repo": repo_root.name,
        "path": out_rel,
        "symbol": symbol,
        "start_line": lo,
        "end_line": hi,
        "total_lines": total,
        "citation": f"{out_rel}:{lo}-{hi}",
        "content": content,
    }


class DaemonSearchRpcMixin:
    """Mixin implementing zero-index live search and symbol lookup RPCs."""

    _DECL_ERE_PREFIX = (
        r"^[ \t]*((export[ \t]+(default[ \t]+)?|pub[ \t]+)?"
        r"(async[ \t]+)?(def|class|function|interface|type|fn|struct|enum|trait)[ \t]+|"
        r"func[ \t]+(\([^)]+\)[ \t]+)?)"
    )
    _DECL_SYMBOL_RE = re.compile(
        r"^[ \t]*(?:(?:export[ \t]+(?:default[ \t]+)?|pub[ \t]+)?"
        r"(?:async[ \t]+)?(?:def|class|function|interface|type|fn|struct|enum|trait)[ \t]+|"
        r"func[ \t]+(?:\([^)]+\)[ \t]+)?)([A-Za-z_][A-Za-z0-9_]*)\b"
    )

    @classmethod
    def _extract_decl_symbol(cls, snippet: str) -> str | None:
        m = cls._DECL_SYMBOL_RE.match(snippet)
        return m.group(1) if m else None

    def _live_grep(
        self,
        repo_root: Path,
        query: str,
        limit: int,
        *,
        path_prefix: str = "",
        is_regex: bool = False,
    ) -> dict[str, Any]:
        grep_fn = _daemon_attr("fast_grep_repo", fast_grep_repo)
        blocklist_fn = _daemon_attr("check_privacy_blocklist", check_privacy_blocklist)
        return grep_fn(
            repo_root,
            query,
            path_prefix=path_prefix,
            is_regex=is_regex,
            limit=limit,
            timeout=15.0,
            allowed=lambda p: blocklist_fn(p, home_dir=self.home_dir).allowed,
        )

    async def _rpc_search_text(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        provider_cls = _daemon_attr("LocalRepoSourceProvider", LocalRepoSourceProvider)
        blocklist_fn = _daemon_attr("check_privacy_blocklist", check_privacy_blocklist)
        scrub_fn = _daemon_attr("scrub_outbound_payload", scrub_outbound_payload)

        path_prefix = str(params.get("path_prefix") or "").strip()
        repo_root, _, err = await self._check_repo_policy_and_ask(
            request_id=request_id,
            action_kind="search_text",
            repo=str(params.get("repo") or "") or None,
            rel_path=path_prefix or None,
        )
        if err is not None or repo_root is None:
            return err or {"_rpc_error": True, "error_code": "REPO_NOT_FOUND", "message": "Repo missing"}

        query = str(params.get("query") or "").strip()
        if not query:
            return {"_rpc_error": True, "error_code": "INVALID_PARAMS", "message": "search_text requires a non-empty query"}
        limit = max(1, min(int(params.get("limit") or 30), 100))

        def _is_allowed(p: Path) -> bool:
            return bool(blocklist_fn(p, home_dir=self.home_dir).allowed)

        try:
            res = await asyncio.to_thread(
                lambda: provider_cls(repo_root, allow_excerpts=True).search_text(
                    query=query,
                    path_prefix=path_prefix,
                    limit=limit,
                    allowed=_is_allowed,
                )
            )
        except ValueError as exc:
            return {"_rpc_error": True, "error_code": "INVALID_PARAMS", "message": str(exc)}
        if res.get("ok") is False:
            return {
                "_rpc_error": True,
                "error_code": str(res.get("error_code") or "SEARCH_FAILED"),
                "message": str(res.get("message") or "search_text failed"),
            }

        matches = await asyncio.to_thread(
            _filter_search_matches_sync,
            repo_root,
            list(res.get("matches") or ()),
            blocklist_fn=blocklist_fn,
            scrub_fn=scrub_fn,
            home_dir=self.home_dir,
        )

        return {
            "repo": repo_root.name,
            "query": query,
            "matches": matches,
        }

    async def _rpc_fast_search(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        provider_cls = _daemon_attr("LocalRepoSourceProvider", LocalRepoSourceProvider)
        blocklist_fn = _daemon_attr("check_privacy_blocklist", check_privacy_blocklist)
        scrub_fn = _daemon_attr("scrub_outbound_payload", scrub_outbound_payload)

        t0 = time.perf_counter()
        repo_root, _, err = await self._check_repo_policy_and_ask(
            request_id=request_id,
            action_kind="fast_search",
            repo=str(params.get("repo") or "") or None,
        )
        if err is not None or repo_root is None:
            return err or {"_rpc_error": True, "error_code": "REPO_NOT_FOUND", "message": "Repo missing"}

        query = str(params.get("query") or "").strip()
        path_prefix = str(params.get("path_prefix") or "").strip()
        limit = max(1, min(int(params.get("limit") or 20), 50))
        if query in ("", "*"):
            tree_res = await asyncio.to_thread(
                lambda: provider_cls(repo_root, allow_excerpts=True).list_tree(
                    path=path_prefix, max_depth=6, limit=limit
                )
            )
            file_matches: list[dict[str, Any]] = []
            for entry in tree_res.get("entries") or ():
                rel = str(entry.get("path") or "")
                if not rel:
                    continue
                full = (repo_root / rel).resolve(strict=False)
                if repo_root not in full.parents or not full.is_file() or not blocklist_fn(full, home_dir=self.home_dir).allowed:
                    continue
                snippet = ""
                with suppress(OSError):
                    for ln, raw_ln in enumerate(full.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                        if raw_ln.strip():
                            snippet = raw_ln.strip()[:240]
                            break
                if not snippet:
                    continue
                file_matches.append(
                    {
                        "path": rel,
                        "line": ln,
                        "symbol": None,
                        "kind": "file",
                        "citation": f"{rel}:{ln}",
                        "snippet": scrub_fn(snippet),
                    }
                )
                if len(file_matches) >= limit:
                    break
            return {
                "repo": repo_root.name,
                "query": query,
                "matches": file_matches,
                "local_elapsed_ms": max(0, int(round((time.perf_counter() - t0) * 1000))),
            }

        grep_res = await asyncio.to_thread(self._live_grep, repo_root, query, limit, path_prefix=path_prefix)
        if not grep_res.get("ok"):
            return {
                "_rpc_error": True,
                "error_code": str(grep_res.get("error_code") or "SEARCH_FAILED"),
                "message": str(grep_res.get("message") or "Search failed"),
            }
        hits = list(grep_res.get("matches") or ())
        matches = []
        for hit in hits:
            rel = str(hit.get("path") or "")
            ln = int(hit.get("line") or 1)
            snip = str(hit.get("snippet") or "")[:240]
            sym = self._extract_decl_symbol(snip)
            matches.append(
                {
                    "path": rel,
                    "line": ln,
                    "symbol": sym,
                    "kind": "symbol" if sym else "text",
                    "citation": f"{rel}:{ln}",
                    "snippet": scrub_fn(snip),
                }
            )

        return {
            "repo": repo_root.name,
            "query": query,
            "matches": matches[:limit],
            "local_elapsed_ms": max(0, int(round((time.perf_counter() - t0) * 1000))),
        }

    async def _rpc_read_symbol_slice(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        blocklist_fn = _daemon_attr("check_privacy_blocklist", check_privacy_blocklist)
        scrub_fn = _daemon_attr("scrub_outbound_payload", scrub_outbound_payload)

        rel_path = str(params.get("path") or "").strip() or None
        symbol = str(params.get("symbol") or "").strip() or None
        repo_root, target_file, err = await self._check_repo_policy_and_ask(
            request_id=request_id,
            action_kind="read_symbol_slice",
            repo=str(params.get("repo") or "") or None,
            rel_path=rel_path,
        )
        if err is not None or repo_root is None:
            return err or {"_rpc_error": True, "error_code": "REPO_NOT_FOUND", "message": "Repo missing"}

        start_line = int(params.get("start_line") or 1)
        end_line = int(params.get("end_line") or (start_line + 59))
        if symbol and target_file is None:
            decl_pattern = self._DECL_ERE_PREFIX + re.escape(symbol) + r"([^A-Za-z0-9_]|$)"
            decl_res = await asyncio.to_thread(self._live_grep, repo_root, decl_pattern, 5, is_regex=True)
            if not decl_res.get("ok"):
                return {
                    "_rpc_error": True,
                    "error_code": str(decl_res.get("error_code") or "SEARCH_FAILED"),
                    "message": str(decl_res.get("message") or "Search failed"),
                }
            decl_hits = list(decl_res.get("matches") or ())
            best = next(
                (h for h in decl_hits if self._extract_decl_symbol(str(h.get("snippet") or "")) == symbol),
                decl_hits[0] if decl_hits else None,
            )
            if best is None:
                plain_res = await asyncio.to_thread(self._live_grep, repo_root, symbol, 20)
                if not plain_res.get("ok"):
                    return {
                        "_rpc_error": True,
                        "error_code": str(plain_res.get("error_code") or "SEARCH_FAILED"),
                        "message": str(plain_res.get("message") or "Search failed"),
                    }
                plain_hits = list(plain_res.get("matches") or ())
                best = next(
                    (h for h in plain_hits if self._extract_decl_symbol(str(h.get("snippet") or "")) == symbol),
                    plain_hits[0] if plain_hits else None,
                )
            if best is None:
                return {"_rpc_error": True, "error_code": "SYMBOL_NOT_FOUND", "message": f"Symbol not found: {symbol!r}"}
            rel_norm = str(best["path"])
            start_line = int(best.get("line") or 1)
            end_line = start_line + 40
            return await asyncio.to_thread(
                _read_symbol_slice_sync,
                repo_root,
                None,
                rel_norm,
                symbol,
                start_line,
                end_line,
                check_symlink_and_size=True,
                blocklist_fn=blocklist_fn,
                scrub_fn=scrub_fn,
                home_dir=self.home_dir,
            )
        return await asyncio.to_thread(
            _read_symbol_slice_sync,
            repo_root,
            target_file,
            rel_path,
            symbol,
            start_line,
            end_line,
            check_symlink_and_size=False,
            blocklist_fn=blocklist_fn,
            scrub_fn=scrub_fn,
            home_dir=self.home_dir,
        )
