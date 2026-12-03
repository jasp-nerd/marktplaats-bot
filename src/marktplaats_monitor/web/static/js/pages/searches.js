/* Zoekopdrachten: pause or resume a search with its switch, and filter the list. */
import { $, $$, send, str } from "../lib/dom.js";
import { toast } from "../lib/toast.js";

export function init() {
  const list = $("[data-searches]");
  if (!list) return;
  list.addEventListener("change", async (event) => {
    const toggle = event.target.closest("[data-pause-toggle]");
    if (!toggle) return;
    const row = toggle.closest(".srow");
    const { ok, data } = await send(`/searches/${row.dataset.id}/pause`, { paused: !toggle.checked });
    if (!ok) { toggle.checked = !toggle.checked; toast(data.message || str("failed")); return; }
    row.classList.toggle("is-paused", !toggle.checked);
    const pill = $(".srow__main .status", row);
    if (pill && data.status) { pill.className = `status status--${data.status}`; pill.textContent = data.status_text; }
    const why = $(".srow__why", row);
    if (why && data.why) why.textContent = data.why;
    toast(data.message || str(toggle.checked ? "resumed" : "paused"));
  });
  const filter = $("[data-search-filter]");
  filter?.addEventListener("input", () => {
    const words = filter.value.trim().toLowerCase();
    $$(".srow", list).forEach((row) => { row.hidden = Boolean(words) && !row.dataset.name.toLowerCase().includes(words); });
  });
}
