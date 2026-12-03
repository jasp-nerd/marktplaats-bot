/* QR codes for phone links (Telegram pairing, BotFather, ntfy). Uses the vendored
 * qrcode.js (MIT), loaded as a classic script by the pages that need it. */
export function drawQr(box, text) {
  if (!box || !window.qrcode || !text) return;
  const code = window.qrcode(0, "M");
  code.addData(text);
  code.make();
  // createSvgTag builds markup from our own text only; no outside input reaches innerHTML.
  box.innerHTML = code.createSvgTag({ cellSize: 4, margin: 0, scalable: true });
}

export function init() {
  document.querySelectorAll("[data-qr]").forEach((box) => drawQr(box, box.dataset.qr));
}
