const tokenMeta = document.querySelector('meta[name="arkrogue-token"]');
const UI_TOKEN = tokenMeta ? tokenMeta.content : "";

export class ApiError extends Error {
  constructor(message, { status, payload } = {}) {
    super(message);
    this.name = "ApiError";
    this.status = status || 0;
    this.payload = payload || null;
  }
}

async function request(path, { method = "GET", body } = {}) {
  const headers = { Accept: "application/json" };
  let encodedBody;
  if (method !== "GET") {
    headers["X-ArkRogue-Token"] = UI_TOKEN;
  }
  if (body !== undefined) {
    headers["Content-Type"] = "application/json; charset=utf-8";
    encodedBody = JSON.stringify(body);
  }
  const response = await fetch(path, { method, headers, body: encodedBody });
  const text = await response.text();
  let payload = null;
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch (_) {
      payload = { message: text };
    }
  }
  if (!response.ok) {
    const message =
      (payload && (payload.message || payload.error)) ||
      `请求失败（HTTP ${response.status}）`;
    throw new ApiError(message, { status: response.status, payload });
  }
  return payload;
}

export const api = {
  getStatus() {
    return request("/api/status");
  },
  getTopics() {
    return request("/api/topics");
  },
  describeTopic(topicId) {
    return request(`/api/topics/${encodeURIComponent(topicId)}`);
  },
  queryCatalog(kind, { topic, query, limit, full } = {}) {
    const params = new URLSearchParams();
    if (topic) params.set("topic", topic);
    if (query) params.set("query", query);
    if (limit != null) params.set("limit", String(limit));
    if (full) params.set("full", "1");
    const suffix = params.toString() ? `?${params.toString()}` : "";
    return request(`/api/catalog/${encodeURIComponent(kind)}${suffix}`);
  },
  getStageDetail(stageId, { topic } = {}) {
    const params = new URLSearchParams();
    if (topic) params.set("topic", topic);
    const suffix = params.toString() ? `?${params.toString()}` : "";
    return request(`/api/catalog/stage/${encodeURIComponent(stageId)}${suffix}`);
  },
  validateSpec(spec, { strict = false } = {}) {
    return request("/api/validate", {
      method: "POST",
      body: { spec, strict },
    });
  },
  previewOperatorAttributes({ topic_id, defaults, operators } = {}) {
    return request("/api/operator-attributes", {
      method: "POST",
      body: { topic_id, defaults, operators },
    });
  },
  startServe(options = {}) {
    return request("/api/serve", {
      method: "POST",
      body: options,
    });
  },
  getSessionStatus(pid) {
    const suffix = pid != null ? `?pid=${encodeURIComponent(String(pid))}` : "";
    return request(`/api/session/status${suffix}`);
  },
  startBattle({ spec, pid, strict = false }) {
    return request("/api/start", {
      method: "POST",
      body: { spec, pid, strict },
    });
  },
  sessionAction(action, { pid } = {}) {
    return request(`/api/session/${encodeURIComponent(action)}`, {
      method: "POST",
      body: pid != null ? { pid } : {},
    });
  },
};
