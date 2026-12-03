# When it stops finding things

## First: are you on 2.0 or newer?

Version 2.0 is a complete rebuild of marktplaats-monitor. If you ran a 1.x version (the
one set up with a `config.yaml` file), 2.0 does not read that file, its `.env` or its
`data/monitor.sqlite3`: add your searches again in the dashboard by pasting their
Marktplaats links, and add your places for alerts under Alerts.

Check the version you run with `marktplaats-monitor --version` (Docker:
`docker compose exec marktplaats-monitor marktplaats-monitor --version`). The dashboard also
says when a newer version is out. Marktplaats changes its site now and then, and an update
is the fix for most sudden breaks.

## Then: how is each search doing?

The dashboard's Searches and Status pages show the state of every search next to its
name, with a sentence saying why on the search's page (its Health tab):

| State | What it means |
|---|---|
| **Watching** | Working. Also shown for a search just added, until its first check is done. |
| **Quiet** | Working; nothing new for six hours or more. Nothing to fix. |
| **Paused** | Your doing, from the dashboard or a Telegram button. Or the app's, when Marktplaats refused the search itself; the sentence says so. |
| **Slowed down** | Marktplaats refused (403) or said "too many requests" (429). The app pauses and tries again by itself. |
| **Stuck** | Checks fail for another reason: no internet, a firewall, or an answer the app didn't expect. The sentence names the error. |
| **Behind** | Nothing has been checked for a while: marktplaats-monitor isn't running, or is stuck itself. |

On the command line, `marktplaats-monitor status` prints the same: each search with a
one-word state (`ok`, `starting`, `quiet`, `paused`, `failing`, or `backing_off` while it
waits to try again), when it last succeeded, and what went wrong if anything did. With
Docker, put `docker compose exec marktplaats-monitor` in front of any
`marktplaats-monitor` command.

```
Running.
Version 2.0.0.

Racefiets Utrecht [ok], marktplaats.nl
  Working, every 5 s.
  last successful check: 4s ago
  last new listing:      112s ago

Bakfiets Gent [backing_off], 2dehands.be
  Failing (blocked, waiting 10s: www.2dehands.be refused the request (403)). Next try in 8 s.
  last successful check: 41s ago
  last new listing:      5400s ago
  refused 3 times, rate limited 0 times
```

The state tells you which of the following sections to read.

## Marktplaats reachable from this machine

Most "it finds nothing" reports come down to one question: does Marktplaats answer the
computer marktplaats-monitor runs on? In the dashboard, a search showing **Slowed down** or
**Stuck** is the "no"; **Watching** or **Quiet** is the "yes". The Status page also has a
button that asks each site once and says what it answered. When every search on a site has failed for 15 minutes, destinations with status
notices on also get a message saying so (whether Marktplaats is refusing this address, or
this computer can't reach the internet at all), and another when it works again. A notice
that can't be sent right away, because the network is down, waits and is sent once it is
back (for up to a day). To test it by hand, try one search once:

```bash
marktplaats-monitor check --url "https://www.marktplaats.nl/q/racefiets/"
```

Listings printed, each with whether it would be sent, means the connection works.
"Refused" means Marktplaats is refusing this address. To confirm without marktplaats-monitor at all, ask Marktplaats' search the same
kind of question the app asks:

```bash
# macOS, Linux, Raspberry Pi
curl -s -o /dev/null -w "%{http_code}\n" "https://www.marktplaats.nl/lrp/api/search?query=fiets&limit=1"

# Windows (PowerShell)
curl.exe -s -o NUL -w "%{http_code}\n" "https://www.marktplaats.nl/lrp/api/search?query=fiets&limit=1"

# Docker
docker compose exec marktplaats-monitor curl -s -o /dev/null -w "%{http_code}\n" "https://www.marktplaats.nl/lrp/api/search?query=fiets&limit=1"
```

For 2dehands or 2ememain, use `www.2dehands.be` or `www.2ememain.be` in place of
`www.marktplaats.nl`.

**`200`** means your address is fine. If searches still fail, the problem is in the app:
please [open an issue](https://github.com/jasp-nerd/marktplaats-monitor/issues/new/choose)
with the output of `marktplaats-monitor status` and the log.

**`403`** means Marktplaats' firewall is refusing this address, and no setting inside
marktplaats-monitor changes that. See [the 403 section](#failing-with-403) for what does.

**`000`** or nothing at all means this computer can't reach Marktplaats: no internet, or a
network that blocks it.

## Nothing arrives

The search is working; it just isn't matching anything. Start with the **Skipped** tab on
the search's page in the dashboard: every listing it skipped in the last week is there
with the reason. Common
causes, in the order worth checking:

**The search itself is narrow, or Marktplaats is quiet.** Open the search on Marktplaats
in a browser, sorted by "Nieuwste eerst". If nothing new is there either, there is nothing
wrong. Remember the first check is silent: you only hear about ads placed after you added
the search.

**Your price limit and the price type.** A maximum price compares with the asking price.
Ads with "Bieden" and no starting amount, "Zie omschrijving" or "N.o.t.k." have no amount
to compare, so a price limit lets them through; the price type filter is what keeps them
out. If you ticked only Vraagprijs, every Bieden ad is skipped.

**Postcode and distance.** A distance only works when the search has a postcode. Pasted
from Marktplaats, both come from the address (the part after `#`). If you set a distance
in the dashboard without a postcode, the search covers the whole country.

**Business sellers.** With "private sellers only" on, Admarkt ads, sellers with a webshop
link and sellers Marktplaats calls a trader are skipped. On some searches (cars, phones,
furniture) that is most of what is placed.

**Excluded words are catching more than you meant.** An excluded word is matched as a whole
word, so excluding "deel" skips "fiets, deel van de set" but not "voordeel". Ending a word
with `*` (`onderdeel*`) also skips every word that starts with it, which can be more than
you meant.

**Must-include words match word beginnings.** "fiets" matches "fietsen" and "Fietsen". Put a
word in double quotes ("fiets") when only that exact word will do.

**Deals only.** A search set to alert only on deals needs 15 priced finds in two weeks
before it knows what "usually" costs, and stays silent until then. The Skipped tab says
"Not enough seen yet to know a usual price".

**Quiet hours or a mute.** Held alerts go out when the quiet hours end; a mute from a
Telegram button lasts an hour. "Quiet for a while" on the Alerts page pauses every alert
until you switch it off.

## The AI verdict doesn't show

Alerts never wait for the AI: they go out first, and the verdict is added a few seconds
later. If it never comes, see [ai.md](ai.md#troubleshooting): usually the provider
refused the key, a daily limit was reached, or a local model is too slow for the time it
is given.

## "Found nothing new while other searches keep finding listings"

Destinations with status notices on get this message when a search has found nothing new
for at least an hour (and at least `MARKTPLAATS_MONITOR_WATCHDOG_STALE_CYCLES` checks),
while another search on the same site found something in the last 15 minutes. Usually the
search has simply dried up, or a filter excludes everything: look at its Skipped tab. The
app does nothing about it by itself; there is no session to renew.

Compare with the same search in a browser, sorted by "Nieuwste eerst". If the browser shows
newer ads that the app doesn't, and they are not on the Skipped tab either, restart it:
`marktplaats-monitor restart`, or `docker compose restart marktplaats-monitor` with Docker.
If it persists, please open an issue with the search's link and the log.

## Slowed down, or "failing" with 403

Marktplaats is refusing the connection: its CloudFront firewall answers 403 instead of
results. Almost always this is about where the request comes from or how many arrive at
once, not what it asked for. Confirm it with the
[reachability check](#marktplaats-reachable-from-this-machine).

The app reacts by itself: it pauses every request to all three sites (Marktplaats counts
per address, not per site), then sends one request every 10 seconds to see whether the
block has lifted. Once one gets through it carries on at half speed and builds back up
over two minutes. A refusal usually clears on its own within a minute. If the reachability check passes, your address is fine and the problem is the app: please open an
issue with your logs. If it keeps failing, options, cheapest first:

1. **Wait.** These are usually temporary. In testing, refusals lasted 15 seconds to a
   minute.
2. **Slow down.** Give your searches a longer interval in the dashboard (10 or 30 seconds),
   or lower `MARKTPLAATS_MONITOR_MAX_REQUESTS_PER_S` to 2. Fifty searches checked every 2
   seconds from one address is a lot more traffic than five.
3. **Turn off the VPN.** Many VPN exits are shared by thousands of people and treated like
   datacenters.
4. **Move it home.** Residential connections are refused far less often than datacenter
   ones. A Raspberry Pi is enough. If you run it on a rented server, run the reachability
   check there before paying for a longer term.
5. **Use a proxy.** `MARKTPLAATS_MONITOR_PROXY` sends every request through one proxy
   URL. Free proxy lists are already blocked; if you go this route, use
   residential proxies in the Netherlands or Belgium. Most people never need this.
6. **TLS impersonation** (`MARKTPLAATS_MONITOR_HTTP_IMPERSONATE=true`, needs the
   `impersonate` extra) makes requests look like a real browser at the connection level.
   Marktplaats did not check for this in December 2026, so it is unlikely to help, but it
   costs nothing to try if a browser on the same connection loads the search fine.

## "failing" with 429

You are asking too often for how Marktplaats feels about your address right now. The app
already pauses and backs off. If it keeps happening, increase the interval or lower
`MARKTPLAATS_MONITOR_MAX_REQUESTS_PER_S`: the listings will still be there.

## "failing" with an unexpected answer

Marktplaats answered with something that is not a list of listings (`malformed` or
`api_changed` in `marktplaats-monitor status`, **Stuck** in the dashboard). That usually means
one of two things: a firewall page instead of an answer (see the 403 section), or a change
on Marktplaats' side, which needs a fix here. A weekly check in this project's CI tests the
live site, so a change is often caught before you notice. If you are on the newest version,
please open an issue with the logged error.

## Notifications stopped but searches are fine

Check the destination:

```bash
marktplaats-monitor destinations
```

A destination marked `disabled` was switched off because the other end said it was gone: a
deleted Discord webhook, a blocked Telegram bot, a wrong chat id. This is deliberate:
repeatedly sending to a dead webhook is what gets your address rate-limited by Discord
itself. Remove it and add the new one.

An ntfy destination can also be **paused**: the public ntfy.sh server allows about 250
messages a day per internet address and answers "too many requests" after that.
marktplaats-monitor then stops sending there until the limit resets, and the Alerts page
says so. Narrow the search, or use Telegram or Discord for busy searches.

Also worth knowing: undelivered notifications are discarded after an hour by default. If
Discord was down all night, you get the current listings when it comes back rather than a
flood of stale ones.

## It won't start and names a setting

A setting it can't use stops it at startup with a short message naming the setting and
what is wrong with it, for example a port that isn't a number. Fix that line where you set
it: the `.env` file in the data folder, or the `environment:` block of
`docker-compose.yml` (then `docker compose up -d`).

Two things only warn and carry on: a `MARKTPLAATS_MONITOR_` name it doesn't know (a typo,
or a setting from an older version), which it lists and ignores; and a time zone it can't
read, such as the `TZ=:/etc/localtime` some systems set, for which it uses the computer's
own time zone instead.

## It says "Not running"

The heartbeat is stale, meaning the process is not coming round its loop, or it is not
running at all. The log says why; see [where the logs are](#where-the-logs-are). With
Docker, `docker compose ps` also shows whether the container keeps restarting.

Also worth searching the logs for `web.no_password`: that warning means the dashboard is
listening on an address other than localhost with no sign-in, so anyone who can reach the
port can change your searches and where alerts go. Set a password in Settings (or
`MARKTPLAATS_MONITOR_WEB_AUTH_TOKEN`), or check that the published port is not public.

## I forgot the dashboard password

On the computer running marktplaats-monitor, run `marktplaats-monitor reset-password` (with
Docker: `docker compose exec marktplaats-monitor marktplaats-monitor reset-password`). It
prints a new password and signs every browser out; change it to your own in Settings. If
the password is `MARKTPLAATS_MONITOR_WEB_AUTH_TOKEN`, it is in the environment or `.env`
file instead.

## The dashboard says "Unknown address"

It only answers to names it was told about, so that another website cannot point its own
name at your computer and use the dashboard through your browser. Localhost, any IP
address, one-word names (such as `nas`) and the names routers and VPNs hand out (`.local`,
`.lan`, `.home`, `.home.arpa`, `.internal`, `fritz.box`, Tailscale's `.ts.net`) always
work, since those only exist on your own network. If you reach it by any other name (a
reverse proxy, a tunnel), add that name to `MARKTPLAATS_MONITOR_WEB_ALLOWED_HOSTS`, or set
`MARKTPLAATS_MONITOR_WEB_PUBLIC_URL` to the full address, and restart it (with Docker,
`docker compose up -d`: a plain restart keeps the old settings). Behind a reverse proxy
that does not pass the original `Host` on, add the name it forwards instead (often the
container's name).

## The dashboard says "Not on this network"

With phone access on (or `MARKTPLAATS_MONITOR_WEB_HOST` set), the dashboard only opens for
this computer and devices on a private network: your home or office Wi-Fi, a LAN,
Tailscale. The page names the address it saw. If that is a public internet address, your
phone is on mobile data or another network: join the same Wi-Fi, or use Tailscale. If you
put the dashboard on the internet on purpose behind a reverse proxy, set
`MARKTPLAATS_MONITOR_WEB_PUBLIC_URL` to its public address (or
`MARKTPLAATS_MONITOR_WEB_ALLOW_PUBLIC=true`) and start it again.

The Settings switch itself refuses to turn on when the network gives this computer only a
public address (some universities and offices do): phone access there would put the
sign-in page on the internet.

## Telegram never connects

The bot cannot message you first: that is a Telegram rule, not a limitation here. In the
dashboard, Alerts, Add a place, Telegram: after the token, the Connect step shows a code.
Then pick where alerts go:

- **A chat with your bot:** scan the QR code with your phone, or press **Open Telegram**,
  and tap Start.
- **A group:** **Add to a group**, and pick the group. Telegram adds the bot and sends the
  code.
- **A topic in a group:** add the bot to the group, then send the code shown under "Or send
  your bot", which starts with `/start`, inside that topic.
- **A channel:** make the bot an admin of the channel that can post, then post the same
  code in the channel.

`marktplaats-monitor pair-telegram --bot-username yourbot` prints the same links and code.
The app must be running for them to work, and they expire after thirty minutes.

In a group with other bots in it, send the code with the bot's name in it, as shown.
Telegram only passes a bare `/start` to the bot that spoke last.

**The bot ignores a pasted link.** Only chats that were connected this way get an answer,
so a link pasted in another chat is ignored on purpose. In a group, everyone may look
(`/lijst`, `/status`), but only the person who connected it can add or change searches. The
link must be a search, listing or seller page on marktplaats.nl, 2dehands.be or
2ememain.be; the Marktplaats app's Share button gives such a link.

## The update button didn't work

The message under Settings, Updates says what happened, and uv's own output is underneath
it (on Windows it is in the log file instead). The two usual causes:

- **"Nothing newer was installed."** A release reaches GitHub a few minutes before PyPI,
  where updates are downloaded from. Try again later.
- **"uv stopped with an error."** Often no internet, or a full disk. marktplaats-monitor
  keeps running the version it was on.

On Windows, if marktplaats-monitor comes back still on the old version, the upgrade that
runs while it is closed failed, and the log file says why. Running the install command
again does the same update by hand, on any system.

## Everything is broken after an update

Go back to the previous release and open an issue. With Docker, pin its tag in
`docker-compose.yml`, then `docker compose up -d`:

```yaml
image: ghcr.io/jasp-nerd/marktplaats-monitor:2.0.0
```

With the installer, run it with the release you want (macOS and Linux shown; on Windows set
the same variable with `$env:MARKTPLAATS_MONITOR_PACKAGE = "..."` first):

```bash
curl -LsSf https://raw.githubusercontent.com/jasp-nerd/marktplaats-monitor/main/install.sh | \
  MARKTPLAATS_MONITOR_PACKAGE="marktplaats-monitor==2.0.0" sh
```

Your searches carry over either way, as long as you go back to a 2.x release: 1.x is a
different program and does not read the 2.x database. The weekly canary tests against the
live site, so an outright break usually gets caught before it ships. If you hit one anyway,
the log is the useful thing to attach.

## Installing

**"marktplaats-monitor: command not found"** (or "not recognized" on Windows) right after
installing: open a new terminal window. The installer adds its folder to your PATH, and
windows that were already open don't see that.

**The installer says port 8090 is taken.** Something else listens there, often an older
copy of marktplaats-monitor running in Docker. Stop that, or install on another port: put
`MARKTPLAATS_MONITOR_WEB_PORT=8091` before `sh` in the install command (Windows:
`$env:MARKTPLAATS_MONITOR_WEB_PORT = 8091` first). The dashboard is then on
http://localhost:8091. vinted-bot uses 8000, so the two run side by side without this.

**"running scripts is disabled on this system"** on Windows: use the install command
exactly as written, including `-ExecutionPolicy ByPass`. That lifts the restriction for
this one command only.

**The download fails** at work or school: some networks block downloads from GitHub or
from astral.sh, where uv comes from. Try from home.

**"It installed, but didn't start".** The log says why: see below.

**Docker: "/data is not writable"** (the container stops straight after printing it): the
folder mounted at `/data` belongs to a user the container can't write as. Set `PUID` and
`PGID` to the folder's owner (`id` on the host prints yours) and start the container
normally, without a `user:` line, so it can fix the ownership itself.

## Where the logs are

| Installed with | Log |
|---|---|
| Installer, Windows | `%LOCALAPPDATA%\marktplaats-monitor\marktplaats-monitor.log` (and `marktplaats-monitor-icon.log` next to it, when the icon couldn't start it) |
| Installer, macOS | `~/Library/Application Support/marktplaats-monitor/marktplaats-monitor.log` |
| Installer, Linux | `journalctl --user -u marktplaats-monitor` (or `~/.local/share/marktplaats-monitor/marktplaats-monitor.log` if it isn't started at login) |
| Docker | `docker compose logs --tail 200 marktplaats-monitor` |

When you open an issue, attach the last couple of hundred lines and the output of
`marktplaats-monitor status`. The app keeps tokens, keys and webhook links out of both, but
glance over them before posting anyway.
