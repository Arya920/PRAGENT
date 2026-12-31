// The one "delete my account" dialog. My Account and the sign-in page both use it, and both send the same request
// (DELETE /api/v1/account), which the server handles with its single account-deletion service.
import { endpoints } from "./api.js";
import { h, replace, alertBox, loading, openDialog } from "./dom.js";

export const DELETE_TITLE = "Permanently Delete Your Account?";
export const DELETE_MESSAGE = "This action will permanently delete your account, saved GitHub token, AI provider API keys, LLM reviews, cached results, and other associated application data. This action cannot be undone.";
const CONFIRM_WORD = "DELETE";
const DELETE_LABEL = "Permanently Delete Account";
const SIGNED_OUT = new Set(["login_required", "session_expired"]);

// What this browser keeps for PRAgent: "don't show this again" flags (keys starting "pragent:" or "pragent.").
// Secrets are never stored in the browser; the server clears the session cookie.
export function clearBrowserData() {
  for (const getStore of [() => window.sessionStorage, () => window.localStorage]) {
    try {
      const store = getStore();
      const keys = [];
      for (let i = 0; i < store.length; i += 1) {
        const key = store.key(i);
        if (key && /^pragent[:.]/.test(key)) keys.push(key);
      }
      keys.forEach((key) => store.removeItem(key));
    } catch { /* storage blocked: nothing was stored */ }
  }
}

// profile: {id, name, github_login}, or null when the account is only identified by the token entered.
// askToken: the sign-in page proves ownership with the account's GitHub token; in My Account the signed-in session
// is the proof. onDeleted(result) runs after the server confirmed that everything was deleted.
export function confirmAccountDeletion(profile, { askToken = false, onDeleted } = {}) {
  let busy = false;
  const status = h("div", { role: "status", "aria-live": "polite" });
  const word = h("input", { type: "text", id: "delete-confirm", autocomplete: "off", spellcheck: "false",
    "aria-describedby": "delete-confirm-help", placeholder: CONFIRM_WORD });
  const token = askToken ? h("input", { type: "password", id: "delete-token", autocomplete: "off", spellcheck: "false",
    "aria-describedby": "delete-token-help", placeholder: "ghp_… or github_pat_…" }) : null;
  const who = profile ? `${profile.name} (@${profile.github_login})` : "the GitHub account of the token you enter";
  const body = h("div", { class: "delete-account" },
    h("p", {}, DELETE_MESSAGE),
    h("p", { class: "help" }, "Account: ", h("strong", {}, who)),
    token ? h("div", { class: "field" }, h("label", { for: "delete-token" }, "GitHub token of this account"), token,
      h("p", { class: "help", id: "delete-token-help" }, "Proves the account is yours. It is checked with GitHub once and never saved.")) : null,
    h("div", { class: "field" }, h("label", { for: "delete-confirm" }, `Type ${CONFIRM_WORD} to confirm`), word,
      h("p", { class: "help", id: "delete-confirm-help" }, "In capital letters, exactly as shown.")),
    status);
  const dlg = openDialog(DELETE_TITLE, "bad", body, {
    icon: "!",
    actions: [
      { text: "Cancel", cls: "ghost" },
      { text: DELETE_LABEL, cls: "danger-solid", onClick: submit },
    ],
  });
  const [cancelBtn, deleteBtn] = dlg.querySelectorAll(".modal-actions .btn");
  const ready = () => word.value.trim() === CONFIRM_WORD && (!token || token.value.trim() !== "");
  const sync = () => { deleteBtn.disabled = busy || !ready(); };
  [word, token].filter(Boolean).forEach((input) => {
    input.addEventListener("input", sync);
    input.addEventListener("keydown", (e) => { if (e.key === "Enter" && ready() && !busy) { e.preventDefault(); deleteBtn.click(); } });
  });
  // While the request runs the dialog stays open, so its outcome is always shown.
  dlg.addEventListener("keydown", (e) => { if (busy && e.key === "Escape") { e.preventDefault(); e.stopImmediatePropagation(); } }, true);
  dlg.addEventListener("click", (e) => { if (busy && e.target === dlg) e.stopImmediatePropagation(); }, true);
  dlg.addEventListener("cancel", (e) => { if (busy) e.preventDefault(); });
  sync();
  (token || word).focus();

  function setBusy(on) {
    busy = on;
    cancelBtn.disabled = on;
    word.disabled = on;
    if (token) token.disabled = on;
    replace(deleteBtn, on ? [h("span", { class: "spinner", "aria-hidden": "true" }), "Deleting…"] : DELETE_LABEL);
    sync();
  }

  async function submit() {
    if (busy || !ready()) return false;
    setBusy(true);
    replace(status, loading("Deleting the account and all of its data…"));
    const request = { confirm: CONFIRM_WORD };
    if (profile) request.profile_id = profile.id;
    if (token) request.token = token.value.trim();
    try {
      const result = await endpoints.deleteAccount(request);
      if (token) token.value = "";
      busy = false;
      clearBrowserData();
      dlg.close();
      if (onDeleted) onDeleted(result || {});
      return true;
    } catch (err) {
      setBusy(false);
      if (!token && SIGNED_OUT.has(err.code)) { dlg.close(); return true; }   // app.js shows the sign-in page
      replace(status, alertBox("bad", "The account was not deleted", h("span", { text: err.message })));
      (token && (err.code === "invalid_token" || err.code === "profile_not_found" || err.code === "forbidden") ? token : word).focus();
      return false;
    }
  }
  return dlg;
}
