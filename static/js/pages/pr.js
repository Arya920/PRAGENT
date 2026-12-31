// PR page: (1) what the PR changes, (2) whether it follows RULES.yaml, (3) how the agent reviewed it, (4) your decision.
import { endpoints } from "../api.js";
import { h, replace, badge, loading, emptyState, errorBox, alertBox, relTime, fullTime, extLink, shortSha, toast, fmtNum, copyText, initials } from "../dom.js";
import { donut, stackBar, legend, barList, diffBlocks, meter } from "../charts.js";
import { feedView, duration, plural, compact } from "../feed.js";

const SEVERITIES = ["critical", "high", "medium", "low"];
const STATUS_LETTER = { added: "A", removed: "D", modified: "M", renamed: "R" };
const CATEGORY = { code: "Code", tests: "Tests", docs: "Docs", config: "Config", dependencies: "Dependencies", assets: "Assets" };
// verdict code -> [glyph, tone, sentence used when the lead model wrote no summary]
const VERDICT = {
  changes_requested: ["!", "bad", "This PR breaks at least one important rule."],
  needs_review: ["?", "warn", "Possible rule problems were found that the AI could not confirm. Please look at them."],
  comments_only: ["i", "warn", "Only minor rule problems were found."],
  clean: ["✓", "ok", "No rule problems were found in the lines this PR adds."],
  incomplete: ["…", "gray", ""],
  no_rules: ["–", "gray", ""],
};
// Rule status -> [words, colour]. "queued" only appears while a review runs.
const RULE_STATUS = {
  failed: ["Failed", "bad"], needs_review: ["Needs your check", "warn"], uncertain: ["Unsure", "warn"],
  not_checked: ["Not checked", "gray"], passed: ["Passed", "ok"], not_applicable: ["Not relevant", "light"],
  queued: ["Checking", "queued"],
};
const STATUS_ORDER = ["failed", "needs_review", "uncertain", "not_checked", "passed", "not_applicable"];
const STATUS_GLYPH = { failed: "✕", needs_review: "?", uncertain: "?", not_checked: "–", passed: "✓", not_applicable: "○" };
const QUIET = new Set(["passed", "not_applicable"]);
const SOURCE_LABEL = { check: "Automatic check", ai: "AI reviewer", "check+ai": "AI + automatic check" };
const PURPOSE_WORD = { brief: "project brief", summary: "PR summary", plan: "planning", check: "rule checks", judge: "double-check", ping: "test" };
const STEP_SHORT = { read: "Read PR", plan: "Plan", check: "Check rules", verify: "Double-check", verdict: "Verdict" };
const STEP_WORD = { done: "done", failed: "failed", skipped: "skipped", running: "running", pending: "not started" };
const STEP_GLYPH = { done: "✓", failed: "✕", skipped: "–" };
const DECISIONS = [["comment", "Comment"], ["request_changes", "Request changes"], ["approve", "Approve"]];
const DECISION_HINT = {
  comment: "On GitHub: open the PR → Files changed → Review changes, paste the comment, choose “Comment” and submit.",
  request_changes: "On GitHub: open the PR → Files changed → Review changes, paste the comment, choose “Request changes” and submit.",
  approve: "Your call, not PRAgent's: it checks written rules, not correctness. On GitHub choose “Approve” in Review changes.",
};
const NAV = [["sec-changes", "Changes"], ["sec-rules", "Rule check"], ["sec-agent", "Agent reasoning"], ["sec-decision", "Decision"]];

function purposes(map) {
  return Object.entries(map || {}).map(([k, n]) => `${PURPOSE_WORD[k] || k}${n > 1 ? ` ×${n}` : ""}`).join(", ");
}

// Read PR → Plan → Check rules → Double-check → Verdict.
function stepper(steps) {
  return h("ol", { class: "stepper" }, steps.map((s, i) => h("li", { class: `st ${s.status}`, title: s.detail ? `${s.label}: ${s.detail}` : s.label },
    h("span", { class: "st-dot", "aria-hidden": "true" }, s.status === "running" ? "" : STEP_GLYPH[s.status] || String(i + 1)),
    h("span", { class: "st-label" }, STEP_SHORT[s.name] || s.label),
    h("span", { class: "sr-only" }, ` (${STEP_WORD[s.status] || s.status})`))));
}

function skeletons(n = 3) { return Array.from({ length: n }, () => h("div", { class: "skeleton" })); }

function secHead(num, title, id, extra) {
  return h("header", { class: "sec-head" }, h("span", { class: "sec-num", "aria-hidden": "true" }, num), h("h2", { id }, title), extra || null);
}

function factsSentence(f) {
  const parts = [];
  if (f.added_files.length) parts.push(`adds ${plural(f.added_files.length, "new file")}`);
  if (f.removed_files.length) parts.push(`deletes ${plural(f.removed_files.length, "file")}`);
  if (f.modified_files.length) parts.push(`modifies ${plural(f.modified_files.length, "file")}`);
  if (f.renamed_files.length) parts.push(`renames ${plural(f.renamed_files.length, "file")}`);
  const what = parts.length ? parts.join(", ") : "changes no files";
  return `This pull request ${what}: ${plural(f.additions, "line")} added and ${plural(f.deletions, "line")} removed.`;
}

function ruleCounts(list) {
  const counts = {};
  list.forEach((e) => { counts[e.status] = (counts[e.status] || 0) + 1; });
  return counts;
}

function statusParts(counts) {
  return STATUS_ORDER.map((st) => ({ value: counts[st] || 0, cls: `c-${RULE_STATUS[st][1]}`, label: RULE_STATUS[st][0] }));
}

// Bars that shrink from "raised" to "kept".
function funnel(rows) {
  const top = Math.max(1, ...rows.map((r) => r.value));
  return h("ol", { class: "funnel" }, rows.map((r) => {
    const bar = h("span", { class: `fn-bar ${r.cls}` });
    bar.style.width = `${Math.max(4, (r.value / top) * 100)}%`;
    return h("li", {}, h("span", { class: "fn-value" }, fmtNum(r.value)), h("div", { class: "fn-main" }, h("span", { class: "fn-track" }, bar), h("span", { class: "fn-label" }, r.label)));
  }));
}

export function renderPull(view, ctx, fullName, number) {
  ctx.title(`PR #${number} · ${fullName}`);
  const state = { detail: null, review: null, jobId: null, summary: null, agentFor: null };
  const headBox = h("div", { class: "page-head" }, h("div", {}, h("h1", {}, `Pull request #${number}`), h("div", { class: "meta-row" }, loading("Loading pull request…"))));
  const nav = h("nav", { class: "jump", "aria-label": "Sections of this page" });
  const notices = h("div", { class: "stack" });
  const aiTag = h("span", { class: "sec-extra" });
  const aiBox = h("div", { class: "sum-main" }, skeletons(4));
  const footBox = h("aside", { class: "sum-side", "aria-label": "Size of the change" }, skeletons(3));
  const attentionBox = h("div", {});
  const filesHint = h("span", { class: "hint" });
  const filesBox = h("div", {}, loading("Loading changed files…"));
  const commitsHint = h("span", { class: "hint" });
  const commitsBox = h("div", { class: "panel-body" });
  const reviewBox = h("div", {}, loading("Preparing the rule check…"));
  const agentSection = h("div", {});
  const commentSection = h("div", {});

  replace(view,
    h("nav", { class: "crumbs", "aria-label": "Breadcrumb" },
      h("a", { href: "#/" }, "Repositories"), h("span", { class: "sep" }, "/"),
      h("a", { href: `#/repo/${fullName}` }, fullName), h("span", { class: "sep" }, "/"), h("span", {}, `PR #${number}`)),
    headBox, nav, notices,
    h("section", { class: "sec", id: "sec-changes", "aria-labelledby": "sec-changes-t" },
      secHead("01", "What this pull request changes", "sec-changes-t", aiTag),
      h("div", { class: "card sum-card" }, aiBox, footBox),
      attentionBox,
      h("section", { class: "card mt", "aria-labelledby": "files-title" },
        h("div", { class: "card-head" }, h("h3", { id: "files-title" }, "Files changed"), filesHint), filesBox),
      h("details", { class: "panel" }, h("summary", {}, "Commits ", commitsHint), commitsBox)),
    h("section", { class: "sec", id: "sec-rules", "aria-labelledby": "sec-rules-t" },
      secHead("02", "Does it follow the repository's rules?", "sec-rules-t"),
      reviewBox),
    agentSection,
    commentSection,
    h("p", { class: "disclaimer" }, "PRAgent checks the repository's written rules, not overall correctness. Code that follows every rule can still be broken, so rely on tests and CI for that. Verdicts are advisory and nothing is posted to GitHub; a human decides."));

  function drawNav() {
    replace(nav, NAV.filter(([id]) => view.querySelector(`#${id}`)).map(([id, label]) => h("button", {
      class: "jump-btn", type: "button",
      onclick: () => { const el = view.querySelector(`#${id}`); if (el) el.scrollIntoView({ behavior: "smooth", block: "start" }); },
    }, label)));
  }
  drawNav();

  // ------------------------------------------------------------------ section 1: changes
  function drawHeader(d) {
    const p = d.pull;
    const rerun = d.ai_ready === false ? null : h("button", { class: "btn secondary", type: "button", id: "rerun", title: "Start a fresh review (ignores the stored one)", onclick: () => startReview(true) }, "Run review again");
    replace(headBox,
      h("div", { class: "ph-main" },
        h("h1", {}, p.title, h("span", { class: "h1-num" }, ` #${p.number}`)),
        h("div", { class: "meta-row" },
          h("span", { class: "who" }, h("span", { class: "mini-avatar", "aria-hidden": "true" }, initials(p.author)), p.author),
          h("span", { class: "branch-flow" }, h("span", { class: "branch" }, p.head_ref), h("span", { class: "flow-arrow", "aria-label": "into" }, "→"), h("span", { class: "branch" }, p.base_ref)),
          h("span", { title: fullTime(p.created_at) }, `opened ${relTime(p.created_at)}`),
          p.draft ? badge("Draft") : null,
          (p.labels || []).map((l) => h("span", { class: "label-chip" }, l)),
          extLink(p.html_url, "Open on GitHub ↗", "ext-link"))),
      h("div", { class: "head-actions" }, rerun));
  }

  function drawFootprint(f) {
    const commits = (f.commits || []).length;
    const byStatus = [
      { value: f.added_files.length, cls: "c-ok", label: "New" },
      { value: f.modified_files.length, cls: "c-info", label: "Modified" },
      { value: f.renamed_files.length, cls: "c-brown", label: "Renamed" },
      { value: f.removed_files.length, cls: "c-bad", label: "Deleted" },
    ];
    const byType = Object.entries(f.by_category || {}).map(([k, v]) => ({ value: v, cls: `c-cat-${k}`, label: CATEGORY[k] || k }));
    replace(footBox,
      h("div", { class: "fp-lines" }, h("span", { class: "fp-add" }, `+${fmtNum(f.additions)}`), h("span", { class: "fp-del" }, `−${fmtNum(f.deletions)}`)),
      h("div", { class: "fp-cap" }, "lines added · removed"),
      stackBar([{ value: f.additions, cls: "c-ok", label: "Lines added" }, { value: f.deletions, cls: "c-bad", label: "Lines removed" }]),
      h("div", { class: "fp-counts" },
        h("div", {}, h("strong", {}, fmtNum(f.files_changed)), h("span", {}, f.files_changed === 1 ? "file" : "files")),
        h("div", {}, h("strong", {}, fmtNum(commits)), h("span", {}, commits === 1 ? "commit" : "commits"))),
      f.files_changed ? [h("div", { class: "fp-label" }, "Files by change"), stackBar(byStatus, { size: "sm" }), legend(byStatus)] : null,
      byType.length ? [h("div", { class: "fp-label" }, "Files by type"), stackBar(byType, { size: "sm" }), legend(byType)] : null);
  }

  function drawFiles(f, aiFiles) {
    filesHint.textContent = plural(f.files_changed, "file");
    if (!f.files.length) { replace(filesBox, emptyState("No changed files", "")); return; }
    replace(filesBox, h("ul", { class: "file-list" }, f.files.map((row) => {
      const cut = row.path.lastIndexOf("/");
      const note = aiFiles && aiFiles[row.path];
      return h("li", { class: "file-row" },
        h("span", { class: `fs-icon ${row.status}`, title: row.status_label }, STATUS_LETTER[row.status] || "M",
          h("span", { class: "sr-only" }, ` ${row.status_label}`)),
        h("div", { class: "file-main" },
          h("div", { class: "file-path", title: row.path }, cut >= 0 ? h("span", { class: "dir" }, row.path.slice(0, cut + 1)) : null,
            h("span", { class: "base" }, row.path.slice(cut + 1))),
          row.previous_path ? h("div", { class: "file-note" }, "renamed from ", h("span", { class: "mono" }, row.previous_path)) : null,
          note ? h("div", { class: "file-ai" }, note) : null,
          !row.has_patch && row.status !== "removed" ? h("div", { class: "file-note" }, "No text diff from GitHub (binary or very large file).") : null),
        h("span", { class: "cat-chip" }, CATEGORY[row.category] || row.category),
        h("span", { class: "file-diff" }, h("span", { class: "adds" }, `+${row.additions}`), h("span", { class: "dels" }, `−${row.deletions}`),
          diffBlocks(row.additions, row.deletions)));
    })));
  }

  function drawCommits(commits) {
    commitsHint.textContent = plural(commits.length, "commit");
    replace(commitsBox, commits.length ? h("ol", { class: "commit-line" }, commits.map((c) => h("li", {},
      h("span", { class: "cm-dot", "aria-hidden": "true" }),
      h("div", { class: "cm-main" },
        h("div", { class: "cm-msg", title: c.message }, String(c.message || "").split("\n")[0]),
        h("div", { class: "cm-meta" }, h("span", { class: "mono" }, shortSha(c.sha)), h("span", {}, c.author),
          h("span", { title: fullTime(c.date) }, relTime(c.date))))))) : h("p", { class: "muted" }, "No commits listed."));
  }

  function changeList(kind, glyph, title, items) {
    if (!items || !items.length) return null;
    return h("div", { class: `chg ${kind}` },
      h("h4", {}, h("span", { class: "chg-glyph", "aria-hidden": "true" }, glyph), title, h("span", { class: "chg-count" }, String(items.length))),
      h("ul", {}, items.map((t) => h("li", {}, t))));
  }

  function drawSummary(summary) {
    state.summary = summary;
    const facts = (state.detail && state.detail.facts) || summary.facts;
    const ai = summary.ai;
    drawFootprint(facts);
    if (!ai) {
      replace(aiTag, h("span", { class: "src-tag" }, "From GitHub data"));
      replace(aiBox, h("p", { class: "headline" }, factsSentence(facts)),
        facts.added_files.length ? h("p", { class: "plain-files" }, h("strong", {}, "New files "), h("span", { class: "mono" }, facts.added_files.join(", "))) : null,
        facts.removed_files.length ? h("p", { class: "plain-files" }, h("strong", {}, "Deleted files "), h("span", { class: "mono" }, facts.removed_files.join(", "))) : null,
        summary.note ? h("p", { class: "help mt" }, summary.note) : null);
      replace(attentionBox);
      return;
    }
    replace(aiTag, h("span", { class: "ai-tag", title: "Written by the AI from the diff; file paths are checked against the PR" }, "AI summary"));
    const cols = [changeList("k-add", "+", "Adds", ai.adds), changeList("k-remove", "−", "Removes", ai.removes),
      changeList("k-change", "~", "Changes", ai.changes)].filter(Boolean);
    replace(aiBox,
      ai.change_type ? h("span", { class: "type-chip" }, ai.change_type) : null,
      h("p", { class: "headline" }, ai.headline || "Summary"),
      ai.overview ? h("p", { class: "overview" }, ai.overview) : null,
      cols.length ? h("div", { class: "chg-grid" }, cols) : null);
    replace(attentionBox, (ai.attention || []).length ? h("div", { class: "callout warn" },
      h("span", { class: "callout-ico", "aria-hidden": "true" }, "!"),
      h("div", {}, h("strong", {}, "Worth a closer look"), h("ul", {}, ai.attention.map((t) => h("li", {}, t))))) : null);
    drawFiles(facts, ai.files);
  }

  // ------------------------------------------------------------------ section 2: review
  let run = null;   // live progress card of the job being polled; updated in place so buttons keep focus

  function progressView(jobId) {
    const title = h("strong", {});
    const detail = h("div", { class: "run-detail" });
    const clock = h("span", { class: "run-clock", title: "Time since the review started" });
    const cancel = h("button", { class: "btn secondary sm", type: "button", onclick: (e) => cancelReview(e, jobId) }, "Cancel");
    const steps = h("div", {});
    const bar = h("div", { class: "run-bar" });
    const rules = h("div", { class: "run-rules" });
    const feed = feedView({ live: true });
    const foot = h("div", { class: "run-foot" });
    const card = h("section", { class: "card run-card", "aria-busy": "true", "aria-label": "Review in progress" },
      h("div", { class: "run-head" },
        h("span", { class: "run-orb", "aria-hidden": "true" }),
        h("div", { class: "run-title", role: "status", "aria-live": "polite" }, title, detail),
        h("div", { class: "run-side" }, clock, cancel)),
      h("div", { class: "run-body" }, steps, bar, rules,
        h("div", { class: "mini-title" }, "Live reasoning", h("span", { class: "mini-hint" }, "what the agent is thinking and doing")),
        feed.el, foot));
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
          ? [meter(prog.done, prog.total, "accent", "Rule check tasks finished"), h("span", { class: "run-bar-text" }, `${prog.done} of ${plural(prog.total, "check task")} finished`)]
          : []);
        const live = Object.entries((job.partial || {}).rules || {});
        replace(rules, live.length ? h("div", { class: "pills" }, live.map(([rid, st]) => {
          const [word, cls] = RULE_STATUS[st] || [st, "gray"];
          return h("span", { class: `pill ${cls}`, title: `${rid}: ${word}` }, rid, h("span", { class: "sr-only" }, `: ${word}`));
        })) : []);
        feed.update(job.activity || [], job.steps || []);
        const used = (job.models || []).map((m) => m.model);
        replace(foot,
          h("span", {}, `${plural(t.llm_calls || 0, "AI call")}${t.cache_hits ? ` (${t.cache_hits} from cache)` : ""}`),
          h("span", {}, `${compact((t.tokens_in || 0) + (t.tokens_out || 0))} tokens`),
          used.length ? h("span", { class: "run-models", title: used.join("\n") }, used.join(" · ")) : null);
      },
    };
  }

  function setBusy(busy) {
    const btn = document.getElementById("rerun");
    if (btn) { btn.disabled = busy; btn.textContent = busy ? "Review running…" : "Run review again"; }
  }

  // No usable AI key for this user: the change facts still show; the rule check waits for a key.
  function showNoAi(message) {
    setBusy(false);
    run = null;
    replace(reviewBox, h("section", { class: "card setup-card" },
      h("span", { class: "setup-icon", "aria-hidden": "true" }, "?"),
      h("div", { class: "setup-main" },
        h("h3", {}, "AI features are not configured"),
        h("p", {}, message || "The rule check needs an AI provider key. Add one on the AI Models page; the changes above are shown without it."),
        h("p", { class: "help" }, "Your keys are used only with your permission, only for the reviews you request.")),
      h("a", { class: "btn", href: "#/models" }, "Go to AI Models")));
    if (!state.summary && state.detail) drawSummary({ facts: state.detail.facts, ai: null, note: "Add an AI key on the AI Models page to get a plain-English AI summary of this pull request." });
  }

  async function startReview(force) {
    setBusy(true);
    run = null;
    if (force) { replace(commentSection); replace(agentSection); state.agentFor = null; drawNav(); }
    replace(reviewBox, loading(force ? "Starting a fresh review…" : "Starting the review…"));
    try {
      const { job_id } = await endpoints.startReview(fullName, number, force);
      if (ctx.alive()) poll(job_id);
    } catch (err) {
      setBusy(false);
      if (!ctx.alive()) return;
      if (err.code === "ai_not_configured") showNoAi(err.message);
      else replace(reviewBox, errorBox(err, () => startReview(force)));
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
    let feed = null;
    if (activity.length) { feed = feedView({}); feed.update(activity, steps); }
    return h("section", { class: `card stop-card ${kind}`, role: kind === "bad" ? "alert" : null },
      h("div", { class: "stop-head" },
        h("span", { class: "stop-icon", "aria-hidden": "true" }, kind === "bad" ? "!" : "i"),
        h("div", { class: "stop-main" }, h("h3", {}, err.title), h("p", {}, err.message)),
        h("button", { class: "btn", type: "button", onclick: () => startReview(false) }, buttonText)),
      steps.length ? h("div", { class: "stop-steps" }, stepper(steps)) : null,
      hints.length ? h("div", { class: "stop-hints" }, h("div", { class: "mini-title" }, "What you can do"),
        h("ul", { class: "bullets" }, hints.map((x) => h("li", {}, x)))) : null,
      err.detail || feed ? h("details", { class: "more" }, h("summary", {}, feed ? "What the agent did before it stopped" : "Technical details"),
        err.detail ? h("pre", { class: "detail-pre" }, err.detail) : null,
        feed ? feed.el : null) : null);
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
    if (v.code === "incomplete") return v.ai_summary || "";
    return v.ai_summary || (VERDICT[v.base_code] || [])[2] || "";
  }

  function drawVerdict(r) {
    const v = r.verdict;
    const [glyph, tone] = VERDICT[v.code] || ["?", "gray"];
    const text = verdictText(r);
    const list = r.has_rules ? r.checklist || [] : [];
    const counts = ruleCounts(list);
    const parts = statusParts(counts);
    const relevant = list.length - (counts.not_applicable || 0);
    const chips = [];
    if (r.has_rules) {
      SEVERITIES.forEach((s) => { if (v.counts[s]) chips.push(h("span", { class: `sev-chip ${s}` }, h("b", {}, String(v.counts[s])), s)); });
      if (v.needs_review) chips.push(h("span", { class: "sev-chip check", title: "The AI reviewers were not sure about these" }, h("b", {}, String(v.needs_review)), "to check yourself"));
      if ((r.counts || {}).suppressed) chips.push(h("span", { class: "sev-chip muted", title: "Dismissed by you; listed below" }, h("b", {}, String(r.counts.suppressed)), "dismissed"));
    }
    return h("section", { class: `verdict tone-${tone}`, "aria-label": "Verdict" },
      list.length ? h("div", { class: "v-chart" },
        donut(parts, { size: 132, stroke: 12, label: `Rule results: ${v.counts_line}`,
          center: relevant ? [`${counts.passed || 0}/${relevant}`, "rules passed"] : [String(list.length), "rules"] }),
        legend(parts)) : null,
      h("div", { class: "v-main" },
        h("div", { class: "v-eyebrow" }, h("span", { class: "v-glyph", "aria-hidden": "true" }, glyph), "Verdict"),
        h("div", { class: "v-label" }, v.label),
        text ? h("p", { class: "v-sub" }, text) : null,
        v.code === "incomplete" ? h("p", { class: "v-sub" }, `Some rules could not be checked (see below). Of the rules that were checked: ${v.base_label.toLowerCase()}.`) : null,
        chips.length ? h("div", { class: "v-chips" }, chips) : null,
        h("div", { class: "v-foot" },
          r.has_rules ? h("span", {}, "Suggested decision ", h("strong", {}, v.suggested_decision_label)) : null,
          h("span", { title: fullTime(r.created_at) }, `Reviewed ${relTime(r.created_at)}`),
          h("span", {}, "at commit ", h("span", { class: "mono" }, shortSha(r.head_sha))))));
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
        h("span", { class: `sev-tag ${f.severity}` }, f.severity),
        h("span", { class: "f-rid" }, f.rule_id),
        h("span", { class: "f-loc" }, f.line ? `${f.path}:${f.line}` : f.path),
        review ? h("span", { class: "flag warn", title: "The AI reviewers were not sure about this one; please look yourself" }, "Needs your check") : null,
        f.kind === "missing" ? h("span", { class: "flag", title: "Something the rule requires is absent; shown at the line that needs it" }, "Something missing") : null,
        h("span", { class: "f-src", title: "Who found it" }, SOURCE_LABEL[f.source] || "AI reviewer")),
      h("p", { class: "f-problem" }, f.problem || f.rule_text),
      f.quote ? h("pre", { class: "quote" }, h("span", { class: "ln", "aria-label": `line ${f.line}` }, String(f.line || "")), f.quote) : null,
      f.suggestion ? h("div", { class: "f-fix" }, h("span", { class: "f-fix-label" }, "Fix"), h("span", {}, f.suggestion)) : null,
      review && f.review_note ? h("p", { class: "f-note" }, f.review_note) : null,
      h("div", { class: "f-foot" },
        h("p", { class: "f-rule" }, f.rule_text),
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
    if (!findings.length) {
      return h("div", { class: "all-clear" }, h("span", { class: "ac-ico", "aria-hidden": "true" }, "✓"),
        h("div", {}, h("strong", {}, partly ? "No problems in what was checked" : "No problems found"),
          h("p", {}, partly ? "Some rules could not be checked; see below." : "The lines this PR adds follow every rule that applies to them.")));
    }
    return h("section", { class: "block", "aria-labelledby": "problems-title" },
      h("div", { class: "block-head" },
        h("h3", { id: "problems-title" }, "Problems to fix", h("span", { class: "count" }, String(findings.length))),
        h("span", { class: "hint" }, "Only lines this PR adds are judged; each problem quotes the exact line.")),
      h("div", { class: "finding-list" }, findings.map((f) => findingCard(r, f, false))));
  }

  function drawCouldNotCheck(r) {
    const errors = r.review_errors || [];
    if (!r.has_rules || !errors.length) return null;
    return h("section", { class: "callout warn issues", "aria-labelledby": "issues-title" },
      h("span", { class: "callout-ico", "aria-hidden": "true" }, "!"),
      h("div", { class: "issues-main" },
        h("div", { class: "issues-head" }, h("strong", { id: "issues-title" }, "Couldn't check everything"),
          h("button", { class: "btn secondary sm", type: "button", onclick: () => startReview(false) }, "Run again")),
        errors.map((e) => h("div", { class: "issue" },
          h("div", { class: "issue-head" }, h("span", { class: "issue-title" }, e.title),
            (e.rules || []).map((id) => h("span", { class: "rule-chip" }, id))),
          h("p", { class: "issue-msg" }, e.message),
          (e.hints || []).length ? h("ul", { class: "issue-hints" }, e.hints.map((x) => h("li", {}, x))) : null,
          e.detail ? h("details", { class: "more" }, h("summary", {}, "Technical detail"), h("pre", { class: "detail-pre" }, e.detail)) : null))));
  }

  function ruleRow(e) {
    const [word, cls] = RULE_STATUS[e.status] || [e.status, "gray"];
    return h("li", { class: `rule-row ${cls}` },
      h("span", { class: "rr-ico", title: word, "aria-hidden": "true" }, STATUS_GLYPH[e.status] || "·"),
      h("div", { class: "rr-main" },
        h("div", { class: "rr-top" }, h("span", { class: "rr-id" }, e.rule_id), h("span", { class: `sev-dot ${e.severity}`, title: e.severity }),
          h("span", { class: "rr-text" }, e.rule), h("span", { class: "sr-only" }, `: ${word}`)),
        e.reason ? h("p", { class: "rr-reason" }, e.reason) : null),
      e.findings ? h("span", { class: "rr-count" }, plural(e.findings, "problem")) : null);
  }

  function drawChecklist(r) {
    const list = r.checklist || [];
    if (!r.has_rules || !list.length) return null;
    const groups = STATUS_ORDER.map((st) => [st, list.filter((e) => e.status === st)]).filter(([, items]) => items.length);
    return h("section", { class: "block", "aria-labelledby": "checklist-title" },
      h("div", { class: "block-head" }, h("h3", { id: "checklist-title" }, "Rule by rule", h("span", { class: "count" }, String(list.length))),
        h("span", { class: "hint" }, r.verdict.counts_line ? `${r.verdict.counts_line}` : "")),
      h("div", { class: "card rules-card" }, groups.map(([st, items]) => {
        const [word, cls] = RULE_STATUS[st];
        const head = [h("span", { class: `grp-dot ${cls}`, "aria-hidden": "true" }), word, h("span", { class: "grp-count" }, String(items.length))];
        const rows = h("ul", { class: "rule-rows" }, items.map(ruleRow));
        return QUIET.has(st)
          ? h("details", { class: "rule-group quiet" }, h("summary", { class: "grp-head" }, head, h("span", { class: "grp-more" }, "show")), rows)
          : h("div", { class: "rule-group" }, h("div", { class: "grp-head" }, head), rows);
      })));
  }

  function drawSuppressed(r) {
    const items = r.suppressed || [];
    if (!items.length) return null;
    return h("details", { class: "panel mt" }, h("summary", {}, `Dismissed by you (${items.length}) `, h("span", { class: "hint" }, "hidden from the verdict; undo to show them again")),
      h("div", { class: "panel-body" }, h("div", { class: "finding-list mt" }, items.map((f) => findingCard(r, f, true)))));
  }

  // ------------------------------------------------------------------ section 3: how the agent reviewed it
  function techDetails(r, tools) {
    const t = r.trace || {};
    const plan = r.plan || {};
    const steps = t.steps || [];
    const notes = steps.flatMap((s) => (s.notes || []).map((n) => `${s.label}: ${n}`)).concat(plan.notes || []);
    const dropped = r.dropped || [];
    const gateDrops = dropped.filter((d) => d.reason !== "judge_rejected");
    const rejected = dropped.filter((d) => d.reason === "judge_rejected");
    const dropItem = (d) => h("li", {},
      h("div", {}, h("span", { class: "rule-chip" }, d.rule_id), " ", h("span", { class: "mono small" }, d.line ? `${d.path}:${d.line}` : d.path)),
      h("div", { class: "small" }, d.reason_text, d.detail ? h("span", { class: "muted" }, ` · ${d.detail}`) : null));
    const c = r.counts || {};
    const planText = { master: "Made by the lead model", fallback: "Simple plan (the lead model was not available)" }[plan.source] || "No AI plan";
    return h("details", { class: "panel tech" },
      h("summary", {}, "Technical details ", h("span", { class: "hint" }, "plan, look-ups, dropped findings")),
      h("div", { class: "panel-body" },
        h("dl", { class: "kv mt" },
          h("dt", {}, "Plan"), h("dd", {}, planText),
          h("dt", {}, "Tasks"), h("dd", {}, (plan.tasks || []).length
            ? h("ul", { class: "task-list" }, plan.tasks.map((x) => h("li", {}, h("span", { class: "th-id" }, x.id),
              (x.rules || []).map((id) => h("span", { class: "rule-chip" }, id)), h("span", { class: "muted small" }, ` in ${(x.files || []).join(", ")}`))))
            : "None"),
          plan.retried ? [h("dt", {}, "Retried"), h("dd", {}, `${fmtNum(plan.retried.count)} unfinished task(s) on ${plan.retried.on}`)] : null,
          h("dt", {}, "Findings"), h("dd", {}, `${fmtNum(c.raw || 0)} raised (${fmtNum(c.check_raw || 0)} by automatic checks, ${fmtNum(c.ai_raw || 0)} by AI); ${fmtNum(gateDrops.length)} dropped by the evidence check; ${fmtNum(rejected.length)} rejected by the lead model on a second look; ${fmtNum((c.verified || 0) + (c.suppressed || 0))} kept.`),
          h("dt", {}, "Rules"), h("dd", {}, `RULES.yaml on ${r.pr ? r.pr.base_ref : "the base branch"} · version `, h("span", { class: "mono" }, String(r.rules_hash || "").slice(0, 12))),
          h("dt", {}, "Compared with"), h("dd", {}, "merge base ", h("span", { class: "mono" }, shortSha(r.merge_base)))),
        (r.switches || []).length ? [h("div", { class: "mini-title" }, "Model switches"), h("ul", { class: "bullets" }, r.switches.map((s) => h("li", {}, s)))] : null,
        notes.length ? [h("div", { class: "mini-title" }, "Notes"), h("ul", { class: "bullets" }, notes.map((n) => h("li", {}, n)))] : null,
        tools.length ? [h("div", { class: "mini-title" }, `Code the agents looked up (${tools.length})`),
          h("ul", { class: "tool-list" }, tools.map((x) => h("li", {},
            h("details", {}, h("summary", {}, x.task ? h("span", { class: "th-id" }, x.task) : null, h("code", { class: "ev-fn" }, x.tool), " ",
              h("span", { class: "muted small mono" }, Object.entries(x.args || {}).map(([k, v]) => `${k}=${v}`).join(", "))),
            h("pre", { class: "detail-pre" }, x.result_preview || "(no output)")))))] : null,
        gateDrops.length ? [h("div", { class: "mini-title" }, `Dropped by the evidence check (${gateDrops.length})`),
          h("ul", { class: "drop-list" }, gateDrops.map(dropItem))] : null,
        rejected.length ? [h("div", { class: "mini-title" }, `Rejected by the lead model on a second look (${rejected.length})`),
          h("ul", { class: "drop-list" }, rejected.map(dropItem))] : null,
        (r.reanchored || []).length ? [h("div", { class: "mini-title" }, "Line numbers corrected"),
          h("ul", { class: "bullets" }, r.reanchored.map((x) => h("li", {}, `${x.rule_id} in ${x.path}: line ${x.from} → ${x.to} (matched by the quoted code)`)))] : null));
  }

  function drawAgent(r) {
    const t = r.trace || {};
    const steps = t.steps || [];
    const models = (t.models || []).slice().sort((a, b) => (b.calls || 0) - (a.calls || 0));
    const tools = steps.flatMap((s) => s.tool_calls || []);
    const c = r.counts || {};
    const stats = [
      [duration(t.seconds), "total time"],
      [fmtNum(t.llm_calls || 0), t.cache_hits ? `AI calls · ${t.cache_hits} cached` : "AI calls"],
      [compact((t.tokens_in || 0) + (t.tokens_out || 0)), "tokens"],
      [fmtNum(models.length), models.length === 1 ? "model" : "models"],
      [fmtNum(tools.length), tools.length === 1 ? "code look-up" : "code look-ups"],
    ];
    const phases = steps.filter((s) => s.seconds > 0).map((s) => ({ value: s.seconds, cls: `ph-${s.name}`, label: STEP_SHORT[s.name] || s.label, text: duration(s.seconds) }));
    const kept = (c.verified || 0) + (c.suppressed || 0);
    const feed = feedView({});
    feed.update(t.activity || [], steps);
    return h("section", { class: "sec", id: "sec-agent", "aria-labelledby": "sec-agent-t" },
      secHead("03", "How the agent reviewed it", "sec-agent-t", h("span", { class: "sec-extra muted small" }, "Every step the AI took, in order")),
      h("div", { class: "card agent-card" },
        h("div", { class: "agent-stats" }, stats.map(([v, l]) => h("div", { class: "astat" }, h("strong", {}, v), h("span", {}, l)))),
        phases.length ? h("div", { class: "agent-phases" }, h("div", { class: "mini-title" }, "Where the time went"),
          stackBar(phases, { size: "lg", label: `Time per step: ${phases.map((p) => `${p.label} ${p.text}`).join(", ")}` }), legend(phases)) : null,
        h("div", { class: "mini-title" }, "Reasoning", h("span", { class: "mini-hint" }, "what it thought, looked up and concluded")),
        feed.el,
        models.length || c.raw ? h("div", { class: "agent-grid" },
          models.length ? h("div", {}, h("div", { class: "mini-title" }, "Models at work"),
            barList(models.map((m) => ({ label: m.model, value: m.calls || 0, cls: "accent",
              text: `${plural(m.calls || 0, "call")} · ${duration(m.seconds)}`,
              sub: `${purposes(m.purposes)} · ${compact((m.tokens_in || 0) + (m.tokens_out || 0))} tokens${m.cache_hits ? ` · ${m.cache_hits} cached` : ""}` })))) : null,
          c.raw ? h("div", {}, h("div", { class: "mini-title" }, "From suspicion to finding"),
            funnel([
              { value: c.raw, label: "possible problems raised", cls: "c-gray" },
              { value: Math.max(0, c.raw - (c.dropped || 0)), label: "backed by the real diff", cls: "c-warn" },
              { value: kept, label: "confirmed by the lead model", cls: "c-bad" },
            ])) : null) : null,
        techDetails(r, tools)));
  }

  // ------------------------------------------------------------------ section 4: decision
  function drawComment(r) {
    const saved = r.decision;
    const suggested = r.verdict.suggested_decision || "comment";
    let choice = saved ? saved.decision : suggested;
    const area = h("textarea", { rows: "14", id: "comment-text", "aria-label": "Review comment in Markdown" });
    area.value = saved ? saved.comment : r.comment;
    const hint = h("p", { class: "help" }, DECISION_HINT[choice]);
    const savedNote = h("span", { class: "help" }, saved ? `Saved ${relTime(saved.created_at)} (${saved.decision.replace("_", " ")})` : "");
    const options = DECISIONS.map(([v, label]) => h("button", {
      class: `seg-opt ${v}`, type: "button", role: "radio", "aria-checked": String(v === choice), tabindex: v === choice ? "0" : "-1",
      onclick: () => choose(v), onkeydown: (e) => move(e, v),
    }, label, v === suggested && r.has_rules ? h("span", { class: "seg-tag" }, "suggested") : null));
    function choose(v, focus) {
      choice = v;
      options.forEach((b, i) => {
        const on = DECISIONS[i][0] === v;
        b.setAttribute("aria-checked", String(on));
        b.tabIndex = on ? 0 : -1;
        if (on && focus) b.focus();
      });
      hint.textContent = DECISION_HINT[v];
    }
    function move(e, v) {
      const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key];
      if (!step) return;
      e.preventDefault();
      const i = DECISIONS.findIndex(([x]) => x === v);
      choose(DECISIONS[(i + step + DECISIONS.length) % DECISIONS.length][0], true);
    }
    replace(commentSection, h("section", { class: "sec", id: "sec-decision", "aria-labelledby": "sec-decision-t" },
      secHead("04", "Your decision", "sec-decision-t"),
      h("div", { class: "card decision-card" },
        h("div", { class: "dc-top" },
          h("div", { class: "segmented", role: "radiogroup", "aria-label": "Your decision" }, options),
          hint),
        h("div", { class: "editor" },
          h("div", { class: "editor-bar" },
            h("span", { class: "editor-title" }, "Comment for GitHub", h("span", { class: "muted" }, " · Markdown")),
            h("span", { class: "editor-actions" },
              h("button", { class: "btn ghost sm", type: "button", onclick: () => { area.value = r.comment; toast("Reset to the generated comment"); } }, "Reset"),
              h("button", { class: "btn secondary sm", type: "button", onclick: async () => toast((await copyText(area.value)) ? "Comment copied to clipboard" : "Copy failed; select the text and press Ctrl+C") }, "Copy"))),
          area),
        h("div", { class: "dc-foot" },
          h("span", { class: "help" }, "Edit freely. PRAgent never posts it; paste it into GitHub yourself."),
          h("span", { class: "dc-save" }, savedNote,
            h("button", { class: "btn", type: "button", onclick: async (e) => {
              const btn = e.currentTarget;
              btn.disabled = true;
              try {
                const d = await endpoints.decision(r.id, choice, area.value);
                savedNote.textContent = `Saved ${relTime(d.created_at)} (${d.decision.replace("_", " ")}), stored locally only`;
                toast("Decision saved locally");
              } catch (err) { toast(err.message); }
              btn.disabled = false;
            } }, "Save decision"))))));
  }

  function drawReview(r) {
    state.review = r;
    if (r.summary) drawSummary(r.summary);
    drawNotices(r);
    replace(reviewBox, drawVerdict(r), drawCouldNotCheck(r), drawProblems(r), drawChecklist(r), drawSuppressed(r));
    if (state.agentFor !== r.id) { replace(agentSection, drawAgent(r)); state.agentFor = r.id; }
    drawComment(r);
    drawNav();
  }

  // ------------------------------------------------------------------ start
  async function start() {
    try {
      const d = await endpoints.pull(fullName, number);
      if (!ctx.alive()) return;
      state.detail = d;
      ctx.title(`#${number} ${d.pull.title}`);
      drawHeader(d);
      drawFootprint(d.facts);
      drawFiles(d.facts, null);
      drawCommits(d.facts.commits || []);
      if (d.active_job) { setBusy(true); poll(d.active_job.job_id); }
      else if (d.latest_review && !d.latest_review.stale) loadReview(d.latest_review.id);
      else if (d.ai_ready === false) showNoAi();
      else startReview(false);
    } catch (err) {
      if (!ctx.alive()) return;
      replace(headBox, h("div", {}, h("h1", {}, `Pull request #${number}`)));
      replace(notices, errorBox(err, start));
      replace(aiBox, h("p", { class: "muted" }, "Unavailable."));
      replace(footBox);
      replace(filesBox, h("div", { class: "card-body muted" }, "Unavailable."));
      replace(reviewBox, h("p", { class: "muted" }, "The rule check needs the pull request details first."));
    }
  }
  start();
}
