/* Runs before first paint, so a theme picked on this device never flashes the other one.
 * A classic script on purpose: modules are deferred and would paint first. */
try {
  var theme = localStorage.getItem("mm-theme");
  if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
  else if (theme === "system") delete document.documentElement.dataset.theme;
} catch (e) { /* storage blocked: the saved setting or the device decides */ }
