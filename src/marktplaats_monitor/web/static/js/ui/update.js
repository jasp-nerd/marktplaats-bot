/* The update banner. The upgrade runs in the app; this only shows its progress and
 * reloads once the new version answers. Hiding the banner is remembered in this browser
 * (localStorage) until a newer version is out; the Settings row stays. */
import { $, $$, send, store, str } from "../lib/dom.js";

function paint(banner, status) {
  const text = $("[data-update-text]", banner);
  if (text && status.message) text.textContent = status.message;
  const button = $("[data-update-now]", banner);
  if (button) {
    button.hidden = ["upgrading", "restarting", "installed"].includes(status.phase);
    button.textContent = status.phase === "failed" ? str("try_again") : button.textContent;
  }
}

function watch(banner, boot) {
  const timer = setInterval(async () => {
    try {
      const { data } = await send("/api/update", null, "GET");
      paint(banner, data);
      if (data.boot && boot && data.boot !== boot) { clearInterval(timer); location.reload(); }
      if (data.phase === "failed" || data.phase === "idle") clearInterval(timer);
    } catch { /* restarting: the next tick asks again */ }
  }, 1500);
}

const DISMISSED = "mm-update-dismissed";

function bind(box) {
  if (box.dataset.updateBusy) watch(box, box.dataset.updateBusy);
  $("[data-update-now]", box)?.addEventListener("click", async () => {
    const { data } = await send("/api/update");
    paint(box, data);
    watch(box, data.boot);
  });
  const dismiss = $("[data-dismiss-update]", box);
  if (!dismiss) return;
  if (!box.dataset.updateBusy && store.get(DISMISSED) === box.dataset.update) box.hidden = true;
  dismiss.addEventListener("click", () => {
    box.hidden = true;
    store.set(DISMISSED, box.dataset.update);
  });
}

/* The banner above every page, and the Updates row in Settings. */
export function init() {
  $$("[data-update]").forEach(bind);
}
