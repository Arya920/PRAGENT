// PR page: (1) what the PR changes, in plain English; (2) does it follow RULES.yaml; (3) your decision.
import { endpoints } from "../api.js";
import { h, replace, badge, loading, emptyState, errorBox, alertBox, relTime, fullTime, extLink, shortSha, toast, fmtNum, copyText } from "../dom.js";

const SEVERITIES = ["critical", "high", "medium", "low"];
const STATUS_CLASS = { added: "st-added", removed: "st-removed", modified: "st-modified", renamed: "st-renamed" };
const CATEGORY = { code: "Code", tests: "Tests", docs: "Docs", config: "Config", dependencies: "Dependencies", assets: "Assets" };
const VERDICT_ICON = { changes_requested: "!", needs_review: "?", comments_only: "i", clean: "✓", incomplete: "…", no_rules: "–" };
const VERDICT_TEXT = {
  changes_requested: "This PR breaks at least one important rule.",
  needs_review: "Possible rule problems were found that the AI could not confirm. Please look at them.",
  comments_only: "Only minor rule problems were found.",
  clean: "No rule problems were found in the lines this PR adds.",
};
// Rule status -> [words, pill colour]. "queued" only appears while a review runs.
const RULE_STATUS = {
  failed: ["Failed", "bad"], needs_review: ["Needs your check", "warn"], uncertain: ["Unsure", "warn"],
  not_checked: ["Not checked", "gray"], passed: ["Passed", "ok"], not_applicable: ["Not relevant", "light"],
  queued: ["Checking", "queued"],
};
const SOURCE_LABEL = { check: "Found by the automatic check", ai: "Found by AI", "check+ai": "Found by AI + automatic check" };
const PURPOSE_WORD = { brief: "project brief", summary: "PR summary", plan: "planning", check: "rule checks", judge: "double-check", ping: "test" };
const ACTIVITY_GLYPH = { info: "•", tool: "›", think: "…", warn: "!", switch: "⇄", wait: "◷", error: "✕" };
const STEP_SHORT = { read: "Read PR", plan: "Plan", check: "Check rules", verify: "Double-check", verdict: "Verdict" };
const STEP_WORD = { done: "done", failed: "failed", skipped: "skipped", running: "running", pending: "not started" };
const DECISIONS = [["comment", "Comment"], ["request_changes", "Request changes"], ["approve", "Approve"]];
const DECISION_HINT = {
  comment: "On GitHub: open the PR → Files changed → Review changes, paste the comment, choose “Comment” and submit.",
  request_changes: "On GitHub: open the PR → Files changed → Review changes, paste the comment, choose “Request changes” and submit.",
  approve: "Your call, not PRAgent's: it checks written rules, not correctness. On GitHub choose “Approve” in Review changes.",
};
const STEP_GLYPH = { done: "✓", failed: "✕", skipped: "–" };

function plural(n, word) { return `${fmtNum(n)} ${word}${n === 1 ? "" : "s"}`; }

function duration(seconds) {
  const s = Math.max(0, Math.round(Number(seconds) || 0));
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`;
}

function purposes(map) {
  return Object.entries(map || {}).map(([k, n]) => `${PURPOSE_WORD[k] || k}${n > 1 ? ` ×${n}` : ""}`).join(", ");
}

// Read PR → Plan → Check rules → Double-check → Verdict, as a row of dots.
function stepper(steps) {
  return h("ol", { class: "stepper" }, steps.map((s, i) => h("li", { class: `st ${s.status}`, title: s.detail ? `${s.label}: ${s.detail}` : s.label },
    h("span", { class: "st-dot", "aria-hidden": "true" }, s.status === "running" ? "" : STEP_GLYPH[s.status] || String(i + 1)),
    h("span", { class: "st-label" }, STEP_SHORT[s.name] || s.label),
    h("span", { class: "sr-only" }, ` (${STEP_WORD[s.status] || s.status})`))));
}

function activityList(items, extra = "") {
  return h("ol", { class: `activity ${extra}`.trim() }, items.map((a) => h("li", { class: `act ${a.kind}` },
    h("span", { class: "act-t" }, duration(a.t)),
    h("span", { class: "act-g", "aria-hidden": "true" }, ACTIVITY_GLYPH[a.kind] || "•"),
    h("span", { class: "act-text" }, a.text))));
}

// Small colour key for the rule pills that are on screen.
function legend(statuses) {
  const seen = [...new Set(statuses)].filter((st) => RULE_STATUS[st]);
  return h("span", { class: "legend" }, seen.map((st) => h("span", { class: `lg ${RULE_STATUS[st][1]}` }, RULE_STATUS[st][0])));
}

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
    const rerun = h("button", { class: "btn secondary", type: "button", id: "rerun", title: "Start a fresh review (ignores the stored one)", onclick: () => startReview(true) }, "Run review again");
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
  let run = null;   // live progress card of the job being polled; updated in place so buttons keep focus

  function progressView(jobId) {
    const title = h("strong", {});
    const detail = h("div", { class: "muted small" });
    const clock = h("span", { class: "run-clock", title: "Time since the review started" });
    const cancel = h("button", { class: "btn secondary sm", type: "button", onclick: (e) => cancelReview(e, jobId) }, "Cancel");
    const steps = h("div", {});
    const bar = h("div", { class: "run-bar" });
    const rules = h("div", { class: "run-block" });
    const acts = h("div", { class: "run-block" });
    const foot = h("div", { class: "run-foot" });
    const card = h("section", { class: "card run-card", "aria-busy": "true", "aria-label": "Review in progress" },
      h("div", { class: "run-head" },
        h("div", { class: "run-title" }, h("span", { class: "spinner", "aria-hidden": "true" }),
          h("div", { role: "status", "aria-live": "polite" }, title, detail)),
        h("div", { class: "run-side" }, clock, cancel)),
      h("div", { class: "run-body" }, steps, bar, rules, acts, foot));
    replace(reviewBox, card);
    return {
      jobId,
      card,
      update(job) {
        const t = job.totals || {};
        const current = (job.steps || []).find((s) => s.status === "running");
        const stopping = !!job.cancel_requested;
        title.textContent = job.status === "queued"
          ? `Waiting for another review to finish${job.queue_position ? ` (number ${job.queue_position} in the queue)` : ""}`
          : stopping ? "Stopping the review…" : current ? `${current.label}…` : "Starting…";
        detail.textContent = stopping ? "Letting the current AI calls finish, then stopping." : (current && current.detail) || "";
        clock.textContent = job.status === "queued" ? "" : duration(t.seconds);
        cancel.disabled = stopping;
        cancel.textContent = stopping ? "Stopping…" : "Cancel";
        replace(steps, stepper(job.steps || []));
        const prog = current && current.progress;
        replace(bar, prog && prog.total
          ? [h("progress", { max: String(prog.total), value: prog.done, "aria-label": "Rule check tasks finished" }),
            h("span", { class: "small muted" }, `${prog.done} of ${plural(prog.total, "check task")} finished`)]
          : []);
        const live = Object.entries((job.partial || {}).rules || {});
        replace(rules, live.length ? [
          h("div", { class: "sub-title" }, "Rules", legend(live.map(([, st]) => st))),
          h("div", { class: "pills" }, live.map(([rid, st]) => {
            const [word, cls] = RULE_STATUS[st] || [st, "gray"];
            return h("span", { class: `pill ${cls}`, title: `${rid}: ${word}` }, rid, h("span", { class: "sr-only" }, `: ${word}`));
          }))] : []);
        const recent = (job.activity || []).slice(-6);
        replace(acts, recent.length ? [h("div", { class: "sub-title" }, "Latest activity"), activityList(recent)] : []);
        const used = (job.models || []).map((m) => m.model);
        replace(foot,
          h("span", {}, `${plural(t.llm_calls || 0, "AI call")}${t.cache_hits ? ` (${t.cache_hits} from cache)` : ""}`),
          h("span", {}, `${fmtNum((t.tokens_in || 0) + (t.tokens_out || 0))} tokens`),
          used.length ? h("span", { class: "run-models", title: used.join("\n") }, `Models: ${used.join(", ")}`) : null);
      },
    };
  }

  function setBusy(busy) {
    const btn = document.getElementById("rerun");
    if (btn) { btn.disabled = busy; btn.textContent = busy ? "Review running…" : "Run review again"; }
  }

  async function startReview(force) {
    setBusy(true);
    run = null;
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

  async function cancelReview(event, jobId) {
    event.currentTarget.disabled = true;
    try {
      await endpoints.cancelJob(jobId);
      toast("Stopping the review…");
    } catch (err) {
      toast(err.message);
    }
  }

  async function poll(jobId) {
    state.jobId = jobId;
    let job;
    try {
      job = await endpoints.job(jobId);
      state.pollErrors = 0;
    } catch (err) {
      if (!ctx.alive()) return;
      if (err.code === "job_not_found") {
        setBusy(false);
        run = null;
        replace(reviewBox, stopCard({ title: "The review is no longer running", message: "PRAgent was restarted while this review was running.", hints: ["Press Run review to start it again."] }, "info", "Run review"));
        return;
      }
      state.pollErrors = (state.pollErrors || 0) + 1;
      if (state.pollErrors < 5) { ctx.later(() => poll(jobId), 2000); return; }   // brief network hiccup
      setBusy(false);
      run = null;
      replace(reviewBox, errorBox(err, () => { state.pollErrors = 0; setBusy(true); poll(jobId); }));
      return;
    }
    if (!ctx.alive()) return;
    if (job.partial && job.partial.summary && !state.summary) drawSummary(job.partial.summary);
    if (job.status === "done" || job.status === "failed") ctx.refreshStatus();   // the review may have found models down (or back up)
    if (job.status === "done") { run = null; loadReview(job.review_id); return; }
    if (job.status === "failed" || job.status === "cancelled") {
      run = null;
      setBusy(false);
      const cancelled = job.status === "cancelled";
      const err = job.error || { title: "The review could not finish", message: "Unknown error.", hints: [] };
      replace(reviewBox, stopCard(err, cancelled ? "info" : "bad", cancelled ? "Run review" : "Run again", job));
      if (!state.summary && state.detail) drawSummary({ facts: state.detail.facts, ai: null, note: "The AI summary is written during the review, which did not finish." });
      return;
    }
    if (!run || run.jobId !== jobId || !reviewBox.contains(run.card)) run = progressView(jobId);
    run.update(job);
    ctx.later(() => poll(jobId), 1000);
  }

  // A review that stopped (failed, cancelled, or lost on restart): what happened, what to do, one button.
  function stopCard(err, kind, buttonText, job) {
    const hints = err.hints || [];
    const activity = (job && job.activity) || [];
    const cancelled = job && job.status === "cancelled";
    const steps = ((job && job.steps) || []).map((s) => (cancelled && s.status === "failed" ? { ...s, status: "skipped" } : s));
    return h("section", { class: `card stop-card ${kind}`, role: kind === "bad" ? "alert" : null },
      h("div", { class: "stop-head" },
        h("span", { class: "stop-icon", "aria-hidden": "true" }, kind === "bad" ? "!" : "i"),
        h("div", { class: "stop-main" }, h("h3", {}, err.title), h("p", {}, err.message)),
        h("button", { class: "btn", type: "button", onclick: () => startReview(false) }, buttonText)),
      steps.length ? h("div", { class: "stop-steps" }, stepper(steps)) : null,
      hints.length ? h("div", { class: "stop-hints" }, h("div", { class: "sub-title" }, "What you can do"),
        h("ul", { class: "bullets" }, hints.map((x) => h("li", {}, x)))) : null,
      err.detail || activity.length ? h("details", { class: "more" }, h("summary", {}, "Technical details"),
        err.detail ? h("pre", { class: "detail-pre" }, err.detail) : null,
        activity.length ? activityList(activity, "scroll") : null) : null);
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
    replace(notices, items);
  }

  function verdictText(r) {
    const v = r.verdict;
    if (v.code === "no_rules") {
      return r.rules_status === "invalid"
        ? "RULES.yaml could not be read, so no rules were checked. The change summary above is still accurate."
        : "This repository has no RULES.yaml, so only the change summary is available.";
    }
    if (v.code === "incomplete") return v.ai_summary || "";   // the "Of the rules that were checked" line says the rest
    return v.ai_summary || VERDICT_TEXT[v.base_code] || "";
  }

  function drawVerdict(r) {
    const v = r.verdict;
    const text = verdictText(r);
    const chips = [];
    if (r.has_rules) {
      SEVERITIES.forEach((s) => { if (v.counts[s]) chips.push(badge(`${v.counts[s]} ${s}`, s)); });
      if (v.needs_review) chips.push(badge(`${v.needs_review} to check yourself`, "warn", "The AI reviewers were not sure about these"));
      if ((r.counts || {}).suppressed) chips.push(badge(`${r.counts.suppressed} dismissed`, "", "Dismissed by you; listed at the bottom"));
    }
    return h("section", { class: `verdict ${v.code}`, "aria-label": "Verdict" },
      h("div", { class: "v-icon", "aria-hidden": "true" }, VERDICT_ICON[v.code] || "?"),
      h("div", { class: "v-main" },
        h("div", { class: "v-label" }, v.label),
        text ? h("p", { class: "v-sub" }, text) : null,
        v.code === "incomplete" ? h("p", { class: "v-sub" }, `Some rules could not be checked (see “Couldn't check everything”). Of the rules that were checked: ${v.base_label.toLowerCase()}.`) : null,
        r.has_rules && v.counts_line ? h("p", { class: "v-line" }, `${v.counts_line}.`) : null,
        chips.length ? h("div", { class: "v-counts" }, chips) : null),
      h("div", { class: "v-side" },
        r.has_rules ? [h("span", {}, "Suggested decision"), h("strong", {}, v.suggested_decision_label)] : null,
        h("span", { title: fullTime(r.created_at) }, `Reviewed ${relTime(r.created_at)}`),
        h("span", { class: "mono" }, `at ${shortSha(r.head_sha)}`)));
  }

  function dismissControls(r, f) {
    const reason = h("input", { type: "text", placeholder: "Why? (optional), e.g. false positive", maxlength: "500", "aria-label": `Reason for dismissing ${f.rule_id} at ${f.path}` });
    const form = h("div", { class: "f-dismiss", hidden: true }, reason,
      h("button", { class: "btn sm", type: "button", onclick: (e) => act(e, () => endpoints.dismiss(r.id, f.fingerprint, reason.value), "Dismissed; it stays hidden in future reviews of this repository") }, "Dismiss"),
      h("button", { class: "btn ghost sm", type: "button", onclick: () => { form.hidden = true; open.hidden = false; open.focus(); } }, "Cancel"));
    const open = h("button", { class: "btn ghost sm", type: "button", title: "Hide this problem here and in future reviews of this repository", onclick: () => { open.hidden = true; form.hidden = false; reason.focus(); } }, "Dismiss…");
    return { open, form };
  }

  function findingCard(r, f, dismissed) {
    const review = f.status === "needs_review";
    const controls = dismissed ? null : dismissControls(r, f);
    return h("article", { class: `finding ${f.severity}${review ? " review" : ""}${dismissed ? " dismissed" : ""}` },
      h("div", { class: "f-head" },
        badge(f.severity, f.severity),
        h("span", { class: "f-loc" }, f.line ? `${f.path}:${f.line}` : f.path),
        review ? badge("Needs your check", "warn", "The AI reviewers were not sure about this one; please look yourself") : null,
        f.kind === "missing" ? badge("Something missing", "", "Something the rule requires is absent; shown at the line that needs it") : null,
        h("span", { class: "f-src", title: "Who found it" }, SOURCE_LABEL[f.source] || "AI")),
      h("p", { class: "f-problem" }, f.problem || f.rule_text),
      f.quote ? h("pre", { class: "quote" }, h("span", { class: "ln", "aria-label": `line ${f.line}` }, String(f.line || "")), f.quote) : null,
      f.suggestion ? h("p", { class: "f-fix" }, h("strong", {}, "How to fix: "), f.suggestion) : null,
      review && f.review_note ? h("p", { class: "f-note" }, f.review_note) : null,
      h("div", { class: "f-foot" },
        h("p", { class: "f-rule" }, h("span", { class: "mono" }, f.rule_id), ` · ${f.rule_text}`),
        dismissed
          ? h("span", { class: "f-actions" }, h("span", { class: "muted small" }, f.dismiss_reason ? `Dismissed: ${f.dismiss_reason}` : "Dismissed"),
            h("button", { class: "btn secondary sm", type: "button", onclick: (e) => act(e, () => endpoints.undismiss(r.id, f.fingerprint), "Restored") }, "Undo"))
          : controls.open),
      controls ? controls.form : null);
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

  function drawProblems(r) {
    if (!r.has_rules) return null;
    const findings = r.findings || [];
    const partly = r.verdict.code === "incomplete";
    return h("section", { class: "card mt", "aria-labelledby": "problems-title" },
      h("div", { class: "card-head" },
        h("h3", { id: "problems-title" }, findings.length ? `Problems found (${findings.length})` : "Problems found"),
        h("span", { class: "hint" }, "Only lines this PR adds are judged; each problem quotes the exact line.")),
      findings.length
        ? h("div", { class: "card-body" }, findings.map((f) => findingCard(r, f, false)))
        : emptyState(partly ? "No problems in what was checked" : "No problems found",
          partly ? "Some rules could not be checked; see below." : "The lines this PR adds follow every rule that applies to them."));
  }

  function drawCouldNotCheck(r) {
    const errors = r.review_errors || [];
    if (!r.has_rules || !errors.length) return null;
    return h("section", { class: "card mt issues", "aria-labelledby": "issues-title" },
      h("div", { class: "card-head" },
        h("h3", { id: "issues-title" }, "Couldn't check everything"),
        h("button", { class: "btn secondary sm", type: "button", onclick: () => startReview(false) }, "Run again")),
      h("div", { class: "card-body" }, errors.map((e) => h("div", { class: "issue" },
        h("div", { class: "issue-head" }, h("strong", {}, e.title),
          (e.rules || []).length ? h("span", { class: "issue-rules" }, e.rules.map((id) => h("span", { class: "rule-chip" }, id))) : null),
        h("p", { class: "issue-msg" }, e.message),
        (e.hints || []).length ? h("ul", { class: "issue-hints" }, e.hints.map((x) => h("li", {}, x))) : null,
        e.detail ? h("details", { class: "more" }, h("summary", {}, "Technical detail"), h("pre", { class: "detail-pre" }, e.detail)) : null))));
  }

  function drawChecklist(r) {
    const list = r.checklist || [];
    if (!r.has_rules || !list.length) return null;
    return h("section", { class: "card mt", "aria-labelledby": "checklist-title" },
      h("div", { class: "card-head" }, h("h3", { id: "checklist-title" }, "Rule by rule"), h("span", { class: "hint" }, "Problems first")),
      h("div", { class: "table-wrap" }, h("table", { class: "checklist" },
        h("thead", {}, h("tr", {}, h("th", {}, "Result"), h("th", {}, "Rule"), h("th", {}, "Why"))),
        h("tbody", {}, list.map((e) => {
          const [word, cls] = RULE_STATUS[e.status] || [e.status, "gray"];
          return h("tr", {},
            h("td", { class: "nowrap" }, h("span", { class: `pill ${cls}` }, word)),
            h("td", {}, h("div", { class: "cl-rule" }, h("span", { class: "mono" }, e.rule_id), badge(e.severity, e.severity)),
              h("div", { class: "small muted" }, e.rule)),
            h("td", { class: "small" }, e.reason || "",
              e.findings ? h("div", { class: "muted" }, plural(e.findings, "problem")) : null));
        })))));
  }

  function drawSuppressed(r) {
    const items = r.suppressed || [];
    if (!items.length) return null;
    return h("details", { class: "panel" }, h("summary", {}, `Dismissed by you (${items.length}) `, h("span", { class: "hint" }, "hidden from the verdict; undo to show them again")),
      h("div", { class: "panel-body" }, h("div", { class: "mt" }, items.map((f) => findingCard(r, f, true)))));
  }

  function drawDetails(r) {
    const t = r.trace || {};
    const models = t.models || [];
    const plan = r.plan || {};
    const steps = t.steps || [];
    const tools = steps.flatMap((s) => s.tool_calls || []);
    const notes = steps.flatMap((s) => (s.notes || []).map((n) => `${s.label}: ${n}`)).concat(plan.notes || []);
    const dropped = r.dropped || [];
    const c = r.counts || {};
    const tokens = (t.tokens_in || 0) + (t.tokens_out || 0);
    const planText = { master: "Made by the lead model", fallback: "Simple plan (the lead model was not available)" }[plan.source] || "No AI plan";
    return h("details", { class: "panel" },
      h("summary", {}, "Review details ", h("span", { class: "hint" },
        [models.length ? plural(models.length, "AI model") : "No AI", plural(t.llm_calls || 0, "AI call"), `${fmtNum(tokens)} tokens`, duration(t.seconds)].join(" · "))),
      h("div", { class: "panel-body" },
        h("dl", { class: "kv mt" },
          h("dt", {}, "Plan"), h("dd", {}, planText, plan.thought ? h("div", { class: "muted small" }, plan.thought) : null),
          h("dt", {}, "Rule checks"), h("dd", {}, (plan.tasks || []).length ? `${plural(plan.tasks.length, "task")}, run in parallel by the worker models${plan.retried ? `; ${fmtNum(plan.retried.count)} unfinished one(s) retried on ${plan.retried.on}` : ""}` : "None"),
          h("dt", {}, "Double-check"), h("dd", {}, `${fmtNum(c.raw || 0)} possible problems raised (${fmtNum(c.check_raw || 0)} by the automatic checks, ${fmtNum(c.ai_raw || 0)} by the AI). ${fmtNum(dropped.length)} dropped by the verification gate and overlaps merged, then the lead model double-checked the rest: ${fmtNum((c.verified || 0) + (c.suppressed || 0))} kept${c.suppressed ? `, ${fmtNum(c.suppressed)} of them dismissed by you` : ""}.`),
          h("dt", {}, "Rules"), h("dd", {}, `RULES.yaml on ${r.pr ? r.pr.base_ref : "the base branch"} · version ${String(r.rules_hash || "").slice(0, 12)}`),
          h("dt", {}, "Compared with"), h("dd", { class: "mono" }, `merge base ${shortSha(r.merge_base)}`)),
        models.length ? [h("div", { class: "sub-title" }, "Models used"),
          h("div", { class: "table-wrap card" }, h("table", {},
            h("thead", {}, h("tr", {}, h("th", {}, "Model"), h("th", {}, "Used for"), h("th", { class: "num" }, "Calls"), h("th", { class: "num" }, "Tokens"), h("th", { class: "num" }, "Time"))),
            h("tbody", {}, models.map((m) => h("tr", {},
              h("td", { class: "mono small" }, m.model),
              h("td", { class: "small" }, purposes(m.purposes)),
              h("td", { class: "num" }, `${m.calls}${m.cache_hits ? ` (${m.cache_hits} cached)` : ""}`),
              h("td", { class: "num" }, fmtNum((m.tokens_in || 0) + (m.tokens_out || 0))),
              h("td", { class: "num" }, duration(m.seconds)))))))] : null,
        (r.switches || []).length ? [h("div", { class: "sub-title" }, "Model switches"), h("ul", { class: "bullets" }, r.switches.map((s) => h("li", {}, s)))] : null,
        notes.length ? [h("div", { class: "sub-title" }, "Notes"), h("ul", { class: "bullets" }, notes.map((n) => h("li", {}, n)))] : null,
        h("div", { class: "sub-title" }, "Steps"),
        h("ul", { class: "step-list" }, steps.map((s) => h("li", { class: s.status },
          h("span", { class: "sl-icon", "aria-hidden": "true" }, STEP_GLYPH[s.status] || "·"),
          h("span", { class: "sl-label" }, s.label),
          h("span", { class: "sl-detail" }, s.detail || STEP_WORD[s.status] || ""),
          h("span", { class: "sl-meta" }, [s.seconds != null ? duration(s.seconds) : "", s.llm_calls ? plural(s.llm_calls, "call") : ""].filter(Boolean).join(" · "))))),
        (t.activity || []).length ? [h("div", { class: "sub-title" }, `Activity (${t.activity.length})`), activityList(t.activity, "scroll")] : null,
        tools.length ? [h("div", { class: "sub-title" }, `Code the agents looked up (${tools.length})`),
          h("ul", { class: "tool-list" }, tools.map((x) => h("li", {},
            h("details", {}, h("summary", {}, h("span", { class: "mono" }, `${x.task ? `${x.task} · ` : ""}${x.tool}`), " ",
              h("span", { class: "muted small mono" }, Object.entries(x.args || {}).map(([k, v]) => `${k}=${v}`).join(", "))),
            h("pre", { class: "detail-pre" }, x.result_preview || "(no output)")))))] : null,
        dropped.length ? [h("div", { class: "sub-title" }, `Dropped by the verification gate (${dropped.length})`),
          h("div", { class: "table-wrap card" }, h("table", {},
            h("thead", {}, h("tr", {}, h("th", {}, "Rule"), h("th", {}, "Where"), h("th", {}, "Why it was dropped"))),
            h("tbody", {}, dropped.map((d) => h("tr", {},
              h("td", { class: "mono" }, d.rule_id), h("td", { class: "path" }, d.line ? `${d.path}:${d.line}` : d.path),
              h("td", { class: "small" }, d.reason_text, d.detail ? h("div", { class: "muted" }, d.detail) : null))))))] : null,
        (r.reanchored || []).length ? [h("div", { class: "sub-title" }, "Line numbers corrected"),
          h("ul", { class: "bullets" }, r.reanchored.map((x) => h("li", {}, `${x.rule_id} in ${x.path}: line ${x.from} → ${x.to} (matched by the quoted code)`)))] : null));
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
      h("h2", { class: "section-title" }, h("span", { class: "num", "aria-hidden": "true" }, "3"), "Your decision"),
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
    replace(reviewBox, drawVerdict(r), drawProblems(r), drawCouldNotCheck(r), drawChecklist(r),
      h("div", { class: "mt" }, drawSuppressed(r), drawDetails(r)));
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
