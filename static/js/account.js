// Account button in the top-right corner: who is signed in, privacy & saved data, sign out, remove from this browser.
import { endpoints } from "./api.js";
import { h, replace, avatar, extLink, loading, errorBox, openDialog, toast, relTime } from "./dom.js";

let cleanup = null;

const KEY_STATUS = {
  valid: ["Working", "ok"],
  unverified: ["Not verified", "warn"],
  invalid: ["Rejected", "bad"],
  unchecked: ["Not checked", "none"],
};

function tokenSaved(user) {
  return !!(user.token_saved && user.save_github_token);
}

export function renderAccount(el, user, { onSignOut, onForget, onDeleted, onUserChange }) {
  if (cleanup) cleanup();
  if (!user) { replace(el); return; }
  const controller = new AbortController();
  cleanup = () => controller.abort();

  const button = h("button", { class: "account-btn", type: "button", "aria-haspopup": "menu", "aria-expanded": "false",
    "aria-controls": "account-menu", title: `Signed in as ${user.name} (@${user.github_login})` },
    avatar(user), h("span", { class: "account-btn-name" }, user.name), h("span", { class: "caret", "aria-hidden": "true" }));
  const item = (text, onclick, cls = "") => h("button", { class: `menu-item ${cls}`.trim(), type: "button", role: "menuitem",
    onclick: () => { close(); onclick(); } }, text);
  const menu = h("div", { class: "account-menu", id: "account-menu", role: "menu", "aria-label": "Account", hidden: true },
    h("div", { class: "account-head" }, avatar(user, "lg"),
      h("div", { class: "account-who" }, h("div", { class: "account-name" }, user.name), h("div", { class: "account-login" }, `@${user.github_login}`))),
    h("div", { class: "account-note" }, h("span", { "aria-hidden": "true" }, "🔒"),
      h("span", {}, tokenSaved(user) ? "GitHub token saved, encrypted" : "GitHub token used for this session only")),
    extLink(`https://github.com/${user.github_login}`, "View GitHub profile ↗", "menu-item"),
    item("Privacy & saved data…", () => privacyDialog(user, { onDeleted, onUserChange })),
    item("Switch profile / sign out", onSignOut),
    item("Remove from this browser…", onForget, "danger"));
  menu.querySelectorAll("a.menu-item").forEach((a) => a.setAttribute("role", "menuitem"));

  function open() {
    menu.hidden = false;
    button.setAttribute("aria-expanded", "true");
    menu.querySelector(".menu-item")?.focus();
  }
  function close() {
    menu.hidden = true;
    button.setAttribute("aria-expanded", "false");
  }
  button.addEventListener("click", () => (menu.hidden ? open() : close()));
  document.addEventListener("click", (e) => { if (!el.contains(e.target)) close(); }, { signal: controller.signal });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !menu.hidden) { close(); button.focus(); }
  }, { signal: controller.signal });
  window.addEventListener("hashchange", close, { signal: controller.signal });

  replace(el, button, menu);
}

// What PRAgent keeps for this account, and the controls to change or delete it.
function privacyDialog(user, { onDeleted, onUserChange }) {
  const body = h("div", { class: "prv" }, loading("Loading your saved data…"));
  const dlg = openDialog("Privacy & saved data", "info", body, { icon: "🔒", wide: true, buttonText: "Done" });

  async function load() {
    replace(body, loading("Loading your saved data…"));
    try {
      draw(await endpoints.account());
    } catch (err) {
      replace(body, errorBox(err, load));
    }
  }

  function row(title, detail, action) {
    return h("div", { class: "prv-row" }, h("div", { class: "prv-text" }, h("div", { class: "prv-title" }, title), detail), action);
  }

  function draw(a) {
    const gh = a.github_token;
    const saved = gh.stored === "saved";
    const toggle = h("button", { class: "btn secondary sm", type: "button", disabled: !saved && !a.vault_available,
      title: !saved && !a.vault_available ? "This server cannot encrypt secrets right now." : null,
      onclick: async () => {
        if (saved && !confirm("Stop saving your GitHub token? It is deleted from the server now, and you will need to paste it again next time.")) return;
        toggle.disabled = true;
        try {
          const next = await endpoints.tokenStorage(!saved);
          toast(saved ? "GitHub token deleted from the server" : "GitHub token saved, encrypted");
          if (onUserChange) onUserChange(next.user);
          draw(next);
        } catch (err) {
          toggle.disabled = false;
          toast(err.message);
        }
      } }, saved ? "Stop saving" : "Save it, encrypted");

    const keys = a.ai_keys || [];
    const keyList = keys.length
      ? h("ul", { class: "prv-keys" }, keys.map((k) => {
        const [label, kind] = KEY_STATUS[k.status] || KEY_STATUS.unchecked;
        return h("li", {},
          h("strong", { class: "prv-name" }, k.name),
          h("span", { class: "mono prv-hint" }, k.hint),
          h("span", { class: "prv-store" }, k.stored === "saved" ? "saved, encrypted" : "this session only"),
          !k.authorized ? h("span", { class: "state-chip none" }, "Paused") : h("span", { class: `state-chip ${kind}` }, label));
      }))
      : h("p", { class: "muted prv-empty" }, "No AI keys added.");

    replace(body,
      h("p", { class: "prv-intro" }, "PRAgent keeps only what you chose to save. Saved secrets are encrypted on the server, never sent back to the browser, and used only for your own sessions."),
      h("section", { class: "prv-section" },
        h("h3", {}, "GitHub token"),
        row(h("span", {}, h("span", { class: "mono" }, gh.hint), " · ", saved ? "saved, encrypted" : "this session only"),
          h("p", { class: "help" }, saved ? "You can continue from this browser without pasting it again."
            : "Forgotten when you sign out or your session ends."), toggle)),
      h("section", { class: "prv-section" },
        h("div", { class: "prv-head" }, h("h3", {}, "AI provider keys"),
          h("a", { href: "#/models", class: "prv-link", onclick: () => dlg.close() }, "Manage on the AI Models page →")),
        keyList),
      h("section", { class: "prv-section" },
        h("h3", {}, "Sessions"),
        h("ul", { class: "prv-facts" },
          h("li", {}, `You are signed out after ${a.session.idle_minutes} minutes without activity, and after ${a.session.max_hours} hours at most.`),
          h("li", {}, `Keys used "for this session only" are forgotten when the session ends.`),
          h("li", {}, `This browser remembers your profile for ${a.remember_days} days after you last used it.`),
          a.user && a.user.created_at ? h("li", {}, `Profile created ${relTime(a.user.created_at)}.`) : null)),
      h("section", { class: "prv-section danger-zone" },
        row("Delete my account",
          h("p", { class: "help" }, "Deletes your profile, saved GitHub token, AI keys, saved repositories and review decisions from this server, and signs you out. Stored reviews of shared repositories stay for other users."),
          h("button", { class: "btn danger sm", type: "button", onclick: deleteAccount }, "Delete account…"))));
  }

  async function deleteAccount(e) {
    const btn = e.currentTarget;
    if (!confirm(`Delete ${user.name} (@${user.github_login}) and everything saved for it?\n\nThis cannot be undone.`)) return;
    btn.disabled = true;
    try {
      await endpoints.deleteAccount();
      dlg.close();
      toast("Your account and saved data were deleted");
      if (onDeleted) onDeleted();
    } catch (err) {
      btn.disabled = false;
      toast(err.message);
    }
  }

  load();
}
