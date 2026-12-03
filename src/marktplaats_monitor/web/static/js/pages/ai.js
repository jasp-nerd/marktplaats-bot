/* The AI provider card (setup and Settings): show the fields of the picked provider and
 * test the connection before saving. The OpenRouter button is a plain link: the app
 * sends the browser to OpenRouter and gets the key back on its own address. */
import { $, $$, send, str } from "../lib/dom.js";

export function init() {
  $$("[data-ai]").forEach((box) => {
    const result = $("[data-ai-result]", box);
    $("[data-ai-test]", box)?.addEventListener("click", async (event) => {
      const button = event.currentTarget;
      button.disabled = true;
      result.className = "help";
      result.textContent = str("ai_testing");
      const form = box.closest("form");
      const { ok, data } = await send("/api/ai/test", new FormData(form));
      button.disabled = false;
      result.className = ok ? "help help--ok" : "help help--error";
      result.textContent = data.message || str(ok ? "ai_ok" : "failed");
    });
    // "Other (OpenAI-compatible)" needs the service's address and a model; the rest know
    // theirs, so their model is optional.
    const service = $("[data-ai-service]", box);
    const custom = $("[data-ai-custom]", box);
    const optional = $("[data-ai-optional]", box);
    service?.addEventListener("change", () => {
      const other = service.value === "custom";
      if (custom) custom.hidden = !other;
      if (optional) optional.hidden = other;
    });
    // A test's answer is about the choice it tested: another choice clears it.
    box.addEventListener("change", () => { result.className = "help"; result.textContent = ""; });
  });
}
