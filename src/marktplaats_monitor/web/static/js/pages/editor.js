/* The search editor (and the wizard's search step): words as chips, the category picker
 * and the live "what would this find" panel. */
import { $, $$, debounce, el, icon, send, str, strn } from "../lib/dom.js";
import { moneyValue } from "../ui/forms.js";

/* A plain "a, b, c" text field becomes chips; the field itself stays the form value. */
function tokenInput(box) {
  const field = $("input[data-tokens-value]", box);
  const typing = el("input", { type: "text", "aria-label": field.getAttribute("aria-label") || "", placeholder: field.placeholder, autocomplete: "off" });
  const words = () => field.value.split(",").map((w) => w.trim()).filter(Boolean);
  const paint = () => {
    $$(".token", box).forEach((t) => t.remove());
    for (const word of words()) {
      const remove = el("button", { type: "button", "aria-label": str("remove_word", { word }) }, icon("x", "i-sm"));
      remove.addEventListener("click", () => {
        field.value = words().filter((w) => w !== word).join(", ");
        paint();
        field.dispatchEvent(new Event("change", { bubbles: true }));
      });
      box.insertBefore(el("span", { class: `token${box.dataset.tokens === "out" ? " token--out" : ""}` }, word, remove), typing);
    }
  };
  const commit = () => {
    const word = typing.value.replace(/,/g, " ").trim();
    if (!word) return;
    field.value = [...words(), word].join(", ");
    typing.value = "";
    paint();
    field.dispatchEvent(new Event("change", { bubbles: true }));
  };
  typing.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === ",") { event.preventDefault(); commit(); }
    if (event.key === "Backspace" && !typing.value && words().length) {
      field.value = words().slice(0, -1).join(", ");
      paint();
    }
  });
  typing.addEventListener("blur", commit);
  // Typed-but-not-entered words still count when the form is saved.
  box.closest("form")?.addEventListener("submit", commit, true);
  box.addEventListener("click", (event) => { if (event.target === box) typing.focus(); });
  field.type = "hidden";
  box.append(typing);
  paint();
}

/* Picking a main category loads its subcategories. */
function categoryPicker(picker) {
  const l1 = $("select[name=l1_category_id]", picker);
  const l2 = $("select[name=l2_category_id]", picker);
  if (!l1 || !l2) return;
  l1.addEventListener("change", async () => {
    l2.replaceChildren(el("option", { value: "", text: str("all_subcategories") }));
    l2.disabled = !l1.value;
    if (!l1.value) return;
    const { ok, data } = await send(`/api/categories/${picker.dataset.site}/${l1.value}`, null, "GET");
    if (!ok) return;
    for (const c of data.categories) l2.append(el("option", { value: c.id, text: c.name }));
  });
}

function photo(src) {
  return src ? el("img", { src, alt: "", loading: "lazy", referrerpolicy: "no-referrer" }) : el("span", { class: "ph" });
}

/* One real search, debounced; the server caches and paces it. */
function livePreview(form) {
  const panel = document.querySelector(form.dataset.preview);
  if (!panel) return;
  const parts = {
    count: $("[data-pv-count]", panel), line: $("[data-pv-line]", panel), list: $("[data-pv-list]", panel),
    removed: $("[data-pv-removed]", panel), backtest: $("[data-pv-backtest]", panel), state: $("[data-pv-state]", panel),
  };
  let asked = 0;
  const run = debounce(async () => {
    const body = new FormData(form);
    for (const [name, value] of body) if (form.elements.namedItem(name)?.dataset?.money !== undefined) body.set(name, moneyValue(value));
    const ticket = ++asked;
    if (parts.state) parts.state.textContent = str("preview_loading");
    const { ok, data } = await send("/api/preview", body);
    if (ticket !== asked) return;
    if (!ok || data.error) { if (parts.state) parts.state.textContent = data.error || str("preview_failed"); return; }
    if (parts.state) parts.state.textContent = "";
    if (parts.count) parts.count.textContent = data.count_text;
    if (parts.line) parts.line.textContent = data.line || "";
    if (parts.list) {
      parts.list.replaceChildren(...(data.items || []).map((it) => el("li", { class: "preview__item" },
        photo(it.photo), el("span", {}, el("b", { text: it.title }), el("span", { class: "t-3", text: it.when || "" })), el("b", { class: "num", text: it.price }))));
    }
    if (parts.removed) parts.removed.replaceChildren(...(data.removed || []).map((r) => el("span", { text: r })));
    if (parts.backtest) parts.backtest.textContent = data.backtest == null ? "" : strn(data.backtest_about ? "backtest_about" : "backtest", data.backtest);
  }, 700);
  form.addEventListener("input", (event) => { if (!event.target.closest("[data-no-preview]")) run(); });
  form.addEventListener("change", run);
  if (form.dataset.previewNow !== undefined) run();
}

/* A link pasted into the editor fills the other fields from it (the server reads the
 * link and shows the form again), so the page never says one thing and saves another. */
function linkFill(form) {
  const field = $("[data-link-field]", form);
  const button = $("[data-link-fill]", form);
  const filled = form.elements.namedItem("filled_from");
  if (!field || !button || !filled) return;
  let sent = false;
  const fill = () => {
    const link = field.value.trim();
    if (sent || !/^https?:\/\/\S+\.\S+/i.test(link) || link === filled.value) return;
    sent = true;
    form.requestSubmit(button);
  };
  field.addEventListener("paste", () => setTimeout(fill, 0));
  field.addEventListener("change", fill);
}

/* "Suggest a search" takes a few seconds: say so on the button, and ask only once. */
function planButton(form) {
  form.addEventListener("submit", (event) => {
    const button = event.submitter;
    if (!button || button.dataset.plan === undefined) return;
    const label = $("span", button);
    if (label) label.textContent = str("plan_busy");
    button.setAttribute("aria-busy", "true");
    setTimeout(() => { button.disabled = true; }, 0);
  });
}

export function init() {
  $$("form.editor").forEach((form) => { linkFill(form); planButton(form); });
  $$("[data-tokens]").forEach(tokenInput);
  $$("[data-categories]").forEach(categoryPicker);
  $$("form[data-preview]").forEach(livePreview);
}
