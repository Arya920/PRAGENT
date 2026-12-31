// Boot (session check), hash router, sidebar and configuration banner.
import { endpoints } from "./api.js";
import { h, replace, alertBox, errorBox, toast, openDialog } from "./dom.js";
import { renderAccount } from "./account.js";
import { renderLogin } from "./pages/login.js";
import { renderRepos } from "./pages/repos.js";
import { renderOverview } from "./pages/overview.js";
import { renderPull } from "./pages/pr.js";
import { renderModels } from "./pages/models.js";

const loginRoot = document.getElementById("login-screen");
const shell = document.getElementById("app-shell");
const account = document.getElementById("account");
const view = document.getElementById("view");
const banner = document.getElementById("banner");
const sideRepos = document.getElementById("side-repos");
const sideStatus = document.getElementById("side-status");
let pageToken = 0;
let config = null;
let user = null;

const NAME = "[A-Za-z0-9_.-]+";
const ROUTES = [
  { re: new RegExp(`^#/repo/(${NAME})/(${NAME})/pr/(\\d+)/?$`), render: (m, ctx) => renderPull(view, ctx, `${m[1]}/${m[2]}`, Number(m[3])) },
  { re: new RegExp(`^#/repo/(${NAME})/(${NAME})/?$`), render: (m, ctx) => renderOverview(view, ctx, `${m[1]}/${m[2]}`) },
  { re: /^#\/models\/?$/, render: (m, ctx) => renderModels(view, ctx) },
  { re: /^#?\/?$/, render: (m, ctx) => renderRepos(view, ctx) },
];

function makeCtx() {
  const token = ++pageToken;
  const timers = new Set();
  return {
    alive: () => token === pageToken,
    later(fn, ms) {
      const id = setTimeout(() => { timers.delete(id); if (token === pageToken) fn(); }, ms);
      timers.add(id);
      return id;
    },
    refreshSidebar: () => loadSidebar(),
    refreshStatus: () => loadConfig(),
    config: () => config,
    user: () => user,
    title(text) { document.title = text ? `${text} · PRAgent` : "PRAgent"; },
  };
}

function route() {
  if (!user) return;
  const hash = location.hash || "#/";
  const ctx = makeCtx();
  for (const r of ROUTES) {
    const m = hash.match(r.re);
    if (m) {
      r.render(m, ctx);
      markActive(hash);
      document.getElementById("main").focus({ preventScroll: true });
      window.scrollTo(0, 0);
      return;
    }
  }
  replace(view, alertBox("warn", "Page not found", h("span", {}, "That address does not match any page. "),
    h("a", { href: "#/" }, "Go to repositories")));
}

function markActive(hash) {
  document.getElementById("nav-repos").classList.toggle("active", hash === "#/" || hash === "");
  document.getElementById("nav-models").classList.toggle("active", hash.startsWith("#/models"));
  sideRepos.querySelectorAll("a").forEach((a) => {
    const target = a.getAttribute("href");
    a.classList.toggle("active", hash === target || hash.startsWith(`${target}/`));
  });
}

async function loadSidebar() {
  try {
    const { repos } = await endpoints.repos();
    if (!repos.length) {
      replace(sideRepos, h("li", { class: "side-empty" }, "None yet. Add one on the Repositories page."));
    } else {
      replace(sideRepos, repos.map((r) => {
        const kind = r.status === "ok" ? "ok" : r.status === "no_rules" ? "warn" : "bad";
        const label = r.status === "ok" ? "rules loaded" : r.status === "no_rules" ? "no RULES.yaml" : "rules invalid";
        return h("li", {}, h("a", { href: `#/repo/${r.full_name}`, title: `${r.full_name} (${label})` },
          h("span", { class: `dot ${kind}`, "aria-hidden": "true" }),
          h("span", { class: "repo-name" }, r.full_name),
          h("span", { class: "sr-only" }, ` (${label})`)));
      }));
    }
    markActive(location.hash || "#/");
  } catch {
    replace(sideRepos, h("li", { class: "side-empty" }, "Could not load saved repositories."));
  }
}

async function loadConfig() {
  try {
    config = await endpoints.config();
  } catch (err) {
    config = null;
    replace(banner, alertBox("bad", "Server unreachable", h("span", { text: err.message })));
    return;
  }
  const llm = config.llm || {};
  const setup = config.ai_setup || {};
  const total = llm.ready_count || 0;
  const usable = llm.usable_count != null ? llm.usable_count : total;
  const aiText = !llm.ready ? (setup.enabled === false ? "turned off" : "add an API key")
    : usable === total ? `${total} model${total === 1 ? "" : "s"} ready` : `${usable} of ${total} models usable`;
  replace(sideStatus,
    h("a", { class: "status-row status-link", href: "#/models", title: llm.ready ? "See and test the AI models" : "Add an AI key on the AI Models page" },
      h("span", { class: `dot ${!llm.ready || !usable ? "bad" : usable < total ? "warn" : "ok"}`, "aria-hidden": "true" }),
      h("span", {}, h("strong", {}, "AI: "), aiText)),
    llm.model ? h("div", { class: "model", title: "Lead model" }, llm.model) : null,
    h("div", { class: "status-row" }, h("span", { class: "dot ok", "aria-hidden": "true" }),
      h("span", {}, h("strong", {}, "GitHub: "), user ? `@${user.github_login}` : "signed in")));
  replace(banner, (config.messages || []).map((m) => alertBox("warn", null, h("span", { text: m }))));
}

// ---------------------------------------------------------------- AI setup prompt
// Shown once per user per browser tab when AI features cannot run (no usable key, or a key the provider rejects).
function promptKey() {
  return user ? `pragent:ai-prompt:${user.id}` : null;
}

function maybeAskForAi() {
  const setup = config && config.ai_setup;
  if (!user || !setup || !setup.enabled || setup.ready) return;
  if ((location.hash || "").startsWith("#/models")) return;
  try { if (sessionStorage.getItem(promptKey())) return; } catch { /* storage blocked: ask anyway */ }
  const remember = () => { try { sessionStorage.setItem(promptKey(), "1"); } catch { /* ignore */ } };
  const attention = setup.attention || [];
  const title = attention.length ? "Your AI Key Needs Attention" : "AI Features Are Not Configured";
  const lead = attention.length
    ? h("p", {}, `${attention.map((a) => a.name).join(" and ")} rejected your key, so AI features are paused until you update it on the AI Models page.`)
    : h("p", {}, "To use PRAgent's AI-powered features, please configure your API keys on the AI Models page.");
  openDialog(title, "info", [
    lead,
    h("ul", { class: "modal-list" },
      h("li", {}, h("strong", {}, "Needs a key: "), "AI pull request reviews and the short AI summary of each repository."),
      h("li", {}, h("strong", {}, "Works now: "), "browsing repositories, pull requests, file changes and RULES.yaml.")),
    h("p", { class: "help" }, "Your API keys are only used with your permission, only for the reviews you request, and never shared with other users."),
  ], {
    icon: "?",
    onDismiss: remember,
    actions: [
      { text: "Not now", cls: "ghost" },
      { text: "Go to AI Models", onClick: () => { remember(); location.hash = "#/models"; } },
    ],
  });
}

// ---------------------------------------------------------------- session
async function enterApp(signedIn) {
  user = signedIn;
  loginRoot.hidden = true;
  replace(loginRoot);
  shell.hidden = false;
  drawAccount();
  await loadConfig();   // pages read the configuration, so it must be loaded before the first route
  loadSidebar();
  route();
  maybeAskForAi();
}

function drawAccount() {
  renderAccount(account, user, {
    onSignOut: signOut,
    onForget: forgetProfile,
    onDeleted: (result) => {
      resetLocation();
      const leftovers = result && (result.warnings || []).length ? " Some temporary data in the server's memory is cleared when PRAgent restarts." : "";
      showLogin(`Your account and all of its data were permanently deleted.${leftovers}`, "ok");
    },
    onUserChange: (u) => { if (u && user && u.id === user.id) { user = u; drawAccount(); } },
  });
}

function showLogin(notice, noticeKind) {
  user = null;
  config = null;
  pageToken++;   // stops timers and pending renders of the page that was open
  renderAccount(account, null, {});
  replace(view);
  replace(banner);
  replace(sideRepos);
  shell.hidden = true;
  loginRoot.hidden = false;
  renderLogin(loginRoot, { notice, noticeKind, onSignedIn: (u) => { enterApp(u); toast(`Signed in as ${u.name}`); } });
}

// Explicit sign-out or switch: the next profile starts on the Repositories page, not the previous user's page.
function resetLocation() {
  if (location.hash && location.hash !== "#/") history.replaceState(null, "", `${location.pathname}${location.search}#/`);
}

async function signOut() {
  try { await endpoints.signOut(); } catch { /* the session is dropped on the page either way */ }
  resetLocation();
  showLogin();
}

async function forgetProfile() {
  if (!user || !confirm(`Remove ${user.name} (@${user.github_login}) from this browser and sign out?\n\nYour saved account stays on the server; you can sign in with your GitHub token again. To delete it, use My Account instead.`)) return;
  try {
    await endpoints.forgetProfile(user.id);
    resetLocation();
    showLogin();
  } catch (err) {
    toast(err.message);
  }
}

async function boot() {
  try {
    const { user: current, expired } = await endpoints.session();
    if (current) await enterApp(current);
    else showLogin(expired ? SIGNED_OUT_NOTICE.session_expired : undefined);
  } catch (err) {
    loginRoot.hidden = false;
    replace(loginRoot, h("div", { class: "login-panel" }, h("div", { class: "login-card" },
      h("h2", {}, "PRAgent"), h("div", { class: "mt" }, errorBox(err, () => boot())))));
  }
}

const SIGNED_OUT_NOTICE = {
  session_expired: "Your session ended after a period of inactivity. Sign in again to continue.",
  github_unauthorized: "GitHub no longer accepts your token (it may have expired or been revoked). Sign in with a new token.",
};

window.addEventListener("pragent:signed-out", (e) => {
  if (!user) return;
  const detail = e.detail || {};
  showLogin(SIGNED_OUT_NOTICE[detail.code]
    || "Your session has ended (PRAgent was restarted, or you signed out in another tab). Choose your profile to continue.");
});
window.addEventListener("hashchange", route);
boot();
