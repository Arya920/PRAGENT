// Repositories page: pick a GitHub repository (yours, an owner's, or by name) and manage the saved list.
import { endpoints } from "../api.js";
import { h, replace, loading, emptyState, errorBox, alertBox, relTime, toast, extLink } from "../dom.js";

const RULE_STATUS = {
  ok: ["Rules loaded", "ok"],
  no_rules: ["No RULES.yaml", "warn"],
  rules_invalid: ["RULES.yaml invalid", "bad"],
};

export function renderRepos(view, ctx) {
  ctx.title("Repositories");
  const pickerBody = h("div", { class: "card-body" });
  const savedBody = h("div", {}, loading("Loading saved repositories…"));
  const tabs = [
    { id: "mine", label: "My GitHub repositories" },
    { id: "owner", label: "Browse a user or organization" },
    { id: "name", label: "Enter a repository" },
  ];
  let active = "mine";   // signed in means a GitHub token is always available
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
    return h("ul", { class: "repo-list" }, rows.map((r) => {
      const [owner, name] = r.full_name.split("/");
      return h("li", { class: "repo-row" },
        h("span", { class: "repo-mono", "aria-hidden": "true" }, (name || "?").slice(0, 1).toUpperCase()),
        h("div", { class: "repo-main" },
          h("div", { class: "repo-line" }, h("a", { class: "repo-link", href: `#/repo/${r.full_name}` }, h("span", { class: "owner" }, `${owner} / `), name),
            r.private ? h("span", { class: "label-chip" }, "private") : null,
            r.archived ? h("span", { class: "label-chip" }, "archived") : null),
          r.description ? h("div", { class: "repo-desc" }, r.description) : null),
        h("div", { class: "repo-meta" }, r.language ? h("span", {}, r.language) : null,
          h("span", { title: r.updated_at || "" }, `pushed ${relTime(r.updated_at)}`)),
        r.saved
          ? h("a", { class: "btn secondary sm", href: `#/repo/${r.full_name}` }, "Open")
          : h("button", { class: "btn sm", type: "button", onclick: (e) => addRepo(r.full_name, e.currentTarget) }, "Add"));
    }));
  }

  async function listInto(target, owner) {
    replace(target, loading(owner ? `Listing ${owner}'s public repositories…` : "Listing repositories your token can see…"));
    try {
      const { repos } = await endpoints.githubRepos(owner);
      if (!ctx.alive()) return;
      const filter = h("input", { type: "search", placeholder: "Filter by name or description", "aria-label": "Filter repositories" });
      const tableBox = h("div", {}, repoTable(repos));
      filter.addEventListener("input", () => replace(tableBox, repoTable(repos, filter.value)));
      replace(target, h("div", { class: "form-row" }, filter, h("span", { class: "help" }, `${repos.length} repositories`)), h("div", { class: "list-box" }, tableBox));
    } catch (err) {
      if (!ctx.alive()) return;
      replace(target, errorBox(err, () => listInto(target, owner)));
    }
  }

  function drawPicker() {
    if (active === "mine") {
      const results = h("div", { class: "stack" });
      replace(pickerBody, results);
      listInto(results, "");
    } else if (active === "owner") {
      const input = h("input", { type: "text", placeholder: "GitHub user or organization, e.g. Arya920", "aria-label": "GitHub user or organization", value: "" });
      const results = h("div", { class: "stack" });
      const form = h("form", { class: "form-row", onsubmit: (e) => { e.preventDefault(); const v = input.value.trim(); if (v) listInto(results, v); } },
        input, h("button", { class: "btn", type: "submit" }, "List repositories"));
      replace(pickerBody, form, h("p", { class: "help mt-s" }, "Shows the owner's public repositories. Private ones you can access are listed under “My GitHub repositories”."), results);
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
        replace(savedBody, h("div", { class: "card" }, emptyState("No saved repositories yet", "Add one below. PRAgent reads its RULES.yaml and lists its open pull requests.")));
        return;
      }
      replace(savedBody, h("ul", { class: "saved-grid" }, repos.map((r) => {
        const [label, kind] = RULE_STATUS[r.status] || ["Unknown", "gray"];
        const [owner, name] = r.full_name.split("/");
        return h("li", { class: `saved-card ${kind}` },
          h("a", { class: "saved-link", href: `#/repo/${r.full_name}` },
            h("span", { class: "saved-owner" }, owner), h("span", { class: "saved-name" }, name)),
          r.description ? h("p", { class: "saved-desc" }, r.description) : null,
          h("div", { class: "saved-meta" },
            h("span", { class: `state-chip ${kind}`, title: r.status_message }, r.status === "ok" ? `${r.rules_count} rules` : label),
            r.default_branch ? h("span", { class: "branch" }, r.default_branch) : null,
            h("span", { class: "muted small", title: r.added_at }, `added ${relTime(r.added_at)}`)),
          r.status !== "ok" && r.status_message ? h("p", { class: "saved-note" }, r.status_message) : null,
          h("div", { class: "saved-actions" },
            h("a", { class: "btn sm", href: `#/repo/${r.full_name}` }, "Open pull requests"),
            h("button", { class: "btn ghost sm danger-text", type: "button", onclick: async (e) => {
              if (!confirm(`Remove ${r.full_name} from PRAgent? Stored reviews are kept.`)) return;
              e.currentTarget.disabled = true;
              try { await endpoints.removeRepo(r.full_name); toast("Removed"); } catch (err) { toast(err.message); }
              ctx.refreshSidebar();
              if (ctx.alive()) drawSaved();
            } }, "Remove")));
      })));
    } catch (err) {
      if (ctx.alive()) replace(savedBody, errorBox(err, drawSaved));
    }
  }

  replace(view, h("div", { class: "view-narrow" },
    h("div", { class: "page-head" }, h("div", { class: "ph-main" },
      h("h1", {}, "Repositories"),
      h("p", { class: "sub" }, "Choose a GitHub repository to see its open pull requests explained in plain English, and whether each one follows the repository's RULES.yaml. Nothing is ever posted to GitHub."))),
    h("section", { class: "sec", "aria-labelledby": "saved-title" },
      h("header", { class: "sec-head" }, h("span", { class: "sec-num", "aria-hidden": "true" }, "01"), h("h2", { id: "saved-title" }, "Your repositories"),
        h("span", { class: "sec-extra muted small" }, "The ones you review regularly")),
      savedBody),
    h("section", { class: "sec", "aria-labelledby": "pick-title" },
      h("header", { class: "sec-head" }, h("span", { class: "sec-num", "aria-hidden": "true" }, "02"), h("h2", { id: "pick-title" }, "Add a repository")),
      h("div", { class: "card" }, h("div", { class: "card-head" }, tabBar), pickerBody)),
    h("p", { class: "help mt" }, "Tip: PR summaries work on any repository. Rule checks need a RULES.yaml on the default branch; see ",
      extLink("https://github.com/Arya920/ticketdesk/blob/main/RULES.yaml", "an example"), ".")));
  drawTabs();
  drawPicker();
  drawSaved();
}
