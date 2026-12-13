import { isPlainTextUploadFile } from "../../lib/privacyRedactor";

export interface PendingSafeUpload {
  file: File;
  previewText: string | null;
  isBinaryDeck: boolean;
}

export async function preparePendingSafeUpload(file: File): Promise<PendingSafeUpload> {
  if (isPlainTextUploadFile(file)) {
    const previewText = await file.text();
    return { file, previewText, isBinaryDeck: false };
  }
  return { file, previewText: null, isBinaryDeck: true };
}

export function buildSafeEphemeralUploadForm(
  file: File,
  options: {
    redactedText?: string;
    sourcePlatform?: string;
    projectId?: number;
    roleHint?: string;
  } = {},
): FormData {
  // Only confirmed text (or an explicitly acknowledged binary original) leaves the browser.
  // Never transmit original source filenames or raw redaction_map rules.
  const suffix = /\.(pptx|pdf|docx|zip)$/i.exec(file.name)?.[0].toLowerCase() || ".bin";
  const uploadName = `confirmed-material-${crypto.randomUUID()}`;
  const payloadFile =
    options.redactedText !== undefined
      ? new File([options.redactedText], `${uploadName}.txt`, { type: "text/plain;charset=utf-8" })
      : new File([file], `${uploadName}${suffix}`, { type: file.type });
  const form = new FormData();
  form.append("file", payloadFile);
  form.append("allow_external_model", "false");
  if (options.sourcePlatform) form.append("source_platform", options.sourcePlatform);
  if (options.projectId != null) form.append("project_id", String(options.projectId));
  if (options.roleHint) form.append("role_hint", options.roleHint);
  return form;
}
