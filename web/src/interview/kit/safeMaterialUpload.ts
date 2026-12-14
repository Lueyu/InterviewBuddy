export interface DirectUploadOptions {
  sourcePlatform?: string;
  projectId?: number;
  roleHint?: string;
  allowExternalModel?: boolean;
}

/** Build a direct multipart upload FormData carrying the original file with zero NDA redaction ceremony. */
export function buildDirectUploadForm(
  file: File,
  options: DirectUploadOptions = {},
): FormData {
  const form = new FormData();
  form.append("file", file);
  form.append("allow_external_model", options.allowExternalModel ? "true" : "false");
  if (options.sourcePlatform) form.append("source_platform", options.sourcePlatform);
  if (options.projectId != null) form.append("project_id", String(options.projectId));
  if (options.roleHint) form.append("role_hint", options.roleHint);
  return form;
}

/** Backwards-compatible alias forwarding to direct file upload. */
export function buildSafeEphemeralUploadForm(
  file: File,
  options: DirectUploadOptions = {},
): FormData {
  return buildDirectUploadForm(file, options);
}
