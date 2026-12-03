/* Setup: focus each new question, swap the preview to the picked channel, and the test
 * step ("Kwam hij aan?"). */
import { $, $$, send, str } from "../lib/dom.js";

function syncPreview(form) {
  const picked = $("input[name=kind]:checked", form)?.value || "";
  $$("[data-preview-for]").forEach((node) => { node.hidden = !node.dataset.previewFor.split(" ").includes(picked); });
}

function initTest() {
  const button = $("[data-send-test]");
  if (!button) return;
  const state = $("[data-test-state]");
  const ask = $("[data-test-ask]");
  button.addEventListener("click", async () => {
    button.disabled = true;
    state.className = "help";
    state.textContent = str("test_sending");
    const { ok, data } = await send(button.dataset.sendTest);
    button.disabled = false;
    state.className = ok ? "help help--ok" : "help help--error";
    state.textContent = data.message || str(ok ? "test_sent" : "failed");
    if (ok && ask) ask.hidden = false;
    document.body.dataset.rein = ok ? "cheer" : "worried";
  });
}

export function init() {
  const form = $("#ob-form");
  if (!form) return;
  $("[data-autofocus]")?.focus();
  form.addEventListener("change", () => syncPreview(form));
  syncPreview(form);
  initTest();
}
