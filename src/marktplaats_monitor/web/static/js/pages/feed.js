/* Vondsten: list or photo view, the listing actions and menu, the live stream of new
 * finds, "show older" and the keyboard shortcuts. Rows are rendered by the server
 * (the same macro as the page), so a live row looks exactly like a loaded one. */
import { $, $$, send, store, str, strn } from "../lib/dom.js";
import { toast } from "../lib/toast.js";
import { setOffline } from "../ui/shell.js";

const feed = () => document.getElementById("feed");
const rowOf = (node) => node?.closest(".lst");

function setView(view) {
  const list = feed();
  if (!list) return;
  list.classList.toggle("feed--grid", view === "grid");
  $$("[data-view]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.view === view)));
  store.set("mm-view", view);
}

/* The page's own "nothing here" card follows the rows: shown once the last one goes. */
function reflectEmpty() {
  const card = $("[data-feed-empty]");
  if (card) card.hidden = $$(".lst", feed()).some((r) => !r.hidden);
}

/* The "Hidden" chip shows once something is hidden. Hides on this page are counted, so
 * undoing the last of them takes the chip away again, unless the page came with it. */
let hiddenHere = 0;
function hiddenChip(change) {
  const chip = $("[data-hidden-chip]");
  if (!chip) return;
  if (chip.dataset.shownBefore === undefined) chip.dataset.shownBefore = String(!chip.hidden);
  hiddenHere = Math.max(0, hiddenHere + change);
  chip.hidden = hiddenHere === 0 && chip.dataset.shownBefore !== "true";
}

async function act(row, action) {
  const id = row.dataset.itemId;
  const hiddenView = feed()?.hasAttribute("data-hidden-view");
  if (action === "save") {
    const button = $("[data-act=save]", row);
    const saved = button.getAttribute("aria-pressed") !== "true";
    const { ok } = await send(`/api/items/${id}/mark`, { mark: saved ? "saved" : "unsaved" });
    if (ok) { button.setAttribute("aria-pressed", String(saved)); toast(str(saved ? "saved_find" : "unsaved_find")); }
  } else if (action === "hide") {
    const { ok } = await send(`/api/items/${id}/mark`, { mark: hiddenView ? "shown" : "hidden" });
    if (!ok) return;
    row.hidden = true;
    if (!hiddenView) hiddenChip(+1);
    reflectEmpty();
    toast(str(hiddenView ? "unhidden" : "hidden"), hiddenView ? {} : {
      action: str("undo"),
      onAction: async () => {
        const { ok: undone } = await send(`/api/items/${id}/mark`, { mark: "shown" });
        if (!undone) { toast(str("failed")); return; }
        row.hidden = false;
        hiddenChip(-1);
        reflectEmpty();
      },
    });
  } else if (action === "block") {
    const dialog = document.getElementById("block-confirm");
    dialog.showModal();
    $("[data-block-confirm]", dialog).onclick = async () => {
      dialog.close();
      const { ok } = await send(`/api/items/${id}/block-seller`);
      if (!ok) return;
      $$(`.lst[data-seller="${row.dataset.seller}"]`).forEach((r) => { r.hidden = true; });
      reflectEmpty();
      toast(str("blocked"));
    };
  } else if (action === "watch" || action === "follow" || action === "ai") {
    const path = { watch: "watch", follow: "follow-seller", ai: "ai" }[action];
    const { ok, data } = await send(`/api/items/${id}/${path}`);
    // The server's own words: "already on your watchlist", "the verdict is already in".
    toast(data?.message || str(ok ? `${action}_ok` : "failed"));
  } else if (action === "copy") {
    try { await navigator.clipboard.writeText(row.dataset.url); toast(str("copied")); } catch { toast(str("copy_failed")); }
  } else if (action === "open") {
    window.open(row.dataset.url, "_blank", "noopener");
  }
}

/* One menu for every row, moved next to the "..." that opened it. */
function initMenu() {
  const menu = document.getElementById("item-menu");
  if (!menu) return;
  let current = null;
  const close = () => {
    if (menu.hidden) return;
    menu.hidden = true;
    current?.setAttribute("aria-expanded", "false");
    current?.focus();
  };
  document.addEventListener("click", (event) => {
    const opener = event.target.closest("[data-menu=item-menu]");
    if (opener) {
      event.preventDefault();
      if (!menu.hidden && current === opener) { close(); return; }
      current = opener;
      const row = rowOf(opener);
      menu.dataset.for = row.dataset.itemId;
      $("[data-act=open]", menu).href = row.dataset.url;
      menu.hidden = false;
      const box = opener.getBoundingClientRect();
      const left = Math.min(box.right - menu.offsetWidth, innerWidth - menu.offsetWidth - 8);
      const top = box.bottom + menu.offsetHeight + 8 > innerHeight ? box.top - menu.offsetHeight - 6 : box.bottom + 6;
      menu.style.setProperty("left", `${Math.max(8, left)}px`);
      menu.style.setProperty("top", `${Math.max(8, top)}px`);
      opener.setAttribute("aria-expanded", "true");
      $("a, button", menu)?.focus();
      return;
    }
    const item = event.target.closest("#item-menu [data-act]");
    if (item) {
      const row = $(`.lst[data-item-id="${menu.dataset.for}"]`);
      if (item.dataset.act !== "open") event.preventDefault();
      close();
      if (row && item.dataset.act !== "open") act(row, item.dataset.act);
      return;
    }
    if (!menu.contains(event.target)) close();
  });
  document.addEventListener("keydown", (event) => { if (event.key === "Escape") close(); });
}

function initActions() {
  feed()?.addEventListener("click", (event) => {
    const button = event.target.closest(".lst__actions [data-act]");
    if (!button) return;
    event.preventDefault();
    act(rowOf(button), button.dataset.act);
  });
}

function append(list, html, atTop) {
  const box = document.createElement("template");
  box.innerHTML = html; // our own server's rendering of the listing macro
  if (atTop) list.prepend(box.content); else list.append(box.content);
}

function initOlder() {
  document.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-older]");
    if (!button) return;
    const params = new URLSearchParams(location.search);
    params.set("before", button.dataset.older);
    const { ok, data } = await send(`/api/finds?${params}`, null, "GET");
    if (!ok) { toast(str("failed")); return; }
    append(feed(), data.html, false);
    if (data.more) button.dataset.older = data.more; else button.closest("[data-older-row]").remove();
  });
}

/* New finds arrive over Server-Sent Events. Someone scrolled down doesn't see a row
 * arrive at the top, so a pill counts them instead. */
function initLive() {
  const list = feed();
  if (!list || !list.dataset.live || list.hasAttribute("data-filtered") || !window.EventSource) return;
  const pill = $("[data-newpill]");
  let unseen = 0;
  const atTop = () => list.getBoundingClientRect().top > -40;
  const badge = $$("[data-new-count]");
  pill?.addEventListener("click", () => { list.scrollIntoView({ behavior: "smooth" }); unseen = 0; pill.hidden = true; });
  const stream = new EventSource(`/api/live?after=${encodeURIComponent(list.dataset.live)}`);
  stream.addEventListener("open", () => setOffline(false));
  stream.addEventListener("error", () => setOffline(stream.readyState !== EventSource.OPEN));
  const counts = $("[data-counts]");
  const number = new Intl.NumberFormat(document.documentElement.lang || "nl");
  stream.addEventListener("find", (event) => {
    const data = JSON.parse(event.data);
    list.hidden = false;
    append(list, data.html, true);
    reflectEmpty();
    if (counts) {
      const [total, today] = counts.dataset.counts.split(" ").map((n) => (parseInt(n, 10) || 0) + 1);
      counts.dataset.counts = `${total} ${today}`;
      $("[data-total]", counts).textContent = strn("total", total).replace(String(total), number.format(total));
      $("[data-today]", counts).textContent = str("today_n", { n: number.format(today) });
    }
    if (!atTop() && pill) {
      unseen += 1;
      pill.hidden = false;
      $("[data-newpill-text]", pill).textContent = strn("new_finds", unseen);
    }
    if (document.hidden) {
      badge.forEach((b) => { b.hidden = false; b.textContent = String((parseInt(b.textContent || "0", 10) || 0) + 1); });
    }
  });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) badge.forEach((b) => { b.hidden = true; b.textContent = ""; });
  });
}

function initKeys() {
  const list = feed();
  if (!list) return;
  let cursor = -1;
  const rows = () => $$(".lst", list).filter((r) => !r.hidden);
  document.addEventListener("keydown", (event) => {
    if (event.metaKey || event.ctrlKey || event.altKey || event.target.closest("input, textarea, select, dialog")) return;
    const all = rows();
    if (event.key === "/") { event.preventDefault(); document.getElementById("q")?.focus(); return; }
    if (event.key === "?") { document.getElementById("keys")?.showModal(); return; }
    if (event.key === "j" || event.key === "k") {
      cursor = Math.max(0, Math.min(all.length - 1, cursor + (event.key === "j" ? 1 : -1)));
      all.forEach((r, i) => r.classList.toggle("is-cursor", i === cursor));
      all[cursor]?.scrollIntoView({ block: "nearest" });
      return;
    }
    const row = all[cursor];
    const action = { o: "open", s: "save", h: "hide", b: "block", w: "watch" }[event.key];
    if (row && action) act(row, action);
  });
}

export function init() {
  if (!feed()) return;
  const saved = store.get("mm-view");
  if (saved === "grid" || saved === "list") setView(saved);
  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-view]");
    if (button) setView(button.dataset.view);
  });
  initMenu();
  initActions();
  initOlder();
  initLive();
  initKeys();
}
