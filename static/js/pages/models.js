// AI models page: which models PRAgent uses, how each is doing right now, and a one-click test of all of them.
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
const PROVIDER = { nvidia: "NVIDIA", groq: "Groq", openrouter: "OpenRouter", ollama: "Ollama" };

export function renderModels(view, ctx) {
  ctx.title("AI models");
  const actions = h("div", { class: "head-actions" });
  const notices = h("div", { class: "stack" });
  const tableBox = h("div", {}, loading("Loading AI models…"));
  const suggestBox = h("div", {});
  let data = null;
  let testing = false;

  replace(view,
    h("div", { class: "page-head" },
      h("div", {},
        h("h1", {}, "AI models"),
        h("p", { class: "sub" }, "A lead model plans each review and double-checks what was found. Worker models check the rules in parallel. If a model is busy, slow or failing, PRAgent rests it and moves to the next one automatically.")),
      actions),
    h("div", { class: "explain" },
      h("div", { class: "explain-item" }, h("strong", {}, "Lead model"), h("span", {}, "Plans which rules to check, then double-checks every problem the workers report.")),
      h("div", { class: "explain-item" }, h("strong", {}, "Worker models"), h("span", { id: "workers-note" }, "Check groups of rules at the same time.")),
      h("div", { class: "explain-item" }, h("strong", {}, "Automatic failover"), h("span", {}, "Rate-limited models rest until they are free again; unavailable models are skipped for an hour."))),
    notices, tableBox, suggestBox,
    h("p", { class: "help mt" }, "To change models, edit ", h("code", {}, "pragent/llm_provider.py"), " or set ",
      h("code", {}, "LLM_MASTER"), " / ", h("code", {}, "LLM_WORKERS"), " (comma-separated ", h("code", {}, "provider:model-id"),
      ") in .env, then restart PRAgent. API keys go in .env only."));

  function drawActions() {
    const usable = data ? data.models.filter((m) => m.has_key).length : 0;
    replace(actions,
      h("button", { class: "btn secondary", type: "button", disabled: testing, onclick: load }, "Refresh"),
      h("button", { class: "btn", type: "button", disabled: testing || !usable, title: usable ? "Send each model one tiny request" : "No model has an API key yet", onclick: testAll },
        testing ? "Testing…" : "Test all models"));
  }

  function stateCell(m) {
    const [word, cls] = STATE[m.state] || [m.state, ""];
    const until = m.until ? (m.state === "cooling" ? `free again around ${m.until}` : `until ${m.until}`) : "";
    return h("td", {},
      badge(word, cls),
      until ? h("span", { class: "muted small" }, ` ${until}`) : null,
      m.reason ? h("div", { class: "small muted cell-reason" }, m.reason) : null);
  }

  function testCell(m) {
    const t = m.test;
    if (!t) return h("td", { class: "muted small" }, m.has_key ? "Not tested" : "—");
    if (t.ok) return h("td", {}, badge("Works", "ok"), h("span", { class: "muted small" }, ` ${t.seconds}s`), t.message !== "Answered." ? h("div", { class: "small muted" }, t.message) : null);
    const e = t.error || {};
    const hint = (e.hints || []).find((x) => !/Test all models/.test(x));
    return h("td", {}, badge(e.title || "Failed", "bad"),
      h("div", { class: "small cell-reason" }, e.message || t.message),
      hint ? h("div", { class: "small muted" }, hint) : null,
      e.detail ? h("details", { class: "more" }, h("summary", {}, "Detail"), h("pre", { class: "detail-pre" }, e.detail)) : null);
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
          : result.working ? "Reviews still run: PRAgent skips the models that failed. Fix or replace them below to get more capacity."
            : "No model answered, so AI review steps will fail. See the reasons in the table.")));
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
      h("p", { class: "help mb" }, "Some models were not found on your account. These are the IDs the provider lists for your key; copy one into pragent/llm_provider.py."),
      entries.map(([provider, ids]) => {
        const list = h("ul", { class: "id-list" });
        const search = h("input", { type: "search", placeholder: "Filter, e.g. qwen or llama", "aria-label": `Filter ${provider} model IDs` });
        const draw = () => {
          const q = search.value.trim().toLowerCase();
          const shown = ids.filter((id) => !q || id.toLowerCase().includes(q)).slice(0, 200);
          replace(list, shown.length ? shown.map((id) => h("li", {}, h("button", {
            class: "id-btn mono", type: "button", title: "Copy provider:model-id",
            onclick: async () => toast((await copyText(`${provider}:${id}`)) ? `Copied ${provider}:${id}` : "Copy failed"),
          }, id))) : h("li", { class: "muted small" }, ids.length ? "No match." : "The provider did not return a model list."));
        };
        search.addEventListener("input", draw);
        draw();
        return h("details", { class: "panel", open: entries.length === 1 },
          h("summary", {}, `${PROVIDER[provider] || provider} `, h("span", { class: "hint" }, `${ids.length} model IDs`)),
          h("div", { class: "panel-body" }, h("div", { class: "form-row mt" }, search), list));
      }));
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

  async function testAll() {
    testing = true;
    drawActions();
    replace(notices, alertBox("info", "Testing every model…", h("span", {}, "Each model gets one tiny request. Slow models can take up to a minute.")));
    try {
      const result = await endpoints.checkModels();
      if (!ctx.alive()) return;
      data = Object.assign({}, data, { models: result.models });
      testing = false;
      drawActions();
      drawTable(result);
      drawSuggestions(result.suggestions);
      ctx.refreshStatus();
    } catch (err) {
      testing = false;
      if (!ctx.alive()) return;
      drawActions();
      replace(notices, errorBox(err, testAll));
    }
  }

  drawActions();
  load();
}
