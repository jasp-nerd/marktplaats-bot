# Configuration

Nobody needs to edit a file. Everything a normal setup needs is in the dashboard (or the
Telegram bot); the environment is for servers and Docker setups that want a value fixed in
place.

**In the dashboard**, stored in the database and changed while the app runs:

| What | Where | Environment variable that overrides it |
|---|---|---|
| Searches, places for alerts, routing, watches, blocked sellers | Searches, Alerts, Watchlist, Settings (Your data) | none |
| Language of the dashboard and the alerts (Nederlands, English, Français) | Settings, General. Until you pick one, the dashboard follows your browser's language and alerts are in Dutch | none |
| The optional AI verdict: provider, key, model, daily maximum | Settings, AI verdict. See [ai.md](ai.md) | none |
| Telegram bot token | Alerts: paste it when adding Telegram | `TELEGRAM_BOT_TOKEN` |
| Dashboard password | Settings, Phone and password | `WEB_AUTH_TOKEN` |
| Who can open the dashboard | Settings, Phone and password, "Open on your phone" | `WEB_HOST` |
| Usage statistics | Settings, Your data, "Share anonymous counts" | `TELEMETRY` |
| Time zone, theme, deal labels, update checks, health check address | Settings | `TIMEZONE` (the dashboard's choice wins over it) |

**The environment wins when it says something.** If one of the overridable variables is
set, in the environment or in the `.env` file, the app uses it and the dashboard shows it
as set by the environment, with no control to change it. A dashboard switch that quietly
overrode a compose file or a service unit would come back wrong at the next deploy.

**Everything else is environment only**: where the database is, how often to check, how to
log, ports. Read once at startup and listed below. Settings, Marktplaats shows the request
budget in use, read-only.

**Coming from 1.x?** Version 2.0 is a complete rebuild. It does not read 1.x's
`config.yaml`, its unprefixed `DB_PATH` or `APPRISE_URLS` lines, or `data/monitor.sqlite3`.
Add your searches again in the dashboard by pasting their Marktplaats links, and your
places for alerts under Alerts.

## Environment variables

Every variable is prefixed `MARKTPLAATS_MONITOR_`. All of them are optional.
[`.env.example`](../.env.example) has the same list with comments, ready to copy. With
Docker, set them in the `environment:` block of `docker-compose.yml` and run
`docker compose up -d` afterwards.

A `MARKTPLAATS_MONITOR_` name the app doesn't know, such as a typo or a setting from an
older version, is ignored, and the log lists it at startup. Other programs' variables in a
shared `.env` (`PUID` and the like) are ignored without a word. A value it can't use stops
it with a one-paragraph message naming the setting and what is wrong with it.

Besides the environment, the app reads a file called `.env` **in the folder you start it
from** (the current directory, not the folder the app is installed in). Variables set in
the environment win over the file. So start it from the folder that holds your own `.env`,
and be aware that starting it inside another checkout of this project picks up that
checkout's `.env`, Telegram token and all.

### Storage

| Variable | Default | What it does |
|---|---|---|
| `DB_PATH` | see below | Where the SQLite file lives. Already set to `/data/app.db` in the container. |
| `ITEM_RETENTION_DAYS` | `30` | Delete stored listings older than this. Does not cause anything to be re-sent: what each search and each watch has already seen is kept separately, in a much smaller form. |
| `KEEP_RAW_JSON` | `false` | Keep each listing's full API payload. Handy when debugging a parsing problem; stores more seller data than notifications need. |

Unset outside a container, the database goes in your user data folder:
`~/.local/share/marktplaats-monitor/app.db` on Linux,
`~/Library/Application Support/marktplaats-monitor/app.db` on macOS,
`%LOCALAPPDATA%\marktplaats-monitor\app.db` on Windows. That way it doesn't matter which
folder you start the app from. `marktplaats-monitor migrate` prints the path it used.

### Time

| Variable | Default | What it does |
|---|---|---|
| `TIMEZONE` | this computer's time zone | IANA time zone such as `Europe/Amsterdam` or `Europe/Brussels`, used for quiet hours, the stats page and the time stamps in the log (with their UTC offset). Falls back to the standard `TZ` variable, then to the computer's own zone (UTC if it can't be told). A `TZ` it can't read, such as the POSIX forms `:/etc/localtime` or `CET-1CEST,M3.5.0,M10.5.0/3`, is logged as a warning and the computer's own zone used instead. The dashboard's settings page can override it. |

### Checking

| Variable | Default | What it does |
|---|---|---|
| `POLL_DEFAULT_INTERVAL_S` | `5` | Seconds between checks for a newly added search. Per-search values override it. The shortest is 2. |
| `FIRST_RUN_MODE` | `silent` | What a brand-new search does first time: `silent` notifies nothing, `newest` sends exactly one listing so you can confirm delivery works. |
| `REQUEST_TIMEOUT_S` | `15` | How long to wait for Marktplaats before giving up on one request. |

**How fast that is**, measured in December 2026: a new ad shows up in Marktplaats' search 4
to 8 seconds after the seller places it (about 6 seconds typically), and no tool can see it
before that. With a check every 5 seconds, an alert usually goes out 6 to 14 seconds after
the ad was placed. Checking every 2 seconds shaves a couple of seconds off; faster than
that finds nothing sooner, because the search itself is the slow part.

**What each check asks for.** Every check is one request: the search's own filters, sorted
newest first, limited to ads placed since shortly before the last check (Marktplaats'
"aangeboden sinds" filter, `offeredSince`). That keeps the answer small, and it is why
Topadvertenties and dagtoppers that are days old but get pushed to the top again never
show up as new. A promoted ad that really was placed just now is new, so it is kept and
labelled as promoted. Only when more than 30 new ads arrived since the last check (a very
broad search, or after a gap) does a check ask for a second page. Two searches that ask
Marktplaats exactly the same thing are fetched once per round and judged separately.

**After a gap** (the app was off, the computer asleep, Marktplaats refusing for a while),
the first check back asks for everything placed since the last check that worked, up to 24
hours back, so nothing placed in between is missed by accident. A gap of up to an hour is
announced as usual; after a longer one, what turned up meanwhile is recorded quietly (it
is on the dashboard), so a laptop waking in the morning does not send a night's worth of
alerts at once.

A search's first check records everything it finds and tells you about none of it, unless
`FIRST_RUN_MODE=newest`. You only hear about ads placed after you added the search.

### Staying unblocked

| Variable | Default | What it does |
|---|---|---|
| `MAX_REQUESTS_PER_S` | `4` | Search requests per second from this computer, for all three sites together: Marktplaats counts them per address, about 1,500 a minute. Requests are spaced evenly, never sent in bursts. When your searches would need more, the most frequent ones are checked a little less often instead of all of them being refused: 30 searches every 5 seconds need 6 a second, so each is checked about every 9 seconds. The dashboard and `marktplaats-monitor status` show the interval actually used. Identical searches are fetched once. The highest allowed is 15. |
| `DETAIL_REQUESTS_PER_S` | `0.5` | Listing pages read per second, for filters that need one (seller account age, bids), watched listings and AI verdicts. Marktplaats refuses more than about one a second for these, so the highest allowed is 1. An alert never waits for a listing page unless its search uses such a filter. |
| `HTTP_IMPERSONATE` | `false` | Make requests present a real browser's TLS fingerprint. Needs the `impersonate` extra. Marktplaats doesn't ask for this today; only worth turning on if you are being refused while the same search loads fine in a browser. |
| `PROXY` | unset | Send every request through this proxy URL, such as `http://user:pass@host:3128`. Rarely needed. |

Why 4: from one home connection in December 2026, Marktplaats answered 20 requests a
second for a minute and 40 a second for half a minute without a single refusal. A burst of
80 a second was refused (a 403 from its CloudFront firewall) for about 15 seconds. Four a
second covers twenty searches checked every 5 seconds with room to spare.

When Marktplaats refuses (403) or says "too many requests" (429), the app pauses **every**
request to all three sites, not just the search that hit it: Marktplaats counts per
address, not per site. After 10 seconds (or the wait Marktplaats asked for, if longer) one
request goes out to see whether the refusal has lifted, then one every 10 seconds until
one gets through. From there it carries on at half speed and builds back up to full speed
over two minutes. Carrying on with the other searches is how a 15-second refusal becomes an
hour-long one. There is no session, cookie or login to renew:
the app reads the same public JSON the website does, as a logged-out visitor.

### Noticing problems

| Variable | Default | What it does |
|---|---|---|
| `WATCHDOG_STALE_CYCLES` | `10` | Checks with no new listing before a search is treated as stuck, and never less than an hour: only if other searches on the same site found something in the last 15 minutes. Destinations with status notices on get one message about it. |
| `OUTBOX_EXPIRY_MINUTES` | `60` | Discard notifications that could not be delivered within this window. |

The watchdog also watches whole sites. When every search on marktplaats.nl (or on
2dehands/2ememain) has failed for 15 minutes (refused, rate limited, or unreachable),
destinations with status notices on get one message about it, and one more when checks
work again. It doesn't repeat in between.

### Telegram

| Variable | Default | What it does |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | unset | Normally pasted on the dashboard's Alerts page, which checks it with Telegram and starts the bot at once. Set here, it wins over the dashboard's and cannot be changed there. From [@BotFather](https://t.me/BotFather). |

### AI

The AI verdict is optional and off until you connect a provider in the dashboard (Settings,
AI). The key or the OpenRouter connection is stored in the database on your own computer.
How to connect each provider, what it costs and what leaves your computer is in
[ai.md](ai.md).

There are no environment variables for it: the provider, the key, the model and the daily
maximum (`$0.50` until you change it) are all set in the dashboard.

### Dashboard

| Variable | Default | What it does |
|---|---|---|
| `WEB_ENABLED` | `true` | The dashboard. Turn it off if you only use the CLI and the Telegram bot. |
| `WEB_AUTH_TOKEN` | unset | A dashboard password fixed by the environment. Normally the password is set in Settings, Phone and password (stored as a salted scrypt fingerprint, never the password itself), and turning on phone access asks for one. Set here, it wins over that one and Settings cannot change it. Generate with `openssl rand -hex 32`. Either way: signing in gives that browser a random session (30 days) that signing out revokes; changing the password signs every browser out; after five wrong passwords from one address, sign-in waits 15 minutes. Forgot the dashboard's own password? `marktplaats-monitor reset-password` prints a new one. |
| `WEB_HOST` | `127.0.0.1` | Unset, the "Open on your phone" switch in Settings, Phone and password decides: `127.0.0.1` (this computer only) or `0.0.0.0` (every device on your network; visitors from the internet are refused, see `WEB_ALLOW_PUBLIC`, and the switch refuses to turn on where the network hands out only public addresses). The switch takes effect at once: the web server listens again on the new address inside the running app, no restart. It needs a password, and the password cannot be removed while it is on. Set here, it wins over the switch; widen it only behind a reverse proxy you trust. |
| `WEB_PORT` | `8090` | 8090 rather than 8000, so [vinted-bot](https://github.com/jasp-nerd/vinted-bot) can run on the same computer. |
| `WEB_PUBLIC_URL` | unset | The address the dashboard is reachable at from wherever you read your alerts. Set it when the dashboard sits behind a reverse proxy or a tunnel. It is the dashboard address the Telegram bot hands out (when it tells you to connect the AI there, for one). Unset, the bot uses this computer's address on your home network while phone access is on, and `http://<WEB_HOST>:<WEB_PORT>` otherwise. Its host name is also one the dashboard answers to (see `WEB_ALLOWED_HOSTS`). |
| `WEB_ALLOWED_HOSTS` | unset | Extra host names the dashboard answers to, comma-separated, such as `finds.example.org`. The dashboard always answers to `localhost`, `127.0.0.1`, `[::1]`, any IP address (so `http://192.168.1.20:8090` from a phone works), one-word names (`nas`, `umbrel`), the names routers and VPNs hand out (`.local`, `.lan`, `.home`, `.home.arpa`, `.internal`, `fritz.box` and its devices, Tailscale's `.ts.net`) and the host of `WEB_PUBLIC_URL`. Those names only resolve on your own network, so no outside website can take them over. Any other name gets a 400 page that names this setting. That is what stops another website from pointing its own name at your computer and using the dashboard through your browser (DNS rebinding), and it applies however the dashboard is bound, the Docker image's `0.0.0.0` included. Add the name your reverse proxy forwards, if it does not pass the original one on. A public name here (or in `WEB_PUBLIC_URL`) also counts as `WEB_ALLOW_PUBLIC=true`. |
| `WEB_ALLOW_PUBLIC` | `false` | Whenever the dashboard listens beyond this computer (phone access on, or `WEB_HOST` set), it only serves requests from this computer and private networks: home and office ranges (`10.*`, `172.16-31.*`, `192.168.*`), self-assigned addresses, Tailscale (`100.64.0.0/10`) and their IPv6 counterparts. Anyone else gets a plain 403, even on a network that gives your computer a public address. Docker's port mapping passes requests on from its own private bridge address, so opening a container from your LAN works as before. Behind a reverse proxy the dashboard sees the proxy's address (or, from a proxy on the same machine, the visitor's address it passes on): a proxy that only serves your LAN or Tailscale needs nothing. One that serves the internet is the case for setting `WEB_PUBLIC_URL` to its public address, which the Telegram bot then hands out too, and that lets the internet in. Set this to `true` only when the dashboard is meant to be reachable from the internet some other way, such as a server with only a public address. |

### Updating

How the dashboard's update button and automatic updates behave for each kind of install is
in [Running it somewhere: Updating](self-hosting.md#updating).

| Variable | Default | What it does |
|---|---|---|
| `SUPERVISED` | unset | `launchd`, `systemd` or `windows-launcher`. Says that something starts the app again whenever it exits. The installers set it in the start-at-login entry they write; you only set it yourself if you wrote your own service that restarts the app after any exit (exit code 75 means "updated, start me again"). With it, **Update now** in the dashboard restarts into the new version by itself, and automatic updates can be switched on. |

### Logging and development

| Variable | Default | What it does |
|---|---|---|
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`. |
| `LOG_FORMAT` | `console` | `json` when something else is collecting the logs. |
| `FETCH_MODE` | `live` | `mock` replays recorded responses from disk instead of calling Marktplaats. |
| `MOCK_SCENARIO_DIR` | unset | Required when `FETCH_MODE=mock`. |
| `TELEMETRY` | `true` | Usage statistics and error reports, as [telemetry.md](telemetry.md) describes. `false` turns them off. Set either way, it wins over the "Share anonymous counts" switch in the dashboard's Settings. |

## Commands

```
marktplaats-monitor                    open the dashboard, starting marktplaats-monitor
                                       first if it isn't running (same as
                                       `marktplaats-monitor open`; prints the address
                                       instead over SSH or without a screen)
marktplaats-monitor open [--no-browser]
                                       the same, spelled out
marktplaats-monitor start              start it in the background, through the installers'
                                       start-at-login entry when there is one
marktplaats-monitor stop               stop it; it stays stopped, even at the next login,
                                       until it is opened or started again
marktplaats-monitor restart            stop, then start
marktplaats-monitor logs [-n N] [-f]   the end of the log the installers' copy writes
marktplaats-monitor address [--allow-network]
                                       where to open the dashboard, with a QR code for a
                                       phone; --allow-network lets devices on your network
                                       in (setting a password if there is none)
marktplaats-monitor shortcuts [--remove]
                                       make (or remove) the marktplaats-monitor icon in
                                       Applications, the Start menu or the apps menu
marktplaats-monitor run [--open]       start watching (what the container runs);
                                       --open also opens the dashboard in your browser
marktplaats-monitor check --url <url> [options]
                                       fetch one search once and say, for each
                                       listing, whether it would be sent and why not
                                       (takes the same filter options as watch)
marktplaats-monitor watch <url> [options]
                                       add a search
marktplaats-monitor searches           list searches
marktplaats-monitor unwatch <id>       remove one
marktplaats-monitor destination <kind> <target> [--name N] [--status]
                                       add somewhere to send: discord, telegram,
                                       webhook, ntfy or apprise
marktplaats-monitor destinations       list them
marktplaats-monitor export [--format csv|json] [--search ID] [--output FILE]
                                       write found listings for a spreadsheet
marktplaats-monitor backup <file>      write a complete copy of the database to <file>,
                                       safe while the app is running
marktplaats-monitor pair-telegram      print a link that connects a Telegram chat
marktplaats-monitor reset-password     give the dashboard a new password and print it
marktplaats-monitor status             how each search is doing
marktplaats-monitor migrate            create or update the database, then exit
marktplaats-monitor heartbeat          exit 0 if the app is alive (the health check)
```

For example, to try a search once before adding it:

```bash
marktplaats-monitor check --url "https://www.marktplaats.nl/q/racefiets/"
```

Only one copy runs per database: `marktplaats-monitor run` while another runs says where
that one is and exits. In Docker, start, stop and restart the container instead
(`docker compose up -d`, `stop`, `restart`); the commands above say so.

`export` writes one row per listing a search matched and still keeps, newest first,
leaving out sellers you blocked. The CSV starts with a UTF-8 byte order mark so Excel shows
accents and the euro sign properly. Prices are in euros, with the price type (vraagprijs,
bieden, gratis and so on) in a column of its own. `found_at` is when the app found the
listing.

Options for `watch`:

| Option | Meaning |
|---|---|
| `--name` | What to call it. Defaults to the search words. |
| `--every N` | Seconds between checks for this search. The shortest is 2. |
| `--max-price N` | Skip anything with an asking price above this, in euros. `12,50` works. Ads without an amount (bieden without a starting bid, zie omschrijving, n.o.t.k.) are let through; use `--price-type` to leave those out. Free counts as zero. |
| `--min-price N` | Skip anything with an asking price below this. A low minimum such as `1` keeps out ads priced at one euro as bait. |
| `--price-type a,b` | Only these kinds of price: `fixed` (vraagprijs), `bid` (bieden, with or without a starting amount), `free` (gratis), `exchange` (ruilen), `see-description` (zie omschrijving), `notk` (n.o.t.k.). |
| `--exclude a,b,c` | Skip listings whose title contains any of these words. Whole words, ignoring case and accents; end one with `*` to match any ending (`onderdeel*`). |
| `--include a,b\|c` | The title must contain every one of these. `b\|c` accepts either. Ignores case and accents, and matches the beginning of a word: `fiets` matches `fietsen` and `Fietsen`. Put a word in double quotes (`'"fiets"'` in a shell) to require exactly that word. |
| `--in-description` | Look for the `--include` and `--exclude` words in the description too, not only the title. |
| `--regex PATTERN` | The title must match this regular expression (case-insensitive). Checked when you save it. |
| `--private-only` | Skip businesses: Admarkt ads (ids starting with `a`), sellers with a webshop link, and sellers Marktplaats calls a trader. |
| `--skip-promoted` | Skip paid placements (Topadvertentie and the like). |
| `--keep-reserved` | Also alert on listings already marked reserved. Skipped by default. |
| `--keep-wanted` | Also alert on "Gezocht" ads, where someone asks for the thing instead of selling it. Skipped by default. |
| `--photos-only` | Skip listings without photos. |
| `--max-km N` | Skip listings further than this many kilometres away. Needs a postcode in the search. |
| `--min-account-days N` | Skip sellers whose account is younger than this. Reads each new listing's own page, which is slower: listing pages are limited to one every two seconds. |
| `--no-bids` | Skip listings someone has already bid on. Also reads each listing's page. |
| `--deal N` | Only alert when the price is at least N% under what this search usually finds. Everything is still recorded, which is how "usually" is learned; it needs 15 finds in two weeks before it alerts at all. |
| `--wish "text"` | What you are really after, in your own words, for the optional AI verdict: `"Racefiets voor iemand van 1,80 m, liefst Shimano 105, geen damesfiets"`. Needs an AI provider, see [ai.md](ai.md). |
| `--ai-mode annotate\|gate` | With `--wish`: add the verdict to alerts once it arrives (`annotate`, the default), or hold each alert up to 8 seconds and drop it when the AI says skip (`gate`). |
| `--sample` | Send the newest match on the first check, to see an alert arrive. Otherwise the first check only records what is already there. |
| `--quiet 23:00-07:00` | Quiet hours, in `TIMEZONE`. Windows through midnight work. |
| `--quiet-mode hold\|drop\|silent\|summary` | During quiet hours: hold alerts until the window ends (default), drop them (they still show in the dashboard), send them without a sound, or send one summary when the window ends. |
| `--color`, `--notes`, `--tags` | For your own bookkeeping; the colour tints this search's alerts and chips. |
| `--to 1,2` | Destination ids to notify. Without it, the search goes to **every active destination, including ones you add later**. |

Listings a search skipped are kept for a week with the reason, on the **Skipped** tab of
the search's page, so the dashboard can answer "why did I not get this one?": over the
price limit, the wrong kind of price, a word it lacks or has, a business seller, a blocked
seller, the AI saying skip, and the rest.

## Adding a search

Search on marktplaats.nl, 2dehands.be or 2ememain.be the way you always do, set your
filters (category, price, postcode and distance, condition, delivery and the rest), copy
the whole address from the address bar, and paste it into the dashboard, into
`marktplaats-monitor watch`, or into a chat with your Telegram bot. Everything after the
`#` in the address, where Marktplaats keeps the postcode, the distance and some filters,
carries over. The dashboard can also build the search for you, from Marktplaats' own
categories and filters, with a live count of what it would find now.

The site you copied from is the site it watches, and the links in alerts point there too:

| Site | Language of the site | Notes |
|---|---|---|
| `marktplaats.nl` | Dutch | The Netherlands. |
| `2dehands.be` | Dutch | Belgium. |
| `2ememain.be` | French | Belgium. The same ads as 2dehands.be, in French: Belgium has one set of ads shown on two sites. A search on each that finds the same ad announces it once. |

Results are always asked for newest first, whatever order the pasted link had, and
tracking parameters are stripped, so pasting the same search twice counts as one search.
The distance in an alert is only known when the search has a postcode: add one on
Marktplaats (or in the dashboard) if you want "4 km" in your alerts.

**The same link twice.** Adding a link that is already watched is refused, in the
dashboard, with `marktplaats-monitor watch` and in Telegram alike, and the message names
the search that already watches it. To watch the same link with different filters or
destinations, use **Duplicate** on that search and change the copy. Editing a search
without changing what it asks Marktplaats (its link, the filters in the link) keeps what it
has already seen and its typical price; only a real change to the search starts it afresh.

## Destinations

Where to get each kind of target:

| Kind | Setup |
|---|---|
| `telegram` | In the dashboard: Alerts, Add a place, Telegram. It walks you through making a bot with [@BotFather](https://t.me/BotFather), checks the token you paste, then gives you a link that connects your chat (no chat id to look up). From the command line, `marktplaats-monitor pair-telegram` prints the same link. Once connected, the chat is also a remote control: paste a Marktplaats link to add a search, and use the buttons under each alert. |
| `discord` | In your server: Settings, Integrations, Webhooks, New Webhook, Copy URL. Nothing to invite, nothing to host. `marktplaats-monitor destination discord` checks that it is a webhook link, like the dashboard does. |
| `ntfy` | A topic name, or the full topic address (`https://ntfy.example.org/my-topic`) for your own server. Install the ntfy app; no account. The public ntfy.sh server allows about 250 messages a day per internet address, so it suits focused searches; use Telegram or Discord for busy ones. |
| `apprise` | Email, Slack, Pushover, Gotify, Matrix, Home Assistant and more: one [Apprise URL](https://github.com/caronc/apprise/wiki) per service, such as `mailtos://user:app-password@gmail.com`. |
| `webhook` | Any URL you control: n8n, Home Assistant, a script. Payload below. |

`--status` also sends status notices there: the watchdog's warnings, a whole site failing
and recovering, "a new version is out" (once per release, with how to install it) and
"updated itself". The first destination you create gets them on by default, from the
dashboard, setup, Telegram pairing or the command line. A notice that can't be delivered
(no network, the service down) is tried again, in order, for up to a day.

Each search can go to its own set of destinations, so a Discord channel for one thing and
your phone for another is normal. A search you have not routed anywhere goes to every
active destination, including ones added later, so the order you set things up in does not
matter. Watches follow the same rule. When two searches match the same listing, each
destination still hears about it once.

What is stored per destination (the dashboard and `marktplaats-monitor destination` fill
these in for you):

| Kind | Fields |
|---|---|
| `telegram` | `chat_id`, optionally `thread_id` for a forum topic, `style` (`photo`, the default; `gallery` for every photo; `text` for no photo), `silent`, `bundle` |
| `discord` | `url`, optionally `style` (`card` or `compact`), `mention` (`<@&role id>` for a role, `<@user id>` for a person, `@everyone` or `@here`), `ping_tiers` (which tiers ping the mention; `[steal, deal]` by default, so only deals ping), `silent` (never make a sound), `thread_id`, `username`, `avatar_url`, `bundle` |
| `ntfy` | `topic` (or a full topic `url`), optionally `server`, `token`, `priority` (1 to 5, default 3) and `bundle`. While the server's daily limit is reached, the destination is paused and the Alerts page shows why. |
| `webhook` | `url`, optionally `secret` (signs every request, see below) and `headers` |
| `apprise` | `urls`: a list of [Apprise](https://github.com/caronc/apprise/wiki) addresses, optionally `bundle`. The dashboard builds the email one from an address, a provider and an app password, or from a mail server you name. |

`bundle` says how a burst of finds goes out: `auto` (the default) sends one message per
listing until there are too many to read that way, then one message for the lot; `single`
always sends one per listing; `round` sends one message for everything a check found.

Every kind also takes `tiers`, the kinds of listing it wants (`steal`, `deal`, `normal`; all
three by default), and `silent_tiers`, the ones to deliver without a sound. A listing a
destination did not want is set aside as skipped, with the reason, and not counted as a
failed delivery. `min_deal_pct` sets a custom bar for how far under the typical price a
listing must be, except on a destination whose `tiers` include `normal`: that one takes
everything, so the bar has nothing to filter.

Those apply to **search listings only**. Watch alerts (a price drop, a reservation, a sale
or removal, a followed seller's new ad) were asked for one by one, so tiers never filter
them out. Whether a destination gets them at all is its own key, `watch_alerts`: `true` by
default, `false` keeps them away from, say, a steals-only channel.

When several ntfy alerts are waiting at once, they go out as one push listing them, which
keeps a busy search inside ntfy.sh's daily allowance. In quiet hours' `silent` mode, Apprise
sends without a sound where the service has such a setting, and webhook items say
`"silent": true`.

## The webhook payload

A plain webhook destination receives a POST like this. The shape is treated as a contract:
fields are only ever added, and any other change bumps `version`, because other people's
automations depend on it.

Each POST carries the listings of **one search**, or of **one watch**, and one kind of
event, so `search` always names where they came from. For a watch's events `search` is
`null` and `watch_id` says which watch. A status notice, for destinations that asked for
them, is `{"version": 1, "event": "status", "sent_at": "...", "message": "..."}` with no
listings.

Money is always in whole euro cents, as Marktplaats itself counts it: `27500` is € 275.
Listing ids are strings, because the letter in front means something: `a` for an Admarkt
(business) ad, `m` for everyone else. Times are ISO 8601 in UTC.

```json
{
  "version": 1,
  "event": "listing",
  "sent_at": "2026-12-03T14:02:09+00:00",
  "search": {"id": 3, "name": "Racefiets", "url": "https://www.marktplaats.nl/q/racefiets/#..."},
  "watch_id": null,
  "listings": [
    {
      "id": "m2472871848",
      "dedup_key": "nl:m2472871848",
      "site": "nl",
      "title": "Racefiets, staal, 56 cm",
      "description": "Mooie stalen racefiets, net nagekeken...",
      "url": "https://www.marktplaats.nl/m2472871848",
      "app_url": "https://link.marktplaats.nl/m2472871848",
      "price_cents": 27500,
      "price_type": "FIXED",
      "price_text": "€ 275",
      "previous_price_cents": null,
      "typical_price_cents": 32000,
      "deal_pct": 14,
      "city": "Utrecht",
      "distance_m": 4000,
      "condition": "Gebruikt",
      "delivery": "Ophalen",
      "seller": {"id": 12345678, "name": "Jan", "business": false, "verified": true},
      "promoted": false,
      "wanted": false,
      "photos": ["https://images.marktplaats.com/...", "https://images.marktplaats.com/..."],
      "posted_at": "2026-12-03T14:01:58+00:00",
      "detected_at": "2026-12-03T14:02:07+00:00",
      "silent": false,
      "ai": null
    }
  ]
}
```

| Field | Meaning |
|---|---|
| `event` | `listing` (a search found it), `price_drop`, `reserved`, `unreserved`, `gone` (a watched listing changed), `seller_upload` (a followed seller placed it), `ai_update` (the AI verdict for a listing already sent), or `status`. |
| `search` | The search's id, name and its address on the site, or `null` for a watch's events. |
| `id`, `dedup_key` | The listing id, and the key it is announced under once: 2dehands and 2ememain share one index, so the same ad on both has one `be:` key. |
| `site` | `nl` (marktplaats.nl), `be-nl` (2dehands.be) or `be-fr` (2ememain.be). |
| `url`, `app_url` | The listing on the site, and a link that opens it in the Marktplaats or 2dehands app. |
| `price_cents` | The asking price in cents, or `null` when there is no amount (bieden without a starting amount, zie omschrijving, n.o.t.k.). |
| `price_type` | Marktplaats' own price type: `FIXED` (vraagprijs), `MIN_BID` (bieden vanaf `price_cents`), `FAST_BID` (bieden), `FREE`, `SEE_DESCRIPTION`, `NOTK`, `ON_REQUEST`, `EXCHANGE`, `RESERVED`, or `UNKNOWN` for anything new. |
| `price_text` | The price as the alert shows it, in the alert's language. |
| `previous_price_cents` | For `price_drop`: the price before the drop. |
| `typical_price_cents`, `deal_pct` | The search's median price over two weeks, and how far under it this listing is in percent (negative when over). `null` until the search has 15 priced finds in two weeks. |
| `distance_m` | Metres from the postcode in the search, or `null` when the search has no postcode. |
| `seller` | The seller's id, name, whether they are a business, and whether Marktplaats shows them as verified; `null` when unknown. |
| `promoted` | A paid placement (dagtopper, topadvertentie) that was placed just now. Old promoted ads pushed to the top again are never announced. |
| `wanted` | A "Gezocht" ad: someone asking for the thing rather than selling it. |
| `posted_at`, `detected_at` | When the seller placed it (only known when the listing's own page was read) and when this app found it. |
| `silent` | `true` when the alert should make no sound: quiet hours in `silent` mode, or a tier in the destination's `silent_tiers`. |
| `ai` | The AI verdict, or `null`. It is usually `null` on the `listing` event, because the alert goes out first; the verdict follows as an `ai_update` event with the same listing. It holds `decision` (`alert`, `maybe` or `skip`), `summary`, `fair_price_low_cents`, `fair_price_high_cents`, `price_label` (`bargain`, `good`, `fair`, `high` or `unknown`), `red_flags`, `ask_seller`, `model`, `reasons` (up to three short lines saying why) and `requirements`: the hard requirements the model read in the search's wish, each as `{"text": "Framemaat 55 tot 57", "status": "met"}` with `met`, `unmet` or `unknown` (the listing doesn't say). The price range is an estimate by the model, not a fact. |

How the app reads the answer: any 2xx is delivered. 429 waits (honouring `Retry-After`)
without counting as a failed try. 401, 403, 404 and 410 switch the destination off, since
asking again will not change a wrong address or secret. Any other 4xx refuses that one
request; 5xx and network trouble are tried again.

### Signed requests

With a `secret` set on the destination, every request carries two headers:

```
X-Marktplaats-Monitor-Timestamp: 1796300000
X-Marktplaats-Monitor-Signature: sha256=<hex>
```

The signature is the HMAC-SHA256, under the secret, of the timestamp, a full stop, and the
raw request body: `"<timestamp>." + body`. Recompute it over the body exactly as received
(before parsing the JSON) and compare in constant time. Refusing timestamps more than a few
minutes old stops someone replaying a request they captured. In Python:

```python
import hashlib, hmac


def genuine(secret: str, timestamp: str, body: bytes, signature: str) -> bool:
    expected = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    return hmac.compare_digest(f"sha256={expected.hexdigest()}", signature)
```

## RSS

Each search has a feed of its newest 50 finds at `/rss/<search id>.xml`, so with the
defaults:

```
http://localhost:8090/rss/1.xml
```

The search's id is the number in the address of its page in the dashboard
(`/searches/1`). While the dashboard has no password, that address is all a feed reader
needs. With a password, feed readers cannot sign in, so the feed asks for a key instead
(`/rss/1.xml?key=<feed key>`), a random value of its own rather than your password. The
dashboard does not show that key yet, so for now a feed works only without a password.
