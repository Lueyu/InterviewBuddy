import { api } from "../../api/client";
import { runtimeApi } from "../../api/runtime";
import { getLocale } from "../../i18n";

interface ProjectReceipt {
  imported?: boolean;
  project?: { id?: number } | null;
  projects?: { id?: number }[];
}

export function requireProjectReceipt(result: ProjectReceipt, upload = false) {
  const ids = [result?.project?.id, ...(result?.projects ?? []).map((p) => p?.id)];
  if (result?.imported === true && ids.some((id) => Number.isSafeInteger(id) && Number(id) > 0)) return;
  if (getLocale() === "en") throw new Error("No saved project was confirmed. Check your projects before retrying.");
  throw new Error(upload
    ? "服务器未返回已保存资料的回执，请检查项目库后重试。"
    : "未收到已保存项目的回执，请检查项目库后重试。");
}

export async function uploadProjectMaterial<T extends ProjectReceipt = ProjectReceipt>(
  file: File,
  options: { sourcePlatform?: string; allowExternalModel?: boolean; projectId?: number } = {},
): Promise<T> {
  // Cloud rejects code archives after multipart parsing. Check before sending any bytes.
  if (/\.(zip|tar|gz|tgz|7z|rar)$/i.test(file.name.trim())) {
    const capabilities = await runtimeApi.capabilities().catch(() => null);
    if (capabilities?.topology !== "self_hosted") {
      throw new Error(getLocale() === "en"
        ? "File not uploaded. Project archives require a self-hosted instance. For cloud, pair a device in Settings and import a repository link."
        : "文件未上传。项目压缩包仅限本机自托管。使用云端时，请在设置中配对设备后导入仓库链接。");
    }
  }
  const form = new FormData();
  form.append("file", file);
  form.append("allow_external_model", options.allowExternalModel === true ? "true" : "false");
  if (options.sourcePlatform) form.append("source_platform", options.sourcePlatform);
  if (options.projectId != null) form.append("project_id", String(options.projectId));
  const result = await api.upload<T>("/projects/scan-ephemeral-upload", form);
  requireProjectReceipt(result, true);
  return result;
}
