// The agent's reasoning as a readable story: one block per phase (read, plan, check, double-check, verdict) and,
// inside it, one thread per rule-check task with what the model thought, looked up and concluded.
import { h, replace, fmtNum } from "./dom.js";

const PHASE = {
  "": "Getting started",
  read: "Reading the pull request",
  plan: "Planning the review",
  check: "Checking the rules",
  verify: "Double-checking the findings",
  verdict: "Verdict",
};
const RESULT_CLASS = { failed: "bad", passed: "ok", unsure: "warn", "not relevant": "light" };
const KIND_ICON = { info: "•", tool: "⌕", think: "✦", warn: "!", switch: "⇄", wait: "◷", error: "✕" };
const KIND_TAG = { think: "Thinking", tool: "Looked up", switch: "Switched model", wait: "Waiting", error: "Problem" };

export function plural(n, word) { return `${fmtNum(n)} ${word}${n === 1 ? "" : "s"}`; }

export function duration(seconds) {
  const s = Math.max(0, Math.round(Number(seconds) || 0));
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`;
}

export function compact(n) {
  const v = Number(n) || 0;
  if (v >= 1e6) return `${(v / 1e6).toFixed(1)}M`;
  if (v >= 1e4) return `${Math.round(v / 1e3)}k`;
  if (v >= 1e3) return `${(v / 1e3).toFixed(1)}k`;
  return String(v);
}

function stamp(t) {
  const s = Math.max(0, Math.round(Number(t) || 0));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

// "A failed, B passed (by groq:x, nvidia:y)." -> [{rid, word}], "groq:x, nvidia:y"
function parseResults(text) {
  let body = text.replace(/\.\s*$/, "");
  let by = "";
  const m = body.match(/^(.*?)\s*\(by (.+)\)$/);
  if (m) { body = m[1]; by = m[2]; }
  const items = body.split(/,\s+/).map((part) => {
    const mm = part.match(/^(\S+)\s+(failed|passed|unsure|not relevant)$/);
    return mm ? { rid: mm[1], word: mm[2] } : null;
  });
  return items.length && items.every(Boolean) ? { items, by } : null;
}

function resultPills(items) {
  return h("span", { class: "ev-pills" }, items.map((x) => h("span", { class: `pill ${RESULT_CLASS[x.word] || ""}` }, x.rid,
    h("span", { class: "pill-word" }, x.word))));
}

// One line of the story.
function event(a, text) {
  const kind = a.kind || "info";
  let body;
  if (kind === "tool") {
    const m = text.match(/^([\w.]+)\((.*)\)$/s);
    body = m ? [h("code", { class: "ev-fn" }, m[1]), m[2] ? h("span", { class: "ev-args" }, m[2]) : null] : h("code", {}, text);
  } else if (kind === "think") {
    body = h("q", { class: "ev-thought" }, text);
  } else {
    const verdict = text.match(/^Verdict:\s*(.+?)\.?$/);
    body = verdict ? h("strong", { class: "ev-verdict" }, verdict[1]) : text;
  }
  return h("li", { class: `ev ${kind}` },
    h("span", { class: "ev-t" }, stamp(a.t)),
    h("span", { class: "ev-ico", "aria-hidden": "true" }, KIND_ICON[kind] || "•"),
    h("div", { class: "ev-body" }, KIND_TAG[kind] ? h("span", { class: "ev-tag" }, KIND_TAG[kind]) : null, body));
}

// Task thread: header ("T1 · checking A, B in x"), its events, then the outcome.
function thread(id) {
  const status = h("span", { class: "th-status running" }, h("span", { class: "th-spin", "aria-hidden": "true" }), "working");
  const title = h("span", { class: "th-title" }, "");
  const items = h("ol", { class: "th-body" });
  const el = h("li", { class: "thread" }, h("div", { class: "th-head" }, h("span", { class: "th-id" }, id), title, status), items);
  return {
    el,
    add(a, rest) {
      const res = rest.match(/^finished:\s*(.*)$/s);
      const fail = rest.match(/^could not finish:\s*(.*)$/s);
      if (!title.textContent && a.kind === "info" && !res && !fail) {
        title.textContent = rest.replace(/\.$/, "");
        return;
      }
      if (res) {
        const parsed = parseResults(res[1]);
        replace(status, parsed ? "done" : res[1].replace(/\.$/, ""));
        status.className = "th-status done";
        items.append(h("li", { class: "ev result" }, h("span", { class: "ev-t" }, stamp(a.t)),
          h("span", { class: "ev-ico", "aria-hidden": "true" }, "→"),
          h("div", { class: "ev-body" }, h("span", { class: "ev-tag" }, "Result"),
            parsed ? [resultPills(parsed.items), parsed.by ? h("span", { class: "ev-by" }, `by ${parsed.by}`) : null] : res[1])));
        return;
      }
      if (fail) {
        replace(status, "stopped");
        status.className = "th-status failed";
        items.append(event({ ...a, kind: a.kind === "warn" ? "warn" : "error" }, `Could not finish: ${fail[1].replace(/\.$/, "")}`));
        return;
      }
      items.append(event(a, rest));
    },
    stop() {
      if (status.classList.contains("running")) { replace(status, "unfinished"); status.className = "th-status idle"; }
    },
  };
}

function render(activity, steps, live) {
  const byName = Object.fromEntries((steps || []).map((s) => [s.name, s]));
  const blocks = [];
  let block = null;
  activity.forEach((a) => {
    const step = a.step || "";
    if (!block || block.step !== step) {
      const s = byName[step];
      const running = live && s && s.status === "running";
      const meta = running ? h("span", { class: "ph-meta running" }, h("span", { class: "th-spin", "aria-hidden": "true" }), "in progress")
        : s && s.seconds != null ? h("span", { class: "ph-meta" }, duration(s.seconds)) : null;
      const list = h("ol", { class: "ph-body" });
      block = { step, list, threads: {}, el: h("section", { class: `phase ph-${step || "start"}` },
        h("div", { class: "ph-head" }, h("span", { class: "ph-dot", "aria-hidden": "true" }), h("span", { class: "ph-name" }, PHASE[step] || step), meta), list) };
      blocks.push(block);
    }
    const text = String(a.text || "");
    const plan = step === "plan" && a.kind === "think" ? text.replace(/^Plan:\s*/, "") : null;
    const task = text.match(/^(T\d+)(?::\s+|\s+(?=finished|could not finish))(.*)$/s);
    if (plan !== null) {
      block.list.append(event(a, plan));
    } else if (task) {
      let th = block.threads[task[1]];
      if (!th) { th = thread(task[1]); block.threads[task[1]] = th; block.list.append(th.el); }
      th.add(a, task[2]);
    } else {
      block.list.append(event(a, text));
    }
  });
  if (!live) blocks.forEach((b) => Object.values(b.threads).forEach((t) => t.stop()));
  return blocks.map((b) => b.el);
}

// A scrollable feed. update() re-renders only when something changed; while live it follows the newest line
// unless the reader scrolled up.
export function feedView({ live = false, empty = "No activity was recorded for this review." } = {}) {
  const scroller = h("div", { class: "feed-scroll", tabindex: "0", "aria-label": "Agent activity" });
  const el = h("div", { class: `feed${live ? " live" : ""}` }, scroller);
  let sig = "";
  let first = true;
  return {
    el,
    update(activity, steps) {
      const items = activity || [];
      const next = `${items.length}|${(steps || []).map((s) => s.status).join(",")}`;
      if (next === sig) return;
      sig = next;
      const follow = first || scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 48;
      const keep = scroller.scrollTop;
      replace(scroller, items.length ? render(items, steps, live)
        : h("p", { class: "feed-empty" }, live ? "Waiting for the agent's first step…" : empty));
      scroller.scrollTop = live && follow ? scroller.scrollHeight : keep;
      first = false;
    },
  };
}
