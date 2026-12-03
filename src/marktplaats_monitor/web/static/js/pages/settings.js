/* Settings: the side menu follows the section on screen, and the phone switch waits for
 * the server to move. Turning phone access on or off makes the server listen on another
 * address (POST /settings/phone answers {ok, message}); GET /api/access says
 * {listening_on, wanted, addresses, error} until it has moved, then the page reloads. */
import { $$, send, str } from "../lib/dom.js";
import { toast } from "../lib/toast.js";
import { showErrors } from "../ui/forms.js";

/* The side menu marks the section at the top of the screen. A short section (Marktplaats)
 * never reaches the middle of the screen, so a picked one stays marked until the reader
 * scrolls themselves; at the very bottom the last section is the one being read. */
function initMenu() {
  const links = $$(".settings__nav a");
  const sections = $$(".ssec[id]");
  if (!links.length || !sections.length) return;
  const mark = (id) => links.forEach((a) => a.setAttribute("aria-current", String(a.hash === `#${id}`)));
  let picked = null;
  const follow = () => {
    if (picked) return;
    const line = (parseFloat(getComputedStyle(sections[0]).scrollMarginTop) || 0) + 24;
    let current = sections[0];
    for (const section of sections) if (section.getBoundingClientRect().top <= line) current = section;
    if (innerHeight + scrollY >= document.documentElement.scrollHeight - 2) current = sections[sections.length - 1];
    mark(current.id);
  };
  links.forEach((a) => a.addEventListener("click", () => { picked = a.hash.slice(1); mark(picked); }));
  const letGo = () => { picked = null; };
  for (const type of ["wheel", "touchmove", "keydown"]) addEventListener(type, letGo, { passive: true });
  addEventListener("scroll", follow, { passive: true });
  if (sections.some((s) => `#${s.id}` === location.hash)) { picked = location.hash.slice(1); mark(picked); } else follow();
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
