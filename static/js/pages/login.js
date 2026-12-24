// Sign-in page: continue as a saved profile, or create one with a name and a GitHub token.
import { endpoints } from "../api.js";
import { h, replace, alertBox, errorBox, loading, relTime, extLink, avatar } from "../dom.js";

const RESUME_NEEDS_TOKEN = new Set(["token_expired", "token_unreadable"]);

function hero() {
  const point = (text) => h("li", {}, h("span", { class: "tick", "aria-hidden": "true" }, "✓"), h("span", {}, text));
  return h("section", { class: "login-hero", "aria-label": "About PRAgent" },
    h("div", { class: "brand" },
      h("span", { class: "brand-mark", "aria-hidden": "true" }, "PR"),
      h("span", { class: "brand-text" }, h("span", { class: "brand-name" }, "PRAgent"), h("span", { class: "brand-tag" }, "Pull request review"))),
    h("h1", {}, "Every open pull request, explained in plain English."),
    h("p", { class: "lead" }, "See what each pull request adds, changes and deletes, and whether it follows your repository's rules, without reading a line of code."),
    h("ul", { class: "login-points" },
      point("Pick any repository your GitHub token can see"),
      point("Plain-English summary of every open pull request"),
      point("Checked against the repository's RULES.yaml")),
    h("p", { class: "login-foot" }, "Runs on your computer. PRAgent only reads from GitHub; it never posts or merges anything."));
}

export function renderLogin(root, { onSignedIn, notice }) {
  const card = h("div", { class: "login-card" });
  replace(root, h("div", { class: "login-wrap" }, hero(), h("main", { class: "login-panel" }, card)));
  document.title = "Sign in · PRAgent";
  let data = { profiles: [], env_token_available: false, token_storage: "" };

  async function load() {
    replace(card, loading("Loading saved profiles…"));
    try {
      data = await endpoints.profiles();
    } catch (err) {
      replace(card, h("h2", {}, "Sign in to PRAgent"), h("div", { class: "mt" }, errorBox(err, load)));
      return;
    }
    if (data.profiles.length) drawProfiles(notice ? alertBox("info", null, h("span", { text: notice })) : null);
    else drawForm({ message: notice ? alertBox("info", null, h("span", { text: notice })) : null });
  }

  function drawProfiles(message) {
    const status = h("div", { role: "status", "aria-live": "polite" }, message);
    const items = data.profiles.map((p) => {
      const go = h("button", { class: "profile-btn", type: "button", onclick: () => resume(p, go, status) },
        avatar(p),
        h("span", { class: "profile-text" },
          h("span", { class: "profile-name" }, `Continue as ${p.name}`),
          h("span", { class: "profile-meta" }, `@${p.github_login} · previously used ${relTime(p.last_used_at)}`)),
        h("span", { class: "profile-go", "aria-hidden": "true" }, "→"));
      const forget = h("button", { class: "btn ghost sm", type: "button", title: `Forget ${p.name} on this computer`,
        "aria-label": `Forget ${p.name}`, onclick: () => forgetProfile(p, forget, status) }, "Forget");
      return h("li", { class: "profile-item" }, go, forget);
    });
    replace(card,
      h("h2", {}, "Welcome back"),
      h("p", { class: "sub" }, "Choose your profile to continue, or create a new one."),
      status,
      h("ul", { class: "profile-list" }, items),
      h("div", { class: "divider" }, "or"),
      h("button", { class: "btn secondary block", type: "button", onclick: () => drawForm({}) }, "+ Create a new profile"));
    card.querySelector(".profile-btn")?.focus();
  }

  async function resume(profile, button, status) {
    card.querySelectorAll("button").forEach((b) => { b.disabled = true; });
    replace(status, loading(`Checking ${profile.name}'s GitHub token…`));
    try {
      const { user } = await endpoints.resume(profile.id);
      onSignedIn(user);
    } catch (err) {
      if (RESUME_NEEDS_TOKEN.has(err.code)) {
        drawForm({ name: profile.name, message: alertBox("warn", "Please enter a new token", h("span", { text: err.message })) });
        return;
      }
      card.querySelectorAll("button").forEach((b) => { b.disabled = false; });
      replace(status, errorBox(err));
      button.focus();
    }
  }

  async function forgetProfile(profile, button, status) {
    if (!confirm(`Forget ${profile.name} (@${profile.github_login})? The saved GitHub token is deleted from this computer.`)) return;
    button.disabled = true;
    try {
      await endpoints.forgetProfile(profile.id);
      await load();
    } catch (err) {
      button.disabled = false;
      replace(status, errorBox(err));
    }
  }

  function drawForm({ name = "", message = null }) {
    const nameInput = h("input", { type: "text", id: "login-name", name: "name", autocomplete: "name", maxlength: "60", required: true, value: name, placeholder: "e.g. Arya" });
    const tokenInput = h("input", { type: "password", id: "login-token", name: "token", autocomplete: "off", spellcheck: "false", placeholder: "ghp_… or github_pat_…", "aria-describedby": "token-help" });
    const useEnv = data.env_token_available ? h("input", { type: "checkbox", id: "login-env" }) : null;
    const error = h("div", { role: "alert" });
    const submit = h("button", { class: "btn block", type: "submit" }, "Continue");

    if (useEnv) {
      useEnv.addEventListener("change", () => {
        tokenInput.disabled = useEnv.checked;
        if (useEnv.checked) tokenInput.value = "";
      });
    }

    const form = h("form", { novalidate: true, onsubmit: async (e) => {
      e.preventDefault();
      replace(error);
      const body = { name: nameInput.value.trim(), token: tokenInput.value.trim(), use_env_token: !!(useEnv && useEnv.checked) };
      if (!body.name) { replace(error, alertBox("warn", null, h("span", {}, "Enter your name."))); nameInput.focus(); return; }
      if (!body.use_env_token && !body.token) { replace(error, alertBox("warn", null, h("span", {}, "Paste your GitHub token."))); tokenInput.focus(); return; }
      submit.disabled = true;
      submit.textContent = "Checking the token with GitHub…";
      try {
        const { user } = await endpoints.signIn(body);
        onSignedIn(user);
      } catch (err) {
        submit.disabled = false;
        submit.textContent = "Continue";
        replace(error, alertBox("bad", "Could not sign in", h("span", { text: err.message })));
        (err.code === "invalid_name" ? nameInput : tokenInput).focus();
      }
    } },
      h("div", { class: "field" }, h("label", { for: "login-name" }, "Your name"), nameInput),
      h("div", { class: "field" }, h("label", { for: "login-token" }, "GitHub personal access token"), tokenInput,
        h("p", { class: "help", id: "token-help" }, "Needs read access to repositories and pull requests: a classic token with the ",
          h("code", {}, "repo"), " scope, or a fine-grained token with Contents and Pull requests set to read. ",
          extLink("https://github.com/settings/tokens", "Create a token on GitHub ↗"))),
      useEnv ? h("label", { class: "check", for: "login-env" }, useEnv, h("span", {}, "Use the GITHUB_TOKEN from the server's ", h("code", {}, ".env"), " file instead")) : null,
      error,
      submit,
      h("p", { class: "secure-note" }, h("span", { "aria-hidden": "true" }, "🔒"),
        h("span", {}, `Your token is checked with GitHub, then stored encrypted on this computer${data.token_storage ? ` (${data.token_storage})` : ""}. It is never sent back to the browser.`)));

    replace(card,
      h("h2", {}, data.profiles.length ? "Create a new profile" : "Sign in to PRAgent"),
      h("p", { class: "sub" }, "Your name is shown in the app. The token lets PRAgent read your repositories and pull requests."),
      message,
      form,
      data.profiles.length ? h("button", { class: "btn ghost mt", type: "button", onclick: () => drawProfiles(null) }, "← Back to saved profiles") : null);
    (name ? tokenInput : nameInput).focus();
  }

  load();
}
