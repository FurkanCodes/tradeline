// Calls to the Tradeline API. The session lives in an HttpOnly cookie; every
// state-changing request carries the CSRF header the server requires.

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

function detail(body: unknown, status: number): string {
  if (body && typeof body === "object" && "detail" in body) {
    const d = (body as { detail: unknown }).detail;
    if (typeof d === "string") return d;
    if (Array.isArray(d)) {
      return d
        .map((e) => {
          const field = Array.isArray(e?.loc) ? e.loc[e.loc.length - 1] : "";
          return field ? `${field}: ${e.msg}` : String(e?.msg ?? e);
        })
        .join("; ");
    }
  }
  return `Request failed (HTTP ${status})`;
}

export async function api<T = unknown>(
  path: string,
  init: { method?: string; json?: unknown; form?: FormData } = {},
): Promise<T> {
  const method = init.method ?? (init.json !== undefined || init.form ? "POST" : "GET");
  const headers: Record<string, string> = { Accept: "application/json" };
  if (method !== "GET") headers["X-Tradeline-CSRF"] = "1";
  let body: BodyInit | undefined;
  if (init.json !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(init.json);
  } else if (init.form) {
    body = init.form;
  }
  const res = await fetch(path, { method, headers, body, credentials: "same-origin" });
  const type = res.headers.get("content-type") ?? "";
  const data = type.includes("application/json") ? await res.json() : await res.text();
  if (!res.ok) {
    if (res.status === 401 && !path.startsWith("/api/auth/")) window.dispatchEvent(new Event("tl:signed-out"));
    throw new ApiError(res.status, detail(data, res.status));
  }
  return data as T;
}

export const errorText = (e: unknown) => (e instanceof Error ? e.message : String(e));
