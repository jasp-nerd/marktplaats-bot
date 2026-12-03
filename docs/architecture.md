# How it works

One process, one event loop, one SQLite file. There is no queue server, no second database
and no worker fleet, because a tool watching a few dozen searches does not need any of that
and every extra moving part is another thing that can break at three in the morning.

```
                         ┌───────────┐  heap of searches by due time; one request budget
   Marktplaats ◀─ HTTP ──┤ scheduler │  for all of them; identical searches fetched once
   2dehands              └───────────┘
   2ememain                    │  one check: fetch → what is new → filters → verdict
                               ▼
                         ┌──────────┐
                         │  SQLite  │  searches, listings, seen ids, rejections, outbox,
                         └──────────┘  watches, settings, AI verdicts
                               │  claim in order, one worker per destination
                               ▼
                         dispatcher ──▶ Telegram · Discord · ntfy · Apprise · webhook
                               ▲
                     ai ───────┘  verdict for a sent alert: the message is edited in place

   watcher     re-reads watched listings and sellers on a slow shared budget
   watchdog    notices a search or a whole site that stopped working, and says so
   heartbeat   writes a timestamp the health check reads, pings an uptime URL if set
   web         the dashboard, setup wizard and RSS feeds, over the same database
   bot         the Telegram bot: paste a link to add a search, buttons on every alert
```

## The parts

**`marktplaats/`** is everything that talks to Marktplaats. One JSON endpoint does the
work: `GET /lrp/api/search` on `www.marktplaats.nl`, `www.2dehands.be` or `www.2ememain.be`,
the same request the website makes in your browser. No login, no cookies, no special
headers. `urls.py` turns a pasted address-bar URL (path segments such as `/q/racefiets/`
and `/l/fietsen-en-brommers/`, plus the `#postcode:...|distanceMeters:...` part) into a
`SearchSpec`, and a `SearchSpec` into request parameters, so a search is stored as what it
means rather than as a URL. `client.py` holds every call: the search, a listing's own page
(exact placement time, bids, seller details), a seller's profile and listings, and the
reachability check behind the dashboard's diagnosis. `transport.py` keeps the HTTP client
swappable: plain httpx by default, curl_cffi for `HTTP_IMPERSONATE`, and a
replay-from-disk transport for `FETCH_MODE=mock`. `parse.py` turns Marktplaats' JSON into
models, forgiving a missing field rather than losing the page. `taxonomy.py`
feeds the dashboard's search builder with Marktplaats' own categories and filters.
`canary.py` is the weekly live check CI runs. `models.py` is the contract the rest of the
app relies on: a `Listing` with its id as a string (`m123` for a private seller, `a123` for
a business), money in whole cents, the price type (Vraagprijs, Bieden, Gratis, ...), place
and distance, seller, photos, and whether it is a paid placement.

**`engine/`** decides. `scheduler.py` keeps every search in a heap ordered by when it is
next due, groups searches that ask Marktplaats the same thing, and stretches intervals
when the searches together would need more than the request budget. `pacing.py` is that
budget: requests spaced evenly, and one cooldown for the whole address after a refusal.
`poller.py` runs one check and works out what is genuinely new. `judge.py` and
`filters.py` apply your rules and say why they skipped anything, `quiet.py` knows when a
search should not wake anyone, `ai.py` asks for verdicts after an alert (or before it, in
gate mode), `watcher.py` runs listing and seller watches, `watchdog.py` notices searches
and sites that stopped working, `health.py` assembles the status view, and `update/`
checks for and installs new versions. Outside `engine/`, `rules.py` holds what a search
is (`SearchDraft`, `SearchFilters`), `deals.py` the typical price and deal tiers, and
`validation.py` turns what someone typed into values a search can hold. The dashboard,
the command line and the Telegram bot all go through `validation.py`, so a bad search
cannot be stored whichever way it arrives.

**`ai/`** is the optional verdict. One interface for every provider: the OpenAI-compatible
chat API covers OpenRouter, OpenAI, Gemini, Groq, Ollama and LM Studio (`config.py` has a
preset for each), and two small adapters run the user's own Codex CLI or a command of
their choosing. `judge.py` turns a listing and the search's wish into a verdict with a
fixed JSON schema, `service.py` adds a cache by listing, wish and model, a limit on
parallel calls and the daily budget, and `hub.py` holds the one connection the running
app uses and swaps it when the dashboard saves a new one. `openrouter_oauth.py` is the
one-click OpenRouter sign-in. See [ai.md](ai.md).

**`deliver/`** gets alerts out. `render.py` decides once how a listing reads (price and
price type, distance, seller, the verdict when there is one) in the chosen language, and
each channel module only lays the result out. `dispatcher.py` runs one worker per
destination, claiming work from the outbox in order through a token bucket in
`ratelimit.py`. When a verdict arrives after the alert was sent, the dispatcher edits the
Telegram message or Discord post in place; ntfy and Apprise get a short follow-up instead.
`actions.py` signs the data behind Telegram's buttons, and `preview.py` renders the sample
alert the dashboard shows and the test it sends.

**`botctl/`** is the Telegram bot, the remote control for people who live on their phone.
It speaks Telegram's Bot API directly over httpx with long polling, sharing the HTTP
client with the Telegram sender. A chat is paired through a one-time code from the
dashboard. Paste a Marktplaats search link to follow it, a listing link to watch its
price, or a seller's page to follow their new listings. Buttons on every alert open, hide,
block the seller, watch the price, ask for an AI verdict or mute the search for an hour.
`/zoek` asks the AI for a search from a description and proposes it the same way as a
pasted link. `/lijst`, `/pauze`, `/hervat`, `/stil`, `/status`, `/postcode`, `/ai` and
`/help` (and their English and French names) do the rest. Only paired chats get an answer.

**`web/`** is the dashboard: FastAPI with server-rendered templates, a little JavaScript for
the live feed, nothing that needs a build step. The setup wizard walks a first-time user
from a pasted link to a test message on their phone. It reads and writes through the same
database as everything else, so a search added there is picked up without a restart.

**`i18n/`** holds every string a person reads, in Dutch, English and French
(`nl/`, `en/`, `fr/`, one file per area: alerts, bot, dashboard, wizard, engine), looked up
with `t(key, **values)`. The dashboard follows the language setting, or the browser's
language until one is chosen; alerts follow the language setting, Dutch until one is
chosen.

**`db/`** holds every SQL statement, split by what it is about (searches, listings,
outbox, destinations, watches, sellers, settings, AI verdicts, feed, stats, export), so a
schema change has one place to look.
Migrations in `db/migrations/` are applied at startup, each in one transaction, so a failed
upgrade leaves the database at the last version that fully applied.

**Getting back to it.** `instance.py` keeps one running copy per database and lets the
commands find it. A note next to the database means "stopped on purpose", so Stop sticks
across restarts while the installers' services still bring it back after a crash or an
update. `control.py` opens, starts and stops it through whichever service the installer set
up (launchd, systemd, the Windows launcher). `shortcuts.py` makes the icon that opens the
dashboard. `network.py` works out the addresses a phone can use.

Process settings (where the database lives, intervals, ports, logging) come from the
environment through `config.py`. Everything a person owns lives in the database:
searches, destinations, watches, the seller blocklist, the language, the AI provider and
the settings the dashboard changes. Three process settings live in both places: the
Telegram bot token, the dashboard password and whether other devices may connect. The
dashboard sets them and the running app follows at once; an environment variable for any
of them wins, and the dashboard says so instead of offering a control.

## Decisions worth explaining

### Anonymous only

Marktplaats' search answers anyone, with no cookie or token. Reading it as a logged-out
visitor means there are no credentials to store and no account to lose. It is also why
there is no buying, bidding or messaging: each of those needs the user's session, spends
or commits on their behalf, and puts their account at risk.

### Asking only for what is new

On a broad search the first few hundred results sorted by "newest" are paid DAGTOPPERs,
whose sort date is pushed days into the future, and Marktplaats never returns more than
30 rows per page once a sort is given. Polling page one would see nothing but
advertisements. So every check asks for `sortBy=SORT_INDEX&sortOrder=DECREASING`, 30 rows,
and `offeredSince` set to a window that starts at the later of 10 minutes ago, three
intervals ago, or the last successful check (never more than 24 hours back, or three
intervals for a search checked less often than every eight hours). Marktplaats
filters that on the real placement time, so the answer holds only ads placed inside the
window: usually a handful, often none. If more than 30 come back, the next pages are
fetched until a page holds nothing unseen, ten pages at most. A promoted ad inside the window was bought at
placement and is genuinely new, so it is kept and labelled rather than dropped.

### How fast is fast enough

Marktplaats adds a new ad to its search 4 to 8 seconds after it is placed (median about 6
seconds, measured in December 2026). Checking every 5 seconds puts an alert on the phone
6 to 14 seconds after placement; checking every second would save about 2 seconds and
multiply the traffic by five. So the default is 5 seconds per search and the minimum is 2.

Identical searches (two people in a household, or a search duplicated with different
filters) are fetched once per round and judged separately. One request budget covers
every search request, 4 a second by default and 15 at most; listing pages (for watches,
filters that need one, and the AI) have their own, stricter budget of one every two
seconds. When the searches together would need more, each is checked a little less often
instead, and the dashboard says so. From one home connection, Marktplaats answered 40
search requests a second for half a minute without complaint and refused a burst of 80 a
second for about 15 seconds; its listing pages are refused past about one a second.

### Errors are not interchangeable

| What happened | What it means | What we do |
|---|---|---|
| 403 from CloudFront | This address is being refused | Pause every request to all three sites for 10 s, then send one probe every 10 s until one gets through; resume at half speed and build back up over two minutes |
| 429 | Too fast | The same, honouring any longer wait Marktplaats asks for |
| 400, or a search that can never work | The search itself is wrong | Pause the search and say why; never retry it every 5 seconds |
| 200 with the wrong shape | Marktplaats changed something | Log it loudly, do not notify, let the watchdog and the canary tell people |
| Network error | Transient | Short backoff |

Retrying a 403 the way you would retry a timeout is how a 15-second block becomes a long
one. Measured refusals lasted 15 to 62 seconds and did not grow when probed every 10
seconds, so a fixed probe gets back sooner than a growing backoff would.

### Alerts are written before they are sent

Finding a listing and queueing its alerts happens in one transaction. Nothing is marked as
sent until the far end has accepted it, and a process killed mid-send returns its claimed
rows to the queue at startup. A unique index on the outbox means one listing reaches each
destination once, however many searches matched it. One worker per destination sends in
the order things were found, inside the platform's rate limits. Alerts that wait too long
expire instead of arriving as a stale flood.

### AI never holds up an alert

A verdict takes 3 to 8 seconds from a hosted model and longer from a local one, which is as
long as the whole detection. So by default the alert goes out first and the verdict is
added to the same message when it arrives. Only a search set to "Only what fits"
waits, for at most 8 seconds, and sends anyway if the model is too slow. The model's output
is a fixed schema it cannot step outside, so text in a listing can at worst produce a wrong
verdict, never an action.

## Deciding what is new

1. **The window.** `offeredSince` means only ads placed recently come back at all.
2. **What this search has already seen.** Each search keeps the ids it has decided about
   (`search_listings`), apart from the listings themselves, so deleting old listings never
   causes a repeat. Marktplaats' ids are nearly, but not strictly, in placement order, and
   a dagtopper bought at placement sits at the top for days, so a set of seen ids is used
   rather than "the highest id so far". Two searches that ask the same thing are fetched
   once and each judges the rows against its own seen-set.
3. **One ad, one alert.** 2dehands and 2ememain are one Belgian index shown in two
   languages, so an ad is keyed on the index and its id (`be:m123`, `nl:m123`), not on the
   website it was found on.

A search's first check records what it finds and tells you about none of it, unless
`FIRST_RUN_MODE=newest`, which sends exactly one so you can see delivery works. So is a
check more than an hour after the last good one (a laptop that slept through the night):
it records what turned up meanwhile without a morning flood of alerts.

## Deciding what is worth sending

The filters run cheapest first:

1. **The listing alone:** words that must or must not appear, the price and the price type,
   private sellers only, the seller blocklist, distance, photos, reserved and wanted ads,
   deals only, quiet hours.
2. **The listing's own page**, one extra request, only when a filter or the alert needs what
   search rows lack (the exact placement time, bids, how long the seller has been on
   Marktplaats), and only for listings that passed everything cheaper.
3. **The AI verdict**, only for listings that passed everything else, and only when the
   search has a wish and AI is on.

Every skipped listing is written to `rejections` with its reason, kept for a week (and at
most 200 per search). That is the Skipped tab on a search's page in the dashboard: a search
that stays quiet should be able to say why.

## Watches

A listing watch re-reads one listing's page every so often and speaks up when the price
drops, or the listing is reserved, available again, sold or removed. A seller watch
announces a seller's new listings. Listing watches share the listing-page budget and
seller watches the search budget with everything else, so they never become a second
source of blocks. Their alerts go through the same outbox as everything
else.

## Usage statistics

`telemetry/` records what [telemetry.md](telemetry.md) lists and sends it to PostHog
through `ingest.jaspnerd.dev`, the same mechanism as vinted-bot. Code anywhere calls
`telemetry.count`, `sample`, `event` or `milestone`; these do nothing until recording is
switched on, so they cost nothing in tests and for people who turned it off.

Rules for adding to it:

- **Names and values come from the code, never from the user.** A route's template, a
  channel's kind, a filter's name: yes. A search term, a wish, a URL, an id, free text: no.
- **Error text goes through `scrub.scrub`.** Add a pattern there before reporting a new
  kind of message that could quote something private.
- **Never change how the install id is made.** It keeps an install's history together.
- **Update telemetry.md in the same change** when something new is sent.

## Testing

`tests/unit` covers the decisions: URL parsing, filters, what counts as new, how a message
reads, pacing, the AI schema. `tests/integration` runs the real scheduler, dispatcher and
database against a scripted transport that replays responses recorded from Marktplaats
(`tests/fixtures/marktplaats/`), and covers the cases that decide whether this survives a
week alone: empty results, 403, 429, a response in a new shape, a crash mid-delivery, and
a restart not resending anything.

Nothing in the suite reaches the network. A separate weekly job (`canary.yml`) makes a few
real requests: that a search still answers in the expected shape, that `offeredSince` still
narrows the results, and that the listing page still parses. If Marktplaats changes
something, we hear about it from CI rather than from an issue.

Run it offline with invented searches and a month of history, the way the screenshots
were made (the mock scenario answers every search with an empty page, so nothing reaches
Marktplaats):

```bash
uv run python scripts/seed_demo.py /tmp/demo.db
MARKTPLAATS_MONITOR_DB_PATH=/tmp/demo.db MARKTPLAATS_MONITOR_FETCH_MODE=mock \
  MARKTPLAATS_MONITOR_MOCK_SCENARIO_DIR=scripts/demo/mock uv run marktplaats-monitor run
```
