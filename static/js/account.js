// Account button in the top-right corner: who is signed in, sign out, forget the saved profile.
import { h, replace, avatar, extLink } from "./dom.js";

let cleanup = null;

export function renderAccount(el, user, { onSignOut, onForget }) {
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
    h("div", { class: "account-note" }, h("span", { "aria-hidden": "true" }, "🔒"), h("span", {}, "GitHub token saved encrypted on this computer")),
    extLink(`https://github.com/${user.github_login}`, "View GitHub profile ↗", "menu-item"),
    item("Switch profile / sign out", onSignOut),
    item("Forget this profile…", onForget, "danger"));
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
