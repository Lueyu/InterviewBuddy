"""Verify (or regenerate) pinned Python dependency lockfiles for InterviewBuddy server (H6).

Default mode verifies that `server/requirements.lock` and `server/requirements-dev.lock`:
1. Strictly pin every requirement with exact `==` versions (no loose ranges or duplicates).
2. Cover every top-level dependency declared in `requirements.txt` (recursively via `-r`)
   and `requirements-dev.txt`, with pinned versions satisfying the declared specifiers.
3. Preserve platform environment markers declared on top-level requirements.

Usage:
  python server/scripts/check_dep_lock.py             # verify lockfiles (CI gate)
  python server/scripts/check_dep_lock.py --generate  # regenerate from active venv
"""
from __future__ import annotations

import argparse
from collections import deque
from collections.abc import Iterable
import importlib.metadata as importlib_metadata
from pathlib import Path
import re
import sys

from packaging.markers import Marker
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

SERVER_ROOT = Path(__file__).resolve().parents[1]
PROD_IN = SERVER_ROOT / "requirements.txt"
DEV_IN = SERVER_ROOT / "requirements-dev.txt"
PROD_LOCK = SERVER_ROOT / "requirements.lock"
DEV_LOCK = SERVER_ROOT / "requirements-dev.lock"


def parse_requirements_file(path: Path, *, seen_files: set[Path] | None = None) -> list[Requirement]:
    """Parse a pip requirements file, recursively expanding `-r <file>` includes."""
    visited = set() if seen_files is None else seen_files
    resolved = path.resolve()
    if resolved in visited:
        return []
    visited.add(resolved)
    reqs: list[Requirement] = []
    for raw in resolved.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith(("-r ", "--requirement ")):
            target = line.split(None, 1)[1].strip()
            reqs.extend(parse_requirements_file(resolved.parent / target, seen_files=visited))
            continue
        if line.startswith("-"):
            raise ValueError(f"Unsupported pip option in {resolved.name}: {line}")
        reqs.append(Requirement(line))
    return reqs


def _parse_lock_entries(path: Path) -> tuple[dict[str, Requirement], list[str]]:
    """Parse a single lockfile, returning `(canonical_name -> Requirement, errors)`."""
    errors: list[str] = []
    entries: dict[str, Requirement] = {}
    if not path.is_file():
        return entries, [f"Missing lockfile: {path}"]

    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("-r "):
            continue
        if line.startswith("-") or line.startswith(("git+", "http://", "https://", ".", "/")):
            errors.append(f"{path.name}:{lineno}: unpinned or non-registry entry '{line}'")
            continue
        try:
            req = Requirement(line)
        except Exception as exc:
            errors.append(f"{path.name}:{lineno}: invalid requirement '{line}' ({exc})")
            continue
        specs = list(req.specifier)
        if len(specs) != 1 or specs[0].operator != "==":
            errors.append(f"{path.name}:{lineno}: requirement must be strictly pinned with '==': '{line}'")
            continue
        cname = canonicalize_name(req.name)
        if cname in entries:
            errors.append(f"{path.name}:{lineno}: duplicate locked package '{req.name}'")
            continue
        entries[cname] = req
    return entries, errors


def verify_lockfiles(
    *,
    prod_in: Path = PROD_IN,
    dev_in: Path = DEV_IN,
    prod_lock: Path = PROD_LOCK,
    dev_lock: Path = DEV_LOCK,
) -> list[str]:
    """Verify lockfile syntax, strict pinning, and consistency with requirements*.txt."""
    errors: list[str] = []
    prod_entries, prod_errs = _parse_lock_entries(prod_lock)
    dev_only_entries, dev_errs = _parse_lock_entries(dev_lock)
    errors.extend(prod_errs)
    errors.extend(dev_errs)
    if errors:
        return errors

    overlap = sorted(set(prod_entries) & set(dev_only_entries))
    if overlap:
        errors.append(
            f"{dev_lock.name}: duplicates packages already pinned in {prod_lock.name}: {', '.join(overlap)}"
        )

    all_dev_entries = {**prod_entries, **dev_only_entries}

    def _check_against(top_reqs: Iterable[Requirement], locked: dict[str, Requirement], label: str) -> None:
        for req in top_reqs:
            cname = canonicalize_name(req.name)
            pin = locked.get(cname)
            if pin is None:
                errors.append(f"{label}: top-level requirement '{req}' missing from lockfile")
                continue
            pinned_ver = Version(next(iter(pin.specifier)).version)
            if req.specifier and not req.specifier.contains(pinned_ver, prereleases=True):
                errors.append(
                    f"{label}: pinned {pin.name}=={pinned_ver} violates declared specifier '{req}'"
                )
            if req.marker is not None:
                if pin.marker is None or str(pin.marker).replace("'", '"') != str(req.marker).replace("'", '"'):
                    errors.append(
                        f"{label}: pinned '{pin}' must preserve marker '; {req.marker}'"
                    )

    _check_against(parse_requirements_file(prod_in), prod_entries, prod_lock.name)
    _check_against(parse_requirements_file(dev_in), all_dev_entries, dev_lock.name)
    return errors


_EXTRA_MARKER_RE = re.compile(r"\bextra\s*(?:==|!=)")


def _strip_outer_parens(expr: str) -> str:
    """Strip enclosing matched parentheses only when balanced across the whole expression."""
    s = expr.strip()
    while len(s) >= 2 and s[0] == "(" and s[-1] == ")":
        depth = 0
        quote: str | None = None
        enclosed = True
        for idx, ch in enumerate(s):
            if quote is not None:
                if ch == quote:
                    quote = None
                continue
            if ch in ("'", '"'):
                quote = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and idx < len(s) - 1:
                    enclosed = False
                    break
        if not enclosed or depth != 0:
            break
        s = s[1:-1].strip()
    return s


def _split_top_level(expr: str, keyword: str) -> list[str]:
    """Split `expr` on ` <keyword> ` at parenthesis depth 0 (outside quotes)."""
    token = f" {keyword} "
    parts: list[str] = []
    depth = 0
    quote: str | None = None
    start = 0
    idx = 0
    n = len(expr)
    while idx < n:
        ch = expr[idx]
        if quote is not None:
            if ch == quote:
                quote = None
            idx += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            idx += 1
            continue
        if ch == "(":
            depth += 1
            idx += 1
            continue
        if ch == ")":
            depth = max(0, depth - 1)
            idx += 1
            continue
        if depth == 0 and expr.startswith(token, idx):
            parts.append(expr[start:idx].strip())
            idx += len(token)
            start = idx
            continue
        idx += 1
    parts.append(expr[start:].strip())
    return [p for p in parts if p]


def _strip_extra_expr(expr: str) -> str | None:
    s = _strip_outer_parens(expr)
    if not s:
        return None
    and_parts = _split_top_level(s, "and")
    if len(and_parts) == 1:
        if _EXTRA_MARKER_RE.search(s):
            return None
        return s
    kept: list[str] = []
    for part in and_parts:
        cleaned = _strip_extra_expr(part)
        if not cleaned:
            continue
        if len(_split_top_level(cleaned, "or")) > 1:
            cleaned = f"({cleaned})"
        kept.append(cleaned)
    if not kept:
        return None
    if len(kept) == 1:
        return _strip_outer_parens(kept[0])
    return " and ".join(kept)


def _strip_extra_from_marker(marker: Marker) -> str | None:
    """Extract non-extra platform/python marker predicates, validated via `Marker`."""
    cleaned = _strip_extra_expr(str(marker))
    if not cleaned:
        return None
    return str(Marker(cleaned))


def _combine_markers(inherited_marker: str | None, dep_marker: str | None) -> str | None:
    if inherited_marker and dep_marker:
        if inherited_marker == dep_marker:
            return str(Marker(dep_marker))
        return str(Marker(f"({inherited_marker}) and ({dep_marker})"))
    raw = dep_marker or inherited_marker
    return str(Marker(raw)) if raw else None


def _resolve_closure(
    top_reqs: list[Requirement],
    installed: dict[str, tuple[str, str, list[str]]],
    *,
    seed_locked: dict[str, tuple[str, str, str | None]] | None = None,
) -> tuple[dict[str, tuple[str, str, str | None]], dict[str, set[str]]]:
    locked: dict[str, tuple[str, str, str | None]] = dict(seed_locked or {})
    via: dict[str, set[str]] = {}
    queue: deque[tuple[Requirement, str, str | None]] = deque()
    for req in top_reqs:
        marker_str = str(req.marker) if req.marker else None
        queue.append((req, "requirements", marker_str))

    while queue:
        req, src, inherited_marker = queue.popleft()
        cname = canonicalize_name(req.name)
        via.setdefault(cname, set()).add(src)
        if cname in locked:
            orig_name, ver, existing_marker = locked[cname]
            if existing_marker is not None and inherited_marker is None:
                locked[cname] = (orig_name, ver, None)
            continue
        if cname not in installed:
            raise RuntimeError(f"Package '{req.name}' is not installed in the active Python environment")
        orig_name, ver, dist_reqs = installed[cname]
        locked[cname] = (orig_name, ver, inherited_marker)

        for dep_str in dist_reqs:
            dep = Requirement(dep_str)
            dep_marker: str | None = None
            if dep.marker is not None:
                m_text = str(dep.marker)
                if _EXTRA_MARKER_RE.search(m_text):
                    if not any(dep.marker.evaluate({"extra": ex}) for ex in req.extras):
                        continue
                    dep_marker = _strip_extra_from_marker(dep.marker)
                else:
                    if not dep.marker.evaluate({"extra": ""}):
                        continue
                    dep_marker = m_text
            combined_marker = _combine_markers(inherited_marker, dep_marker)
            queue.append((dep, orig_name, combined_marker))
    return locked, via


def generate_lockfiles(
    *,
    prod_in: Path = PROD_IN,
    dev_in: Path = DEV_IN,
    prod_lock: Path = PROD_LOCK,
    dev_lock: Path = DEV_LOCK,
) -> tuple[int, int]:
    """Generate pinned `requirements.lock` and `requirements-dev.lock` from the active venv."""
    installed: dict[str, tuple[str, str, list[str]]] = {}
    for dist in importlib_metadata.distributions():
        name = dist.metadata.get("Name")
        if not name:
            continue
        installed[canonicalize_name(name)] = (name, dist.version, list(dist.requires or ()))

    prod_reqs = parse_requirements_file(prod_in)
    dev_reqs = parse_requirements_file(dev_in)
    prod_map, prod_via = _resolve_closure(prod_reqs, installed)
    all_dev_map, dev_via = _resolve_closure(dev_reqs, installed, seed_locked=prod_map)

    prod_lines = [
        "# Reproducible pinned lockfile for server/requirements.txt (KNOWN_ISSUES H6).",
        "# Generated via: python server/scripts/check_dep_lock.py --generate",
        "# Verify via:    python server/scripts/check_dep_lock.py",
        "",
    ]
    for cname in sorted(prod_map):
        orig_name, ver, marker = prod_map[cname]
        spec = f"{orig_name}=={ver}" + (f"; {marker}" if marker else "")
        sources = ", ".join(sorted(prod_via.get(cname, ())))
        prod_lines.append(f"{spec}  # via {sources}" if sources else spec)
    prod_lock.write_text("\n".join(prod_lines) + "\n", encoding="utf-8")

    dev_only_keys = sorted(set(all_dev_map) - set(prod_map))
    dev_lines = [
        "# Reproducible pinned dev lockfile for server/requirements-dev.txt (KNOWN_ISSUES H6).",
        "# Generated via: python server/scripts/check_dep_lock.py --generate",
        "# Verify via:    python server/scripts/check_dep_lock.py",
        "",
        "-r requirements.lock",
        "",
    ]
    for cname in dev_only_keys:
        orig_name, ver, marker = all_dev_map[cname]
        spec = f"{orig_name}=={ver}" + (f"; {marker}" if marker else "")
        sources = ", ".join(sorted(dev_via.get(cname, ())))
        dev_lines.append(f"{spec}  # via {sources}" if sources else spec)
    dev_lock.write_text("\n".join(dev_lines) + "\n", encoding="utf-8")
    return len(prod_map), len(dev_only_keys)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify or regenerate pinned server Python lockfiles.")
    parser.add_argument("--generate", action="store_true", help="Regenerate requirements*.lock from active venv.")
    args = parser.parse_args(argv)
    if args.generate:
        n_prod, n_dev = generate_lockfiles()
        print(f"Generated {PROD_LOCK.name} ({n_prod} packages) and {DEV_LOCK.name} (+{n_dev} dev packages).")
    errors = verify_lockfiles()
    if errors:
        print("Dependency lockfile verification failed:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    print("OK: requirements.lock and requirements-dev.lock are strictly pinned and consistent.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
