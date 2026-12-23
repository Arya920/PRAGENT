// PR page: (1) what the PR changes, in plain English; (2) does it follow RULES.yaml; (3) review comment.
import { endpoints } from "../api.js";
import { h, replace, badge, loading, emptyState, errorBox, alertBox, relTime, fullTime, extLink, shortSha, toast, fmtNum, copyText } from "../dom.js";

const SEVERITIES = ["critical", "high", "medium", "low"];
const STATUS_CLASS = { added: "st-added", removed: "st-removed", modified: "st-modified", renamed: "st-renamed" };
const CATEGORY = { code: "Code", tests: "Tests", docs: "Docs", config: "Config", dependencies: "Dependencies", assets: "Assets" };
const VERDICT_ICON = { changes_requested: "!", comments_only: "i", clean: "✓", incomplete: "?", no_rules: "–" };
const DECISIONS = [["comment", "Comment"], ["request_changes", "Request changes"], ["approve", "Approve"]];
const DECISION_HINT = {
  comment: "On GitHub: open the PR → Files changed → Review changes, paste the comment, choose “Comment” and submit.",
  request_changes: "On GitHub: open the PR → Files changed → Review changes, paste the comment, choose “Request changes” and submit.",
  approve: "Your call, not PRAgent's: it checks written rules, not correctness. On GitHub choose “Approve” in Review changes.",
};
const STEP_ICON = { done: "✓", failed: "✕", skipped: "–" };

function plural(n, word) { return `${fmtNum(n)} ${word}${n === 1 ? "" : "s"}`; }

function skeletons(n = 3) { return Array.from({ length: n }, () => h("div", { class: "skeleton" })); }

function factsSentence(f) {
  const parts = [];
  if (f.added_files.length) parts.push(`adds ${plural(f.added_files.length, "new file")}`);
  if (f.removed_files.length) parts.push(`deletes ${plural(f.removed_files.length, "file")}`);
  if (f.modified_files.length) parts.push(`modifies ${plural(f.modified_files.length, "file")}`);
  if (f.renamed_files.length) parts.push(`renames ${plural(f.renamed_files.length, "file")}`);
  const what = parts.length ? parts.join(", ") : "changes no files";
  const cats = Object.entries(f.by_category || {}).map(([k, v]) => `${v} ${(CATEGORY[k] || k).toLowerCase()}`).join(", ");
  return `This pull request ${what}: ${plural(f.additions, "line")} added and ${plural(f.deletions, "line")} removed${cats ? ` (${cats})` : ""}.`;
}

export function renderPull(view, ctx, fullName, number) {
  ctx.title(`PR #${number} · ${fullName}`);
  const state = { detail: null, review: null, jobId: null, summary: null };
  const headBox = h("div", { class: "page-head" }, h("div", {}, h("h1", {}, `Pull request #${number}`), h("div", { class: "meta-row" }, loading("Loading pull request…"))));
  const notices = h("div", { class: "stack" });
  const statsBox = h("div", { class: "stats" });
  const aiTag = h("span", {});
  const aiBox = h("div", { class: "card-body" }, skeletons());
  const filesHint = h("span", { class: "hint" });
  const filesBox = h("div", { class: "card-body tight" }, loading("Loading changed files…"));
  const commitsSummary = h("span", { class: "hint" });
  const commitsBox = h("div", { class: "panel-body" });
  const reviewBox = h("div", {}, loading("Preparing the rule check…"));
  const commentSection = h("div", {});

  replace(view,
    h("nav", { class: "crumbs", "aria-label": "Breadcrumb" },
      h("a", { href: "#/" }, "Repositories"), h("span", { class: "sep" }, "/"),
      h("a", { href: `#/repo/${fullName}` }, fullName), h("span", { class: "sep" }, "/"), h("span", {}, `PR #${number}`)),
    headBox, notices,
    h("h2", { class: "section-title" }, h("span", { class: "num", "aria-hidden": "true" }, "1"), "What this pull request changes"),
    statsBox,
    h("section", { class: "card mt", "aria-labelledby": "ai-title" },
      h("div", { class: "card-head" }, h("h3", { id: "ai-title" }, "Summary"), aiTag), aiBox),
    h("section", { class: "card", "aria-labelledby": "files-title" },
      h("div", { class: "card-head" }, h("h3", { id: "files-title" }, "Files changed"), filesHint), filesBox),
    h("details", { class: "panel" }, h("summary", {}, "Commits ", commitsSummary), commitsBox),
    h("h2", { class: "section-title" }, h("span", { class: "num", "aria-hidden": "true" }, "2"), "Does it follow the repository's rules?"),
    reviewBox,
    commentSection,
    h("p", { class: "disclaimer" }, "PRAgent checks the repository's written rules, not overall correctness. Code that follows every rule can still be broken, so rely on tests and CI for that. Verdicts are advisory and nothing is posted to GitHub; a human decides."));

  // ------------------------------------------------------------------ section 1: changes
  function drawHeader(d) {
    const p = d.pull;
    const rerun = h("button", { class: "btn secondary", type: "button", id: "rerun", onclick: () => startReview(true) }, "Re-run review");
    replace(headBox,
      h("div", {},
        h("h1", {}, p.title, h("span", { class: "muted" }, ` #${p.number}`)),
        h("div", { class: "meta-row" },
          h("span", {}, "by ", h("strong", {}, p.author)),
          h("span", {}, h("span", { class: "branch" }, p.head_ref), " → ", h("span", { class: "branch" }, p.base_ref)),
          h("span", {}, "head ", h("span", { class: "mono" }, shortSha(p.head_sha))),
          h("span", { title: fullTime(p.created_at) }, `opened ${relTime(p.created_at)}`),
          p.draft ? badge("Draft") : null,
          (p.labels || []).map((l) => h("span", { class: "label-chip" }, l)),
          extLink(p.html_url, "Open on GitHub ↗"))),
      h("div", { class: "head-actions" }, rerun));
  }

  function drawStats(f) {
    replace(statsBox,
      h("div", { class: "stat" }, h("div", { class: "label" }, "Files changed"), h("div", { class: "value" }, fmtNum(f.files_changed))),
      h("div", { class: "stat" }, h("div", { class: "label" }, "Lines added"), h("div", { class: "value add" }, `+${fmtNum(f.additions)}`)),
      h("div", { class: "stat" }, h("div", { class: "label" }, "Lines removed"), h("div", { class: "value del" }, `−${fmtNum(f.deletions)}`)),
      h("div", { class: "stat" }, h("div", { class: "label" }, "New / deleted files"), h("div", { class: "value" }, `${f.added_files.length} / ${f.removed_files.length}`)),
      h("div", { class: "stat" }, h("div", { class: "label" }, "Commits"), h("div", { class: "value" }, fmtNum((f.commits || []).length))));
  }

  function drawFiles(f, aiFiles) {
    filesHint.textContent = `${plural(f.files_changed, "file")} · +${fmtNum(f.additions)} −${fmtNum(f.deletions)}`;
    if (!f.files.length) { replace(filesBox, emptyState("No changed files", "")); return; }
    replace(filesBox, h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}, "Change"), h("th", {}, "File and what changes"), h("th", {}, "Type"), h("th", { class: "num" }, "Lines"))),
      h("tbody", {}, f.files.map((row) => h("tr", {},
        h("td", {}, badge(row.status_label, STATUS_CLASS[row.status] || "")),
        h("td", {},
          h("div", { class: "path" }, row.path),
          row.previous_path ? h("div", { class: "muted small" }, "renamed from ", h("span", { class: "mono" }, row.previous_path)) : null,
          aiFiles && aiFiles[row.path] ? h("div", { class: "file-summary" }, aiFiles[row.path]) : null,
          !row.has_patch && row.status !== "removed" ? h("div", { class: "muted small" }, "No text diff from GitHub (binary or very large file).") : null),
        h("td", {}, badge(CATEGORY[row.category] || row.category, "")),
        h("td", { class: "num" }, h("span", { class: "adds" }, `+${row.additions}`), " ", h("span", { class: "dels" }, `−${row.deletions}`))))))));
  }

  function drawCommits(commits) {
    commitsSummary.textContent = plural(commits.length, "commit");
    replace(commitsBox, commits.length ? h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}, "Commit"), h("th", {}, "Message"), h("th", {}, "Author"), h("th", {}, "When"))),
      h("tbody", {}, commits.map((c) => h("tr", {},
        h("td", { class: "mono" }, shortSha(c.sha)), h("td", {}, c.message), h("td", {}, c.author),
        h("td", { class: "muted", title: fullTime(c.date) }, relTime(c.date))))))) : h("p", { class: "muted" }, "No commits listed."));
  }

  function list(title, cls, items, emptyText) {
    return h("div", { class: `change-col ${cls}` }, h("h4", {}, title),
      items.length ? h("ul", {}, items.map((t) => h("li", {}, t))) : h("p", { class: "none" }, emptyText));
  }

  function drawSummary(summary) {
    state.summary = summary;
    const facts = (state.detail && state.detail.facts) || summary.facts;
    const ai = summary.ai;
    if (!ai) {
      replace(aiTag, badge("From GitHub data", ""));
      replace(aiBox, h("p", { class: "headline" }, factsSentence(facts)),
        facts.added_files.length ? h("p", { class: "mt-s" }, h("strong", {}, "New files: "), h("span", { class: "mono small" }, facts.added_files.join(", "))) : null,
        facts.removed_files.length ? h("p", { class: "mt-s" }, h("strong", {}, "Deleted files: "), h("span", { class: "mono small" }, facts.removed_files.join(", "))) : null,
        summary.note ? h("div", { class: "mt" }, alertBox("info", null, h("span", {}, summary.note))) : null);
      return;
    }
    replace(aiTag, h("span", { class: "ai-tag", title: "Written by the LLM from the diff; file paths are checked against the PR" }, "AI summary"));
    replace(aiBox,
      h("div", { class: "f-head" }, h("p", { class: "headline" }, ai.headline || "Summary"), badge(ai.change_type, "brown")),
      ai.overview ? h("p", { class: "prose mt-s" }, ai.overview) : null,
      h("p", { class: "muted small mt-s" }, factsSentence(facts)),
      h("div", { class: "change-cols" },
        list("＋ Adds", "adds-col", ai.adds, "Nothing new added."),
        list("− Removes", "removes-col", ai.removes, "Nothing removed."),
        list("～ Changes", "changes-col", ai.changes, "No existing behaviour changed.")),
      ai.attention.length ? h("div", { class: "attention" }, alertBox("warn", "Worth a closer look", h("ul", { class: "bullets" }, ai.attention.map((t) => h("li", {}, t))))) : null);
    drawFiles(facts, ai.files);
  }

  // ------------------------------------------------------------------ section 2: review
  function drawProgress(job) {
    const t = job.totals || {};
    const title = job.status === "queued" ? `Waiting in queue${job.queue_position ? ` (position ${job.queue_position})` : ""}…` : "Reviewing against RULES.yaml…";
    replace(reviewBox, h("section", { class: "card", "aria-live": "polite", "aria-busy": "true" },
      h("div", { class: "card-head" }, h("h3", { class: "f-head" }, h("span", { class: "spinner", "aria-hidden": "true" }), title),
        h("span", { class: "hint" }, "Steps run one at a time to respect rate limits")),
      h("div", { class: "card-body" },
        h("ol", { class: "steps" }, job.steps.map((s) => h("li", { class: s.status },
          s.status === "running" ? h("span", { class: "spinner", "aria-hidden": "true" }) : h("span", { class: "s-icon", "aria-hidden": "true" }, STEP_ICON[s.status] || ""),
          h("div", {}, h("div", {}, s.label, h("span", { class: "sr-only" }, ` (${s.status})`)), s.detail ? h("div", { class: "s-detail" }, s.detail) : null),
          h("span", { class: "s-meta" }, s.seconds != null ? `${s.seconds}s` : "", s.tokens_in ? ` · ${fmtNum(s.tokens_in + s.tokens_out)} tokens` : "")))),
        h("div", { class: "progress-foot" },
          h("span", {}, `Model: ${t.model || "none"}`),
          h("span", {}, `LLM calls: ${fmtNum(t.llm_calls)}${t.cache_hits ? ` (${t.cache_hits} cached)` : ""}`),
          h("span", {}, `Tokens so far: ${fmtNum((t.tokens_in || 0) + (t.tokens_out || 0))}`),
          h("span", {}, `Elapsed: ${Math.round(t.seconds || 0)}s`)))));
  }

  function setBusy(busy) {
    const btn = document.getElementById("rerun");
    if (btn) { btn.disabled = busy; btn.textContent = busy ? "Review running…" : "Re-run review"; }
  }

  async function startReview(force) {
    setBusy(true);
    if (force) replace(commentSection);
    replace(reviewBox, loading(force ? "Starting a fresh review…" : "Starting the review…"));
    try {
      const { job_id } = await endpoints.startReview(fullName, number, force);
      if (ctx.alive()) poll(job_id);
    } catch (err) {
      setBusy(false);
      if (ctx.alive()) replace(reviewBox, errorBox(err, () => startReview(force)));
    }
  }

  async function poll(jobId) {
    state.jobId = jobId;
    let job;
    try {
      job = await endpoints.job(jobId);
    } catch (err) {
      if (ctx.alive()) replace(reviewBox, errorBox(err, () => poll(jobId)));
      return;
    }
    if (!ctx.alive()) return;
    if (job.partial && job.partial.summary && !state.summary) drawSummary(job.partial.summary);
    if (job.status === "done") { loadReview(job.review_id); return; }
    if (job.status === "failed") {
      setBusy(false);
      replace(reviewBox, alertBox("bad", "The review could not finish",
        h("span", {}, (job.error && job.error.message) || "Unknown error."),
        h("div", {}, h("button", { class: "btn secondary sm", type: "button", onclick: () => startReview(false) }, "Try again"))));
      if (!state.summary && state.detail) drawSummary({ facts: state.detail.facts, ai: null, note: "The AI summary is produced during the review, which did not finish." });
      return;
    }
    drawProgress(job);
    ctx.later(() => poll(jobId), 1000);
  }

  async function loadReview(id) {
    try {
      const review = await endpoints.review(id);
      if (!ctx.alive()) return;
      setBusy(false);
      drawReview(review);
    } catch (err) {
      setBusy(false);
      if (ctx.alive()) replace(reviewBox, errorBox(err, () => loadReview(id)));
    }
  }

  function drawNotices(r) {
    const items = [];
    if (r.stale) {
      items.push(alertBox("warn", "This review is out of date",
        h("span", {}, `It was made for commit ${shortSha(r.head_sha)}, but the PR now points to ${shortSha(r.current_head_sha)}.`),
        h("div", {}, h("button", { class: "btn sm", type: "button", onclick: () => startReview(false) }, "Review the latest commit"))));
    }
    if (r.pr_edits_rules) items.push(alertBox("warn", "This PR edits RULES.yaml", h("span", {}, "Rules were read from the base branch, not from this PR, so the PR cannot relax its own checks.")));
    if (r.rules_status === "invalid") items.push(alertBox("bad", "RULES.yaml is invalid", h("ul", { class: "bullets" }, (r.rules_errors || []).map((e) => h("li", {}, e)))));
    if (r.llm_stopped) items.push(alertBox("warn", "LLM limit reached", h("span", {}, r.llm_stopped)));
    replace(notices, items);
  }

  function verdictSub(r) {
    const v = r.verdict;
    if (v.code === "no_rules") return r.rules_status === "invalid" ? "RULES.yaml could not be parsed, so no rules were checked. The change summary above is still accurate." : "This repository has no RULES.yaml, so only the change summary is available.";
    const found = v.total ? `${plural(v.total, "rule violation")} introduced by this PR.` : "No rule violations found in the lines this PR adds.";
    if (v.code === "incomplete") return `Partial result: ${found} Not everything could be checked.`;
    return found;
  }

  function drawVerdict(r) {
    const v = r.verdict;
    const c = r.counts || {};
    return h("section", { class: `verdict ${v.code}`, "aria-label": "Verdict" },
      h("div", { class: "v-icon", "aria-hidden": "true" }, VERDICT_ICON[v.code] || "?"),
      h("div", { class: "v-main" },
        h("div", { class: "v-label" }, v.label),
        h("div", { class: "v-sub" }, verdictSub(r)),
        r.has_rules ? h("div", { class: "v-counts" },
          SEVERITIES.filter((s) => v.counts[s]).map((s) => badge(`${v.counts[s]} ${s}`, s)),
          c.suppressed ? badge(`${c.suppressed} suppressed`, "", "Dismissed earlier by you") : null,
          badge(`${fmtNum(c.raw || 0)} raw → ${fmtNum(c.verified || 0)} verified · ${fmtNum(c.dropped || 0)} dropped`, "info",
            "Every finding must pass the verification gate (rule exists, line was added by this PR, quote matches). Dropped findings are listed under “How this review was made”.")) : null,
        v.incomplete_reasons && v.incomplete_reasons.length ? h("ul", {}, v.incomplete_reasons.map((t) => h("li", {}, t))) : null,
        r.has_rules && v.coverage_line ? h("p", { class: "small mt-s" }, `Coverage: ${v.coverage_line}.`) : null),
      h("div", { class: "v-side" },
        r.has_rules ? [h("span", {}, "Suggested decision"), h("strong", {}, v.suggested_decision_label)] : null,
        h("span", { title: fullTime(r.created_at) }, `Reviewed ${relTime(r.created_at)}`),
        h("span", { class: "mono" }, `at ${shortSha(r.head_sha)}`)));
  }

  function findingCard(r, f, dismissed) {
    const reason = h("input", { type: "text", placeholder: "Reason (optional), e.g. false positive", "aria-label": `Reason for dismissing ${f.rule_id} at ${f.path}:${f.line}`, maxlength: "500" });
    const actions = dismissed
      ? h("div", { class: "f-actions" }, h("span", { class: "muted small" }, f.dismiss_reason ? `Dismissed: ${f.dismiss_reason}` : "Dismissed"),
        h("button", { class: "btn secondary sm", type: "button", onclick: (e) => act(e, () => endpoints.undismiss(r.id, f.fingerprint), "Restored") }, "Undo"))
      : h("div", { class: "f-actions" }, reason,
        h("button", { class: "btn secondary sm", type: "button", title: "Hide this finding here and in future reviews of this repository", onclick: (e) => act(e, () => endpoints.dismiss(r.id, f.fingerprint, reason.value), "Dismissed; it will be suppressed in future reviews too") }, "Dismiss"));
    return h("article", { class: `finding ${f.severity}${dismissed ? " dismissed" : ""}` },
      h("div", { class: "f-head" },
        h("span", { class: "f-loc" }, f.line ? `${f.path}:${f.line}` : f.path),
        badge(f.severity, f.severity), badge(f.rule_id, "brown"),
        badge(f.source === "deterministic" ? "Code check" : "AI judgment · verified", f.source === "deterministic" ? "info" : ""),
        f.kind === "missing" ? badge("missing item", "", "Something required is absent, anchored to the line that triggered it") : null,
        f.source === "llm" && f.confidence ? h("span", { class: "muted small" }, `confidence: ${f.confidence}`) : null),
      h("p", { class: "f-rule" }, h("strong", {}, `${f.rule_id}: `), f.rule_text),
      h("pre", { class: "quote" }, h("span", { class: "ln", "aria-label": `line ${f.line}` }, String(f.line || "")), f.quote),
      (f.problem || f.suggestion) ? h("dl", {},
        f.problem ? [h("dt", {}, "Problem"), h("dd", {}, f.problem)] : null,
        f.suggestion ? [h("dt", {}, "Suggestion"), h("dd", {}, f.suggestion)] : null) : null,
      f.note ? h("p", { class: "f-note" }, f.note) : null,
      actions);
  }

  async function act(event, call, message) {
    const btn = event.currentTarget;
    btn.disabled = true;
    try {
      const updated = await call();
      if (!ctx.alive()) return;
      updated.stale = state.review ? state.review.stale : null;
      updated.current_head_sha = state.review ? state.review.current_head_sha : null;
      toast(message);
      drawReview(updated);
    } catch (err) {
      btn.disabled = false;
      toast(err.message);
    }
  }

  function drawFindings(r) {
    if (!r.has_rules) return null;
    const findings = r.findings || [];
    let body;
    if (!findings.length) {
      body = r.verdict.code === "incomplete"
        ? emptyState("No verified findings so far", "Some rules or files could not be checked; see “Not checked”.")
        : emptyState("No rule violations found", r.verdict.coverage_line ? `Coverage: ${r.verdict.coverage_line}.` : "");
    } else {
      body = h("div", { class: "card-body" }, SEVERITIES.map((sev) => {
        const group = findings.filter((f) => f.severity === sev);
        if (!group.length) return null;
        const paths = [...new Set(group.map((f) => f.path))];
        return h("div", { class: "sev-group" },
          h("div", { class: "sev-head" }, badge(sev, sev), h("h4", {}, plural(group.length, "finding"))),
          paths.map((p) => h("div", { class: "file-group" }, h("span", { class: "path" }, p),
            group.filter((f) => f.path === p).map((f) => findingCard(r, f, false)))));
      }));
    }
    return h("section", { class: "card mt", "aria-labelledby": "findings-title" },
      h("div", { class: "card-head" }, h("h3", { id: "findings-title" }, "Findings"), h("span", { class: "hint" }, "Grouped by severity, then file. Every finding was verified against the diff.")),
      body);
  }

  function drawSuppressed(r) {
    const items = r.suppressed || [];
    if (!items.length) return null;
    return h("details", { class: "panel" }, h("summary", {}, `${plural(items.length, "suppressed finding")} `, h("span", { class: "hint" }, "dismissed earlier; undo to show them again")),
      h("div", { class: "panel-body" }, items.map((f) => findingCard(r, f, true))));
  }

  function drawNotChecked(r) {
    const cov = r.coverage || {};
    const rules = cov.not_checked_rules || [];
    const files = cov.not_checked_files || [];
    if (!r.has_rules || (!rules.length && !files.length)) return null;
    return h("details", { class: "panel", open: r.verdict.code === "incomplete" },
      h("summary", {}, "Not checked ", h("span", { class: "hint" }, `${plural(rules.length, "rule")} and ${plural(files.length, "file")}, with reasons`)),
      h("div", { class: "panel-body" },
        rules.length ? [h("div", { class: "sub-title" }, "Rules"), h("ul", { class: "bullets" }, rules.map((x) => h("li", {}, h("span", { class: "mono" }, x.rule_id), `: ${x.reason}`)))] : null,
        files.length ? [h("div", { class: "sub-title" }, "Files"), h("ul", { class: "bullets" }, files.map((x) => h("li", {}, h("span", { class: "mono" }, x.path), `: ${x.reason}`)))] : null));
  }

  function drawHowMade(r) {
    const t = r.trace || {};
    const steps = t.steps || [];
    const notes = steps.flatMap((s) => (s.notes || []).map((n) => ({ step: s.label, text: n })));
    const tools = steps.flatMap((s) => s.tool_calls || []);
    const dropped = r.dropped || [];
    return h("details", { class: "panel" },
      h("summary", {}, "How this review was made ", h("span", { class: "hint" }, `${t.model || "no LLM"} · ${fmtNum((t.tokens_in || 0) + (t.tokens_out || 0))} tokens · ${t.seconds || 0}s`)),
      h("div", { class: "panel-body" },
        h("dl", { class: "kv mt" },
          h("dt", {}, "Model"), h("dd", { class: "mono" }, `${t.provider || "none"} / ${t.model || "none"}`),
          h("dt", {}, "LLM calls"), h("dd", {}, `${fmtNum(t.llm_calls)} (${fmtNum(t.cache_hits)} served from cache)`),
          h("dt", {}, "Tokens"), h("dd", {}, `${fmtNum(t.tokens_in)} in · ${fmtNum(t.tokens_out)} out`),
          h("dt", {}, "Project brief"), h("dd", {}, r.brief_source === "llm" ? "AI brief of README and file tree" : "README excerpt (no LLM)"),
          h("dt", {}, "Rules"), h("dd", {}, `RULES.yaml on ${r.pr ? r.pr.base_ref : "base"} · hash ${String(r.rules_hash || "").slice(0, 12)}`),
          h("dt", {}, "Merge base"), h("dd", { class: "mono" }, shortSha(r.merge_base))),
        h("div", { class: "sub-title" }, "Steps"),
        h("div", { class: "table-wrap card" }, h("table", {},
          h("thead", {}, h("tr", {}, h("th", {}, "Step"), h("th", {}, "Status"), h("th", { class: "num" }, "Time"), h("th", { class: "num" }, "LLM calls"), h("th", { class: "num" }, "Tokens in / out"), h("th", {}, "Detail"))),
          h("tbody", {}, steps.map((s) => h("tr", {},
            h("td", {}, s.label), h("td", {}, badge(s.status, s.status === "done" ? "ok" : s.status === "failed" ? "bad" : "")),
            h("td", { class: "num" }, s.seconds != null ? `${s.seconds}s` : "—"),
            h("td", { class: "num" }, `${s.llm_calls}${s.cache_hits ? ` (${s.cache_hits} cached)` : ""}`),
            h("td", { class: "num" }, `${fmtNum(s.tokens_in)} / ${fmtNum(s.tokens_out)}`),
            h("td", { class: "small muted" }, s.detail || "")))))),
        notes.length ? [h("div", { class: "sub-title" }, "Notes"), h("ul", { class: "bullets" }, notes.map((n) => h("li", {}, h("strong", {}, `${n.step}: `), n.text)))] : null,
        h("div", { class: "sub-title" }, `Agent tool calls (${tools.length})`),
        tools.length ? tools.map((c) => h("div", { class: "tool-call" },
          h("div", {}, h("strong", { class: "mono" }, c.tool), " on ", h("span", { class: "mono" }, c.file), " ", h("span", { class: "muted mono small" }, JSON.stringify(c.args || {}))),
          h("pre", {}, c.result_preview || ""))) : h("p", { class: "muted small" }, "No tools were needed."),
        h("div", { class: "sub-title" }, `Verification gate: ${fmtNum((r.counts || {}).raw || 0)} raw, ${fmtNum(dropped.length)} dropped`),
        dropped.length ? h("div", { class: "table-wrap card" }, h("table", {},
          h("thead", {}, h("tr", {}, h("th", {}, "Rule"), h("th", {}, "Location"), h("th", {}, "Why it was dropped"), h("th", {}, "Quote"))),
          h("tbody", {}, dropped.map((d) => h("tr", {},
            h("td", { class: "mono" }, d.rule_id), h("td", { class: "path" }, d.line ? `${d.path}:${d.line}` : d.path),
            h("td", {}, d.reason_text, d.detail ? h("div", { class: "muted small" }, d.detail) : null),
            h("td", { class: "mono small" }, d.quote || "")))))) : h("p", { class: "muted small" }, "No findings were dropped."),
        (r.reanchored || []).length ? [h("div", { class: "sub-title" }, "Line corrections"),
          h("ul", { class: "bullets" }, r.reanchored.map((x) => h("li", {}, `${x.rule_id} in ${x.path}: line ${x.from} → ${x.to} (matched by quoted code)`)))] : null));
  }

  function drawComment(r) {
    const saved = r.decision;
    const area = h("textarea", { rows: "16", id: "comment-text", "aria-label": "Review comment in Markdown" });
    area.value = saved ? saved.comment : r.comment;
    const select = h("select", { id: "decision", "aria-label": "Your decision" },
      DECISIONS.map(([v, label]) => h("option", { value: v }, label)));
    select.value = saved ? saved.decision : (r.verdict.suggested_decision || "comment");
    const hint = h("p", { class: "help mt-s" }, DECISION_HINT[select.value]);
    const savedNote = h("span", { class: "help" }, saved ? `Saved ${relTime(saved.created_at)} (${saved.decision.replace("_", " ")})` : "");
    select.addEventListener("change", () => { hint.textContent = DECISION_HINT[select.value]; });
    replace(commentSection,
      h("h2", { class: "section-title" }, h("span", { class: "num", "aria-hidden": "true" }, "3"), "Review comment"),
      h("section", { class: "card" },
        h("div", { class: "card-head" }, h("h3", {}, "Comment for GitHub (Markdown)"), h("span", { class: "hint" }, "Edit freely. PRAgent never posts it; copy and paste it into GitHub.")),
        h("div", { class: "card-body" }, area,
          h("div", { class: "comment-tools" },
            h("button", { class: "btn", type: "button", onclick: async () => toast((await copyText(area.value)) ? "Comment copied to clipboard" : "Copy failed; select the text and press Ctrl+C") }, "Copy comment"),
            h("button", { class: "btn ghost", type: "button", onclick: () => { area.value = r.comment; toast("Reset to the generated comment"); } }, "Reset to generated"),
            h("div", { class: "field" }, h("label", { for: "decision" }, "Your decision"), select),
            h("button", { class: "btn secondary", type: "button", onclick: async (e) => {
              const btn = e.currentTarget;
              btn.disabled = true;
              try {
                const d = await endpoints.decision(r.id, select.value, area.value);
                savedNote.textContent = `Saved ${relTime(d.created_at)} (${d.decision.replace("_", " ")}), stored locally only`;
                toast("Decision saved locally");
              } catch (err) { toast(err.message); }
              btn.disabled = false;
            } }, "Save decision"),
            savedNote),
          hint)));
  }

  function drawReview(r) {
    state.review = r;
    if (r.summary) drawSummary(r.summary);
    drawNotices(r);
    replace(reviewBox, drawVerdict(r), drawFindings(r), h("div", { class: "mt" }, drawSuppressed(r), drawNotChecked(r), drawHowMade(r)));
    drawComment(r);
  }

  // ------------------------------------------------------------------ start
  async function start() {
    try {
      const d = await endpoints.pull(fullName, number);
      if (!ctx.alive()) return;
      state.detail = d;
      ctx.title(`#${number} ${d.pull.title}`);
      drawHeader(d);
      drawStats(d.facts);
      drawFiles(d.facts, null);
      drawCommits(d.facts.commits || []);
      if (d.active_job) { setBusy(true); poll(d.active_job.job_id); }
      else if (d.latest_review && !d.latest_review.stale) loadReview(d.latest_review.id);
      else startReview(false);
    } catch (err) {
      if (!ctx.alive()) return;
      replace(headBox, h("div", {}, h("h1", {}, `Pull request #${number}`)));
      replace(notices, errorBox(err, start));
      replace(aiBox, h("p", { class: "muted" }, "Unavailable."));
      replace(filesBox, h("div", { class: "card-body muted" }, "Unavailable."));
      replace(reviewBox, h("p", { class: "muted" }, "The rule check needs the pull request details first."));
    }
  }
  start();
}
