import { csrfToken } from './csrf.ts';

export const MAX_DOCUMENT_BYTES = 5 * 1024 * 1024; // 5 MiB

export type ApiErrorKind =
  | 'unauthenticated'
  | 'tenant_access'
  | 'csrf'
  | 'case_permission'
  | 'conflict'
  | 'validation'
  | 'rate_limited'
  | 'other';

export class ApiError extends Error {
  status: number;
  code: string;
  retryAfter: number | null;
  details: unknown;

  constructor(
    status: number,
    code: string,
    message: string,
    retryAfter: number | null = null,
    details: unknown = null,
  ) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.retryAfter = retryAfter;
    this.details = details;
  }
}

export function classifyError(error: ApiError): ApiErrorKind {
  if (error.status === 401) return 'unauthenticated';
  if (error.status === 403) {
    if (
      ['TENANT_NOT_SELECTED', 'TENANT_ACCESS_DENIED', 'NOT_AUTHORIZED_FOR_TENANT'].includes(
        error.code,
      )
    ) {
      return 'tenant_access';
    }
    if (error.code === 'CSRF_VALIDATION_FAILED') {
      return 'csrf';
    }
    return 'case_permission';
  }
  if (error.status === 409) return 'conflict';
  if (error.status === 422 || error.status === 413) return 'validation';
  if (error.status === 429) return 'rate_limited';
  return 'other';
}

export function redirectFor(error: ApiError): string | null {
  const kind = classifyError(error);
  if (kind === 'unauthenticated') return '/login';
  if (kind === 'tenant_access') return '/select-tenant';
  return null;
}

export function parseErrorPayload(status: number, data: unknown, retryHeader: string | null): ApiError {
  const detail = (data as { detail?: unknown } | null)?.detail;
  const code =
    typeof detail === 'object' && detail !== null && !Array.isArray(detail)
      ? ((detail as { code?: string }).code || 'REQUEST_FAILED')
      : 'REQUEST_FAILED';

  let message: string | undefined;
  if (typeof detail === 'string') {
    message = detail;
  } else if (typeof detail === 'object' && detail !== null && !Array.isArray(detail)) {
    const obj = detail as { message?: string; missing?: string[] };
    message = obj.message;
    if (!message && Array.isArray(obj.missing) && obj.missing.length > 0) {
      message = `Missing requirements: ${obj.missing.join(', ')}`;
    }
  } else if (Array.isArray(detail)) {
    message = detail
      .map(
        (x: { loc?: unknown[]; msg?: string }) =>
          `${x.loc?.slice(1).join('.') || 'Input'}: ${x.msg}`,
      )
      .join('; ');
  }

  const retry = retryHeader !== null ? Number(retryHeader) : NaN;
  return new ApiError(
    status,
    code,
    message || `Request failed (${status})`,
    status === 429 && Number.isFinite(retry) ? retry : null,
    detail,
  );
}

export async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  if (!path.startsWith('/api/') || path.includes('://')) {
    throw new Error('API requests must use a same-origin /api/ path');
  }
  const method = (options.method || 'GET').toUpperCase();
  const headers = new Headers(options.headers);
  if (!['GET', 'HEAD', 'OPTIONS'].includes(method)) {
    const token = csrfToken();
    if (token) headers.set('X-CSRF-Token', token);
  }
  const response = await fetch(path, {
    ...options,
    method,
    headers,
    credentials: 'include',
    cache: 'no-store',
  });
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const error = parseErrorPayload(
      response.status,
      data,
      response.headers.get('Retry-After'),
    );
    const target = redirectFor(error);
    if (
      target &&
      typeof window !== 'undefined' &&
      !path.startsWith('/api/auth/') &&
      !path.startsWith('/api/invitations/resolve/')
    ) {
      window.dispatchEvent(
        new CustomEvent('brades:access-required', {
          detail: { target, message: error.message, code: error.code },
        }),
      );
    }
    if (error.code === 'CSRF_VALIDATION_FAILED' && typeof window !== 'undefined') {
      window.dispatchEvent(
        new CustomEvent('brades:csrf-expired', { detail: { message: error.message } }),
      );
    }
    throw error;
  }
  return data as T;
}

export function post<T>(
  path: string,
  payload: unknown,
  options: RequestInit = {},
): Promise<T> {
  return api<T>(path, {
    ...options,
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    body: JSON.stringify(payload),
  });
}

export function put<T>(
  path: string,
  payload: unknown,
  options: RequestInit = {},
): Promise<T> {
  return api<T>(path, {
    ...options,
    method: 'PUT',
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    body: JSON.stringify(payload),
  });
}

export interface UploadDocumentParams {
  caseId: string;
  expectedRevision: number;
  category: string;
  file: File;
  predecessorId?: string | null;
  signal?: AbortSignal;
}

export async function uploadCaseDocument<T = unknown>({
  caseId,
  expectedRevision,
  category,
  file,
  predecessorId,
  signal,
}: UploadDocumentParams): Promise<T> {
  if (!file || file.size === 0) {
    throw new ApiError(422, 'EMPTY_FILE', 'Choose a nonempty file.');
  }
  if (file.size > MAX_DOCUMENT_BYTES) {
    throw new ApiError(413, 'FILE_TOO_LARGE', 'Choose a file no larger than 5 MiB.');
  }
  const params = new URLSearchParams({
    expected_revision: String(expectedRevision),
    category,
    file_name: file.name,
  });
  if (predecessorId) {
    params.set('predecessor_id', predecessorId);
  }
  return api<T>(`/api/cases/${encodeURIComponent(caseId)}/documents?${params.toString()}`, {
    method: 'POST',
    headers: {
      'Content-Type': file.type || 'application/octet-stream',
    },
    body: file,
    signal,
  });
}

export function getDocumentDownloadUrl(caseId: string, documentId: string): string {
  return `/api/cases/${encodeURIComponent(caseId)}/documents/${encodeURIComponent(documentId)}/download`;
}

export function describeError(error: unknown): string {
  if (error instanceof ApiError) {
    return (
      error.message +
      (error.retryAfter !== null ? ` Retry after ${error.retryAfter} seconds.` : '')
    );
  }
  return error instanceof Error
    ? error.message
    : 'Something went wrong. Please try again.';
}
