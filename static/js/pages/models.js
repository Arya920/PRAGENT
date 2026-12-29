// AI models page: which models PRAgent uses, how each is doing right now, a one-click test of all of them,
// and "Find working models", which tries what each provider offers your key and prints ready-to-paste .env lines.
import { endpoints } from "../api.js";
import { h, replace, badge, loading, errorBox, alertBox, toast, copyText } from "../dom.js";

// state -> [words, badge colour]
const STATE = {
  ready: ["Ready", "ok"],
  cooling: ["Resting", "warn"],
  unavailable: ["Unavailable", "bad"],
  failing: ["Failing", "bad"],
  no_key: ["No API key", ""],
  unused: ["Not in use", ""],
};
const ROLE = { master: ["Lead", "brown"], worker: ["Worker", "info"] };
const PROVIDER = { freeai: "FreeAI", nvidia: "NVIDIA", groq: "Groq", openrouter: "OpenRouter", sambanova: "SambaNova", ollama: "Ollama" };

// The user is already on the AI models page, so hints pointing here are left out.
const usefulHint = (e) => (e && e.hints || []).find((x) => !x.startsWith("Open AI models"));

function resultBadge(r) {
  if (r.ok) return r.slow ? badge("Slow", "warn", "Answers, but takes long") : badge("Works", "ok");
  return badge((r.error && r.error.title) || "Failed", "bad");
}

async function copy(text, what) {
  toast((await copyText(text)) ? `Copied ${what}` : "Copy failed: select the text and copy it by hand");
}

export function renderModels(view, ctx) {
  ctx.title("AI models");
  const actions = h("div", { class: "head-actions" });
  const notices = h("div", { class: "stack" });
  const tableBox = h("div", {}, loading("Loading AI models…"));
  const findBox = h("div", {});
  const suggestBox = h("div", {});
  let data = null;
  let busy = "";   // "", "test" or "find"

  replace(view,
    h("div", { class: "page-head" },
      h("div", {},
        h("h1", {}, "AI models"),
        h("p", { class: "sub" }, "A lead model plans each review and double-checks what was found. Worker models check the rules in parallel. If a model is busy, slow or failing, PRAgent rests it and moves to the next one automatically.")),
      actions),
    h("div", { class: "explain" },
      h("div", { class: "explain-item" }, h("strong", {}, "Lead model"), h("span", {}, "Plans which rules to check, then double-checks every problem the workers report.")),
      h("div", { class: "explain-item" }, h("strong", {}, "Worker models"), h("span", { id: "workers-note" }, "Check groups of rules at the same time.")),
      h("div", { class: "explain-item" }, h("strong", {}, "Automatic failover"), h("span", {}, "A model that does not start answering within 45 seconds is skipped. Rate-limited models rest until they are free again; unavailable ones for an hour."))),
    notices, tableBox, findBox, suggestBox,
    h("p", { class: "help mt" }, "To change models, edit ", h("code", {}, "pragent/llm_provider.py"), " or set ",
      h("code", {}, "LLM_MASTER"), " / ", h("code", {}, "LLM_WORKERS"), " (comma-separated ", h("code", {}, "provider:model-id"),
      ") in .env, then restart PRAgent. API keys go in .env only."));

  function drawActions() {
    const usable = data ? data.models.filter((m) => m.has_key).length : 0;
    replace(actions,
      h("button", { class: "btn secondary", type: "button", disabled: !!busy, onclick: load }, "Refresh"),
      h("button", { class: "btn secondary", type: "button", disabled: !!busy, title: "Try the models each provider offers your API keys and suggest the ones that answer", onclick: findWorking },
        busy === "find" ? "Searching…" : "Find working models"),
      h("button", { class: "btn", type: "button", disabled: !!busy || !usable, title: usable ? "Send each configured model one tiny request" : "No model has an API key yet", onclick: testAll },
        busy === "test" ? "Testing…" : "Test all models"));
  }

  function stateCell(m) {
    const [word, cls] = STATE[m.state] || [m.state, ""];
    const until = m.until ? (m.state === "cooling" ? `free again around ${m.until}` : `until ${m.until}`) : "";
    return h("td", {},
      badge(word, cls),
      until ? h("span", { class: "muted small" }, ` ${until}`) : null,
      m.reason && !m.test ? h("div", { class: "small muted cell-reason" }, m.reason) : null);
  }

  function testCell(m) {
    const t = m.test;
    if (!t) return h("td", { class: "muted small" }, m.has_key ? "Not tested" : "—");
    const hint = t.ok ? null : usefulHint(t.error);
    return h("td", {}, resultBadge(t),
      h("div", { class: `small cell-reason${t.ok ? " muted" : ""}` }, t.message),
      hint ? h("div", { class: "small muted cell-reason" }, hint) : null);
  }

  function usage(m) {
    if (!m.calls) return "—";
    const avg = m.avg_seconds != null ? ` · avg ${m.avg_seconds}s` : "";
    return `${m.ok} of ${m.calls} OK${avg}`;
  }

  function drawTable(result) {
    const models = data.models;
    const workersNote = document.getElementById("workers-note");
    if (workersNote) workersNote.textContent = `Check groups of rules at the same time (up to ${data.max_parallel_workers} at once).`;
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
            : "No model answered, so AI review steps will fail. The reason is shown next to each model; Find working models can look for others.")));
    }
    replace(notices, items);
    if (!models.length) { replace(tableBox); return; }
    replace(tableBox, h("section", { class: "card" },
      h("div", { class: "table-wrap" }, h("table", { class: "models-table" },
        h("thead", {}, h("tr", {}, h("th", {}, "Model"), h("th", {}, "Role"), h("th", {}, "Status"), h("th", {}, "Since start"), h("th", {}, "Test"))),
        h("tbody", {}, models.map((m) => h("tr", {},
          h("td", {}, h("div", { class: "mono model-id" }, m.model), h("div", { class: "small muted" }, PROVIDER[m.provider] || m.provider, m.key_env ? ` · ${m.key_env}` : "")),
          h("td", { class: "nowrap" }, m.roles.map((r) => badge((ROLE[r] || [r])[0], (ROLE[r] || ["", ""])[1]))),
          stateCell(m),
          h("td", { class: "small nowrap" }, usage(m)),
          testCell(m))))))));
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

  function providerPanel(p) {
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
      body.push(h("ul", { class: "found-list" }, results.map((r) => h("li", { class: r.ok ? "" : "failed" },
        h("div", { class: "found-id" },
          h("span", { class: "mono model-id" }, r.model),
          r.configured ? badge("In your list", "brown") : null),
        h("div", { class: "found-state" }, resultBadge(r),
          shared.has(r.code) && !r.ok ? null : h("span", { class: "small muted" }, r.message)),
        r.ok ? h("button", { class: "btn ghost sm", type: "button", title: "Copy provider:model-id",
          onclick: () => copy(`${p.provider}:${r.model}`, `${p.provider}:${r.model}`) }, "Copy ID") : h("span", {})))));
    } else if (!p.error) {
      body.push(h("p", { class: "help mt" }, "The provider listed no chat models to try."));
    }
    const summary = results.length ? `${working.length} of ${results.length} answered` : "not tried";
    return h("details", { class: "panel", open: true },
      h("summary", {}, name, h("span", { class: "hint" }, summary + (p.catalog ? ` · ${p.catalog} models listed` : ""))),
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
      parts.push(h("section", { class: "card env-card" },
        h("div", { class: "env-head" },
          h("strong", {}, "Use the models that answered"),
          h("button", { class: "btn sm", type: "button", onclick: () => copy(text, "the two lines") }, "Copy lines")),
        h("pre", { class: "env-lines" }, text),
        h("p", { class: "help" }, "Paste these lines into .env (replace any LLM_MASTER / LLM_WORKERS lines already there), then restart PRAgent. Faster models come first; SambaNova is kept last because its free tier allows only 20 requests a day per model.")));
    } else {
      parts.push(alertBox("bad", "No model answered", h("span", {}, "The reason is shown under each provider below.")));
    }
    providers.forEach((p) => parts.push(providerPanel(p)));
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
      drawTable(null);
    } catch (err) {
      if (ctx.alive()) replace(tableBox, errorBox(err, load));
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
    run("test", endpoints.checkModels, (result) => { drawTable(result); drawSuggestions(result.suggestions); });
  }

  function findWorking() {
    replace(notices, alertBox("info", "Finding working models…", h("span", {}, "Each provider with a key lists its models, then up to six of them get one tiny request. This can take up to two minutes.")));
    replace(findBox);
    run("find", endpoints.discoverModels, (found) => {
      drawTable(null);
      drawSuggestions(null);
      drawFound(found);
      findBox.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  }

  drawActions();
  load();
}
