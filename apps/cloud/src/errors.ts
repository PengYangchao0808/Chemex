/**
 * Wire errors and the JSON envelope (TASKBOOK §3.3).
 *
 * Every `/api/v2` response — success, failure, 404, 405, 500 — is JSON:
 *
 *   {ok:true,value} | {ok:false,error:{code,message,current_version,claim_expires_at,conflict_event_ids}}
 *
 * The codes are frozen in `contracts/v2/api.ts` and status mapping follows the
 * local service (`apps/local/chemex_local/review/errors.py`) so the same client
 * code works against both endpoints.
 */

export const ERROR_STATUS = {
  version_conflict: 409,
  claim_held: 423,
  claim_expired: 409,
  claim_required: 409,
  not_found: 404,
  invalid_payload: 400,
  import_conflict: 409,
  patch_conflict: 409,
  unsupported: 501,
  provider_unavailable: 503,
} as const;

export type ErrorCode = keyof typeof ERROR_STATUS;

export interface ApiErrorBody {
  code: ErrorCode;
  message: string;
  current_version: number | null;
  claim_expires_at: string | null;
  conflict_event_ids: string[];
}

export interface ApiErrorOptions {
  status?: number;
  currentVersion?: number | null;
  claimExpiresAt?: string | null;
  conflictEventIds?: string[];
}

/** A failure that maps 1:1 onto the frozen wire envelope. */
export class ApiError extends Error {
  readonly code: ErrorCode;
  readonly status: number;
  readonly currentVersion: number | null;
  readonly claimExpiresAt: string | null;
  readonly conflictEventIds: string[];

  constructor(code: ErrorCode, message: string, options: ApiErrorOptions = {}) {
    super(`${code}: ${message}`);
    this.name = "ApiError";
    this.code = code;
    this.status = options.status ?? ERROR_STATUS[code];
    this.currentVersion = options.currentVersion ?? null;
    this.claimExpiresAt = options.claimExpiresAt ?? null;
    this.conflictEventIds = [...(options.conflictEventIds ?? [])];
  }

  toBody(): ApiErrorBody {
    return {
      code: this.code,
      message: this.message.replace(/^[a-z_]+: /, ""),
      current_version: this.currentVersion,
      claim_expires_at: this.claimExpiresAt,
      conflict_event_ids: this.conflictEventIds,
    };
  }

  toEnvelope(): { ok: false; error: ApiErrorBody } {
    return { ok: false, error: this.toBody() };
  }
}

export function isApiError(error: unknown): error is ApiError {
  return error instanceof ApiError;
}

/**
 * Convert anything thrown in a handler into an `ApiError`.
 *
 * Contract violations become `invalid_payload`; anything unexpected becomes a
 * JSON 500 that still carries a frozen code (`provider_unavailable`) so a client
 * never has to parse an HTML error page.
 */
export function toApiError(error: unknown): ApiError {
  if (isApiError(error)) return error;
  if (typeof error === "object" && error !== null && "code" in error) {
    const candidate = error as { code?: unknown; message?: unknown; path?: unknown };
    if (typeof candidate.code === "string" && typeof candidate.message === "string") {
      const path = typeof candidate.path === "string" ? candidate.path : "$";
      return new ApiError("invalid_payload", `${candidate.message} (at ${path})`);
    }
  }
  const message = error instanceof Error ? error.message : String(error);
  return new ApiError("provider_unavailable", `internal error: ${message}`, { status: 500 });
}
