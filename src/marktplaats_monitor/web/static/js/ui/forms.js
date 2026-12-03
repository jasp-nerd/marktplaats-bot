/* Forms: money fields that take "12,50", settings that save as you change them, and forms
 * that answer in JSON with errors under the field they are about. */
import { $, $$, el, icon, send, str } from "../lib/dom.js";
import { toast, toastAfterLoad } from "../lib/toast.js";

/* "1.250", "1250,50" and "12.5" all become what the server reads: 1250 / 1250.50 / 12.50. */
export function moneyValue(text) {
  let value = String(text).trim().replace(/[€\s]/g, "");
  if (!value) return "";
  if (/,\d{1,2}$/.test(value)) value = value.replace(/\./g, "").replace(",", ".");
  else value = value.replace(/[.,](?=\d{3}(\D|$))/g, "");
  return value;
}

function initMoney() {
  document.addEventListener("submit", (event) => {
    $$("input[data-money]", event.target).forEach((input) => { input.value = moneyValue(input.value); });
  }, true);
}

export function showErrors(form, errors) {
  $$(".help--error[data-js]", form).forEach((node) => node.remove());
  $$("[aria-invalid]", form).forEach((node) => node.removeAttribute("aria-invalid"));
  let first = null;
  for (const [name, message] of Object.entries(errors || {})) {
    const input = form.elements.namedItem(name);
    const target = input instanceof RadioNodeList ? input[0] : input;
    const note = el("p", { class: "help help--error", "data-js": true }, icon("circle-alert", "i-sm"), el("span", { text: message }));
    if (target) {
      target.setAttribute("aria-invalid", "true");
      (target.closest(".field") || target.parentElement).append(note);
      first = first || target;
    } else {
      form.prepend(note);
    }
  }
  first?.focus();
}

/* Follow a reply's `next`. One that differs only by its #section would just scroll, leaving
 * the old form on screen, so that one reloads the page. */
function go(next) {
  const target = new URL(next, location.href);
  const same = target.pathname === location.pathname && target.search === location.search;
  location.assign(target);
  if (same) location.reload();
}

/* data-json forms post with fetch: errors go under their fields, success follows `next`. */
function initJsonForms() {
  document.addEventListener("submit", async (event) => {
    const form = event.target;
    if (!form.dataset.json) return;
    event.preventDefault();
    $$("input[data-money]", form).forEach((input) => { input.value = moneyValue(input.value); });
    const { ok, data } = await send(form.action, new FormData(form));
    if (!ok) { showErrors(form, data.errors || { "": data.message || str("failed") }); return; }
    if (data.next) { if (data.message) toastAfterLoad(data.message); go(data.next); }
    else { toast(data.message || str("saved")); showErrors(form, {}); }
  });
}

/* data-autosave forms save one field at a time, as it changes. */
function initAutosave() {
  $$("form[data-autosave]").forEach((form) => {
    form.addEventListener("change", async (event) => {
      const field = event.target;
      if (!field.name) return;
      const body = new FormData();
      body.append(field.name, field.type === "checkbox" ? (field.checked ? "on" : "off") : field.value);
      const { ok, data } = await send(form.action, body);
      toast(ok ? str("saved") : (data.message || str("failed")));
      if (ok && "reloadOnSave" in field.dataset) location.reload();
    });
  });
}

/* Show a field only while a switch or choice is on: data-shows="<id>". */
function initDependents() {
  const sync = () => $$("[data-shows]").forEach((control) => {
    const target = document.getElementById(control.dataset.shows);
    if (target) target.hidden = !control.checked;
  });
  document.addEventListener("change", sync);
  sync();
}

export function init() {
  initMoney();
  initJsonForms();
  initAutosave();
  initDependents();
}
