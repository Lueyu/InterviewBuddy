import { runtimeApi } from "../../api/runtime";
import { getLocale } from "../../i18n";
import { SHARED_SKILL_SPEC } from "./builtinSkills";
import type { AuthorizedFolderPayload } from "./model";

const FOLDER_IGNORED_SEGMENTS = new Set(
  SHARED_SKILL_SPEC.folder_filter.ignored_dirs.map((d) => d.toLowerCase()),
);
const FOLDER_SENSITIVE_FILENAMES = new Set(
  SHARED_SKILL_SPEC.folder_filter.sensitive_filenames.map((f) => f.toLowerCase()),
);
const FOLDER_SENSITIVE_PREFIXES = SHARED_SKILL_SPEC.folder_filter.sensitive_filename_prefixes.map(
  (p) => p.toLowerCase(),
);
const FOLDER_BLOCKED_EXTS = new Set(
  SHARED_SKILL_SPEC.folder_filter.blocked_extensions.map((e) => e.toLowerCase()),
);

const MAX_CLIENT_FOLDER_FILES = 200;
const MAX_CLIENT_FILE_BYTES = 200 * 1024;
const MAX_CLIENT_TOTAL_BYTES = 3.8 * 1024 * 1024;

export async function requireLocalFolderRuntime(phase: "read" | "send") {
  const runtime = await runtimeApi.capabilities().catch(() => null);
  if (runtime?.topology === "self_hosted") return;
  const en = getLocale() === "en";
  const action = phase === "read"
    ? (en ? "No files read. " : "未读取文件。")
    : (en ? "No files sent. " : "未发送文件。");
  throw new Error(action + (en
    ? "Folders require a verified self-hosted instance. In cloud mode, pair your computer and use a repository link."
    : "文件夹仅限已确认的本机自托管环境。云端请先配对电脑，再导入仓库链接。"));
}

export async function readLocalFolderSelection(rawFiles: File[]): Promise<AuthorizedFolderPayload | null> {
  if (!rawFiles.length) return null;
  await requireLocalFolderRuntime("read");
  let folderName = "local-folder";
  const collected: Array<{ path: string; content: string }> = [];
  let totalBytes = 0;

  for (const file of rawFiles) {
    if (collected.length >= MAX_CLIENT_FOLDER_FILES) break;
    const relRaw = ((file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name)
      .replace(/\\/g, "/")
      .replace(/^\/+/, "");
    const parts = relRaw.split("/").filter(Boolean);
    if (parts.length >= 2 && folderName === "local-folder") {
      folderName = parts[0];
    }
    const relPath = parts.length >= 2 ? parts.slice(1).join("/") : parts[0] || file.name;
    if (!relPath) continue;
    const segs = relPath.split("/");
    if (segs.slice(0, -1).some((seg) => FOLDER_IGNORED_SEGMENTS.has(seg.toLowerCase()))) continue;
    const leaf = segs[segs.length - 1].toLowerCase();
    if (
      FOLDER_SENSITIVE_FILENAMES.has(leaf) ||
      FOLDER_SENSITIVE_PREFIXES.some((prefix) => leaf.startsWith(prefix))
    ) {
      continue;
    }
    const dotIdx = leaf.lastIndexOf(".");
    const ext = dotIdx >= 0 ? leaf.slice(dotIdx) : "";
    if (FOLDER_BLOCKED_EXTS.has(ext)) continue;
    if (file.size <= 0 || file.size > MAX_CLIENT_FILE_BYTES) continue;
    if (totalBytes + file.size > MAX_CLIENT_TOTAL_BYTES) continue;
    try {
      const text = await file.text();
      if (text.includes("\u0000")) continue;
      collected.push({ path: relPath, content: text });
      totalBytes += file.size;
    } catch {
      // Skip unreadable file cleanly.
    }
  }
  if (!collected.length) return null;
  return { folder_name: folderName, files: collected };
}
