// Repositories page: pick a GitHub repository (yours, an owner's, or by name) and manage the saved list.
import { endpoints } from "../api.js";
import { h, replace, badge, loading, emptyState, errorBox, alertBox, relTime, toast, extLink } from "../dom.js";

const RULE_STATUS = {
  ok: ["Rules loaded", "ok"],
  no_rules: ["No RULES.yaml", "warn"],
  rules_invalid: ["RULES.yaml invalid", "bad"],
};

export function renderRepos(view, ctx) {
  ctx.title("Repositories");
  const cfg = ctx.config() || {};
  const pickerBody = h("div", { class: "card-body" });
  const savedBody = h("div", { class: "card-body tight" }, loading("Loading saved repositories…"));
  const tabs = [
    { id: "mine", label: "My GitHub repositories" },
    { id: "owner", label: "Browse a user or organization" },
    { id: "name", label: "Enter a repository" },
  ];
  let active = cfg.github_token_present ? "mine" : "owner";
  const tabBar = h("div", { class: "tabs", role: "tablist", "aria-label": "How to choose a repository" });

  function drawTabs() {
    replace(tabBar, tabs.map((t) => h("button", {
      class: "tab", type: "button", role: "tab", "aria-selected": String(t.id === active),
      onclick: () => { active = t.id; drawTabs(); drawPicker(); },
    }, t.label)));
  }

  async function addRepo(fullName, button) {
    if (button) button.disabled = true;
    try {
      const res = await endpoints.addRepo(fullName);
      toast(`${res.repo.full_name} added`);
      await ctx.refreshSidebar();
      if (!ctx.alive()) return;
      location.hash = `#/repo/${res.repo.full_name}`;
    } catch (err) {
      if (button) button.disabled = false;
      toast(err.message);
      return err;
    }
    return null;
  }

  function repoTable(repos, filterText = "") {
    const needle = filterText.trim().toLowerCase();
    const rows = repos.filter((r) => !needle || r.full_name.toLowerCase().includes(needle) || (r.description || "").toLowerCase().includes(needle));
    if (!rows.length) return emptyState("No repositories match", needle ? "Try a different filter." : "This account has no repositories you can see.");
    return h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}, "Repository"), h("th", {}, "Language"), h("th", {}, "Last push"), h("th", { class: "num" }, h("span", { class: "sr-only" }, "Actions")))),
      h("tbody", {}, rows.map((r) => h("tr", {},
        h("td", {},
          h("div", {}, h("a", { class: "pr-title", href: `#/repo/${r.full_name}` }, r.full_name),
            r.private ? h("span", { class: "label-chip" }, "private") : null,
            r.archived ? h("span", { class: "label-chip" }, "archived") : null),
          r.description ? h("div", { class: "muted small" }, r.description) : null),
        h("td", { class: "muted" }, r.language || "—"),
        h("td", { class: "muted", title: r.updated_at || "" }, relTime(r.updated_at)),
        h("td", { class: "num" }, r.saved
          ? h("a", { class: "btn secondary sm", href: `#/repo/${r.full_name}` }, "Open")
          : h("button", { class: "btn sm", type: "button", onclick: (e) => addRepo(r.full_name, e.currentTarget) }, "Add"))))))); 
  }

  async function listInto(target, owner) {
    replace(target, loading(owner ? `Listing ${owner}'s public repositories…` : "Listing repositories your token can see…"));
    try {
      const { repos } = await endpoints.githubRepos(owner);
      if (!ctx.alive()) return;
      const filter = h("input", { type: "search", placeholder: "Filter by name or description", "aria-label": "Filter repositories" });
      const tableBox = h("div", {}, repoTable(repos));
      filter.addEventListener("input", () => replace(tableBox, repoTable(repos, filter.value)));
      replace(target, h("div", { class: "form-row" }, filter, h("span", { class: "help" }, `${repos.length} repositories`)), h("div", { class: "card" }, tableBox));
    } catch (err) {
      if (!ctx.alive()) return;
      replace(target, errorBox(err, () => listInto(target, owner)));
    }
  }

  function drawPicker() {
    if (active === "mine") {
      if (!cfg.github_token_present) {
        replace(pickerBody, alertBox("info", "A GitHub token is needed to list your repositories",
          h("span", {}, "Add GITHUB_TOKEN to the .env file and restart PRAgent. Until then, browse a user or organization, or enter a public repository by name.")));
        return;
      }
      const results = h("div", { class: "stack" });
      replace(pickerBody, results);
      listInto(results, "");
    } else if (active === "owner") {
      const input = h("input", { type: "text", placeholder: "GitHub user or organization, e.g. Arya920", "aria-label": "GitHub user or organization", value: "" });
      const results = h("div", { class: "stack" });
      const form = h("form", { class: "form-row", onsubmit: (e) => { e.preventDefault(); const v = input.value.trim(); if (v) listInto(results, v); } },
        input, h("button", { class: "btn", type: "submit" }, "List repositories"));
      replace(pickerBody, form, h("p", { class: "help mt-s" }, "Shows the owner's public repositories. With a token, private ones you can access are listed under “My GitHub repositories”."), results);
      input.focus();
    } else {
      const input = h("input", { type: "text", placeholder: "owner/repo or https://github.com/owner/repo", "aria-label": "Repository name" });
      const msg = h("div", { class: "mt-s" });
      const submit = h("button", { class: "btn", type: "submit" }, "Add repository");
      const form = h("form", { class: "form-row", onsubmit: async (e) => {
        e.preventDefault();
        const v = input.value.trim();
        if (!v) { replace(msg, alertBox("warn", null, h("span", {}, "Enter a repository such as Arya920/ticketdesk."))); return; }
        replace(msg, loading("Checking the repository and its RULES.yaml…"));
        const err = await addRepo(v, submit);
        if (err && ctx.alive()) replace(msg, errorBox(err));
      } }, input, submit);
      replace(pickerBody, form, msg);
      input.focus();
    }
  }

  async function drawSaved() {
    try {
      const { repos } = await endpoints.repos();
      if (!ctx.alive()) return;
      if (!repos.length) {
        replace(savedBody, emptyState("No saved repositories yet", "Pick one above. PRAgent reads its RULES.yaml and lists its open pull requests."));
        return;
      }
      replace(savedBody, h("div", { class: "table-wrap" }, h("table", {},
        h("thead", {}, h("tr", {}, h("th", {}, "Repository"), h("th", {}, "Rules"), h("th", {}, "Default branch"), h("th", {}, "Added"), h("th", { class: "num" }, h("span", { class: "sr-only" }, "Actions")))),
        h("tbody", {}, repos.map((r) => {
          const [label, kind] = RULE_STATUS[r.status] || ["Unknown", ""];
          return h("tr", {},
            h("td", {}, h("a", { class: "pr-title", href: `#/repo/${r.full_name}` }, r.full_name),
              r.description ? h("div", { class: "muted small" }, r.description) : null),
            h("td", {}, badge(r.status === "ok" ? `${label} (${r.rules_count})` : label, kind, r.status_message),
              r.status !== "ok" ? h("div", { class: "muted small" }, r.status_message) : null),
            h("td", {}, r.default_branch ? h("span", { class: "branch" }, r.default_branch) : "—"),
            h("td", { class: "muted", title: r.added_at }, relTime(r.added_at)),
            h("td", { class: "num" },
              h("a", { class: "btn sm", href: `#/repo/${r.full_name}` }, "Open PRs"), " ",
              h("button", { class: "btn danger sm", type: "button", onclick: async (e) => {
                if (!confirm(`Remove ${r.full_name} from PRAgent? Stored reviews are kept.`)) return;
                e.currentTarget.disabled = true;
                try { await endpoints.removeRepo(r.full_name); toast("Removed"); } catch (err) { toast(err.message); }
                ctx.refreshSidebar();
                if (ctx.alive()) drawSaved();
              } }, "Remove")));
        })))));
    } catch (err) {
      if (ctx.alive()) replace(savedBody, errorBox(err, drawSaved));
    }
  }

  replace(view, h("div", { class: "view-narrow" },
    h("div", { class: "page-head" }, h("div", {},
      h("h1", {}, "Repositories"),
      h("p", { class: "sub" }, "Choose a GitHub repository to see its open pull requests explained in plain English, and whether each one follows the repository's RULES.yaml. Nothing is ever posted to GitHub."))),
    h("section", { class: "card", "aria-labelledby": "pick-title" },
      h("div", { class: "card-head" }, h("h2", { id: "pick-title" }, "Choose a repository"), tabBar),
      pickerBody),
    h("section", { class: "card", "aria-labelledby": "saved-title" },
      h("div", { class: "card-head" }, h("h2", { id: "saved-title" }, "Saved repositories"),
        h("span", { class: "hint" }, "Repositories you review regularly")),
      savedBody),
    h("p", { class: "help mt" }, "Tip: PR summaries work on any repository. Rule checks need a RULES.yaml on the default branch; see ",
      extLink("https://github.com/Arya920/ticketdesk/blob/main/RULES.yaml", "an example"), ".")));
  drawTabs();
  drawPicker();
  drawSaved();
}
