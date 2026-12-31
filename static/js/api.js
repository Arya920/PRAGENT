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
    const error = new ApiError(resp.status, err.code || `http_${resp.status}`, err.message || `Request failed (HTTP ${resp.status}).`);
    if (resp.status === 401 && SIGNED_OUT_CODES.has(error.code)) {
      window.dispatchEvent(new CustomEvent("pragent:signed-out", { detail: { code: error.code, message: error.message } }));
    }
    throw error;
  }
  return data;
}

// The server answers these when the session has ended; app.js then shows the sign-in page.
const SIGNED_OUT_CODES = new Set(["login_required", "session_expired", "github_unauthorized"]);

export function repoPath(fullName) {
  const [owner, repo] = String(fullName).split("/");
  return `${encodeURIComponent(owner)}/${encodeURIComponent(repo)}`;
}

export const endpoints = {
  config: () => api("/config"),
  session: () => api("/session"),
  signIn: (body) => api("/session", { method: "POST", body }),
  resume: (profileId) => api("/session/resume", { method: "POST", body: { profile_id: profileId } }),
  signOut: () => api("/session", { method: "DELETE" }),
  profiles: () => api("/profiles"),
  forgetProfile: (profileId) => api(`/profiles/${Number(profileId)}`, { method: "DELETE" }),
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
  cancelJob: (id) => api(`/jobs/${encodeURIComponent(id)}/cancel`, { method: "POST" }),
  models: () => api("/models"),
  checkModels: () => api("/models/check", { method: "POST" }),
  discoverModels: () => api("/models/discover", { method: "POST" }),
  aiProviders: () => api("/ai/providers"),
  validateKey: (provider, key) => api(`/ai/keys/${encodeURIComponent(provider)}/validate`, { method: "POST", body: key ? { key } : {} }),
  saveKey: (provider, key, save, authorized) => api(`/ai/keys/${encodeURIComponent(provider)}`, { method: "PUT", body: { key, save, authorized } }),
  authorizeKey: (provider, authorized) => api(`/ai/keys/${encodeURIComponent(provider)}`, { method: "PATCH", body: { authorized } }),
  removeKey: (provider) => api(`/ai/keys/${encodeURIComponent(provider)}`, { method: "DELETE" }),
  account: () => api("/account"),
  tokenStorage: (save) => api("/account/github-token", { method: "PUT", body: { save } }),
  deleteAccount: (body) => api("/account", { method: "DELETE", body }),
  review: (id) => api(`/reviews/${Number(id)}`),
  dismiss: (id, fingerprint, reason) => api(`/reviews/${Number(id)}/findings/dismiss`, { method: "POST", body: { fingerprint, reason } }),
  undismiss: (id, fingerprint) => api(`/reviews/${Number(id)}/findings/undismiss`, { method: "POST", body: { fingerprint } }),
  decision: (id, decision, comment) => api(`/reviews/${Number(id)}/decision`, { method: "POST", body: { decision, comment } }),
};
