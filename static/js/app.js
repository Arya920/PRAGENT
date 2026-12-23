// Hash router, sidebar and configuration banner.
import { endpoints } from "./api.js";
import { h, replace, alertBox } from "./dom.js";
import { renderRepos } from "./pages/repos.js";
import { renderOverview } from "./pages/overview.js";
import { renderPull } from "./pages/pr.js";

const view = document.getElementById("view");
const banner = document.getElementById("banner");
const sideRepos = document.getElementById("side-repos");
const sideStatus = document.getElementById("side-status");
let pageToken = 0;
let config = null;

const NAME = "[A-Za-z0-9_.-]+";
const ROUTES = [
  { re: new RegExp(`^#/repo/(${NAME})/(${NAME})/pr/(\\d+)/?$`), render: (m, ctx) => renderPull(view, ctx, `${m[1]}/${m[2]}`, Number(m[3])) },
  { re: new RegExp(`^#/repo/(${NAME})/(${NAME})/?$`), render: (m, ctx) => renderOverview(view, ctx, `${m[1]}/${m[2]}`) },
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
    config: () => config,
    title(text) { document.title = text ? `${text} · PRAgent` : "PRAgent"; },
  };
}

function route() {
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
    replace(banner, alertBox("bad", "Server unreachable", h("span", { text: err.message })));
    return;
  }
  const llm = config.llm || {};
  replace(sideStatus,
    h("div", { class: "status-row" }, h("span", { class: `dot ${llm.ready ? "ok" : "bad"}`, "aria-hidden": "true" }),
      h("span", {}, h("strong", {}, "LLM: "), llm.ready ? `${llm.provider} ready` : "not configured")),
    llm.model ? h("div", { class: "model", title: "Model (change in pragent/llm_provider.py)" }, llm.model) : null,
    h("div", { class: "status-row" }, h("span", { class: `dot ${config.github_token_present ? "ok" : "warn"}`, "aria-hidden": "true" }),
      h("span", {}, h("strong", {}, "GitHub: "), config.github_token_present ? "token set" : "no token (public, 60/h)")));
  replace(banner, (config.messages || []).map((m) => alertBox("warn", null, h("span", { text: m }))));
}

window.addEventListener("hashchange", route);
loadConfig();
loadSidebar();
route();
