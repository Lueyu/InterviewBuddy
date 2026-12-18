"""Historical repository scan coverage normalization (never fabricates ability scores)."""
from __future__ import annotations

_LIMITATIONS = [
    "此处仅盘点路径与抽样文本关键词，不评估代码质量、实现正确性或个人能力。",
    "最多抽样读取 8 个文件，每个文件仅检查前 12000 个字符；未匹配不代表功能缺失。",
    "每个路径按首个匹配规则归类；领域计数不代表完整模块覆盖。",
]


def coverage_for_scan(scan_stats: dict | None) -> dict:
    """Never translate legacy scores into fabricated historical inspection counts."""
    saved = scan_stats or {}
    if isinstance(saved.get("coverage"), dict):
        return saved["coverage"]
    stats = saved.get("stats") or {}
    return {
        "domains": [],
        "files_total": stats.get("files"),
        "files_sampled": None,
        "files_read": None,
        "files_failed": None,
        "files_truncated": None,
        "tree_truncated": stats.get("truncated"),
        "history_unknown": True,
        "limitations": [*_LIMITATIONS, "历史扫描未记录读取覆盖明细；原能力分数不再展示，请重新扫描获取覆盖信息。"],
    }


__all__ = ["coverage_for_scan"]
