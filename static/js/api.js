// Thin JSON client for /api/v1 with the server's error shape {"error": {"code", "message"}}.

export class ApiError extends Error {
  constructor(status, code, message) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

export async function api(path, { method = "GET", body } = {}) {
  let resp;
  try {
    resp = await fetch(`/api/v1${path}`, {
      method,
      headers: body !== undefined ? { "Content-Type": "application/json" } : {},
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new ApiError(0, "network", "Could not reach the PRAgent server. Is it still running?");
  }
  if (resp.status === 204) return null;
  let data = null;
  try {
    data = await resp.json();
  } catch {
    data = null;
  }
  if (!resp.ok) {
    const err = (data && data.error) || {};
    throw new ApiError(resp.status, err.code || `http_${resp.status}`, err.message || `Request failed (HTTP ${resp.status}).`);
  }
  return data;
}

export function repoPath(fullName) {
  const [owner, repo] = String(fullName).split("/");
  return `${encodeURIComponent(owner)}/${encodeURIComponent(repo)}`;
}

export const endpoints = {
  config: () => api("/config"),
  githubRepos: (owner) => api(`/github/repos${owner ? `?owner=${encodeURIComponent(owner)}` : ""}`),
  repos: () => api("/repos"),
  addRepo: (fullName) => api("/repos", { method: "POST", body: { full_name: fullName } }),
  removeRepo: (fullName) => api(`/repos/${repoPath(fullName)}`, { method: "DELETE" }),
  overview: (fullName) => api(`/repos/${repoPath(fullName)}/overview`),
  brief: (fullName) => api(`/repos/${repoPath(fullName)}/brief`),
  branches: (fullName) => api(`/repos/${repoPath(fullName)}/branches`),
  pulls: (fullName) => api(`/repos/${repoPath(fullName)}/pulls`),
  pull: (fullName, n) => api(`/repos/${repoPath(fullName)}/pulls/${Number(n)}`),
  startReview: (fullName, n, force) => api(`/repos/${repoPath(fullName)}/pulls/${Number(n)}/review`, { method: "POST", body: { force: !!force } }),
  job: (id) => api(`/jobs/${encodeURIComponent(id)}`),
  review: (id) => api(`/reviews/${Number(id)}`),
  dismiss: (id, fingerprint, reason) => api(`/reviews/${Number(id)}/findings/dismiss`, { method: "POST", body: { fingerprint, reason } }),
  undismiss: (id, fingerprint) => api(`/reviews/${Number(id)}/findings/undismiss`, { method: "POST", body: { fingerprint } }),
  decision: (id, decision, comment) => api(`/reviews/${Number(id)}/decision`, { method: "POST", body: { decision, comment } }),
};
