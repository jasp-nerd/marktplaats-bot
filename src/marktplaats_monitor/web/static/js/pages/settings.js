/* Settings: the side menu follows the section on screen, and the phone switch waits for
 * the server to move. Turning phone access on or off makes the server listen on another
 * address (POST /settings/phone answers {ok, message}); GET /api/access says
 * {listening_on, wanted, addresses, error} until it has moved, then the page reloads. */
import { $$, send, str } from "../lib/dom.js";
import { toast } from "../lib/toast.js";
import { showErrors } from "../ui/forms.js";

function initMenu() {
  const links = $$(".settings__nav a");
  if (!links.length || !window.IntersectionObserver) return;
  const watcher = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      links.forEach((a) => a.setAttribute("aria-current", String(a.hash === `#${entry.target.id}`)));
    }
  }, { rootMargin: "-30% 0px -60% 0px" });
  $$(".ssec[id]").forEach((section) => watcher.observe(section));
}

const MOVE_TRIES = 20;

async function waitForMove() {
  for (let i = 0; i < MOVE_TRIES; i += 1) {
    await new Promise((resolve) => { setTimeout(resolve, 500); });
    try {
      const { data } = await send("/api/access", null, "GET");
      if (data.error || data.listening_on === data.wanted) break;
    } catch { /* between addresses for a moment: ask again */ }
  }
  location.reload();
}

function initPhone() {
  document.addEventListener("submit", async (event) => {
    const form = event.target;
    if (!form.matches("form[data-phone]")) return;
    event.preventDefault();
    const { ok, data } = await send(form.action, new FormData(form));
    if (!ok) { showErrors(form, { "": data.message || str("failed") }); return; }
    toast(data.message || str("saved"));
    waitForMove();
  });
}

export function init() {
  initMenu();
  initPhone();
}
