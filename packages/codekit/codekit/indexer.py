"""SQLite FTS5 structural index + Python/JS/TS/Go symbol and import/call graph (`index/<repo>@<sha>.sqlite`)."""
from __future__ import annotations

import ast
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime, timezone
import hashlib
from pathlib import Path, PurePosixPath
import re
import sqlite3
from typing import Any

from codekit.sources import MAX_FILE_READ_BYTES, LocalRepoSourceProvider, _SKIP_PARTS, is_safe_source_path, redact_source, within_prefix

_JS_TS_SUFFIXES = frozenset({".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"})
_GO_SUFFIXES = frozenset({".go"})
_CALL_STOPWORDS = frozenset({
    "if", "for", "while", "switch", "catch", "return", "sizeof", "typeof", "await", "new",
    "func", "function", "class", "def", "import", "from", "export", "print", "len", "str", "int",
})
_JS_DEF_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?"
    r"(?:function\s+([A-Za-z_$][\w$]*)|class\s+([A-Za-z_$][\w$]*)|"
    r"(?:interface|type)\s+([A-Za-z_$][\w$]*)|"
    r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?\([^)]*\)\s*=>)"
)
_JS_IMPORT_RE = re.compile(
    r"""(?:import\s+(?:[\s\S]*?\s+from\s+)?['"]([^'"]+)['"]|require\(\s*['"]([^'"]+)['"]\s*\))"""
)
_GO_FUNC_RE = re.compile(r"^\s*func\s+(?:\([^)]+\)\s*)?([A-Za-z_]\w*)\s*\(")
_GO_TYPE_RE = re.compile(r"^\s*type\s+([A-Za-z_]\w*)\s+(?:struct|interface)\b")
_GO_IMPORT_LINE_RE = re.compile(r'^\s*(?:[A-Za-z_.]\w*\s+)?"([^"]+)"')
_CALL_RE = re.compile(r"\b([A-Za-z_]\w*)\s*\(")
_INDEX_AUDIT_SECRET_RE = re.compile(
    r"(?:-----BEGIN [^-]*PRIVATE KEY-----|"
    r"\b(?:sk-(?:ant-|proj-|svcacct-|live-|test-)?[a-z0-9_-]{16,}|gh[pousr]_[a-z0-9]{16,}|"
    r"github_pat_[a-z0-9_]{16,}|AKIA[A-Z0-9]{16}|AIza[0-9A-Za-z_-]{20,}|LTAI[0-9A-Za-z]{12,24}|"
    r"cp_dev_live_[A-Za-z0-9_-]{16,})\b|"
    r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9._-]{10,}\.[A-Za-z0-9._-]{10,}\b|"
    r"\bBearer\s+[A-Za-z0-9._\-]{16,})",
    re.I,
)


def _language_for(path: str) -> str:
    suf = PurePosixPath(path).suffix.lower()
    if suf in (".py", ".pyi"):
        return "python"
    if suf in _JS_TS_SUFFIXES:
        return "typescript" if suf in (".ts", ".tsx") else "javascript"
    if suf in _GO_SUFFIXES:
        return "go"
    return suf.lstrip(".") or "text"


def _extract_python(text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    symbols: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return symbols, edges

    def _visit_calls(node: ast.AST, owner: str) -> None:
        for child in ast.walk(node):
            if isinstance(child, ast.Call):
                callee = ""
                if isinstance(child.func, ast.Name):
                    callee = child.func.id
                elif isinstance(child.func, ast.Attribute):
                    callee = child.func.attr
                if callee and callee not in _CALL_STOPWORDS:
                    edges.append({
                        "src_symbol": owner,
                        "dst_name": callee,
                        "edge_kind": "call",
                        "line": getattr(child, "lineno", 1),
                    })

    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                edges.append({
                    "src_symbol": "",
                    "dst_name": alias.name,
                    "edge_kind": "import",
                    "line": node.lineno,
                })
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            target = f"{'.' * node.level}{mod}" if node.level else mod
            if target:
                edges.append({
                    "src_symbol": "",
                    "dst_name": target,
                    "edge_kind": "import",
                    "line": node.lineno,
                })
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = [a.arg for a in node.args.args[:6]]
            symbols.append({
                "name": node.name,
                "kind": "function",
                "line_start": node.lineno,
                "line_end": getattr(node, "end_lineno", node.lineno),
                "signature": f"def {node.name}({', '.join(args)})",
            })
            _visit_calls(node, node.name)
        elif isinstance(node, ast.ClassDef):
            symbols.append({
                "name": node.name,
                "kind": "class",
                "line_start": node.lineno,
                "line_end": getattr(node, "end_lineno", node.lineno),
                "signature": f"class {node.name}",
            })
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    args = [a.arg for a in item.args.args[:6]]
                    symbols.append({
                        "name": f"{node.name}.{item.name}",
                        "kind": "method",
                        "line_start": item.lineno,
                        "line_end": getattr(item, "end_lineno", item.lineno),
                        "signature": f"def {item.name}({', '.join(args)})",
                    })
                    _visit_calls(item, f"{node.name}.{item.name}")
    return symbols, edges


def _extract_js_ts(text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    symbols: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    lines = text.splitlines()
    for match in _JS_IMPORT_RE.finditer(text):
        mod = match.group(1) or match.group(2)
        if mod:
            ln = text[: match.start()].count("\n") + 1
            edges.append({"src_symbol": "", "dst_name": mod, "edge_kind": "import", "line": ln})
    current_owner = ""
    for ln, line in enumerate(lines, start=1):
        m_def = _JS_DEF_RE.match(line)
        if m_def:
            name = next(g for g in m_def.groups() if g)
            kind = "class" if "class " in line else "type" if ("interface " in line or "type " in line) else "function"
            symbols.append({"name": name, "kind": kind, "line_start": ln, "line_end": ln, "signature": line.strip()[:140]})
            current_owner = name
            continue
        for c_m in _CALL_RE.finditer(line):
            callee = c_m.group(1)
            if callee not in _CALL_STOPWORDS:
                edges.append({"src_symbol": current_owner, "dst_name": callee, "edge_kind": "call", "line": ln})
    return symbols, edges


def _extract_go(text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    symbols: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    lines = text.splitlines()
    in_import_block = False
    current_owner = ""
    for ln, line in enumerate(lines, start=1):
        stripped = line.strip()
        if stripped.startswith("import ("):
            in_import_block = True
            continue
        if in_import_block:
            if stripped == ")":
                in_import_block = False
            elif m_imp := _GO_IMPORT_LINE_RE.match(stripped):
                edges.append({"src_symbol": "", "dst_name": m_imp.group(1), "edge_kind": "import", "line": ln})
            continue
        if stripped.startswith("import "):
            if m_imp := _GO_IMPORT_LINE_RE.match(stripped[len("import "):]):
                edges.append({"src_symbol": "", "dst_name": m_imp.group(1), "edge_kind": "import", "line": ln})
            continue
        if m_fn := _GO_FUNC_RE.match(line):
            name = m_fn.group(1)
            symbols.append({"name": name, "kind": "function", "line_start": ln, "line_end": ln, "signature": stripped[:140]})
            current_owner = name
            continue
        if m_ty := _GO_TYPE_RE.match(line):
            name = m_ty.group(1)
            symbols.append({"name": name, "kind": "type", "line_start": ln, "line_end": ln, "signature": stripped[:140]})
            continue
        for c_m in _CALL_RE.finditer(line):
            callee = c_m.group(1)
            if callee not in _CALL_STOPWORDS:
                edges.append({"src_symbol": current_owner, "dst_name": callee, "edge_kind": "call", "line": ln})
    return symbols, edges


def _extract_structure(path: str, text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    lang = _language_for(path)
    if lang == "python":
        return _extract_python(text)
    if lang in ("javascript", "typescript"):
        return _extract_js_ts(text)
    if lang == "go":
        return _extract_go(text)
    return [], []


def _iter_repo_files(root: Path) -> list[tuple[str, Path]]:
    from codekit.fast_repo import list_repo_safe_files

    entries, _ = list_repo_safe_files(root, max_depth=16)
    return [(rel, path) for rel, path, _sz in entries]


def _fts_terms(raw: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9_\u4e00-\u9fff]+", raw or "")[:12]


def _fts_query(raw: str) -> str:
    return " OR ".join(f'"{t}"' for t in _fts_terms(raw))


class SourceChangedError(ValueError):
    """An indexed location cannot safely be attributed to the current file."""


class RepoStructuralIndex:
    """Versioned SQLite FTS5 + symbol/import/call graph index at `index/<repo>@<sha>.sqlite`."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # Auto-heal pathologically bloated legacy index DBs (> 128 MB) instead of locking/OOMing.
        try:
            if self.db_path.is_file() and self.db_path.stat().st_size > 128 * 1024 * 1024:
                for suffix in ("", "-wal", "-shm"):
                    cand = Path(f"{self.db_path}{suffix}")
                    if cand.exists():
                        cand.unlink(missing_ok=True)
        except OSError:
            pass
        self._conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS files (
                path TEXT PRIMARY KEY,
                blob_sha TEXT NOT NULL,
                language TEXT NOT NULL,
                line_count INTEGER NOT NULL,
                size_bytes INTEGER NOT NULL,
                mtime REAL NOT NULL
            );
            CREATE VIRTUAL TABLE IF NOT EXISTS files_fts USING fts5(
                path,
                symbols_text,
                imports_text,
                content_excerpt,
                tokenize='unicode61'
            );
            CREATE TABLE IF NOT EXISTS symbols (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                path TEXT NOT NULL,
                name TEXT NOT NULL,
                kind TEXT NOT NULL,
                line_start INTEGER NOT NULL,
                line_end INTEGER NOT NULL,
                signature TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS ix_symbols_name ON symbols(name);
            CREATE INDEX IF NOT EXISTS ix_symbols_path ON symbols(path);
            CREATE TABLE IF NOT EXISTS edges (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                src_path TEXT NOT NULL,
                src_symbol TEXT NOT NULL,
                dst_name TEXT NOT NULL,
                dst_path TEXT,
                edge_kind TEXT NOT NULL,
                line INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS ix_edges_dst ON edges(dst_name);
            CREATE INDEX IF NOT EXISTS ix_edges_src ON edges(src_path);
            """
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> RepoStructuralIndex:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    @classmethod
    def clone_for_delta(cls, previous_db: Path | str, target_db: Path | str) -> RepoStructuralIndex:
        """Copy an existing versioned index safely before applying an incremental delta."""
        src_path = Path(previous_db)
        dst_path = Path(target_db)
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        if dst_path.exists():
            dst_path.unlink()
        src = sqlite3.connect(str(src_path))
        dst = sqlite3.connect(str(dst_path))
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        return cls(dst_path)

    def _set_meta(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    def _delete_path(self, path: str) -> None:
        self._conn.execute("DELETE FROM files WHERE path = ?", (path,))
        self._conn.execute("DELETE FROM files_fts WHERE path = ?", (path,))
        self._conn.execute("DELETE FROM symbols WHERE path = ?", (path,))
        self._conn.execute("DELETE FROM edges WHERE src_path = ?", (path,))

    def _index_file(self, rel: str, fpath: Path) -> tuple[int, int]:
        try:
            st = fpath.stat()
            if st.st_size > MAX_FILE_READ_BYTES:
                return 0, 0
            raw = fpath.read_bytes()
        except OSError:
            return 0, 0
        if b"\x00" in raw:
            return 0, 0
        try:
            text = redact_source(raw.decode("utf-8"))
        except UnicodeDecodeError:
            return 0, 0
        blob_sha = hashlib.sha256(raw).hexdigest()
        lang = _language_for(rel)
        line_count = len(text.splitlines())
        symbols, edges = _extract_structure(rel, text)

        self._delete_path(rel)
        self._conn.execute(
            "INSERT INTO files(path, blob_sha, language, line_count, size_bytes, mtime) VALUES (?, ?, ?, ?, ?, ?)",
            (rel, blob_sha, lang, line_count, len(raw), float(st.st_mtime)),
        )
        for sym in symbols:
            self._conn.execute(
                "INSERT INTO symbols(path, name, kind, line_start, line_end, signature) VALUES (?, ?, ?, ?, ?, ?)",
                (rel, sym["name"], sym["kind"], sym["line_start"], sym["line_end"], sym["signature"]),
            )
        for edge in edges:
            self._conn.execute(
                "INSERT INTO edges(src_path, src_symbol, dst_name, dst_path, edge_kind, line) VALUES (?, ?, ?, ?, ?, ?)",
                (rel, edge["src_symbol"], edge["dst_name"], None, edge["edge_kind"], edge["line"]),
            )
        sym_text = " ".join(s["name"] for s in symbols)
        imp_text = " ".join(e["dst_name"] for e in edges if e["edge_kind"] == "import")
        self._conn.execute(
            "INSERT INTO files_fts(path, symbols_text, imports_text, content_excerpt) VALUES (?, ?, ?, ?)",
            (rel, sym_text, imp_text, text[:4000]),
        )
        return len(symbols), len(edges)

    def _resolve_import_targets(self) -> None:
        all_paths = {row["path"] for row in self._conn.execute("SELECT path FROM files").fetchall()}
        imp_rows = self._conn.execute("SELECT id, src_path, dst_name FROM edges WHERE edge_kind = 'import'").fetchall()
        for row in imp_rows:
            dst = row["dst_name"]
            resolved: str | None = None
            if dst.startswith("."):
                base_dir = PurePosixPath(row["src_path"]).parent
                rel = str(base_dir / dst.lstrip("./")).replace("\\", "/")
                for ext in (".py", ".ts", ".tsx", ".js", ".jsx", "/index.ts", "/index.js", "/__init__.py"):
                    cand = rel + ext
                    if cand in all_paths:
                        resolved = cand
                        break
            else:
                mod_path = dst.replace(".", "/")
                for suffix in (".py", "/__init__.py", ".ts", ".js", ".go"):
                    cand = mod_path + suffix
                    if cand in all_paths:
                        resolved = cand
                        break
            if resolved:
                self._conn.execute("UPDATE edges SET dst_path = ? WHERE id = ?", (resolved, row["id"]))

    def build_full(self, root: Path | str, *, commit_sha: str = "", repo_key: str = "") -> dict[str, Any]:
        """Scan all safe files under `root` and build FTS5 + symbol/call graph from scratch."""
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("DELETE FROM files")
        self._conn.execute("DELETE FROM files_fts")
        self._conn.execute("DELETE FROM symbols")
        self._conn.execute("DELETE FROM edges")

        files_rows: list[tuple[Any, ...]] = []
        fts_rows: list[tuple[Any, ...]] = []
        sym_rows: list[tuple[Any, ...]] = []
        edge_rows: list[tuple[Any, ...]] = []
        files_indexed = 0
        secrets_redacted_count = 0
        patterns_matched: list[str] = []

        for rel, fpath in _iter_repo_files(Path(root)):
            files_indexed += 1
            try:
                st = fpath.stat()
                if st.st_size > MAX_FILE_READ_BYTES:
                    continue
                raw = fpath.read_bytes()
            except OSError:
                continue
            if b"\x00" in raw:
                continue
            try:
                decoded = raw.decode("utf-8")
            except UnicodeDecodeError:
                continue

            text = redact_source(decoded)
            added_redactions = max(0, text.count("[REDACTED]") - decoded.count("[REDACTED]"))
            if added_redactions:
                secrets_redacted_count += added_redactions
                matched_any = False
                for hit in _INDEX_AUDIT_SECRET_RE.finditer(decoded):
                    token = hit.group(0)
                    label = "private_key" if token[:8].lower().startswith("-----beg") else "secret_token"
                    if label not in patterns_matched:
                        patterns_matched.append(label)
                    matched_any = True
                if not matched_any and "key_assignment" not in patterns_matched:
                    patterns_matched.append("key_assignment")

            blob_sha = hashlib.sha256(raw).hexdigest()
            lang = _language_for(rel)
            line_count = len(text.splitlines())
            symbols, edges = _extract_structure(rel, text)

            files_rows.append((rel, blob_sha, lang, line_count, len(raw), float(st.st_mtime)))
            for sym in symbols:
                sym_rows.append((rel, sym["name"], sym["kind"], sym["line_start"], sym["line_end"], sym["signature"]))
            for edge in edges:
                edge_rows.append((rel, edge["src_symbol"], edge["dst_name"], None, edge["edge_kind"], edge["line"]))
            sym_text = " ".join(s["name"] for s in symbols)
            imp_text = " ".join(e["dst_name"] for e in edges if e["edge_kind"] == "import")
            fts_rows.append((rel, sym_text, imp_text, text[:4000]))

        if files_rows:
            self._conn.executemany(
                "INSERT INTO files(path, blob_sha, language, line_count, size_bytes, mtime) VALUES (?, ?, ?, ?, ?, ?)",
                files_rows,
            )
        if sym_rows:
            self._conn.executemany(
                "INSERT INTO symbols(path, name, kind, line_start, line_end, signature) VALUES (?, ?, ?, ?, ?, ?)",
                sym_rows,
            )
        if edge_rows:
            self._conn.executemany(
                "INSERT INTO edges(src_path, src_symbol, dst_name, dst_path, edge_kind, line) VALUES (?, ?, ?, ?, ?, ?)",
                edge_rows,
            )
        if fts_rows:
            self._conn.executemany(
                "INSERT INTO files_fts(path, symbols_text, imports_text, content_excerpt) VALUES (?, ?, ?, ?)",
                fts_rows,
            )

        self._resolve_import_targets()
        now_iso = datetime.now(timezone.utc).isoformat()
        self._set_meta("repo_key", repo_key)
        self._set_meta("commit_sha", commit_sha)
        self._set_meta("schema_version", "1")
        self._set_meta("updated_at", now_iso)
        self._conn.commit()
        return {
            "files_indexed": files_indexed,
            "symbols_indexed": len(sym_rows),
            "edges_indexed": len(edge_rows),
            "secrets_redacted_count": secrets_redacted_count,
            "patterns_matched": patterns_matched,
        }

    def update_incremental(
        self,
        root: Path | str,
        *,
        previous_sha: str = "",
        target_sha: str,
        changed_paths: Sequence[str] = (),
        deleted_paths: Sequence[str] = (),
        renamed_paths: Sequence[tuple[str, str]] = (),
    ) -> dict[str, int]:
        """Apply incremental delta changes (or auto-diff by SHA-256) to this structural index."""
        resolved_root = Path(root).resolve()
        updated = 0
        deleted = 0

        for old_p, new_p in renamed_paths:
            self._delete_path(old_p)
            deleted += 1
            fpath = resolved_root.joinpath(*new_p.split("/"))
            if is_safe_source_path(new_p) and fpath.is_file() and not fpath.is_symlink():
                self._index_file(new_p, fpath)
                updated += 1

        if changed_paths or deleted_paths:
            for p in deleted_paths:
                self._delete_path(p)
                deleted += 1
            for p in changed_paths:
                fpath = resolved_root.joinpath(*p.split("/"))
                if is_safe_source_path(p) and fpath.is_file() and not fpath.is_symlink():
                    self._index_file(p, fpath)
                    updated += 1
        else:
            existing = {
                row["path"]: (row["blob_sha"], int(row["size_bytes"]), float(row["mtime"]))
                for row in self._conn.execute("SELECT path, blob_sha, size_bytes, mtime FROM files").fetchall()
            }
            disk = dict(_iter_repo_files(resolved_root))
            for p in sorted(set(existing) - set(disk)):
                self._delete_path(p)
                deleted += 1
            for rel, fpath in sorted(disk.items()):
                try:
                    st = fpath.stat()
                except OSError:
                    continue
                prev = existing.get(rel)
                if prev is not None and prev[1] == int(st.st_size) and abs(prev[2] - float(st.st_mtime)) < 1e-6:
                    continue
                try:
                    raw = fpath.read_bytes()
                except OSError:
                    continue
                sha = hashlib.sha256(raw).hexdigest()
                if prev is None or prev[0] != sha:
                    self._index_file(rel, fpath)
                    updated += 1

        self._resolve_import_targets()
        self._set_meta("previous_sha", previous_sha)
        self._set_meta("commit_sha", target_sha)
        self._set_meta("updated_at", datetime.now(timezone.utc).isoformat())
        self._conn.commit()
        return {"updated": updated, "deleted": deleted}

    def search(self, query: str, *, limit: int = 20, path_prefix: str = "") -> list[dict[str, Any]]:
        """BM25 search across paths, symbol names, imports, and redacted excerpts."""
        fts_q = _fts_query(query)
        if not fts_q:
            return []
        cap = max(1, min(int(limit), 100))
        rows = self._conn.execute(
            """
            SELECT f.path, f.language, f.line_count, bm25(files_fts) AS rank,
                   snippet(files_fts, 3, '', '', '...', 24) AS excerpt
            FROM files_fts
            JOIN files f ON f.path = files_fts.path
            WHERE files_fts MATCH ? AND (? = '' OR f.path = ? OR instr(f.path, ? || '/') = 1)
            ORDER BY rank
            LIMIT ?
            """,
            (fts_q, path_prefix, path_prefix, path_prefix, cap),
        ).fetchall()
        return [
            {
                "path": row["path"],
                "language": row["language"],
                "line_count": row["line_count"],
                "score": float(-row["rank"]),
                "excerpt": row["excerpt"] or "",
            }
            for row in rows
        ]

    def source_hits(
        self, root: Path, query: str, *, limit: int, allowed: Callable[[Path], bool], path_prefix: str = "",
        collect_source: Callable[[str, str], None] | None = None,
    ) -> Iterator[tuple[dict[str, Any], list[str]]]:
        """Resolve cached hits against the same bytes in the authorized working tree."""
        provider = LocalRepoSourceProvider(root)
        seen: set[tuple[str, int]] = set()
        terms = _fts_terms(query.casefold())
        path_prefix = path_prefix.rstrip("/")
        candidates = self.find_definitions(query, limit=limit, path_prefix=path_prefix)
        candidates += self.search(query, limit=limit, path_prefix=path_prefix)
        for hit in candidates:
            rel = hit["path"]
            if not within_prefix(rel, path_prefix) or not is_safe_source_path(rel):
                continue
            path = provider._safe_file(rel)
            if path is None or not allowed(path):
                continue
            row = self._conn.execute("SELECT blob_sha FROM files WHERE path = ?", (rel,)).fetchone()
            try:
                with path.open("rb") as stream:
                    data = stream.read(MAX_FILE_READ_BYTES + 1)
            except OSError as exc:
                raise SourceChangedError("File changed during source lookup.") from exc
            if not row or len(data) > MAX_FILE_READ_BYTES or hashlib.sha256(data).hexdigest() != row["blob_sha"]:
                raise SourceChangedError("Source changed since indexing. Refresh the repository before citing lines.")
            source = data.decode("utf-8")
            lines = redact_source(source).splitlines()
            # FTS5 ranks files, not lines. A path match alone cannot substantiate a line citation.
            line = hit.get("line_start") or next(
                (n for n, text in enumerate(lines, 1) if any(term in text.casefold() for term in terms)), 0
            )
            if not 1 <= line <= len(lines) or (rel, line) in seen:
                continue
            seen.add((rel, line))
            if collect_source is not None:
                collect_source(rel, source)
            yield {**hit, "line": line}, lines
            if len(seen) >= limit:
                break

    def verified_hits(
        self, root: Path, query: str, *, limit: int, allowed: Callable[[Path], bool],
        path_prefix: str = "", refresh_empty: bool = False,
    ) -> list[tuple[dict[str, Any], list[str]]]:
        """Discard partial matches and try one fresh index on a racing edit or a cached miss."""
        def read():
            return list(self.source_hits(root, query, limit=limit, allowed=allowed, path_prefix=path_prefix))

        try:
            hits = read()
        except SourceChangedError:
            pass
        else:
            if hits or not refresh_empty:
                return hits
        self.update_incremental(root, target_sha="working-tree")
        return read()

    def find_definitions(self, symbol: str, *, limit: int = 20, path_prefix: str = "") -> list[dict[str, Any]]:
        """Locate where `symbol` is defined."""
        q = (symbol or "").strip()
        if not q:
            return []
        rows = self._conn.execute(
            """
            SELECT path, name, kind, line_start, line_end, signature
            FROM symbols
            WHERE (name = ? OR name LIKE ?)
              AND (? = '' OR path = ? OR instr(path, ? || '/') = 1)
            ORDER BY CASE WHEN name = ? THEN 0 ELSE 1 END, path, line_start
            LIMIT ?
            """,
            (q, f"%.{q}", path_prefix, path_prefix, path_prefix, q, max(1, min(int(limit), 100))),
        ).fetchall()
        return [dict(row) for row in rows]

    def find_callers(self, symbol: str, *, limit: int = 30) -> list[dict[str, Any]]:
        """Locate call sites referencing `symbol`."""
        q = (symbol or "").strip()
        if not q:
            return []
        rows = self._conn.execute(
            """
            SELECT src_path, src_symbol, dst_name, line
            FROM edges
            WHERE edge_kind = 'call' AND dst_name = ?
            ORDER BY src_path, line
            LIMIT ?
            """,
            (q, max(1, min(int(limit), 100))),
        ).fetchall()
        return [dict(row) for row in rows]

    def get_imports(self, path: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT src_path, dst_name, dst_path, line FROM edges WHERE edge_kind = 'import' AND src_path = ? ORDER BY line",
            (path,),
        ).fetchall()
        return [dict(row) for row in rows]

    def get_repo_map(self, *, limit: int = 50) -> list[dict[str, Any]]:
        """Return core files ranked by symbol density and graph degree."""
        rows = self._conn.execute(
            """
            SELECT f.path, f.language, f.line_count,
                   (SELECT COUNT(*) FROM symbols s WHERE s.path = f.path) AS symbol_count,
                   (SELECT COUNT(*) FROM edges e WHERE e.dst_path = f.path) AS in_degree,
                   (SELECT COUNT(*) FROM edges e WHERE e.src_path = f.path AND e.edge_kind = 'import') AS out_degree
            FROM files f
            ORDER BY (in_degree * 2 + out_degree + symbol_count) DESC, f.path ASC
            LIMIT ?
            """,
            (max(1, min(int(limit), 200)),),
        ).fetchall()
        return [dict(row) for row in rows]

    def find_reverse_impact(self, changed_paths: Sequence[str], *, limit: int = 25) -> list[str]:
        """Expand changed files by 1-hop reverse importers & callers (bounded for incremental deep scan)."""
        cap = max(1, min(int(limit), 100))
        norm_changed: list[str] = []
        seen: set[str] = set()
        for raw in changed_paths:
            p = str(raw or "").replace("\\", "/").strip().lstrip("/")
            if p and p not in seen:
                seen.add(p)
                norm_changed.append(p)
        if not norm_changed:
            return []

        impacted: list[str] = list(norm_changed[:cap])
        if len(impacted) >= cap:
            return impacted

        placeholders = ",".join("?" for _ in norm_changed)
        # 1a. Direct reverse importers referencing any changed file via resolved dst_path
        imp_rows = self._conn.execute(
            f"""
            SELECT DISTINCT src_path
            FROM edges
            WHERE edge_kind = 'import' AND dst_path IN ({placeholders})
            ORDER BY src_path
            """,
            norm_changed,
        ).fetchall()
        for row in imp_rows:
            src = str(row["src_path"] or "")
            if src and src not in seen:
                seen.add(src)
                impacted.append(src)
                if len(impacted) >= cap:
                    return impacted

        # 1b. Direct reverse callers referencing symbols defined inside changed files
        sym_rows = self._conn.execute(
            f"SELECT DISTINCT name FROM symbols WHERE path IN ({placeholders}) LIMIT 80",
            norm_changed,
        ).fetchall()
        sym_names = [
            str(r["name"]).rsplit(".", 1)[-1]
            for r in sym_rows
            if r["name"] and len(str(r["name"]).rsplit(".", 1)[-1]) >= 3
        ]
        sym_names = list(dict.fromkeys(sym_names))[:60]
        if sym_names:
            sym_ph = ",".join("?" for _ in sym_names)
            caller_rows = self._conn.execute(
                f"""
                SELECT src_path, COUNT(*) AS hit_cnt
                FROM edges
                WHERE edge_kind = 'call' AND dst_name IN ({sym_ph})
                GROUP BY src_path
                ORDER BY hit_cnt DESC, src_path ASC
                LIMIT ?
                """,
                [*sym_names, cap],
            ).fetchall()
            for row in caller_rows:
                src = str(row["src_path"] or "")
                if src and src not in seen:
                    seen.add(src)
                    impacted.append(src)
                    if len(impacted) >= cap:
                        return impacted
        return impacted

    def format_compact_repomap(self, *, limit: int = 40, symbols_per_file: int = 6) -> str:
        """Render a compact AST RepoMap (top files + key symbol signatures & line ranges)."""
        ranked = self.get_repo_map(limit=max(1, min(int(limit), 80)))
        if not ranked:
            return ""
        lines: list[str] = []
        per_file = max(1, min(int(symbols_per_file), 12))
        for item in ranked:
            path = str(item["path"])
            syms = self._conn.execute(
                "SELECT name, kind, line_start, line_end, signature FROM symbols WHERE path = ? ORDER BY line_start LIMIT ?",
                (path, per_file),
            ).fetchall()
            if syms:
                sym_parts = [f"{s['name']}({s['line_start']}-{s['line_end']})" for s in syms]
                lines.append(f"- {path} [{item['line_count']}L]: {', '.join(sym_parts)}")
            else:
                lines.append(f"- {path} [{item['line_count']}L]")
        return "\n".join(lines)

    def stats(self) -> dict[str, Any]:
        meta = {row["key"]: row["value"] for row in self._conn.execute("SELECT key, value FROM meta").fetchall()}
        return {
            **meta,
            "file_count": self._conn.execute("SELECT COUNT(*) FROM files").fetchone()[0],
            "symbol_count": self._conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0],
            "edge_count": self._conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0],
        }
