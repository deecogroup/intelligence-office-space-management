/** An API error with the server's reason (`detail`) when it gave one. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly detail: string,
    /** Set when the page can act on the error, for example "confirmation_required". */
    readonly code?: string,
  ) {
    super(`API request failed (${status})${detail ? `: ${detail}` : ""}`);
  }
}

type ErrorBody = { detail?: string | { msg: string }[]; code?: string };

function readDetail(body: ErrorBody): string {
  if (typeof body.detail === "string") return body.detail;
  if (Array.isArray(body.detail)) {
    return body.detail.map((d) => d.msg.replace(/^Value error, /, "")).join("; ");
  }
  return "";
}

/** Sent on `window` when the API answers 401: the session ended, so the app shows sign-in. */
export const SIGNED_OUT_EVENT = "deeco:signed-out";

/** Browser requests use the same-origin Next.js proxy. */
export async function apiRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`/api${path}`, init);
  if (response.status === 401 && typeof window !== "undefined") {
    window.dispatchEvent(new Event(SIGNED_OUT_EVENT));
  }
  if (!response.ok) {
    const body = (await response.json().catch(() => ({}))) as ErrorBody;
    throw new ApiError(response.status, readDetail(body), body.code);
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

/** The server's reason for an error, or `fallback`. */
export function errorMessage(error: unknown, fallback: string): string {
  return error instanceof ApiError && error.detail ? error.detail : fallback;
}
