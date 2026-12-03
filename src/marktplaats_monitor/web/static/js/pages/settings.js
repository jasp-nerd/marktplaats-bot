/* Settings: the side menu follows the section on screen. */
import { $$ } from "../lib/dom.js";

export function init() {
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
