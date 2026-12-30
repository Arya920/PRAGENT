// AI models page: the user's own AI provider keys (add, validate, save or use for this session, authorize,
// remove), then how a review uses the models, how each is doing, a one-click test, and "Find working models".
import { endpoints } from "../api.js";
import { h, replace, loading, errorBox, alertBox, toast, copyText, relTime, httpsLink, storageChoice } from "../dom.js";
import { donut, legend, meter } from "../charts.js";
import { plural } from "../feed.js";

// state -> [words, tone]
const STATE = {
  ready: ["Ready", "ok"],
  cooling: ["Resting", "warn"],
  unavailable: ["Unavailable", "bad"],
  failing: ["Failing", "bad"],
  no_key: ["No key", "gray"],
  key_attention: ["Key needs attention", "warn"],
  unused: ["Not in use", "gray"],
};
const IDLE = new Set(["no_key", "key_attention", "unused"]);
const ROLE = { master: "Lead", worker: "Worker" };
const PROVIDER = { freeai: "FreeAI", nvidia: "NVIDIA", groq: "Groq", openrouter: "OpenRouter", sambanova: "SambaNova", ollama: "Ollama" };
const MONO = { freeai: "Fa", nvidia: "Nv", groq: "Gq", openrouter: "Or", sambanova: "Sn", ollama: "Ol" };
// key status -> [words, chip tone]
const KEY_STATE = {
  none: ["Not configured", "none"],
  paused: ["Paused", "none"],
  valid: ["Connected", "ok"],
  unverified: ["Not verified", "warn"],
  invalid: ["Rejected", "bad"],
  unchecked: ["Not checked", "none"],
};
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

function keyState(key) {
  if (!key) return "none";
  if (!key.authorized) return "paused";
  return KEY_STATE[key.status] ? key.status : "unchecked";
}

function checkResult(result) {
  const kind = result.status === "valid" ? "ok" : result.status === "invalid" ? "bad" : "warn";
  const title = result.status === "valid" ? "The key works" : result.status === "invalid" ? "The provider rejected this key" : "The key could not be confirmed";
  return alertBox(kind, title, h("span", { text: result.message || "" }));
}

export function renderModels(view, ctx) {
  ctx.title("AI models");
  const actions = h("div", { class: "head-actions" });
  const keysBox = h("div", {}, loading("Loading your AI keys…"));
  const notices = h("div", { class: "stack" });
  const flowBox = h("div", {});
  const fleetBox = h("div", {}, loading("Loading AI models…"));
  const findBox = h("div", {});
  const suggestBox = h("div", {});
  let data = null;      // GET /models
  let keys = null;      // GET /ai/providers
  let busy = "";        // "", "test" or "find"
  const editing = new Set();   // providers whose card shows the "replace key" form

  replace(view,
    h("div", { class: "page-head" },
      h("div", { class: "ph-main" },
        h("h1", {}, "AI models"),
        h("p", { class: "sub" }, "Add your own API key to turn on AI reviews. One lead model plans each review and double-checks the findings; worker models check the rules in parallel.")),
      actions),
    keysBox,
    h("h2", { class: "section-title models-title" }, "How reviews use the models"),
    flowBox, notices, fleetBox, findBox, suggestBox,
    h("p", { class: "help mt" }, "The list of models is chosen by whoever runs this PRAgent server (",
      h("code", {}, "pragent/llm_provider.py"), ", or ", h("code", {}, "LLM_MASTER"), " / ", h("code", {}, "LLM_WORKERS"),
      " in its configuration). API keys are never part of the server configuration: each person adds their own above."));

  function drawActions() {
    const live = data ? data.models.filter((m) => !IDLE.has(m.state)).length : 0;
    const keyed = keys ? keys.providers.some((p) => p.needs_key && p.usable) : false;
    replace(actions,
      h("button", { class: "btn ghost", type: "button", disabled: !!busy, onclick: loadAll }, "Refresh"),
      h("button", { class: "btn secondary", type: "button", disabled: !!busy || !keyed, title: keyed ? "Try the models each provider offers your key and suggest the ones that answer" : "Add an AI key first", onclick: findWorking },
        busy === "find" ? "Searching…" : "Find working models"),
      h("button", { class: "btn", type: "button", disabled: !!busy || !live, title: live ? "Send each of your models one tiny request" : "Add an AI key first", onclick: testAll },
        busy === "test" ? "Testing…" : "Test all models"));
  }

  // ------------------------------------------------------------------ your AI keys
  function drawKeys() {
    const setup = keys.ai_setup;
    const cards = keys.providers.filter((p) => p.needs_key);
    const ready = setup.ready;
    const attention = setup.attention || [];
    const feature = (on, title, note) => h("li", { class: on ? "on" : "off" },
      h("span", { class: "wk-mark", "aria-hidden": "true" }, on ? "✓" : "–"),
      h("span", { class: "wk-text" }, h("strong", {}, title), h("span", {}, note)));
    const headline = !setup.enabled ? "AI features are turned off on this server"
      : ready ? "AI features are on" : attention.length ? "Your AI key needs attention" : "AI features are not configured";
    const detail = !setup.enabled ? "Whoever runs PRAgent has switched AI off. Pull requests and their changes can still be browsed."
      : ready ? `Reviews run with your ${setup.usable_providers.map((p) => PROVIDER[p] || p).join(" and ")} key${setup.usable_providers.length === 1 ? "" : "s"}, only when you ask for them.`
        : attention.length ? `${attention.map((a) => a.name).join(" and ")} rejected your key. Replace it below to turn AI features back on.`
          : setup.requirement;
    replace(keysBox, h("section", { class: "keys", "aria-labelledby": "keys-title" },
      h("div", { class: `ready-card ${ready ? "on" : "off"}` },
        h("div", { class: "ready-main" },
          h("span", { class: "ready-orb", "aria-hidden": "true" }),
          h("div", {},
            h("div", { class: "eyebrow", id: "keys-title" }, "Your AI keys"),
            h("h2", {}, headline),
            h("p", {}, detail))),
        h("ul", { class: "works-list", "aria-label": "What works now" },
          feature(true, "Repositories and pull requests", "Browse PRs, file changes and RULES.yaml with your GitHub token"),
          feature(setup.features.pr_review, "AI pull request review", setup.features.pr_review ? "Plain-English summary and rule check" : "Needs an AI key"),
          feature(setup.features.repo_summary, "AI repository summary", setup.features.repo_summary ? "Short summary on each repository page" : "Needs an AI key"))),
      h("div", { class: "key-grid" }, cards.map((p) => keyCard(p, setup))),
      h("p", { class: "keys-note" }, h("span", { "aria-hidden": "true" }, "🔒"),
        h("span", {}, "Keys are checked with the provider, never shown again after you add them, and used only for the AI features you request. Saved keys are encrypted on the server; session-only keys are forgotten when you sign out or your session ends."))));
  }

  function keyCard(p, setup) {
    const key = p.key;
    const st = keyState(key);
    const [word, tone] = KEY_STATE[st];
    const roles = [...new Set(p.models.flatMap((m) => m.roles))].map((r) => ROLE[r] || r);
    const showForm = !key || editing.has(p.provider);
    const result = h("div", { class: "kc-result", role: "status", "aria-live": "polite" });
    const signup = httpsLink(p.signup_url, `Get a ${p.name} key ↗`, "kc-signup");
    const card = h("article", { class: `key-card ${key ? `has-key ${tone}` : ""}${p.recommended ? " recommended" : ""}`, "aria-label": `${p.name} key`, dataset: { provider: p.provider } });

    const head = h("header", { class: "kc-head" }, monogram(p.provider),
      h("div", { class: "kc-name" },
        h("div", { class: "kc-title" }, h("strong", {}, p.name), h("span", { class: `state-chip ${tone}` }, word)),
        h("span", { class: "kc-sub" }, p.recommended ? h("span", { class: "kc-tag rec" }, "Recommended") : h("span", { class: "kc-tag" }, "Optional"),
          roles.length ? h("span", { class: "kc-roles" }, `${roles.join(" + ")} · ${plural(p.models.length, "model")}`) : null)));
    const desc = p.description ? h("p", { class: "kc-desc" }, p.description) : null;

    if (!showForm) {
      const allow = h("input", { type: "checkbox", checked: key.authorized });
      allow.addEventListener("change", async () => {
        allow.disabled = true;
        try {
          keys = await endpoints.authorizeKey(p.provider, allow.checked);
          toast(allow.checked ? `${p.name} key turned on` : `${p.name} key paused`);
          afterChange();
        } catch (err) {
          allow.checked = !allow.checked;
          allow.disabled = false;
          replace(result, alertBox("bad", null, h("span", { text: err.message })));
        }
      });
      const recheck = h("button", { class: "btn ghost sm", type: "button", onclick: async () => {
        recheck.disabled = true;
        recheck.textContent = "Checking…";
        try {
          const out = await endpoints.validateKey(p.provider);
          keys = { providers: out.providers, ai_setup: out.ai_setup };
          afterChange(p.provider, checkResult(out.result));
        } catch (err) {
          recheck.disabled = false;
          recheck.textContent = "Check again";
          const box = alertBox("bad", null, h("span", { text: err.message }));
          if (err.code === "credential_unreadable") { editing.add(p.provider); drawKeys(); showResult(p.provider, box); }
          else replace(result, box);
        }
      } }, "Check again");
      const remove = h("button", { class: "btn ghost sm danger-text", type: "button", onclick: async () => {
        if (!confirm(`Remove your ${p.name} key?${key.stored === "saved" ? " It is deleted from the server." : ""}`)) return;
        remove.disabled = true;
        try {
          keys = await endpoints.removeKey(p.provider);
          editing.delete(p.provider);
          toast(`${p.name} key removed`);
          afterChange();
        } catch (err) {
          remove.disabled = false;
          replace(result, alertBox("bad", null, h("span", { text: err.message })));
        }
      } }, "Remove");
      replace(card, head, desc,
        h("div", { class: "kc-key" },
          h("span", { class: "kc-mask mono" }, key.hint),
          h("span", { class: "kc-store" }, key.stored === "saved" ? "Saved, encrypted" : "This session only",
            key.checked_at ? ` · checked ${relTime(key.checked_at)}` : "")),
        key.status !== "valid" && key.status_message ? h("p", { class: `kc-msg ${tone}` }, key.status_message) : null,
        h("label", { class: "check kc-allow" }, allow, h("span", {}, "Allow PRAgent to use this key for the AI features I request")),
        result,
        h("div", { class: "kc-actions" },
          h("button", { class: "btn secondary sm", type: "button", onclick: () => { editing.add(p.provider); drawKeys(); focusCard(p.provider); } }, "Replace key"),
          recheck, h("span", { class: "grow" }), remove));
      return card;
    }

    const input = h("input", { type: "password", autocomplete: "off", spellcheck: "false", placeholder: `Paste your ${p.name} API key`, "aria-label": `${p.name} API key` });
    const reveal = h("button", { class: "reveal", type: "button", "aria-label": "Show key", "aria-pressed": "false", onclick: () => {
      const show = input.type === "password";
      input.type = show ? "text" : "password";
      reveal.textContent = show ? "Hide" : "Show";
      reveal.setAttribute("aria-pressed", String(show));
      reveal.setAttribute("aria-label", show ? "Hide key" : "Show key");
    } }, "Show");
    const allow = h("input", { type: "checkbox" });
    const choice = storageChoice(`store-${p.provider}`, {
      legend: "Remember this key?",
      saveLabel: "Save, encrypted", saveHelp: "",
      sessionLabel: "This session only", sessionHelp: "",
      saveDisabled: !setup.vault_available, disabledNote: "unavailable on this server",
      compact: true,
    });
    const validate = h("button", { class: "btn secondary sm", type: "button", onclick: async () => {
      const value = input.value.trim();
      if (!value) { replace(result, alertBox("warn", null, h("span", {}, "Paste the key first."))); input.focus(); return; }
      validate.disabled = true;
      validate.textContent = "Validating…";
      try {
        replace(result, checkResult(await endpoints.validateKey(p.provider, value)));
      } catch (err) {
        replace(result, alertBox("bad", null, h("span", { text: err.message })));
      }
      validate.disabled = false;
      validate.textContent = "Validate";
    } }, "Validate");
    const save = h("button", { class: "btn sm", type: "button", onclick: async () => {
      const value = input.value.trim();
      const keep = choice.value();
      if (!value) { replace(result, alertBox("warn", null, h("span", {}, "Paste the key first."))); input.focus(); return; }
      if (!allow.checked) { replace(result, alertBox("warn", null, h("span", {}, "Tick the box to allow PRAgent to use this key."))); allow.focus(); return; }
      if (keep === null) { replace(result, alertBox("warn", null, h("span", {}, "Choose whether to save the key or use it for this session only."))); choice.focus(); return; }
      save.disabled = true;
      validate.disabled = true;
      save.textContent = "Checking and saving…";
      try {
        const out = await endpoints.saveKey(p.provider, value, keep, true);
        input.value = "";
        keys = { providers: out.providers, ai_setup: out.ai_setup };
        editing.delete(p.provider);
        toast(keep ? `${p.name} key saved, encrypted` : `${p.name} key added for this session`);
        afterChange(p.provider, checkResult(out.result));
      } catch (err) {
        save.disabled = false;
        validate.disabled = false;
        save.textContent = key ? "Update key" : "Save key";
        replace(result, alertBox("bad", err.code === "key_invalid" ? "The provider rejected this key" : null, h("span", { text: err.message })));
      }
    } }, key ? "Update key" : "Save key");
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); save.click(); } });

    replace(card, head, desc,
      key ? h("p", { class: "kc-msg" }, `Replacing the key ending ${key.hint.replace(/^•+/, "")}.`) : null,
      h("div", { class: "secret-input" }, input, reveal),
      h("label", { class: "check kc-allow" }, allow, h("span", {}, "I authorize PRAgent to use this API key for the AI features I request")),
      choice.el,
      result,
      h("div", { class: "kc-actions" },
        signup, h("span", { class: "grow" }),
        key ? h("button", { class: "btn ghost sm", type: "button", onclick: () => { editing.delete(p.provider); drawKeys(); } }, "Cancel") : null,
        validate, save));
    return card;
  }

  function cardOf(provider) {
    return [...keysBox.querySelectorAll(".key-card")].find((c) => c.dataset.provider === provider) || null;
  }

  function focusCard(provider) {
    const input = cardOf(provider)?.querySelector("input[type=password]");
    if (input) input.focus();
  }

  function showResult(provider, node) {
    const box = cardOf(provider)?.querySelector(".kc-result");
    if (box) replace(box, node);
  }

  // A key changed: redraw the cards (optionally with a result under one card), then reload the model list.
  function afterChange(provider, message) {
    drawKeys();
    if (provider && message) showResult(provider, message);
    drawActions();
    ctx.refreshStatus();
    loadModels();
  }

  // ------------------------------------------------------------------ how a review uses the models
  // Lead plans -> workers check in parallel -> lead double-checks -> verdict.
  function drawFlow() {
    const models = data.models;
    const lead = models.filter((m) => m.roles.includes("master"));
    const workers = models.filter((m) => m.roles.includes("worker"));
    const ready = (list) => list.filter((m) => m.state === "ready").length;
    const who = (list) => {
      const first = list.find((m) => m.state === "ready") || list.find((m) => !IDLE.has(m.state)) || list[0];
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
    return h("article", { class: `model-card ${IDLE.has(m.state) ? "gray" : tone}` },
      h("header", { class: "mc-head" }, monogram(m.provider),
        h("div", { class: "mc-name" }, h("span", { class: "mc-id", title: m.model }, m.model),
          h("span", { class: "mc-prov" }, m.provider_name || PROVIDER[m.provider] || m.provider)),
        h("span", { class: `status ${tone}` }, h("span", { class: "dot-live", "aria-hidden": "true" }), word)),
      h("div", { class: "mc-roles" }, m.roles.map((r) => h("span", { class: `role-chip ${r}` }, ROLE[r] || r)),
        until ? h("span", { class: "muted small" }, until) : null),
      IDLE.has(m.state) ? null : h("div", { class: "mc-stat" },
        h("div", { class: "mc-stat-head" }, h("span", {}, "This session"),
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
      items.push(alertBox("warn", "No AI models configured", h("span", {}, "This server lists no AI models. Whoever runs PRAgent can add them in pragent/llm_provider.py.")));
    }
    const missing = data.missing_providers || [];
    if (missing.length && data.ready) {
      items.push(alertBox("info", null,
        h("span", {}, `Models from ${missing.map((p) => p.name).join(", ")} are skipped because you have not added a working key for ${missing.length === 1 ? "it" : "them"}. Reviews run with the others.`)));
    }
    if (result) {
      const all = result.working === result.tested;
      items.push(alertBox(result.working ? (all ? "ok" : "warn") : "bad",
        `${result.working} of ${result.tested} models answered`,
        h("span", {}, all ? "Every model you have a key for works."
          : result.working ? "Reviews still run: PRAgent skips the models that failed. Press Find working models to see which others answer."
            : "No model answered, so AI review steps will fail. The reason is shown on each model; Find working models can look for others.")));
    }
    replace(notices, items);
    if (!models.length) { replace(fleetBox); return; }
    const counts = {};
    models.forEach((m) => { counts[m.state] = (counts[m.state] || 0) + 1; });
    const parts = [
      { value: counts.ready || 0, cls: "c-ok", label: "Ready" },
      { value: counts.cooling || 0, cls: "c-warn", label: "Resting" },
      { value: (counts.failing || 0) + (counts.unavailable || 0), cls: "c-bad", label: "Failing or unavailable" },
      { value: (counts.no_key || 0) + (counts.key_attention || 0) + (counts.unused || 0), cls: "c-light", label: "No key / not in use" },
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
    const name = p.name || PROVIDER[p.provider] || p.provider;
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
          r.configured ? h("span", { class: "role-chip" }, "in the lineup") : null),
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
      parts.push(alertBox("warn", "No provider to try", h("span", {}, "Add a working AI key under Your AI keys first.")));
      replace(findBox, parts);
      return;
    }
    parts.push(h("p", { class: "help mb" }, `Each provider was asked for its model list, then the most promising chat models got one tiny request: ${found.working} of ${found.tested} answered.`));
    if ((found.env_lines || []).length) {
      const text = found.env_lines.join("\n");
      parts.push(h("section", { class: "env-card" },
        h("div", { class: "env-head" },
          h("span", {}, h("span", { class: "env-dots", "aria-hidden": "true" }, h("i", {}), h("i", {}), h("i", {})), "server settings"),
          h("button", { class: "btn sm", type: "button", onclick: () => copy(text, "the two lines") }, "Copy lines")),
        h("pre", { class: "env-lines" }, text),
        h("p", { class: "env-help" }, "For whoever runs this PRAgent server: these lines choose which models everyone's reviews use (they contain model names only, never keys). Put them in the server configuration in place of any LLM_MASTER / LLM_WORKERS lines and restart PRAgent. Faster models come first; SambaNova is kept last because its free tier allows only 20 requests a day per model.")));
    } else {
      parts.push(alertBox("bad", "No model answered", h("span", {}, "The reason is shown under each provider below.")));
    }
    parts.push(h("div", { class: "stack" }, providers.map(providerCard)));
    if ((found.missing_providers || []).length) {
      parts.push(h("p", { class: "help mt" }, `Not tried because you have no working key for: ${found.missing_providers.map((p) => p.name).join(", ")}.`));
    }
    replace(findBox, parts);
  }

  // ------------------------------------------------------------------ loading and actions
  async function loadKeys() {
    try {
      keys = await endpoints.aiProviders();
      if (!ctx.alive()) return;
      drawKeys();
      drawActions();
    } catch (err) {
      if (ctx.alive()) replace(keysBox, errorBox(err, loadKeys));
    }
  }

  async function loadModels() {
    try {
      data = await endpoints.models();
      if (!ctx.alive()) return;
      drawActions();
      drawFlow();
      drawFleet(null);
    } catch (err) {
      if (ctx.alive()) replace(fleetBox, errorBox(err, loadModels));
    }
  }

  function loadAll() {
    editing.clear();
    loadKeys();
    loadModels();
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
      loadKeys();   // a test can mark a key the provider rejects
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
    replace(notices, alertBox("info", "Finding working models…", h("span", {}, "Each provider you have a key for lists its models, then up to six of them get one tiny request. This can take up to two minutes.")));
    replace(findBox);
    run("find", endpoints.discoverModels, (found) => {
      drawFleet(null);
      drawSuggestions(null);
      drawFound(found);
      findBox.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  }

  drawActions();
  loadAll();
}
