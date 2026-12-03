/* Short confirmations at the bottom of the screen, with an optional undo-style action. */
import { $, el } from "./dom.js";

// An undo needs time to read, find and press; a plain confirmation does not.
export function toast(text, { action = null, onAction = null, ms = action ? 10000 : 4000 } = {}) {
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

// A confirmation that has to survive the page loading again (a form that moves on).
export function toastAfterLoad(text) {
  try { sessionStorage.setItem("mm-toast", text); } catch { /* private mode: no toast then */ }
}

export function init() {
  const box = $("#toasts");
  if (box && box.dataset.flash) toast(box.dataset.flash);
  let carried = null;
  try { carried = sessionStorage.getItem("mm-toast"); sessionStorage.removeItem("mm-toast"); } catch { /* none */ }
  if (carried) toast(carried);
}
