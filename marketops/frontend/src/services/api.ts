/** REST client. The acting user is a demo identity (X-User) the backend checks against its users table. */

const USER_KEY = "marketops.user";

export function currentUser(): string {
  try { return localStorage.getItem(USER_KEY) || "ops.lead"; } catch { return "ops.lead"; }
}

export function setCurrentUser(name: string): void {
  try { localStorage.setItem(USER_KEY, name); } catch { /* storage unavailable: session-only */ }
}

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(path, {
    method,
    headers: { "X-User": currentUser(), ...(body !== undefined ? { "Content-Type": "application/json" } : {}) },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  const text = await res.text();
  const data = text ? JSON.parse(text) : null;
  if (!res.ok) {
    const detail = data?.detail?.detail ?? data?.detail?.error ?? data?.detail ?? res.statusText;
    throw new ApiError(res.status, typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return data as T;
}

export const api = {
  get: <T,>(path: string) => request<T>("GET", path),
  post: <T,>(path: string, body?: unknown) => request<T>("POST", path, body ?? {}),
  put: <T,>(path: string, body?: unknown) => request<T>("PUT", path, body ?? {}),
  del: <T,>(path: string) => request<T>("DELETE", path),
};
