/* What every page has: the theme switch, the check ring around Rein, dialogs, copy
 * buttons, the offline banner and the one-time time zone hint. */
import { $, $$, send, store, str } from "../lib/dom.js";
import { toast } from "../lib/toast.js";

const root = document.documentElement;
const isDark = () => (root.dataset.theme ? root.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches);

function paintThemeButtons() {
  $$("[data-theme-toggle]").forEach((button) => {
    button.setAttribute("aria-label", str(isDark() ? "theme_light" : "theme_dark"));
    const use = $("use", button);
    if (use) use.setAttribute("href", isDark() ? "#i-sun" : "#i-moon");
  });
}

function initTheme() {
  paintThemeButtons();
  document.addEventListener("click", (event) => {
    if (!event.target.closest("[data-theme-toggle]")) return;
    const theme = isDark() ? "light" : "dark";
    root.dataset.theme = theme;
    store.set("mm-theme", theme);
    paintThemeButtons();
  });
}

/* The ring around Rein fills up towards the next check, then starts again. */
function initRing() {
  const mark = $(".brand__mark");
  if (!mark) return;
  const start = parseFloat(mark.dataset.tick || "1");
  const left = parseInt(mark.dataset.nextCheck || "", 10);
  mark.style.setProperty("--tick", String(start));
  if (Number.isNaN(left) || left <= 0) return;
  const total = left / Math.max(1 - start, 0.05);
  let remaining = left;
  setInterval(() => {
    remaining = remaining <= 1 ? total : remaining - 1;
    mark.style.setProperty("--tick", (1 - remaining / total).toFixed(3));
  }, 1000);
}

function initDialogs() {
  document.addEventListener("click", (event) => {
    const opener = event.target.closest("[data-open]");
    if (opener) {
      const dialog = document.getElementById(opener.dataset.open);
      if (dialog && dialog.showModal) { event.preventDefault(); dialog.showModal(); }
      return;
    }
    const closer = event.target.closest("[data-close]");
    if (closer) closer.closest("dialog")?.close();
    // A click on the backdrop closes a dialog.
    if (event.target instanceof HTMLDialogElement) event.target.close();
  });
  // Forms that ask first: data-confirm names the dialog; its [data-confirm-go] submits.
  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (!form.dataset.confirm || form.dataset.confirmed) return;
    const dialog = document.getElementById(form.dataset.confirm);
    if (!dialog) return;
    event.preventDefault();
    dialog.showModal();
    $("[data-confirm-go]", dialog)?.addEventListener("click", () => {
      form.dataset.confirmed = "1";
      form.requestSubmit();
    }, { once: true });
  });
}

function initSmall() {
  document.addEventListener("click", async (event) => {
    const copy = event.target.closest("[data-copy]");
    if (copy) {
      try { await navigator.clipboard.writeText(copy.dataset.copy); toast(str("copied")); }
      catch { toast(str("copy_failed")); }
    }
    if (event.target.closest("[data-reload]")) location.reload();
    const reveal = event.target.closest("[data-reveal]");
    if (reveal) {
      const input = document.getElementById(reveal.dataset.reveal);
      if (input) input.type = input.type === "password" ? "text" : "password";
    }
  });
  // A select that applies itself: the filter row on Finds, the period on Status.
  document.addEventListener("change", (event) => {
    if (event.target.matches("[data-autosubmit]")) event.target.form?.requestSubmit();
  });
  // One click per submit: a double click must not add the same search twice.
  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (event.defaultPrevented || form.dataset.json) return;
    setTimeout(() => $$("button[type=submit], button:not([type])", form).forEach((b) => { b.disabled = true; }), 0);
  });
}

/* Told once by the browser when the computer's own time zone could not be read. Sent as
 * {timezone_guess}: the server only takes it while no zone was chosen or set. */
function initTimezone() {
  if (!document.body.hasAttribute("data-guess-tz")) return;
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  if (zone) send("/settings", { timezone_guess: zone });
}

/* Shown when the live stream (feed.js) loses the app; hidden when it is back. */
export function setOffline(offline) {
  const banner = $("#offline-banner");
  if (banner) banner.hidden = !offline;
}

export function init() {
  initTheme();
  initRing();
  initDialogs();
  initSmall();
  initTimezone();
}
