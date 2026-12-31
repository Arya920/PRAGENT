// Sign-in page: continue as a profile this browser remembers, or sign in with a name and a GitHub token.
// Saving the token is the user's explicit choice; nothing is preselected. An account can also be deleted from here
// (with its GitHub token as proof), through the same dialog and server endpoint as My Account.
import { endpoints } from "../api.js";
import { h, replace, alertBox, errorBox, loading, relTime, extLink, avatar, storageChoice } from "../dom.js";
import { confirmAccountDeletion } from "../deleteAccount.js";

const RESUME_NEEDS_TOKEN = new Set(["token_expired", "token_required"]);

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
    h("p", { class: "login-foot" }, "PRAgent only reads from GitHub; it never posts or merges anything. Your token and AI keys are used only for your own sessions."));
}

export function renderLogin(root, { onSignedIn, notice, noticeKind = "info" }) {
  const card = h("div", { class: "login-card" });
  replace(root, h("div", { class: "login-wrap" }, hero(), h("main", { class: "login-panel" }, card)));
  document.title = "Sign in · PRAgent";
  let data = { profiles: [], vault_available: true };
  const noticeBox = () => (notice ? alertBox(noticeKind, null, h("span", { text: notice })) : null);

  async function load(message) {
    replace(card, loading("Loading…"));
    try {
      data = await endpoints.profiles();
    } catch (err) {
      replace(card, h("h2", {}, "Sign in to PRAgent"), h("div", { class: "mt" }, errorBox(err, () => load(message))));
      return;
    }
    if (data.profiles.length) drawProfiles(message || noticeBox());
    else drawForm({ message: message || noticeBox() });
  }

  function drawProfiles(message) {
    const status = h("div", { role: "status", "aria-live": "polite" }, message);
    const items = data.profiles.map((p) => {
      const saved = p.token_saved && p.save_github_token;
      const go = h("button", { class: "profile-btn", type: "button", onclick: () => resume(p, go, status) },
        avatar(p),
        h("span", { class: "profile-text" },
          h("span", { class: "profile-name" }, `Continue as ${p.name}`),
          h("span", { class: "profile-meta" }, `@${p.github_login} · ${saved ? `last used ${relTime(p.last_used_at)}` : "token not saved, enter it to continue"}`)),
        h("span", { class: "profile-go", "aria-hidden": "true" }, "→"));
      const forget = h("button", { class: "btn ghost sm", type: "button", title: `Remove ${p.name} from this browser`,
        "aria-label": `Remove ${p.name} from this browser`, onclick: () => forgetProfile(p, forget, status) }, "Remove");
      const remove = h("button", { class: "btn ghost sm danger-text", type: "button", title: `Permanently delete ${p.name}'s account`,
        "aria-label": `Permanently delete ${p.name}'s account`, onclick: () => deleteAccount(p) }, "Delete");
      return h("li", { class: "profile-item" }, go, forget, remove);
    });
    replace(card,
      h("h2", {}, "Welcome back"),
      h("p", { class: "sub" }, "Profiles used in this browser. Choose yours, or sign in with another GitHub account."),
      status,
      h("ul", { class: "profile-list" }, items),
      h("div", { class: "divider" }, "or"),
      h("button", { class: "btn secondary block", type: "button", onclick: () => drawForm({}) }, "+ Sign in with another account"));
    card.querySelector(".profile-btn")?.focus();
  }

  // Deleting needs the account's GitHub token: being listed on this browser is not proof of owning the account.
  function deleteAccount(profile) {
    confirmAccountDeletion(profile, {
      askToken: true,
      onDeleted: () => load(alertBox("ok", null, h("span", { text:
        `${profile ? `The account of ${profile.name} (@${profile.github_login})` : "The account"} and all of its data were permanently deleted.` }))),
    });
  }

  async function resume(profile, button, status) {
    if (!(profile.token_saved && profile.save_github_token)) {
      drawForm({ name: profile.name, message: alertBox("info", null, h("span", {}, `${profile.name} chose not to save the GitHub token. Enter it to continue.`)) });
      return;
    }
    card.querySelectorAll("button").forEach((b) => { b.disabled = true; });
    replace(status, loading(`Checking ${profile.name}'s GitHub token…`));
    try {
      const { user } = await endpoints.resume(profile.id);
      onSignedIn(user);
    } catch (err) {
      if (RESUME_NEEDS_TOKEN.has(err.code)) {
        drawForm({ name: profile.name, message: alertBox("warn", "Please enter your token", h("span", { text: err.message })) });
        return;
      }
      if (err.code === "not_remembered" || err.code === "profile_not_found") {
        await load(alertBox("warn", null, h("span", { text: err.message })));
        return;
      }
      card.querySelectorAll("button").forEach((b) => { b.disabled = false; });
      replace(status, errorBox(err));
      button.focus();
    }
  }

  async function forgetProfile(profile, button, status) {
    if (!confirm(`Remove ${profile.name} (@${profile.github_login}) from this browser's list?\n\nThis only affects this browser; the account and its data stay on the server. To delete the account and everything saved for it, use Delete instead.`)) return;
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
    const reveal = h("button", { class: "reveal", type: "button", "aria-label": "Show token", "aria-pressed": "false",
      onclick: () => {
        const show = tokenInput.type === "password";
        tokenInput.type = show ? "text" : "password";
        reveal.textContent = show ? "Hide" : "Show";
        reveal.setAttribute("aria-pressed", String(show));
        reveal.setAttribute("aria-label", show ? "Hide token" : "Show token");
      } }, "Show");
    const choice = storageChoice("save-token", {
      saveLabel: "Save my token, encrypted",
      saveHelp: "Continue next time from this browser without pasting it again. You can stop saving it at any time.",
      sessionLabel: "Use it for this session only",
      sessionHelp: "Forgotten when you sign out, after a period of inactivity, or when PRAgent restarts.",
      saveDisabled: !data.vault_available,
      disabledNote: "Not available: this server cannot encrypt secrets right now.",
    });
    const error = h("div", { role: "alert" });
    const submit = h("button", { class: "btn block", type: "submit" }, "Continue");

    const form = h("form", { novalidate: true, onsubmit: async (e) => {
      e.preventDefault();
      replace(error);
      const body = { name: nameInput.value.trim(), token: tokenInput.value.trim(), save_token: choice.value() };
      if (!body.name) { replace(error, alertBox("warn", null, h("span", {}, "Enter your name."))); nameInput.focus(); return; }
      if (!body.token) { replace(error, alertBox("warn", null, h("span", {}, "Paste your GitHub token."))); tokenInput.focus(); return; }
      if (body.save_token === null) { replace(error, alertBox("warn", null, h("span", {}, "Choose whether PRAgent should remember your token."))); choice.focus(); return; }
      submit.disabled = true;
      submit.textContent = "Checking the token with GitHub…";
      try {
        const { user } = await endpoints.signIn(body);
        onSignedIn(user);
      } catch (err) {
        submit.disabled = false;
        submit.textContent = "Continue";
        replace(error, alertBox("bad", "Could not sign in", h("span", { text: err.message })));
        if (err.code === "invalid_name") nameInput.focus();
        else if (err.code === "consent_required" || err.code === "vault_unavailable") choice.focus();
        else tokenInput.focus();
      }
    } },
      h("div", { class: "field" }, h("label", { for: "login-name" }, "Your name"), nameInput),
      h("div", { class: "field" }, h("label", { for: "login-token" }, "GitHub personal access token"),
        h("div", { class: "secret-input" }, tokenInput, reveal),
        h("p", { class: "help", id: "token-help" }, "Read access is enough: a classic token with the ",
          h("code", {}, "repo"), " scope, or a fine-grained token with Contents and Pull requests set to read. ",
          extLink("https://github.com/settings/tokens", "Create a token on GitHub ↗"))),
      choice.el,
      error,
      submit,
      h("p", { class: "secure-note" }, h("span", { "aria-hidden": "true" }, "🔒"),
        h("span", {}, "Your token is checked with GitHub and is never sent back to the browser. If you save it, it is encrypted on the PRAgent server and only used for your sessions.")));

    replace(card,
      h("h2", {}, data.profiles.length ? "Sign in with your GitHub account" : "Sign in to PRAgent"),
      h("p", { class: "sub" }, "Your name is shown in the app. The token lets PRAgent read your repositories and pull requests."),
      message,
      form,
      data.profiles.length ? h("button", { class: "btn ghost mt", type: "button", onclick: () => drawProfiles(null) }, "← Back to profiles") : null,
      h("p", { class: "login-delete" }, h("button", { class: "btn ghost sm danger-text", type: "button", onclick: () => deleteAccount(null) },
        "Delete an account permanently…")));
    (name ? tokenInput : nameInput).focus();
  }

  load();
}
