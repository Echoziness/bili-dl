// Thin HTTP + SSE client wrapper for the local bili-dl Web UI.

export class ApiError extends Error {
  constructor(status, code, message, extra = {}) {
    super(message || "请求失败");
    this.status = status;
    this.code = code || "ERROR";
    this.extra = extra;
  }
}

async function requestJson(url, options = {}) {
  const resp = await fetch(url, {
    credentials: "same-origin",
    headers: {
      ...(options.body ? { "Content-Type": "application/json" } : {}),
      ...(options.headers || {}),
    },
    ...options,
  });

  let data = {};
  try {
    data = await resp.json();
  } catch {
    data = {};
  }

  if (!resp.ok) {
    const err = data.error || {};
    throw new ApiError(resp.status, err.code, err.message || `HTTP ${resp.status}`, err);
  }
  return data;
}

export function getJson(url) {
  return requestJson(url, { method: "GET" });
}

export function postJson(url, body = {}) {
  return requestJson(url, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function connectEvents(handlers) {
  const source = new EventSource("/api/events");
  const eventNames = [
    "snapshot",
    "task_queued",
    "task_started",
    "sdk_event",
    "task_finished",
    "queue_changed",
    "qr_state",
  ];
  for (const name of eventNames) {
    source.addEventListener(name, (ev) => {
      try {
        const parsed = JSON.parse(ev.data);
        handlers[name]?.(parsed);
      } catch {
        // Ignore malformed frame safely.
      }
    });
  }
  source.onopen = () => {
    handlers.onOpen?.();
  };
  source.onerror = () => {
    handlers.onError?.();
  };
  return source;
}
