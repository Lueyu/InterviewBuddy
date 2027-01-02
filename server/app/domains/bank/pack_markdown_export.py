"""Markdown ZIP archive renderer for `ib-bank/v1` portable question-bank bundles."""
from __future__ import annotations

import io
import re
import zipfile
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.domains.bank.pack_bundle import BankQuestionItem, IbBankBundle


def build_markdown_zip(bundle: IbBankBundle) -> bytes:
    """Export an `ib-bank/v1` bundle into an Obsidian/Notion-friendly Markdown archive."""
    buf = io.BytesIO()
    by_topic: dict[str, list[BankQuestionItem]] = {}
    for q in bundle.questions:
        by_topic.setdefault(q.topic, []).append(q)

    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        readme_lines = [
            f"# {bundle.pack.title_zh}",
            "",
            f"- 行业：{bundle.pack.industry_name_zh} (`{bundle.pack.industry_key}`)",
            f"- 协议版本：`{bundle.schema_version}` · 包版本：`{bundle.pack.version}`",
            f"- 题量：**{len(bundle.questions)} 题** · 许可：`{bundle.pack.license}`",
            f"- 内容指纹：`{bundle.pack.content_sha256[:16]}`",
            "",
            bundle.pack.summary_zh,
            "",
            "## 章节目录",
            "",
        ]
        for idx, (topic, items) in enumerate(by_topic.items(), start=1):
            safe_name = re.sub(r'[\\/:*?"<>|\s]+', "-", topic).strip("-") or f"section-{idx}"
            filename = f"{idx:02d}-{safe_name}.md"
            readme_lines.append(f"- [{topic} ({len(items)} 题)](./{filename})")

            sec_lines = [f"# {topic}（{len(items)} 题）", ""]
            for q in items:
                meta = [f"编号 `{q.short_code}`", f"题型 `{q.qtype}`", f"难度 L{q.difficulty}"]
                if q.company:
                    meta.append(f"高频/来源：{q.company}")
                sec_lines.append(f"## {q.short_code} · {q.title}")
                sec_lines.append("")
                sec_lines.append(" · ".join(meta))
                sec_lines.append("")
                if q.code_snippet:
                    sec_lines.extend(["```", q.code_snippet, "```", ""])
                if q.options:
                    for oi, opt in enumerate(q.options):
                        letter = chr(65 + oi) if oi < 26 else str(oi + 1)
                        sec_lines.append(f"- **{letter}.** {opt}")
                    sec_lines.append("")
                if q.exhibit and isinstance(q.exhibit.get("columns"), list):
                    cols = q.exhibit["columns"]
                    sec_lines.append(f"**{q.exhibit.get('title') or 'Exhibit'}**")
                    sec_lines.append("")
                    sec_lines.append("| " + " | ".join(str(c) for c in cols) + " |")
                    sec_lines.append("| " + " | ".join("---" for _ in cols) + " |")
                    for r in q.exhibit.get("rows") or []:
                        sec_lines.append("| " + " | ".join(str(c) for c in r) + " |")
                    sec_lines.append("")
                if q.answer_markdown:
                    sec_lines.append(q.answer_markdown)
                    sec_lines.append("")
                sec_lines.append("---")
                sec_lines.append("")
            zf.writestr(filename, "\n".join(sec_lines))

        zf.writestr("README.md", "\n".join(readme_lines))
    return buf.getvalue()


__all__ = ["build_markdown_zip"]
