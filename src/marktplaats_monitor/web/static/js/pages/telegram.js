/* Telegram in three stages on one screen: make a bot (the token is checked with Telegram
 * as it is pasted), connect a chat (a QR and a one-time code the bot claims by itself),
 * then test. Used by the setup wizard and the Meldingen page. */
import { $, $$, debounce, send, str } from "../lib/dom.js";
import { drawQr } from "../lib/qr.js";

const TOKEN = /^\d{5,}:[\w-]{30,}$/;

function stage(box, name) {
  const order = ["bot", "pair", "test"];
  const now = order.indexOf(name);
  $$("[data-tg-stage]", box).forEach((li) => {
    const i = order.indexOf(li.dataset.tgStage);
    li.classList.toggle("is-done", i < now);
    li.classList.toggle("is-now", i === now);
  });
  $$("[data-tg-step]", box).forEach((step) => { step.hidden = step.dataset.tgStep !== name; });
}

async function pair(box) {
  stage(box, "pair");
  const { ok, data } = await send("/destinations/telegram/pair", { id: $("[data-tg-id]", box)?.value || null });
  const wait = $("[data-tg-wait]", box);
  if (!ok) { wait.textContent = data.message || str("failed"); return; }
  const link = $("[data-tg-link]", box);
  link.href = data.link;
  link.hidden = false;
  const group = $("[data-tg-group]", box);
  if (group && data.group_link) { group.href = data.group_link; group.hidden = false; }
  $("[data-tg-command]", box).textContent = data.command;
  drawQr($("[data-tg-qr]", box), data.link);
  $("[data-tg-id]", box).value = data.id;
  const poll = setInterval(async () => {
    const answer = await send(`/destinations/telegram/pair/${data.id}`, null, "GET");
    if (!answer.data.paired) return;
    clearInterval(poll);
    $("[data-tg-chat]", box).textContent = answer.data.chat || "";
    stage(box, "test");
    box.dispatchEvent(new CustomEvent("mm:paired", { bubbles: true }));
  }, 2000);
}

function initBox(box) {
  const input = $("[data-tg-token]", box);
  const state = $("[data-tg-token-state]", box);
  const check = async () => {
    const token = input.value.trim();
    if (!TOKEN.test(token)) {
      state.className = "help";
      state.textContent = token ? str("tg_token_shape") : "";
      return;
    }
    state.className = "help";
    state.textContent = str("tg_checking");
    const { ok, data } = await send("/destinations/telegram/token", { token });
    if (!ok) { state.className = "help help--error"; state.textContent = data.message || str("tg_token_bad"); return; }
    state.className = "help help--ok";
    state.textContent = str("tg_found", { bot: data.bot });
    $$("[data-tg-bot]", box).forEach((n) => { n.textContent = `@${data.bot}`; });
    input.value = ""; // kept by the app now; never sent back into the page
    setTimeout(() => pair(box), 900);
  };
  input?.addEventListener("input", debounce(check, 400));
  input?.addEventListener("paste", () => setTimeout(check, 0));
  $("[data-tg-pair]", box)?.addEventListener("click", () => pair(box));
  if (box.dataset.tgStart) stage(box, box.dataset.tgStart);
}

export function init() {
  $$("[data-tg]").forEach(initBox);
}
