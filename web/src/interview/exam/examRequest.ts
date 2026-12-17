import { sha256 } from "@noble/hashes/sha2.js";
import { createRequestId } from "../../lib/requestId";

export type ExamRequest = { scope: string; fingerprint: string; key: string };

// Match the existing SHA-256 receipt format across HTTPS and HTTP LAN reloads.
// The draft topic and exam settings must never be written to storage.
export function examRequest(scope: string, body: object, pending?: ExamRequest): ExamRequest {
  const fingerprint = Array.from(sha256(JSON.stringify(body))).join(".");
  if (pending?.scope === scope && pending.fingerprint === fingerprint) return pending;
  try {
    const [digest, key] = (sessionStorage.getItem(scope) ?? "").split(":");
    if (digest === fingerprint && key) return { scope, fingerprint, key };
  } catch {
    // The caller keeps the receipt in memory when storage is unavailable.
  }
  const key = createRequestId();
  try {
    sessionStorage.setItem(scope, fingerprint + ":" + key);
  } catch {
    // Optional persistence.
  }
  return { scope, fingerprint, key };
}

export function forgetExamRequest(request: ExamRequest): void {
  const { scope, fingerprint, key } = request;
  try {
    if (sessionStorage.getItem(scope) === fingerprint + ":" + key) {
      sessionStorage.removeItem(scope);
    }
  } catch {
    // Optional persistence.
  }
}
