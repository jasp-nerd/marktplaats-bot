/* The one script every page loads. Each part looks for its own markup and does nothing
 * on pages without it, so there is no per-page wiring to keep in step. */
import * as qr from "./lib/qr.js";
import * as toast from "./lib/toast.js";
import * as forms from "./ui/forms.js";
import * as shell from "./ui/shell.js";
import * as update from "./ui/update.js";
import * as ai from "./pages/ai.js";
import * as editor from "./pages/editor.js";
import * as feed from "./pages/feed.js";
import * as searches from "./pages/searches.js";
import * as settings from "./pages/settings.js";
import * as telegram from "./pages/telegram.js";
import * as wizard from "./pages/wizard.js";

for (const part of [toast, shell, forms, update, qr, feed, searches, editor, telegram, ai, wizard, settings]) {
  part.init();
}
