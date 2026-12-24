// Repository overview: open pull requests first, then project summary, rules and branches.
import { endpoints } from "../api.js";
import { h, replace, badge, loading, emptyState, errorBox, alertBox, relTime, fullTime, extLink, shortSha, toast, fmtNum, openDialog } from "../dom.js";

const EXAMPLE_RULES = "https://github.com/Arya920/ticketdesk/blob/main/RULES.yaml";

const VERDICT_BADGE = {
  changes_requested: ["Changes needed", "bad"],
  needs_review: ["Needs your check", "warn"],
  comments_only: ["Minor issues", "warn"],
  clean: ["Follows the rules", "ok"],
  incomplete: ["Partly checked", ""],
  no_rules: ["Summary only", "info"],
};

export function reviewStatusBadge(pr) {
  const st = pr.review_status;
  if (st === "running") return badge("Reviewing…", "brown");
  if (st === "queued") return badge("Queued", "brown");
  if (st === "not_reviewed") return badge("Not reviewed", "");
  const verdict = pr.review && VERDICT_BADGE[pr.review.verdict];
  if (st === "stale") return h("span", {}, badge("Stale", "warn", "New commits since the last review"), " ",
    verdict ? badge(verdict[0], "", "Verdict of the older review") : null);
  return verdict ? badge(verdict[0], verdict[1]) : badge("Reviewed", "ok");
}

// Pop-up when the chosen repository has no usable RULES.yaml. Shown until the user dismisses it, then not again
// for that repository in this browser session; the inline notice on the page stays.
let rulesDialogOpen = null;
function rulesDialog(o) {
  const key = `pragent.rules-notice.${String(o.full_name).toLowerCase()}`;
  try {
    if (sessionStorage.getItem(key)) return;
  } catch { /* storage disabled: show it every time */ }
  if (rulesDialogOpen && rulesDialogOpen.open) return;
  const remember = () => { try { sessionStorage.setItem(key, "1"); } catch { /* ignore */ } };
  const missing = o.rules_status === "no_rules";
  const col = (cls, title, items) => h("div", { class: `modal-col ${cls}` }, h("h3", {}, title), h("ul", {}, items.map((t) => h("li", {}, t))));
  const cols = h("div", { class: "modal-cols" },
    col("yes", "Still available", ["Plain-English summary of every pull request", "Files added, changed and deleted", "Project overview"]),
    col("no", "Not possible", ["Checking pull requests against the repository's rules", "Rule violations and a pass / fail verdict"]));
  if (missing) {
    rulesDialogOpen = openDialog("RULES.yaml is not available in this repository", "warn", [
      h("p", {}, h("strong", {}, o.full_name), " has no RULES.yaml on its default branch ", h("span", { class: "branch" }, o.default_branch || "main"),
        ", so some of the core review won't be possible for this repository."),
      cols,
      h("p", { class: "help" }, "To turn on rule checks, add a RULES.yaml file to the default branch (",
        extLink(EXAMPLE_RULES, "see an example ↗"), "), then reopen this repository."),
    ], { onDismiss: remember });
  } else {
    rulesDialogOpen = openDialog("RULES.yaml could not be read", "bad", [
      h("p", {}, h("strong", {}, o.full_name), " has a RULES.yaml, but it is not valid, so some of the core review won't be possible until it is fixed."),
      (o.rules_errors || []).length ? h("ul", { class: "bullets" }, o.rules_errors.slice(0, 6).map((e) => h("li", {}, e))) : null,
      cols,
    ], { onDismiss: remember });
  }
}

export function renderOverview(view, ctx, fullName) {
  ctx.title(fullName);
  const head = h("div", { class: "page-head" }, h("div", {}, h("h1", {}, fullName), h("div", { class: "meta-row" }, loading("Loading repository…"))));
  const notices = h("div", {});
  const pullsBody = h("div", { class: "card-body tight" }, loading("Loading open pull requests…"));
  const pullsHint = h("span", { class: "hint" }, "");
  const summaryBody = h("div", { class: "card-body" }, h("div", { class: "skeleton" }), h("div", { class: "skeleton" }), h("div", { class: "skeleton" }));
  const rulesBody = h("div", { class: "card-body tight" }, loading("Loading rules…"));
  const branchesBody = h("div", { class: "panel-body" }, loading("Loading branches…"));

  replace(view,
    h("nav", { class: "crumbs", "aria-label": "Breadcrumb" }, h("a", { href: "#/" }, "Repositories"), h("span", { class: "sep" }, "/"), h("span", {}, fullName)),
    head, notices,
    h("section", { class: "card", "aria-labelledby": "prs-title" },
      h("div", { class: "card-head" }, h("h2", { id: "prs-title" }, "Open pull requests"), pullsHint), pullsBody),
    h("div", { class: "grid-2 wide-right mt" },
      h("section", { class: "card", "aria-labelledby": "summary-title" },
        h("div", { class: "card-head" }, h("h2", { id: "summary-title" }, "About this project")), summaryBody),
      h("section", { class: "card", "aria-labelledby": "rules-title" },
        h("div", { class: "card-head" }, h("h2", { id: "rules-title" }, "Rules (RULES.yaml)")), rulesBody)),
    h("details", { class: "panel mt", ontoggle: (e) => { if (e.currentTarget.open && !branchesLoaded) { branchesLoaded = true; loadBranches(); } } },
      h("summary", {}, "Branches ", h("span", { class: "hint" }, "all branches in the repository")), branchesBody));
  let branchesLoaded = false;

  async function loadPulls() {
    try {
      const { pulls } = await endpoints.pulls(fullName);
      if (!ctx.alive()) return;
      pullsHint.textContent = `${pulls.length} open · click a pull request for its summary and rule check`;
      if (!pulls.length) {
        replace(pullsBody, emptyState("No open pull requests", "When someone opens a pull request it will appear here."));
        return;
      }
      replace(pullsBody, h("div", { class: "table-wrap" }, h("table", {},
        h("thead", {}, h("tr", {}, h("th", {}, "Pull request"), h("th", {}, "Author"), h("th", {}, "Branches"), h("th", {}, "Updated"), h("th", {}, "Review"), h("th", { class: "num" }, h("span", { class: "sr-only" }, "Actions")))),
        h("tbody", {}, pulls.map((p) => {
          const link = `#/repo/${fullName}/pr/${p.number}`;
          return h("tr", { class: "clickable", onclick: (e) => { if (!e.target.closest("a,button")) location.hash = link; } },
            h("td", {},
              h("a", { class: "pr-title", href: link }, `#${p.number} ${p.title}`),
              p.draft ? h("span", { class: "label-chip" }, "draft") : null,
              (p.labels || []).slice(0, 4).map((l) => h("span", { class: "label-chip" }, l))),
            h("td", {}, p.author),
            h("td", {}, h("span", { class: "branch" }, p.head_ref), h("span", { class: "muted" }, " → "), h("span", { class: "branch" }, p.base_ref)),
            h("td", { class: "muted", title: fullTime(p.updated_at) }, relTime(p.updated_at)),
            h("td", {}, reviewStatusBadge(p)),
            h("td", { class: "num" }, h("a", { class: "btn sm", href: link }, p.review_status === "reviewed" ? "View" : "Review")));
        })))));
      if (pulls.some((p) => p.review_status === "running" || p.review_status === "queued")) ctx.later(loadPulls, 4000);
    } catch (err) {
      if (ctx.alive()) replace(pullsBody, h("div", { class: "card-body" }, errorBox(err, loadPulls)));
    }
  }

  function drawBrief(target, brief) {
    const tag = brief.source === "llm" ? h("span", { class: "ai-tag" }, "AI brief") : h("span", { class: "badge" }, "README excerpt");
    replace(target, h("div", { class: "sub-title" }, "Project brief ", tag), h("div", { class: "prose" }, brief.text),
      brief.note ? h("p", { class: "help mt-s" }, brief.note) : null);
  }

  async function loadOverview() {
    try {
      const o = await endpoints.overview(fullName);
      if (!ctx.alive()) return;
      replace(head,
        h("div", {},
          h("h1", {}, o.full_name),
          o.description ? h("p", { class: "sub" }, o.description) : null,
          h("div", { class: "meta-row" },
            h("span", {}, "Default branch ", h("span", { class: "branch" }, o.default_branch)),
            h("span", { title: fullTime(o.last_commit_date) }, `Last commit ${relTime(o.last_commit_date)}`),
            h("span", {}, `${fmtNum(o.open_pr_count)} open PRs`),
            o.language ? h("span", {}, o.language) : null,
            o.private ? badge("private", "") : null,
            extLink(o.html_url, "View on GitHub ↗"))),
        o.saved ? null : h("div", { class: "head-actions" }, h("button", { class: "btn", type: "button", onclick: async (e) => {
          e.currentTarget.disabled = true;
          try { await endpoints.addRepo(o.full_name); toast("Saved"); ctx.refreshSidebar(); e.target.remove(); } catch (err) { toast(err.message); e.target.disabled = false; }
        } }, "Save to my repositories")));
      const kinds = { ok: "ok", no_rules: "warn", rules_invalid: "bad" };
      if (o.saved) ctx.refreshSidebar();   // the overview just re-read RULES.yaml; keep the sidebar label in step
      if (o.rules_status !== "ok") {
        replace(notices, alertBox(kinds[o.rules_status], o.rules_status === "no_rules" ? "No RULES.yaml" : "RULES.yaml is invalid",
          h("span", {}, o.rules_message),
          (o.rules_errors || []).length ? h("ul", { class: "bullets" }, o.rules_errors.map((e) => h("li", {}, e))) : null));
        notices.classList.add("mt", "mb");
        rulesDialog(o);
      } else if ((o.rules_warnings || []).length) {
        replace(notices, alertBox("info", "RULES.yaml notes", h("ul", { class: "bullets" }, o.rules_warnings.map((w) => h("li", {}, w)))));
      }
      const briefBox = h("div", {});
      replace(summaryBody,
        h("dl", { class: "kv" },
          h("dt", {}, "Description"), h("dd", {}, o.description || "—"),
          h("dt", {}, "Default branch"), h("dd", {}, h("span", { class: "branch" }, o.default_branch)),
          h("dt", {}, "Last commit"), h("dd", { title: fullTime(o.last_commit_date) }, relTime(o.last_commit_date)),
          h("dt", {}, "Open PRs"), h("dd", {}, fmtNum(o.open_pr_count))),
        briefBox);
      drawBrief(briefBox, o.brief);
      if (o.brief.pending) {
        briefBox.prepend(loading("Writing an AI brief of the project…"));
        endpoints.brief(fullName).then((b) => { if (ctx.alive()) drawBrief(briefBox, b); })
          .catch((err) => { if (ctx.alive()) briefBox.querySelector(".loading")?.replaceWith(h("p", { class: "help" }, `AI brief unavailable: ${err.message}`)); });
      }
      if (!o.rules.length) {
        replace(rulesBody, emptyState(o.rules_status === "no_rules" ? "No rules yet" : "Rules could not be loaded",
          "PR summaries still work. Add a RULES.yaml to the default branch to enable rule checks."));
      } else {
        replace(rulesBody, h("div", { class: "table-wrap" }, h("table", {},
          h("thead", {}, h("tr", {}, h("th", {}, "ID"), h("th", {}, "Severity"), h("th", {}, "Rule"), h("th", {}, "Checked by"))),
          h("tbody", {}, o.rules.map((r) => h("tr", {},
            h("td", { class: "mono nowrap" }, r.id),
            h("td", {}, badge(r.severity, r.severity)),
            h("td", {}, h("div", {}, r.rule), h("div", { class: "muted small mono" }, (r.paths || []).join(", "))),
            h("td", {}, badge(r.deterministic ? "AI + automatic check" : "AI", r.deterministic ? "info" : "brown",
              r.deterministic ? "The owner's automatic check runs first; the AI also reads the change" : "Judged by the AI reviewers"))))))));
      }
    } catch (err) {
      if (!ctx.alive()) return;
      replace(head, h("div", {}, h("h1", {}, fullName)));
      replace(notices, errorBox(err, loadOverview));
      replace(summaryBody, h("p", { class: "muted" }, "Unavailable."));
      replace(rulesBody, h("div", { class: "card-body muted" }, "Unavailable."));
    }
  }

  async function loadBranches() {
    try {
      const { branches } = await endpoints.branches(fullName);
      if (!ctx.alive()) return;
      replace(branchesBody, branches.length ? h("div", { class: "table-wrap" }, h("table", {},
        h("thead", {}, h("tr", {}, h("th", {}, "Branch"), h("th", {}, "Head commit"), h("th", {}, "Protected"))),
        h("tbody", {}, branches.map((b) => h("tr", {},
          h("td", {}, h("span", { class: "branch" }, b.name)),
          h("td", { class: "mono" }, shortSha(b.sha)),
          h("td", {}, b.protected ? badge("protected", "info") : h("span", { class: "muted" }, "no"))))))) : emptyState("No branches", ""));
    } catch (err) {
      if (ctx.alive()) replace(branchesBody, errorBox(err, loadBranches));
    }
  }

  loadPulls();
  loadOverview();
}
