export function formatRubricMarkdown(rubric: unknown): string {
  if (!rubric) return "";
  if (typeof rubric === "string") return rubric.trim();
  if (Array.isArray(rubric)) {
    return rubric
      .map((entry) => {
        if (typeof entry === "string") return `- ${entry.trim()}`;
        if (entry && typeof entry === "object") {
          const item = entry as Record<string, unknown>;
          const heading = String(
            item.title ?? item.criterion ?? item.name ?? "",
          ).trim();
          const detail = String(
            item.detail ?? item.description ?? item.expected ?? "",
          ).trim();
          const weight = item.weight ?? item.score ?? item.points;
          const weightSuffix = weight != null ? `（权重 ${weight}）` : "";
          if (heading && detail)
            return `- **${heading}**${weightSuffix}：${detail}`;
          if (heading) return `- **${heading}**${weightSuffix}`;
          if (detail) return `- ${detail}`;
        }
        return "";
      })
      .filter(Boolean)
      .join("\n");
  }
  if (typeof rubric === "object") {
    const obj = rubric as Record<string, unknown>;
    const parts: string[] = [];
    if (typeof obj.summary === "string" && obj.summary.trim()) {
      parts.push(obj.summary.trim());
    }
    const list = obj.points ?? obj.criteria ?? obj.items ?? obj.dimensions;
    if (Array.isArray(list)) {
      const rendered = formatRubricMarkdown(list);
      if (rendered) parts.push(rendered);
    }
    if (typeof obj.markdown === "string" && obj.markdown.trim()) {
      parts.push(obj.markdown.trim());
    }
    return parts.join("\n\n");
  }
  return "";
}
