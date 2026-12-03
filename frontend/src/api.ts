// Thin fetch wrapper. The session lives in an HttpOnly cookie, so JS never sees it; only the CSRF token is held in memory.
export class ApiError extends Error {
  constructor(public code: string, message: string, public status: number) { super(message); }
}
let csrf = "";
export const setCsrf = (t: string) => { csrf = t; };

export async function api<T = any>(path: string, opts: { method?: string; body?: unknown } = {}): Promise<T> {
  const method = opts.method ?? (opts.body ? "POST" : "GET");
  const headers: Record<string, string> = {};
  if (opts.body) headers["Content-Type"] = "application/json";
  if (method !== "GET" && csrf) headers["X-CSRF-Token"] = csrf;
  let res: Response;
  try {
    res = await fetch("/api/v1" + path, { method, headers, credentials: "same-origin", body: opts.body ? JSON.stringify(opts.body) : undefined });
  } catch {
    throw new ApiError("network", "Could not reach the server. Check your connection and try again.", 0);
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const msg = typeof data.message === "string" ? data.message
      : Array.isArray(data.detail) ? "Please check the details you entered." : "Something went wrong. Please try again.";
    throw new ApiError(data.code ?? "error", msg, res.status);
  }
  return data as T;
}
