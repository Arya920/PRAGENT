// Safe DOM helpers. All dynamic text goes through textContent / text nodes; never innerHTML.

export function h(tag, props, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") el.className = value;
    else if (key === "text") el.textContent = String(value);
    else if (key === "dataset") Object.assign(el.dataset, value);
    else if (key.startsWith("on") && typeof value === "function") el.addEventListener(key.slice(2).toLowerCase(), value);
    else if (key === "value") el.value = value;
    else if (value === true) el.setAttribute(key, "");
    else el.setAttribute(key, String(value));
  }
  append(el, children);
  return el;
}

export function append(el, children) {
  for (const child of [children].flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

// SVG elements (h() creates HTML ones). Attributes only: the CSP forbids inline style attributes.
export function svg(tag, attrs, ...children) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "text") el.textContent = String(value);
    else el.setAttribute(key, String(value));
  }
  append(el, children);
  return el;
}

export function clear(el) {
  while (el.firstChild) el.removeChild(el.firstChild);
  return el;
}

export function replace(el, ...children) {
  clear(el);
  return append(el, children);
}

// Only allow links to GitHub web pages from API data.
export function safeGithubUrl(url) {
  return typeof url === "string" && /^https:\/\/github\.com\//.test(url) ? url : null;
}

export function extLink(url, text, cls) {
  const safe = safeGithubUrl(url);
  if (!safe) return h("span", { class: cls }, text);
  return h("a", { href: safe, target: "_blank", rel: "noopener noreferrer", class: cls }, text);
}

// Links from the server's own configuration (provider sign-up pages): https only.
export function httpsLink(url, text, cls) {
  if (typeof url !== "string" || !/^https:\/\/[^\s"'<>]+$/.test(url)) return null;
  return h("a", { href: url, target: "_blank", rel: "noopener noreferrer", class: cls }, text);
}

export function badge(text, kind = "", title) {
  return h("span", { class: `badge ${kind}`.trim(), title }, text);
}

export function loading(text = "Loading…") {
  return h("div", { class: "loading", role: "status" }, h("span", { class: "spinner", "aria-hidden": "true" }), text);
}

export function emptyState(title, text, ...extra) {
  return h("div", { class: "empty" }, h("h3", { text: title }), text ? h("p", { text }) : null, ...extra);
}

export function alertBox(kind, title, ...body) {
  return h("div", { class: `alert ${kind}`, role: kind === "bad" ? "alert" : null },
    h("div", { class: "alert-body" }, title ? h("strong", { text: title }) : null, ...body));
}

export function errorBox(err, retry) {
  const message = (err && err.message) || String(err);
  return alertBox("bad", "Something went wrong", h("span", { text: message }),
    retry ? h("div", {}, h("button", { class: "btn secondary sm", type: "button", onclick: retry }, "Try again")) : null);
}

export function shortSha(sha) {
  return (sha || "").slice(0, 7);
}

export function relTime(iso) {
  if (!iso) return "unknown";
  const then = new Date(iso);
  if (Number.isNaN(then.getTime())) return "unknown";
  const secs = Math.round((Date.now() - then.getTime()) / 1000);
  const abs = Math.abs(secs);
  const units = [[60, "second"], [3600, "minute"], [86400, "hour"], [2592000, "day"], [31536000, "month"], [Infinity, "year"]];
  const divisors = { second: 1, minute: 60, hour: 3600, day: 86400, month: 2592000, year: 31536000 };
  for (const [limit, unit] of units) {
    if (abs < limit) {
      const n = Math.max(1, Math.floor(abs / divisors[unit]));
      return secs >= 0 ? `${n} ${unit}${n === 1 ? "" : "s"} ago` : `in ${n} ${unit}${n === 1 ? "" : "s"}`;
    }
  }
  return then.toLocaleDateString();
}

export function fullTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleString();
}

export function fmtNum(n) {
  return (Number(n) || 0).toLocaleString();
}

let toastTimer = null;
export function toast(text) {
  document.querySelectorAll(".toast").forEach((t) => t.remove());
  const el = h("div", { class: "toast", role: "status" }, text);
  document.body.append(el);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.remove(), 2600);
}

export async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const area = h("textarea", { "aria-hidden": "true", class: "sr-only" });
    area.value = text;
    document.body.append(area);
    area.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch { ok = false; }
    area.remove();
    return ok;
  }
}

export function initials(name) {
  const parts = String(name || "?").trim().split(/\s+/).filter(Boolean);
  const first = (parts[0] || "?")[0];
  const last = parts.length > 1 ? parts[parts.length - 1][0] : "";
  return (first + last).toUpperCase();
}

// GitHub avatar when available (CSP allows only avatars.githubusercontent.com), otherwise initials.
export function avatar(user, size = "") {
  const cls = `avatar ${size}`.trim();
  const fallback = h("span", { class: cls, "aria-hidden": "true" }, initials(user && user.name));
  const url = user && user.avatar_url;
  if (typeof url !== "string" || !/^https:\/\/avatars\.githubusercontent\.com\//.test(url)) return fallback;
  const img = h("img", { class: cls, src: url, alt: "", onerror: () => img.replaceWith(fallback) });
  return img;
}

// Two explicit choices for a secret ("save it encrypted" / "this session only"); neither is selected until the
// user picks one, so saving is always a deliberate choice. value() is true, false, or null (not chosen yet).
export function storageChoice(name, { saveLabel, saveHelp, sessionLabel, sessionHelp, saveDisabled, disabledNote, legend = "Should PRAgent remember it?", compact = false }) {
  const option = (value, label, help, disabled) => {
    const input = h("input", { type: "radio", name, value, disabled: !!disabled });
    return h("label", { class: `choice${disabled ? " disabled" : ""}` }, input,
      h("span", { class: "choice-text" }, h("span", { class: "choice-label" }, label), help ? h("span", { class: "choice-help" }, help) : null));
  };
  const el = h("fieldset", { class: `choices${compact ? " compact" : ""}` },
    h("legend", {}, legend),
    option("save", saveLabel, saveDisabled ? disabledNote : saveHelp, saveDisabled),
    option("session", sessionLabel, sessionHelp, false));
  return {
    el,
    value() {
      const picked = el.querySelector("input:checked");
      return picked ? picked.value === "save" : null;
    },
    focus() { el.querySelector("input:not([disabled])")?.focus(); },
  };
}

let dialogSeq = 0;
// Modal dialog (native <dialog>: focus trap, Escape to close). Closes on backdrop click or navigation;
// onDismiss runs only when the user closed it (button, backdrop, Escape), not when navigation did.
// `actions`: [{ text, cls, onClick }] replaces the single button; an action closes the dialog after onClick
// unless onClick returns false. `icon` replaces the "!" mark.
export function openDialog(title, kind, body, { buttonText = "Got it", onDismiss, actions, icon = "!", wide = false } = {}) {
  const id = `dialog-title-${++dialogSeq}`;
  let byNavigation = false;
  const buttons = (actions || [{ text: buttonText }]).map((a) => h("button", { class: `btn ${a.cls || ""}`.trim(), type: "button",
    onclick: async () => { if (a.onClick && (await a.onClick(dlg)) === false) return; if (dlg.open) dlg.close(); } }, a.text));
  const dlg = h("dialog", { class: `modal ${kind}${wide ? " wide" : ""}`, "aria-labelledby": id },
    h("div", { class: "modal-head" }, h("span", { class: "modal-icon", "aria-hidden": "true" }, icon), h("h2", { id }, title)),
    h("div", { class: "modal-body" }, body),
    h("div", { class: "modal-actions" }, buttons));
  const onHash = () => { byNavigation = true; dlg.close(); };
  dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });
  // Chromium can ignore Esc on a modal opened after an async load (close-watcher rules), so handle it here.
  dlg.addEventListener("keydown", (e) => { if (e.key === "Escape") { e.preventDefault(); dlg.close(); } });
  dlg.addEventListener("close", () => {
    window.removeEventListener("hashchange", onHash);
    dlg.remove();
    if (!byNavigation && onDismiss) onDismiss();
  });
  window.addEventListener("hashchange", onHash);
  document.body.append(dlg);
  dlg.showModal();
  (buttons.find((b) => !b.classList.contains("ghost")) || buttons[0]).focus();
  return dlg;
}
