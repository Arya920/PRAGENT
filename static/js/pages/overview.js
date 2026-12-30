// Repository overview: open pull requests first, then what the project is, its rules and its branches.
import { endpoints } from "../api.js";
import { h, replace, badge, loading, emptyState, errorBox, alertBox, relTime, fullTime, extLink, shortSha, toast, fmtNum, openDialog, initials } from "../dom.js";
import { donut, stackBar, legend } from "../charts.js";

const EXAMPLE_RULES = "https://github.com/Arya920/ticketdesk/blob/main/RULES.yaml";
const SEVERITIES = ["critical", "high", "medium", "low"];

// verdict -> [words, tone]
const VERDICT_BADGE = {
  changes_requested: ["Changes needed", "bad"],
  needs_review: ["Needs your check", "warn"],
  comments_only: ["Minor issues", "warn"],
  clean: ["Follows the rules", "ok"],
  incomplete: ["Partly checked", "gray"],
  no_rules: ["Summary only", "gray"],
};
const CATEGORY = {
  SEC: "Security", ARCH: "Architecture", API: "API", OBS: "Observability", TEST: "Testing", TST: "Testing",
  DOC: "Documentation", DOCS: "Documentation", PERF: "Performance", STYLE: "Style", DEP: "Dependencies", DEPS: "Dependencies",
  CFG: "Configuration", CONF: "Configuration", DB: "Data", DATA: "Data", UI: "User interface", LOG: "Logging", ERR: "Error handling",
  QA: "Quality", CODE: "Code quality", GEN: "General", OPS: "Operations", A11Y: "Accessibility", PRIV: "Privacy",
};

// Tone of one pull request for the status ring, the health bar and its chip.
function prTone(pr) {
  const st = pr.review_status;
  if (st === "running" || st === "queued") return ["busy", st === "running" ? "Reviewing…" : "Queued"];
  if (st === "not_reviewed") return ["none", "Not reviewed"];
  const v = pr.review && VERDICT_BADGE[pr.review.verdict];
  if (st === "stale") return ["stale", "Out of date"];
  return v ? [v[1], v[0]] : ["ok", "Reviewed"];
}

export function reviewStatusBadge(pr) {
  const [tone, word] = prTone(pr);
  const older = pr.review_status === "stale" && pr.review && VERDICT_BADGE[pr.review.verdict];
  return h("span", { class: `state-chip ${tone}`, title: older ? `New commits since the last review (it said: ${older[0]})` : word },
    tone === "busy" ? h("span", { class: "th-spin", "aria-hidden": "true" }) : null, word);
}

function category(id) {
  const m = String(id).match(/^([A-Za-z0-9]+?)[-_.]?\d+$/) || String(id).match(/^([A-Za-z]+)[-_.]/);
  const key = m ? m[1].toUpperCase() : "";
  return key ? CATEGORY[key] || key : "General";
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
  const [owner, repo] = fullName.split("/");
  const head = h("div", { class: "page-head" }, h("div", {}, h("h1", { class: "repo-title" }, h("span", { class: "owner" }, `${owner} / `), repo),
    h("div", { class: "meta-row" }, loading("Loading repository…"))));
  const notices = h("div", { class: "stack" });
  const pullsHealth = h("div", {});
  const pullsBody = h("div", {}, loading("Loading open pull requests…"));
  const pullsHint = h("span", { class: "count" });
  const aboutTag = h("span", {});
  const aboutBody = h("div", { class: "about-body" }, h("div", { class: "skeleton" }), h("div", { class: "skeleton" }), h("div", { class: "skeleton" }));
  const glanceBody = h("div", { class: "glance" }, h("div", { class: "skeleton" }), h("div", { class: "skeleton" }));
  const rulesBody = h("div", {}, loading("Loading rules…"));
  const rulesHint = h("span", { class: "count" });
  const branchesBody = h("div", { class: "panel-body" }, loading("Loading branches…"));
  let branchesLoaded = false;

  replace(view,
    h("nav", { class: "crumbs", "aria-label": "Breadcrumb" }, h("a", { href: "#/" }, "Repositories"), h("span", { class: "sep" }, "/"), h("span", {}, fullName)),
    head, notices,
    h("section", { class: "sec", "aria-labelledby": "prs-title" },
      h("header", { class: "sec-head" }, h("span", { class: "sec-num", "aria-hidden": "true" }, "01"),
        h("h2", { id: "prs-title" }, "Open pull requests", pullsHint),
        h("span", { class: "sec-extra muted small" }, "Open one for its plain-English summary and rule check")),
      pullsHealth, pullsBody),
    h("section", { class: "sec", "aria-labelledby": "about-title" },
      h("header", { class: "sec-head" }, h("span", { class: "sec-num", "aria-hidden": "true" }, "02"),
        h("h2", { id: "about-title" }, "About this project"), h("span", { class: "sec-extra" }, aboutTag)),
      h("div", { class: "about-grid" },
        h("div", { class: "card about-card" }, aboutBody),
        h("aside", { class: "card glance-card", "aria-label": "Rules at a glance" }, glanceBody))),
    h("section", { class: "sec", "aria-labelledby": "rules-title" },
      h("header", { class: "sec-head" }, h("span", { class: "sec-num", "aria-hidden": "true" }, "03"),
        h("h2", { id: "rules-title" }, "The rulebook", rulesHint),
        h("span", { class: "sec-extra muted small" }, "From RULES.yaml on the default branch")),
      rulesBody),
    h("details", { class: "panel mt", ontoggle: (e) => { if (e.currentTarget.open && !branchesLoaded) { branchesLoaded = true; loadBranches(); } } },
      h("summary", {}, "Branches ", h("span", { class: "hint" }, "every branch in the repository")), branchesBody));

  function drawHealth(pulls) {
    const tally = {};
    pulls.forEach((p) => { const t = prTone(p)[0]; tally[t] = (tally[t] || 0) + 1; });
    const parts = [
      { value: tally.bad || 0, cls: "c-bad", label: "Changes needed" },
      { value: tally.warn || 0, cls: "c-warn", label: "Needs a look" },
      { value: tally.ok || 0, cls: "c-ok", label: "Follows the rules" },
      { value: tally.gray || 0, cls: "c-gray", label: "Partly checked" },
      { value: tally.stale || 0, cls: "c-brown", label: "Out of date" },
      { value: tally.busy || 0, cls: "c-queued", label: "Reviewing" },
      { value: tally.none || 0, cls: "c-light", label: "Not reviewed" },
    ];
    replace(pullsHealth, h("div", { class: "health" }, stackBar(parts, { size: "lg", label: `Pull request status: ${parts.filter((p) => p.value).map((p) => `${p.value} ${p.label}`).join(", ")}` }), legend(parts)));
  }

  async function loadPulls() {
    try {
      const { pulls } = await endpoints.pulls(fullName);
      if (!ctx.alive()) return;
      pullsHint.textContent = String(pulls.length);
      if (!pulls.length) {
        replace(pullsHealth);
        replace(pullsBody, h("div", { class: "card" }, emptyState("No open pull requests", "When someone opens a pull request it will appear here.")));
        return;
      }
      drawHealth(pulls);
      replace(pullsBody, h("ul", { class: "pr-list" }, pulls.map((p) => {
        const link = `#/repo/${fullName}/pr/${p.number}`;
        const [tone] = prTone(p);
        return h("li", {}, h("a", { class: `pr-row ${tone}`, href: link },
          h("span", { class: `ring ${tone}`, "aria-hidden": "true" }),
          h("span", { class: "pr-main" },
            h("span", { class: "pr-title" }, p.title, h("span", { class: "pr-num" }, ` #${p.number}`),
              p.draft ? h("span", { class: "label-chip" }, "draft") : null,
              (p.labels || []).slice(0, 3).map((l) => h("span", { class: "label-chip" }, l))),
            h("span", { class: "pr-meta" },
              h("span", { class: "who" }, h("span", { class: "mini-avatar", "aria-hidden": "true" }, initials(p.author)), p.author),
              h("span", { class: "branch-flow" }, h("span", { class: "branch" }, p.head_ref), h("span", { class: "flow-arrow" }, "→"), h("span", { class: "branch" }, p.base_ref)),
              h("span", { title: fullTime(p.updated_at) }, `updated ${relTime(p.updated_at)}`))),
          reviewStatusBadge(p),
          h("span", { class: "pr-go", "aria-hidden": "true" }, "→")));
      })));
      if (pulls.some((p) => p.review_status === "running" || p.review_status === "queued")) ctx.later(loadPulls, 4000);
    } catch (err) {
      if (ctx.alive()) replace(pullsBody, errorBox(err, loadPulls));
    }
  }

  function drawAbout(o, brief, waiting) {
    const ai = brief.source === "llm";
    replace(aboutTag, ai ? h("span", { class: "ai-tag", title: "Written by the AI from the README and file list" }, "AI summary")
      : h("span", { class: "src-tag" }, (brief.about || "") === (o.description || "") ? "From the description" : "From the README"));
    const areas = brief.areas || [];
    replace(aboutBody,
      brief.about ? h("p", { class: "about-text" }, brief.about) : h("p", { class: "muted" }, "This repository has no README or description to summarise."),
      waiting ? h("p", { class: "writing" }, h("span", { class: "th-spin", "aria-hidden": "true" }), "Writing a short AI summary…") : null,
      areas.length ? [h("div", { class: "mini-title" }, "Where things live"),
        h("ul", { class: "areas" }, areas.map((a) => h("li", {}, h("span", { class: "area-path" }, a.path), h("span", { class: "area-what" }, a.what))))] : null,
      brief.note ? h("p", { class: "help" }, brief.note, o.ai_ready === false ? [" ", h("a", { href: "#/models" }, "Go to AI Models →")] : null) : null,
      h("div", { class: "about-facts" },
        h("div", {}, h("span", {}, "Default branch"), h("strong", {}, h("span", { class: "branch" }, o.default_branch))),
        h("div", {}, h("span", {}, "Last commit"), h("strong", { title: fullTime(o.last_commit_date) }, relTime(o.last_commit_date))),
        o.language ? h("div", {}, h("span", {}, "Language"), h("strong", {}, o.language)) : null,
        h("div", {}, h("span", {}, "Open PRs"), h("strong", {}, fmtNum(o.open_pr_count)))));
  }

  function drawGlance(o) {
    const rules = o.rules || [];
    if (!rules.length) {
      replace(glanceBody, h("div", { class: "glance-empty" }, h("span", { class: "glance-ico", "aria-hidden": "true" }, o.rules_status === "no_rules" ? "∅" : "!"),
        h("strong", {}, o.rules_status === "no_rules" ? "No rulebook" : "Rulebook unreadable"),
        h("p", {}, o.rules_status === "no_rules" ? "Add RULES.yaml to the default branch to turn on rule checks." : "Fix RULES.yaml to turn rule checks back on."),
        o.rules_status === "no_rules" ? extLink(EXAMPLE_RULES, "See an example ↗") : null));
      return;
    }
    const sev = SEVERITIES.map((s) => ({ value: rules.filter((r) => r.severity === s).length, cls: `c-${s}`, label: s[0].toUpperCase() + s.slice(1) }));
    const auto = rules.filter((r) => r.deterministic).length;
    const areas = new Set(rules.map((r) => category(r.id))).size;
    replace(glanceBody,
      h("div", { class: "mini-title" }, "Rules at a glance"),
      h("div", { class: "glance-chart" }, donut(sev, { size: 120, stroke: 11, center: [String(rules.length), rules.length === 1 ? "rule" : "rules"],
        label: `${rules.length} rules by severity` }), legend(sev)),
      h("div", { class: "glance-facts" },
        h("div", {}, h("strong", {}, String(areas)), h("span", {}, areas === 1 ? "topic" : "topics")),
        h("div", {}, h("strong", {}, String(auto)), h("span", {}, "also auto-checked")),
        h("div", {}, h("strong", {}, String(rules.length - auto)), h("span", {}, "AI-judged only"))));
  }

  function drawRules(o) {
    const rules = o.rules || [];
    rulesHint.textContent = rules.length ? String(rules.length) : "";
    if (!rules.length) {
      replace(rulesBody, h("div", { class: "card" }, emptyState(o.rules_status === "no_rules" ? "No rules yet" : "Rules could not be loaded",
        "PR summaries still work. Add a RULES.yaml to the default branch to enable rule checks.")));
      return;
    }
    const groups = new Map();
    rules.forEach((r) => { const c = category(r.id); if (!groups.has(c)) groups.set(c, []); groups.get(c).push(r); });
    replace(rulesBody, h("div", { class: "rule-cats" }, [...groups.entries()].map(([name, items]) => {
      const sev = SEVERITIES.map((s) => ({ value: items.filter((r) => r.severity === s).length, cls: `c-${s}`, label: s }));
      return h("article", { class: "card rule-cat" },
        h("header", { class: "rc-head" }, h("h3", {}, name), h("span", { class: "count" }, String(items.length)),
          stackBar(sev, { size: "xs", label: `${name}: ${sev.filter((p) => p.value).map((p) => `${p.value} ${p.label}`).join(", ")}` })),
        h("ul", { class: "rc-list" }, items.map((r) => h("li", { class: `rc-rule ${r.severity}` },
          h("div", { class: "rc-top" }, h("span", { class: "rc-id" }, r.id), h("span", { class: `sev-tag ${r.severity}` }, r.severity),
            r.deterministic ? h("span", { class: "auto-tag", title: "The owner's automatic check runs first; the AI also reads the change" }, "auto-check") : null),
          h("p", { class: "rc-text" }, r.rule),
          (r.paths || []).length ? h("div", { class: "rc-paths" }, r.paths.map((p) => h("span", { class: "path-chip" }, p))) : null))));
    })));
  }

  async function loadOverview() {
    try {
      const o = await endpoints.overview(fullName);
      if (!ctx.alive()) return;
      const [own, name] = String(o.full_name).split("/");
      replace(head,
        h("div", { class: "ph-main" },
          h("h1", { class: "repo-title" }, h("span", { class: "owner" }, `${own} / `), name),
          o.description ? h("p", { class: "sub" }, o.description) : null,
          h("div", { class: "meta-row" },
            h("span", { class: "branch" }, o.default_branch),
            o.language ? h("span", {}, o.language) : null,
            h("span", {}, `${fmtNum(o.open_pr_count)} open PRs`),
            h("span", { title: fullTime(o.last_commit_date) }, `last commit ${relTime(o.last_commit_date)}`),
            o.private ? badge("private", "") : null,
            extLink(o.html_url, "View on GitHub ↗", "ext-link"))),
        o.saved ? null : h("div", { class: "head-actions" }, h("button", { class: "btn", type: "button", onclick: async (e) => {
          const btn = e.currentTarget;
          btn.disabled = true;
          try { await endpoints.addRepo(o.full_name); toast("Saved"); ctx.refreshSidebar(); btn.remove(); } catch (err) { toast(err.message); btn.disabled = false; }
        } }, "Save to my repositories")));
      const kinds = { ok: "ok", no_rules: "warn", rules_invalid: "bad" };
      if (o.saved) ctx.refreshSidebar();   // the overview just re-read RULES.yaml; keep the sidebar label in step
      if (o.rules_status !== "ok") {
        replace(notices, alertBox(kinds[o.rules_status], o.rules_status === "no_rules" ? "No RULES.yaml" : "RULES.yaml is invalid",
          h("span", {}, o.rules_message),
          (o.rules_errors || []).length ? h("ul", { class: "bullets" }, o.rules_errors.map((e) => h("li", {}, e))) : null));
        rulesDialog(o);
      } else if ((o.rules_warnings || []).length) {
        replace(notices, alertBox("info", "RULES.yaml notes", h("ul", { class: "bullets" }, o.rules_warnings.map((w) => h("li", {}, w)))));
      }
      drawAbout(o, o.brief, !!o.brief.pending);
      if (o.brief.pending) {
        endpoints.brief(fullName).then((b) => { if (ctx.alive()) drawAbout(o, b, false); })
          .catch((err) => { if (ctx.alive()) drawAbout(o, { ...o.brief, note: `AI summary unavailable: ${err.message}` }, false); });
      }
      drawGlance(o);
      drawRules(o);
    } catch (err) {
      if (!ctx.alive()) return;
      replace(head, h("div", {}, h("h1", { class: "repo-title" }, fullName)));
      replace(notices, errorBox(err, loadOverview));
      replace(aboutBody, h("p", { class: "muted" }, "Unavailable."));
      replace(glanceBody, h("p", { class: "muted" }, "Unavailable."));
      replace(rulesBody, h("p", { class: "muted" }, "Unavailable."));
    }
  }

  async function loadBranches() {
    try {
      const { branches } = await endpoints.branches(fullName);
      if (!ctx.alive()) return;
      replace(branchesBody, branches.length ? h("ul", { class: "branch-cloud" }, branches.map((b) => h("li", { class: b.protected ? "protected" : "" },
        h("span", { class: "b-name" }, b.name), h("span", { class: "b-sha" }, shortSha(b.sha)),
        b.protected ? h("span", { class: "lock", title: "Protected branch" }, "protected") : null))) : emptyState("No branches", ""));
    } catch (err) {
      if (ctx.alive()) replace(branchesBody, errorBox(err, loadBranches));
    }
  }

  loadPulls();
  loadOverview();
}
