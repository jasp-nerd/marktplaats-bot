/* Short confirmations at the bottom of the screen, with an optional undo-style action. */
import { $, el } from "./dom.js";

export function toast(text, { action = null, onAction = null, ms = 4000 } = {}) {
  const box = $("#toasts");
  if (!box) return;
  const note = el("div", { class: "toast", role: "status" }, el("span", { text }));
  if (action && onAction) {
    const button = el("button", { class: "btn btn--link", type: "button", text: action });
    button.addEventListener("click", () => { onAction(); note.remove(); });
    note.append(button);
  }
  box.append(note);
  setTimeout(() => note.remove(), ms);
}

export function init() {
  const box = $("#toasts");
  if (box && box.dataset.flash) toast(box.dataset.flash);
}
