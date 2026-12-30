// AI models page: how a review uses the models, how each is doing right now, a one-click test of all of them,
// and "Find working models", which tries what each provider offers your key and prints ready-to-paste .env lines.
import { endpoints } from "../api.js";
import { h, replace, badge, loading, errorBox, alertBox, toast, copyText } from "../dom.js";
import { donut, legend, meter } from "../charts.js";
import { plural } from "../feed.js";

// state -> [words, tone]
const STATE = {
  ready: ["Ready", "ok"],
  cooling: ["Resting", "warn"],
  unavailable: ["Unavailable", "bad"],
  failing: ["Failing", "bad"],
  no_key: ["No API key", "gray"],
  unused: ["Not in use", "gray"],
};
const ROLE = { master: "Lead", worker: "Worker" };
const PROVIDER = { freeai: "FreeAI", nvidia: "NVIDIA", groq: "Groq", openrouter: "OpenRouter", sambanova: "SambaNova", ollama: "Ollama" };
const MONO = { freeai: "Fa", nvidia: "Nv", groq: "Gq", openrouter: "Or", sambanova: "Sn", ollama: "Ol" };
const LIMIT = 45;   // seconds a model gets to start answering

// The user is already on the AI models page, so hints pointing here are left out.
const usefulHint = (e) => (e && e.hints || []).find((x) => !x.startsWith("Open AI models"));

function resultChip(r) {
  if (r.ok) return h("span", { class: `state-chip ${r.slow ? "warn" : "ok"}`, title: r.slow ? "Answers, but takes long" : "" }, r.slow ? "Slow" : "Works");
  return h("span", { class: "state-chip bad" }, (r.error && r.error.title) || "Failed");
}

function latency(seconds, ok) {
  if (seconds == null) return null;
  const tone = !ok ? "bad" : seconds > 20 ? "warn" : "ok";
  return h("div", { class: "lat" }, meter(Math.min(seconds, LIMIT), LIMIT, tone, `Answered in ${seconds}s out of ${LIMIT}s allowed`),
    h("span", { class: "lat-text" }, `${seconds}s`));
}

function monogram(provider) {
  return h("span", { class: `mono-badge pv-${provider}`, "aria-hidden": "true" }, MONO[provider] || String(provider).slice(0, 2));
}

async function copy(text, what) {
  toast((await copyText(text)) ? `Copied ${what}` : "Copy failed: select the text and copy it by hand");
}

export function renderModels(view, ctx) {
  ctx.title("AI models");
  const actions = h("div", { class: "head-actions" });
  const notices = h("div", { class: "stack" });
  const flowBox = h("div", {});
  const fleetBox = h("div", {}, loading("Loading AI models…"));
  const findBox = h("div", {});
  const suggestBox = h("div", {});
  let data = null;
  let busy = "";   // "", "test" or "find"

  replace(view,
    h("div", { class: "page-head" },
      h("div", { class: "ph-main" },
        h("h1", {}, "AI models"),
        h("p", { class: "sub" }, "One lead model plans each review and double-checks the findings; worker models check the rules in parallel. Busy, slow or failing models are rested and the next one takes over automatically.")),
      actions),
    flowBox, notices, fleetBox, findBox, suggestBox,
    h("p", { class: "help mt" }, "To change models, edit ", h("code", {}, "pragent/llm_provider.py"), " or set ",
      h("code", {}, "LLM_MASTER"), " / ", h("code", {}, "LLM_WORKERS"), " (comma-separated ", h("code", {}, "provider:model-id"),
      ") in .env, then restart PRAgent. API keys go in .env only."));

  function drawActions() {
    const usable = data ? data.models.filter((m) => m.has_key).length : 0;
    replace(actions,
      h("button", { class: "btn ghost", type: "button", disabled: !!busy, onclick: load }, "Refresh"),
      h("button", { class: "btn secondary", type: "button", disabled: !!busy, title: "Try the models each provider offers your API keys and suggest the ones that answer", onclick: findWorking },
        busy === "find" ? "Searching…" : "Find working models"),
      h("button", { class: "btn", type: "button", disabled: !!busy || !usable, title: usable ? "Send each configured model one tiny request" : "No model has an API key yet", onclick: testAll },
        busy === "test" ? "Testing…" : "Test all models"));
  }

  // Lead plans -> workers check in parallel -> lead double-checks -> verdict.
  function drawFlow() {
    const models = data.models;
    const lead = models.filter((m) => m.roles.includes("master"));
    const workers = models.filter((m) => m.roles.includes("worker"));
    const ready = (list) => list.filter((m) => m.state === "ready").length;
    const who = (list) => {
      const first = list.find((m) => m.state === "ready") || list[0];
      return first ? first.model : "none configured";
    };
    const node = (cls, step, title, text, foot) => h("li", { class: `flow-node ${cls}` },
      h("span", { class: "fn-step" }, step), h("strong", {}, title), h("span", { class: "fn-text" }, text), foot ? h("span", { class: "fn-foot", title: foot }, foot) : null);
    replace(flowBox, h("section", { class: "flow-card", "aria-label": "How a review uses the models" },
      h("ol", { class: "flow" },
        node("n-lead", "1", "Lead plans", "Groups the rules into small tasks for the changed files.", who(lead)),
        node("n-workers", "2", `Workers ×${Math.min(data.max_parallel_workers || 1, Math.max(1, workers.length))}`, "Check their tasks at the same time, reading code with tools.", `${ready(workers)} of ${plural(workers.length, "worker")} ready`),
        node("n-lead", "3", "Lead double-checks", "Rejects false alarms before anything reaches you.", who(lead)),
        node("n-verdict", "4", "Verdict", "Plain-English result plus a suggested decision.", "")),
      h("p", { class: "flow-note" }, `A model that has not started answering within ${LIMIT} seconds is skipped. Rate-limited models rest until they are free again; unavailable ones for an hour.`)));
  }

  function modelCard(m) {
    const [word, tone] = STATE[m.state] || [m.state, "gray"];
    const until = m.until ? (m.state === "cooling" ? `free around ${m.until}` : `until ${m.until}`) : "";
    const t = m.test;
    const hint = t && !t.ok ? usefulHint(t.error) : null;
    return h("article", { class: `model-card ${tone}` },
      h("header", { class: "mc-head" }, monogram(m.provider),
        h("div", { class: "mc-name" }, h("span", { class: "mc-id", title: m.model }, m.model),
          h("span", { class: "mc-prov" }, PROVIDER[m.provider] || m.provider, m.key_env ? ` · ${m.key_env}` : "")),
        h("span", { class: `status ${tone}` }, h("span", { class: "dot-live", "aria-hidden": "true" }), word)),
      h("div", { class: "mc-roles" }, m.roles.map((r) => h("span", { class: `role-chip ${r}` }, ROLE[r] || r)),
        until ? h("span", { class: "muted small" }, until) : null),
      h("div", { class: "mc-stat" },
        h("div", { class: "mc-stat-head" }, h("span", {}, "Since start"),
          h("span", {}, m.calls ? `${m.ok}/${m.calls} OK${m.avg_seconds != null ? ` · avg ${m.avg_seconds}s` : ""}` : "no calls yet")),
        meter(m.ok || 0, m.calls || 1, m.calls ? (m.failures ? "warn" : "ok") : "", m.calls ? `${m.ok} of ${m.calls} calls succeeded` : "No calls yet")),
      t ? h("div", { class: "mc-test" },
        h("div", { class: "mc-stat-head" }, h("span", {}, "Last test"), resultChip(t)),
        latency(t.seconds, t.ok),
        h("p", { class: "mc-msg" }, t.message), hint ? h("p", { class: "mc-msg muted" }, hint) : null)
        : m.reason ? h("p", { class: "mc-msg" }, m.reason) : null);
  }

  function drawFleet(result) {
    const models = data.models;
    const items = [];
    if (!models.length) {
      items.push(alertBox("warn", "No AI models configured", h("span", {}, "Add models to pragent/llm_provider.py and restart PRAgent.")));
    }
    if ((data.missing_keys || []).length) {
      items.push(alertBox("info", "Some providers have no API key",
        h("span", {}, `Add ${data.missing_keys.join(", ")} to .env and restart PRAgent to use their models. Models without a key are skipped.`)));
    }
    if (result) {
      const all = result.working === result.tested;
      items.push(alertBox(result.working ? (all ? "ok" : "warn") : "bad",
        `${result.working} of ${result.tested} models answered`,
        h("span", {}, all ? "Every model with a key works on your account."
          : result.working ? "Reviews still run: PRAgent skips the models that failed. Press Find working models to replace them."
            : "No model answered, so AI review steps will fail. The reason is shown on each model; Find working models can look for others.")));
    }
    replace(notices, items);
    if (!models.length) { replace(fleetBox); return; }
    const counts = {};
    models.forEach((m) => { const tone = m.state === "unused" ? "unused" : m.state; counts[tone] = (counts[tone] || 0) + 1; });
    const parts = [
      { value: counts.ready || 0, cls: "c-ok", label: "Ready" },
      { value: counts.cooling || 0, cls: "c-warn", label: "Resting" },
      { value: (counts.failing || 0) + (counts.unavailable || 0), cls: "c-bad", label: "Failing or unavailable" },
      { value: (counts.no_key || 0) + (counts.unused || 0), cls: "c-light", label: "No key / not in use" },
    ];
    const tested = models.filter((m) => m.test);
    const fastest = tested.filter((m) => m.test.ok).sort((a, b) => a.test.seconds - b.test.seconds)[0];
    replace(fleetBox,
      h("section", { class: "fleet-head card" },
        h("div", { class: "fleet-chart" }, donut(parts, { size: 112, stroke: 10, center: [`${counts.ready || 0}/${models.length}`, "ready"], label: `${counts.ready || 0} of ${models.length} models ready` }), legend(parts)),
        h("div", { class: "fleet-facts" },
          h("div", {}, h("strong", {}, String(models.filter((m) => m.roles.includes("master")).length)), h("span", {}, "lead models")),
          h("div", {}, h("strong", {}, String(models.filter((m) => m.roles.includes("worker")).length)), h("span", {}, "worker models")),
          h("div", {}, h("strong", {}, String(data.max_parallel_workers || 1)), h("span", {}, "in parallel")),
          h("div", {}, h("strong", {}, fastest ? `${fastest.test.seconds}s` : "–"), h("span", {}, fastest ? "fastest test" : "not tested yet")))),
      h("div", { class: "model-grid" }, models.map(modelCard)));
  }

  function drawSuggestions(suggestions) {
    const entries = Object.entries(suggestions || {});
    if (!entries.length) { replace(suggestBox); return; }
    replace(suggestBox, h("h2", { class: "section-title" }, "Model IDs your keys can use"),
      h("p", { class: "help mb" }, "Some models were not found on your account. These are chat models the provider lists for your key; click one to copy it, or press Find working models to have them tried for you."),
      entries.map(([provider, ids]) => {
        const list = h("ul", { class: "id-list" });
        const search = h("input", { type: "search", placeholder: "Filter, e.g. qwen or llama", "aria-label": `Filter ${provider} model IDs` });
        const draw = () => {
          const q = search.value.trim().toLowerCase();
          const shown = ids.filter((id) => !q || id.toLowerCase().includes(q)).slice(0, 200);
          replace(list, shown.length ? shown.map((id) => h("li", {}, h("button", {
            class: "id-btn mono", type: "button", title: "Copy provider:model-id",
            onclick: () => copy(`${provider}:${id}`, `${provider}:${id}`),
          }, id))) : h("li", { class: "muted small" }, ids.length ? "No match." : "The provider did not return a model list."));
        };
        search.addEventListener("input", draw);
        draw();
        return h("details", { class: "panel", open: entries.length === 1 },
          h("summary", {}, `${PROVIDER[provider] || provider} `, h("span", { class: "hint" }, `${ids.length} model IDs`)),
          h("div", { class: "panel-body" }, h("div", { class: "form-row mt" }, search), list));
      }));
  }

  function providerCard(p) {
    const name = PROVIDER[p.provider] || p.provider;
    const results = p.results || [];
    const working = results.filter((r) => r.ok);
    const failed = results.filter((r) => !r.ok);
    // A reason shared by several models is said once, above the list, instead of on every row.
    const groups = {};
    failed.forEach((r) => { (groups[r.code] = groups[r.code] || []).push(r); });
    const shared = new Set(Object.keys(groups).filter((code) => groups[code].length > 1));
    const body = [];
    if (p.error) {
      const hint = usefulHint(p.error);
      body.push(alertBox("bad", `Could not list ${name} models: ${p.error.title}`,
        h("span", {}, p.error.detail || p.error.message), hint ? h("span", { class: "muted" }, hint) : null));
    }
    shared.forEach((code) => {
      const group = groups[code];
      const first = group[0];
      const hint = usefulHint(first.error);
      const who = group.length === results.length ? `Every ${name} model` : `${group.length} ${name} models`;
      body.push(alertBox("bad", `${who} failed: ${(first.error && first.error.title) || "error"}`,
        h("span", {}, first.message), hint ? h("span", { class: "muted" }, hint) : null));
    });
    if (results.length) {
      body.push(h("ul", { class: "found-list" }, results.map((r) => h("li", { class: r.ok ? "ok" : "failed" },
        h("div", { class: "found-id" }, h("span", { class: "mono model-id", title: r.model }, r.model),
          r.configured ? h("span", { class: "role-chip" }, "in your list") : null),
        h("div", { class: "found-state" }, resultChip(r), r.ok ? latency(r.seconds, true) : null,
          shared.has(r.code) && !r.ok ? null : h("span", { class: "small muted" }, r.message)),
        r.ok ? h("button", { class: "btn ghost sm", type: "button", title: "Copy provider:model-id",
          onclick: () => copy(`${p.provider}:${r.model}`, `${p.provider}:${r.model}`) }, "Copy ID") : h("span", {})))));
    } else if (!p.error) {
      body.push(h("p", { class: "help mt" }, "The provider listed no chat models to try."));
    }
    return h("details", { class: "panel provider-card", open: true },
      h("summary", {}, monogram(p.provider), h("span", { class: "pc-name" }, name),
        results.length ? meter(working.length, results.length, working.length ? "ok" : "bad", `${working.length} of ${results.length} answered`) : null,
        h("span", { class: "hint" }, (results.length ? `${working.length} of ${results.length} answered` : "not tried") + (p.catalog ? ` · ${p.catalog} listed` : ""))),
      h("div", { class: "panel-body" }, body));
  }

  function drawFound(found) {
    const parts = [h("h2", { class: "section-title" }, "Models that work with your keys")];
    const providers = found.providers || [];
    if (!providers.length) {
      parts.push(alertBox("warn", "No provider has an API key",
        h("span", {}, `Add ${(found.missing_keys || []).join(", ") || "an API key"} to .env and restart PRAgent.`)));
      replace(findBox, parts);
      return;
    }
    parts.push(h("p", { class: "help mb" }, `Each provider was asked for its model list, then the most promising chat models got one tiny request: ${found.working} of ${found.tested} answered.`));
    if ((found.env_lines || []).length) {
      const text = found.env_lines.join("\n");
      parts.push(h("section", { class: "env-card" },
        h("div", { class: "env-head" },
          h("span", {}, h("span", { class: "env-dots", "aria-hidden": "true" }, h("i", {}), h("i", {}), h("i", {})), ".env"),
          h("button", { class: "btn sm", type: "button", onclick: () => copy(text, "the two lines") }, "Copy lines")),
        h("pre", { class: "env-lines" }, text),
        h("p", { class: "env-help" }, "Paste these lines into .env (replace any LLM_MASTER / LLM_WORKERS lines already there), then restart PRAgent. Faster models come first; SambaNova is kept last because its free tier allows only 20 requests a day per model.")));
    } else {
      parts.push(alertBox("bad", "No model answered", h("span", {}, "The reason is shown under each provider below.")));
    }
    parts.push(h("div", { class: "stack" }, providers.map(providerCard)));
    if ((found.missing_keys || []).length) {
      parts.push(h("p", { class: "help mt" }, `Not tried because the key is not in .env: ${found.missing_keys.join(", ")}.`));
    }
    replace(findBox, parts);
  }

  async function load() {
    try {
      data = await endpoints.models();
      if (!ctx.alive()) return;
      drawActions();
      drawFlow();
      drawFleet(null);
    } catch (err) {
      if (ctx.alive()) replace(fleetBox, errorBox(err, load));
    }
  }

  async function run(kind, call, after) {
    busy = kind;
    drawActions();
    try {
      const result = await call();
      if (!ctx.alive()) return;
      data = Object.assign({}, data, { models: result.models });
      busy = "";
      drawActions();
      drawFlow();
      after(result);
      ctx.refreshStatus();
    } catch (err) {
      busy = "";
      if (!ctx.alive()) return;
      drawActions();
      replace(notices, errorBox(err, () => run(kind, call, after)));
    }
  }

  function testAll() {
    replace(notices, alertBox("info", "Testing every model…", h("span", {}, "Each model gets one tiny request. A model that has not started answering after 40 seconds is marked as not starting.")));
    run("test", endpoints.checkModels, (result) => { drawFleet(result); drawSuggestions(result.suggestions); });
  }

  function findWorking() {
    replace(notices, alertBox("info", "Finding working models…", h("span", {}, "Each provider with a key lists its models, then up to six of them get one tiny request. This can take up to two minutes.")));
    replace(findBox);
    run("find", endpoints.discoverModels, (found) => {
      drawFleet(null);
      drawSuggestions(null);
      drawFound(found);
      findBox.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  }

  drawActions();
  load();
}
