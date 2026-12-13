import { api } from './client';

export type SandboxExecStatus =
  | 'passed'
  | 'failed'
  | 'no_test_cases'
  | 'timeout'
  | 'resource_exceeded'
  | 'security_blocked'
  | 'unavailable'
  | 'error';

export interface CodeTestCase {
  name?: string;
  input_code?: string;
  stdin?: string;
  expected_stdout?: string | null;
  assert_expr?: string | null;
}

export interface SandboxTestCaseResult {
  name: string;
  passed: boolean;
  stdout?: string;
  stderr?: string;
  expected_stdout?: string | null;
  error?: string | null;
  elapsed_ms?: number;
}

export interface SandboxStatusResponse {
  enabled: boolean;
  paired_devices?: string[];
  online_devices?: string[];
  docker_available: boolean;
  transport: string;
  server_version: string | null;
  image: string;
  image_available: boolean;
  warm_pool_size: number;
  pool_ready: number;
  security_flags: string[];
}

export interface RunExamCodeRequest {
  code: string;
  language?: 'python';
  stdin?: string | null;
  test_cases?: CodeTestCase[] | null;
  timeout_seconds?: number | null;
  device_id?: number;
  queue_if_offline?: boolean;
}

export interface SandboxReceipt {
  ok: false;
  task_id: string;
  status: string;
  status_url?: string;
  queued: boolean;
  pending_execution?: boolean;
}

export interface RunExamCodeResponse {
  ok: boolean;
  status: SandboxExecStatus;
  exit_code: number | null;
  stdout: string;
  stderr: string;
  duration_ms: number;
  cleaned_up: boolean;
  passed_count: number;
  total_count: number;
  test_results: SandboxTestCaseResult[];
}

export function isExecutionResult(value: unknown): value is RunExamCodeResponse {
  if (!value || typeof value !== 'object' || 'task_id' in value) return false;
  const result = value as Partial<RunExamCodeResponse>;
  return typeof result.ok === 'boolean' && typeof result.status === 'string' &&
    ['passed', 'failed', 'no_test_cases', 'timeout', 'resource_exceeded', 'security_blocked', 'unavailable', 'error'].includes(result.status) &&
    typeof result.stdout === 'string' && typeof result.stderr === 'string' &&
    typeof result.cleaned_up === 'boolean' && (result.exit_code === null || Number.isInteger(result.exit_code)) &&
    Number.isFinite(result.duration_ms) && Number.isInteger(result.passed_count) && Number.isInteger(result.total_count) &&
    Array.isArray(result.test_results) && result.test_results.every(tc =>
      tc && typeof tc.name === 'string' && typeof tc.passed === 'boolean');
}

export interface SandboxVerifyRequest {
  purpose: 'snippet_verify' | 'readonly_unittest';
  language?: 'python';
  code: string;
  test_cases?: CodeTestCase[];
  read_only_files?: Record<string, string> | null;
  timeout_seconds?: number | null;
  device_id?: number;
  queue_if_offline?: boolean;
  stdin?: string | null;
}

export type SandboxVerifyResponse = RunExamCodeResponse | SandboxReceipt;

export const sandboxApi = {
  getStatus: (signal?: AbortSignal) =>
    api.get<SandboxStatusResponse>('/sandbox/status', signal),

  runExamQuestionCode: (
    examId: number,
    orderNo: number,
    body: RunExamCodeRequest,
  ) =>
    api.post<RunExamCodeResponse | SandboxReceipt>(
      `/exams/${examId}/questions/${orderNo}/run-code`,
      {
        language: 'python',
        ...body,
      },
    ),

  verify: (body: SandboxVerifyRequest) =>
    api.post<SandboxVerifyResponse>('/sandbox/verify', {
      language: 'python',
      ...body,
    }),
};
