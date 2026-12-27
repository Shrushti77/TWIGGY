export const API = (import.meta.env.VITE_API_URL || "http://localhost:8000").replace(/\/$/, "");

export function extractErrorMessage(payload: unknown, fallback = "Something went wrong. Please try again."): string {
  if (!payload) return fallback;
  if (typeof payload === "string") return payload;
  if (payload instanceof Error) {
    return payload.message && payload.message !== "[object Object]" ? payload.message : fallback;
  }
  if (Array.isArray(payload)) {
    const msgs = payload.map((item) => extractErrorMessage(item, "")).filter(Boolean);
    return msgs.length ? msgs.join("; ") : fallback;
  }
  if (typeof payload === "object") {
    const obj = payload as Record<string, unknown>;
    if (typeof obj.detail === "string" && obj.detail.trim()) return obj.detail;
    if (Array.isArray(obj.detail)) {
      const msgs = obj.detail
        .map((e) => {
          if (typeof e === "string") return e;
          if (e && typeof e === "object") {
            const eo = e as Record<string, unknown>;
            const loc = Array.isArray(eo.loc) ? eo.loc.filter((x) => x !== "body").join(".") : "";
            const msg = typeof eo.msg === "string" ? eo.msg : typeof eo.message === "string" ? eo.message : "";
            return loc && msg ? `${loc}: ${msg}` : msg;
          }
          return "";
        })
        .filter(Boolean);
      if (msgs.length) return msgs.join("; ");
    }
    if (Array.isArray(obj.errors)) {
      const msgs = obj.errors
        .map((e) => {
          if (e && typeof e === "object") {
            const eo = e as Record<string, unknown>;
            const field = typeof eo.field === "string" ? eo.field : "";
            const msg = typeof eo.message === "string" ? eo.message : "";
            return field && msg ? `${field}: ${msg}` : msg;
          }
          return "";
        })
        .filter(Boolean);
      if (msgs.length) return msgs.join("; ");
    }
    if (typeof obj.error === "string" && obj.error.trim()) return obj.error;
    if (typeof obj.message === "string" && obj.message.trim()) return obj.message;
  }
  return fallback;
}

export async function apiFetch<T = any>(
  path: string,
  options: { method?: string; token?: string; body?: unknown } = {}
): Promise<T> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (options.token) headers["Authorization"] = `Bearer ${options.token}`;

  let res: Response;
  try {
    res = await fetch(API + path, {
      method: options.method || "GET",
      headers,
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
    });
  } catch {
    throw new Error("Could not reach the Twiggy server. Check that the backend is running.");
  }

  let data: unknown = null;
  const ct = res.headers.get("content-type") || "";
  if (ct.includes("application/json")) {
    try {
      data = await res.json();
    } catch {
      data = null;
    }
  } else {
    const text = await res.text();
    data = text ? { detail: text } : null;
  }

  if (!res.ok) {
    throw new Error(extractErrorMessage(data, `Request failed (${res.status})`));
  }
  return data as T;
}

export function parseSSEChunks(buffer: string): { events: Array<{ event: string; data: any }>; rest: string } {
  const parts = buffer.split("\n\n");
  const rest = parts.pop() || "";
  const events: Array<{ event: string; data: any }> = [];
  for (const part of parts) {
    const lines = part.split("\n");
    let eventName = "message";
    const dataLines: string[] = [];
    for (const line of lines) {
      if (line.startsWith("event:")) eventName = line.slice(6).trim();
      else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
    }
    if (!dataLines.length) continue;
    const raw = dataLines.join("\n");
    try {
      events.push({ event: eventName, data: JSON.parse(raw) });
    } catch {
      events.push({ event: eventName, data: raw });
    }
  }
  return { events, rest };
}
