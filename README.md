<div align="center">

**English** · [Nederlands](https://github.com/jasp-nerd/marktplaats-bot/blob/main/README.nl.md) · [Français](https://github.com/jasp-nerd/marktplaats-bot/blob/main/README.fr.md)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/jasp-nerd/marktplaats-bot/main/docs/media/banner-dark.png">
  <img src="https://raw.githubusercontent.com/jasp-nerd/marktplaats-bot/main/docs/media/banner.png" alt="marktplaats-bot: alerts for new Marktplaats listings, on your phone. Rein the heron next to a phone showing an alert for a racing bike." width="820">
</picture>

# marktplaats-bot: free Marktplaats alerts on Telegram and Discord

**Marktplaats sends your saved search's new listings once a day. This sends them within seconds.**

Paste a Marktplaats, 2dehands or 2ememain search and get a message on Telegram, Discord or your phone<br>
seconds after a matching listing goes up, with the photo, the price and how far away it is.<br>
Free and open source, on your own computer, with no Marktplaats account. Paid alert services charge €4 to €50 a month.

[![CI](https://github.com/jasp-nerd/marktplaats-bot/actions/workflows/ci.yml/badge.svg?branch=main&event=push)](https://github.com/jasp-nerd/marktplaats-bot/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/jasp-nerd/marktplaats-bot?color=116db4)](https://github.com/jasp-nerd/marktplaats-bot/releases)
[![PyPI](https://img.shields.io/pypi/v/marktplaats-bot?color=116db4&label=pypi)](https://pypi.org/project/marktplaats-bot/)
[![Container image](https://img.shields.io/badge/ghcr.io-marktplaats--bot-2496ED?logo=docker&logoColor=white)](https://github.com/jasp-nerd/marktplaats-bot/pkgs/container/marktplaats-bot)
[![MIT](https://img.shields.io/badge/license-MIT-green)](https://github.com/jasp-nerd/marktplaats-bot/blob/main/LICENSE)

**[Install](#install)** · **[Let an AI help](#let-an-ai-walk-you-through-it)** · [Features](#what-you-get) · [FAQ](#faq) · [Docs](#docs) · [Report a problem](https://github.com/jasp-nerd/marktplaats-bot/issues/new/choose)

</div>

<table>
<tr>
<td width="45%" align="center" valign="top"><img src="https://raw.githubusercontent.com/jasp-nerd/marktplaats-bot/main/docs/media/alert-telegram.png" alt="A Telegram alert: a photo of a racing bike, € 275 and 31% under the usual price, the place and the seller, an AI verdict that it fits the wish with an estimated fair price, and buttons to open it, watch its price, hide it, block the seller or mute the search for an hour."><br><sub>On Telegram, with the AI verdict</sub></td>
<td width="55%" align="center" valign="top"><img src="https://raw.githubusercontent.com/jasp-nerd/marktplaats-bot/main/docs/media/alert-discord.png" alt="The same alert as a Discord card: price, title, photo, buttons to open the listing, open it in the app or open the search, then the place, the seller and the AI verdict."><br><sub>On Discord</sub></td>
</tr>
</table>

<p align="center"><img src="https://raw.githubusercontent.com/jasp-nerd/marktplaats-bot/main/docs/media/dashboard.png" width="820" alt="The dashboard in Dutch: Rein the heron above the searches it watches and how many each found today, filters, and new finds as photo cards with price, place, search and an AI line."><br><sub>The dashboard, here in Dutch</sub></p>

## How it works

<table>
<tr>
<td width="33%" align="center" valign="top"><img src="https://raw.githubusercontent.com/jasp-nerd/marktplaats-bot/main/docs/media/rein/rein-ai.webp" height="150" alt="Rein the heron looking through a magnifying glass"><br><br><b>1. Search the way you always do</b><br>on Marktplaats, 2dehands or 2ememain, with your filters, postcode and distance. Copy the link.</td>
<td width="33%" align="center" valign="top"><img src="https://raw.githubusercontent.com/jasp-nerd/marktplaats-bot/main/docs/media/rein/rein-watch.webp" height="150" alt="Rein the heron standing on one leg, keeping watch"><br><br><b>2. Paste it in</b><br>in the dashboard, or send it to your own Telegram bot. Every filter in the link carries over.</td>
<td width="33%" align="center" valign="top"><img src="https://raw.githubusercontent.com/jasp-nerd/marktplaats-bot/main/docs/media/rein/rein-alert.webp" height="150" alt="Rein the heron holding up a phone with a new message"><br><br><b>3. Get a message</b><br>for each new listing, usually within 15 seconds, with buttons to open it, hide it or watch its price.</td>
</tr>
</table>

Rein the heron checks each search every 5 seconds. Marktplaats adds a new listing to its search 4 to 8 seconds after it is placed, and no tool can see it before that, so faster checking gains nothing. The first check of a new search is silent on purpose: you only hear about listings placed after you added it.

> [!NOTE]
> Version 2.0 is a complete rebuild. Coming from 1.x (called marktplaats-monitor, the one with `config.yaml`)? Install it below and add your searches again by pasting their links: nothing from 1.x is read.

## Install

| You have | Use | Keeps working when you walk away? |
|---|---|---|
| A Windows PC | [Windows](#windows) | While it's on and awake |
| A Mac | [macOS](#macos) | While it's on and awake |
| A Raspberry Pi or a Linux machine | [Linux and Raspberry Pi](#linux-and-raspberry-pi) | Yes |
| Docker already installed | [Docker](#docker) | Yes, if the machine stays on |
| Unraid, Synology, Umbrel or CasaOS | [NAS](#nas) | Yes |
| Python already installed | `uvx marktplaats-bot run --open` or `pipx install marktplaats-bot` | While it's on and awake |

The installers need no admin rights and no Docker, start it at login, put an icon on your desktop or in your apps, and open the dashboard at http://localhost:8090 when they finish. Run the same command again to update.

### Windows

Open **PowerShell** (Start menu, type `PowerShell`, press Enter), paste this and press Enter:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/jasp-nerd/marktplaats-bot/main/install.ps1 | iex"
```

### macOS

Open **Terminal** (press Cmd+Space, type `Terminal`, press Enter), paste this and press Enter:

```bash
curl -LsSf https://raw.githubusercontent.com/jasp-nerd/marktplaats-bot/main/install.sh | sh
```

### Linux and Raspberry Pi

The same command works on any Linux and on a Raspberry Pi with 64-bit Raspberry Pi OS:

```bash
curl -LsSf https://raw.githubusercontent.com/jasp-nerd/marktplaats-bot/main/install.sh | sh
```

Closing the browser doesn't stop it. To open the dashboard again, click the **marktplaats-bot** icon or type `marktplaats-bot` in a terminal. Prefer to read a script before running it? Download [install.sh](https://github.com/jasp-nerd/marktplaats-bot/blob/main/install.sh) or [install.ps1](https://github.com/jasp-nerd/marktplaats-bot/blob/main/install.ps1) first; each explains its steps at the top.

### Docker

```bash
mkdir marktplaats-bot && cd marktplaats-bot
curl -fsSLO https://raw.githubusercontent.com/jasp-nerd/marktplaats-bot/main/docker-compose.yml
docker compose up -d
```

Then open http://localhost:8090. Images run on x86 and ARM.

### NAS

Unraid, Umbrel, CasaOS, Synology and Portainer each take a ready-made template or the compose file: see [On a NAS](https://github.com/jasp-nerd/marktplaats-bot/blob/main/docs/self-hosting.md#on-a-nas). Nothing that stays on at home? A small rented server works too, but [read this first](https://github.com/jasp-nerd/marktplaats-bot/blob/main/docs/self-hosting.md#on-a-vps-or-a-cloud-host): Marktplaats refuses some datacenter addresses.

Already running [vinted-bot](https://github.com/jasp-nerd/vinted-bot)? They run side by side: vinted-bot on port 8000, this one on 8090.

## Let an AI walk you through it

Never opened a terminal? Copy this into ChatGPT, Claude or Gemini and it will guide you one step at a time:

```text
Please help me install and set up marktplaats-bot, a free open-source app that watches my Marktplaats or 2dehands searches and sends me a message on Telegram, Discord or my phone when a new listing matches.

First read its setup guide: https://raw.githubusercontent.com/jasp-nerd/marktplaats-bot/main/llms.txt
If you can't open links, tell me and I'll paste it in.

How I'd like you to help:
- I'm not technical. Start by asking what computer I have and whether it stays switched on.
- Give me one small step at a time. Tell me exactly where to click or what to paste, and what I should see afterwards. Wait for me to say it worked before the next step.
- Only use the commands from the guide. Don't invent commands or settings.
- Never ask me to paste my Telegram token, Discord webhook link, AI key or any password into this chat. Tell me where to put them in the app instead.
- If something goes wrong, ask me for the exact error message, then help using the troubleshooting part of the guide.

Once it's installed, help me add my first search and check that a test alert arrives on my phone.
```

Or open it directly: **[Open in Claude](https://claude.ai/new?q=Please%20help%20me%20install%20and%20set%20up%20marktplaats-bot%2C%20a%20free%20open-source%20app%20that%20watches%20my%20Marktplaats%20or%202dehands%20searches%20and%20sends%20me%20a%20message%20on%20Telegram%2C%20Discord%20or%20my%20phone%20when%20a%20new%20listing%20matches.%0A%0AFirst%20read%20its%20setup%20guide%3A%20https%3A%2F%2Fraw.githubusercontent.com%2Fjasp-nerd%2Fmarktplaats-bot%2Fmain%2Fllms.txt%0AIf%20you%20can%27t%20open%20links%2C%20tell%20me%20and%20I%27ll%20paste%20it%20in.%0A%0AHow%20I%27d%20like%20you%20to%20help%3A%0A-%20I%27m%20not%20technical.%20Start%20by%20asking%20what%20computer%20I%20have%20and%20whether%20it%20stays%20switched%20on.%0A-%20Give%20me%20one%20small%20step%20at%20a%20time.%20Tell%20me%20exactly%20where%20to%20click%20or%20what%20to%20paste%2C%20and%20what%20I%20should%20see%20afterwards.%20Wait%20for%20me%20to%20say%20it%20worked%20before%20the%20next%20step.%0A-%20Only%20use%20the%20commands%20from%20the%20guide.%20Don%27t%20invent%20commands%20or%20settings.%0A-%20Never%20ask%20me%20to%20paste%20my%20Telegram%20token%2C%20Discord%20webhook%20link%2C%20AI%20key%20or%20any%20password%20into%20this%20chat.%20Tell%20me%20where%20to%20put%20them%20in%20the%20app%20instead.%0A-%20If%20something%20goes%20wrong%2C%20ask%20me%20for%20the%20exact%20error%20message%2C%20then%20help%20using%20the%20troubleshooting%20part%20of%20the%20guide.%0A%0AOnce%20it%27s%20installed%2C%20help%20me%20add%20my%20first%20search%20and%20check%20that%20a%20test%20alert%20arrives%20on%20my%20phone.)** · **[Open in ChatGPT](https://chatgpt.com/?q=Please%20help%20me%20install%20and%20set%20up%20marktplaats-bot%2C%20a%20free%20open-source%20app%20that%20watches%20my%20Marktplaats%20or%202dehands%20searches%20and%20sends%20me%20a%20message%20on%20Telegram%2C%20Discord%20or%20my%20phone%20when%20a%20new%20listing%20matches.%0A%0AFirst%20read%20its%20setup%20guide%3A%20https%3A%2F%2Fraw.githubusercontent.com%2Fjasp-nerd%2Fmarktplaats-bot%2Fmain%2Fllms.txt%0AIf%20you%20can%27t%20open%20links%2C%20tell%20me%20and%20I%27ll%20paste%20it%20in.%0A%0AHow%20I%27d%20like%20you%20to%20help%3A%0A-%20I%27m%20not%20technical.%20Start%20by%20asking%20what%20computer%20I%20have%20and%20whether%20it%20stays%20switched%20on.%0A-%20Give%20me%20one%20small%20step%20at%20a%20time.%20Tell%20me%20exactly%20where%20to%20click%20or%20what%20to%20paste%2C%20and%20what%20I%20should%20see%20afterwards.%20Wait%20for%20me%20to%20say%20it%20worked%20before%20the%20next%20step.%0A-%20Only%20use%20the%20commands%20from%20the%20guide.%20Don%27t%20invent%20commands%20or%20settings.%0A-%20Never%20ask%20me%20to%20paste%20my%20Telegram%20token%2C%20Discord%20webhook%20link%2C%20AI%20key%20or%20any%20password%20into%20this%20chat.%20Tell%20me%20where%20to%20put%20them%20in%20the%20app%20instead.%0A-%20If%20something%20goes%20wrong%2C%20ask%20me%20for%20the%20exact%20error%20message%2C%20then%20help%20using%20the%20troubleshooting%20part%20of%20the%20guide.%0A%0AOnce%20it%27s%20installed%2C%20help%20me%20add%20my%20first%20search%20and%20check%20that%20a%20test%20alert%20arrives%20on%20my%20phone.)**

## What you get

<table>
<tr>
<td width="50%" valign="top">

**Finding the right listings**

- Paste any search link: category, price, postcode and distance, and the filters in it all carry over. Or build the search in the dashboard and see what it would find right now.
- Words a listing must have (with alternatives such as `gazelle|batavus`) and words to skip.
- Price type: only Vraagprijs, Bieden or Gratis, for example.
- Private sellers only, if you don't want shops. Block a seller for good with one tap.
- Old paid listings (Topadvertenties, dagtoppers) never come back as "new".
- Quiet hours that hold alerts until morning.

</td>
<td width="50%" valign="top">

**Getting told**

- **Telegram**, with buttons on every alert: open, hide, block the seller, watch the price, ask the AI, mute. Paste a Marktplaats link to your bot to add a search; `/list`, `/find`, `/pause` and `/status` work from the chat.
- **Discord** cards through a webhook: nothing to host.
- **ntfy** push notifications on your phone, no account needed.
- Email, Slack, Pushover, Matrix and more through [Apprise](https://github.com/caronc/apprise), plus RSS feeds and signed JSON webhooks.

</td>
</tr>
<tr>
<td valign="top">

**An AI verdict, if you want one**

- Off by default. Turned on, describe what you want ("a racing bike for someone 1.80 m tall, under €300") and each alert gets a verdict: worth a look or not, in one line, with a fair price estimate, red flags and one question to ask the seller. The dashboard shows which of your requirements each find meets.
- Describe what you want and the AI proposes the search for you to check and save, in the dashboard or with `/find` in the Telegram bot.
- The alert goes out first; the verdict is added to it a few seconds later. Or, for busy searches, only send what the AI says fits.
- Connect [OpenRouter](https://openrouter.ai) in one click, run a local model (Ollama, LM Studio), use your own Codex CLI, or paste an OpenAI, Gemini or Groq key, or one for any other OpenAI-compatible service. With Claude Haiku 5.5 it costs about $0.30 to $0.70 per 1,000 listings. [How it works](https://github.com/jasp-nerd/marktplaats-bot/blob/main/docs/ai.md).

</td>
<td valign="top">

**Staying reliable**

- **It tells you when it stops working.** Each search says in plain words how it's doing, and you get a message when Marktplaats stops answering and again when it's back.
- No lost or doubled alerts: each one is saved before it's sent, and sent once.
- Watch a single listing for a price drop, a reservation or a sale, and follow a seller's new listings.
- A polite pace: one shared request budget, identical searches fetched once, and a pause when Marktplaats says slow down.
- In Dutch, English or French, and for marktplaats.nl, 2dehands.be and 2ememain.be.

</td>
</tr>
</table>

### Compared with the alternatives

| | marktplaats-bot | Marktplaats' own saved search | Paid alert services |
|---|---|---|---|
| Price | Free | Free | About €4 to €50 a month |
| New listings arrive | Within seconds | Once a day [^daily] | Every 10 seconds to every hour, depending on the plan |
| Number of searches | Unlimited | Unlimited | Capped on most plans, often 3 to 50 |
| Telegram, Discord, ntfy, email | Yes | No (app and email) | Some of them |
| Old paid listings hidden | Yes | No | Some |
| AI check of each listing | Optional, your own key or a local model | No | On the more expensive plans |
| Marktplaats account needed | No | Yes | No |
| Where it runs | Your own computer | Marktplaats | Their servers, with your searches |

[^daily]: Marktplaats' help pages say saved searches send new results "dagelijks" (daily); price drops on favourites are notified sooner.

## Updating

- **Installer:** it installs new versions by itself at night (switch that off in Settings, Updates). Or click **Update now** when the dashboard says a new version is out, or run the install command again.
- **Docker:** `docker compose pull && docker compose up -d`
- **NAS:** pull the new image with the NAS's own container update.

Your searches are kept. What changed is in the [changelog](https://github.com/jasp-nerd/marktplaats-bot/blob/main/CHANGELOG.md).

## Stopping and uninstalling

To stop it, use **Stop marktplaats-bot** in Settings, or type `marktplaats-bot stop`. It stays stopped, even after a restart, until you open it again. To remove it, run the uninstaller for your system. It keeps your searches in case you come back: they stay in `%LOCALAPPDATA%\marktplaats-bot` on Windows, `~/Library/Application Support/marktplaats-bot` on macOS and `~/.local/share/marktplaats-bot` on Linux, until you delete that folder.

```powershell
powershell -ExecutionPolicy ByPass -c '$env:MARKTPLAATS_BOT_UNINSTALL=1; irm https://raw.githubusercontent.com/jasp-nerd/marktplaats-bot/main/install.ps1 | iex'
```

```bash
curl -LsSf https://raw.githubusercontent.com/jasp-nerd/marktplaats-bot/main/install.sh | sh -s -- --uninstall
```

With Docker: `docker compose down` stops it; `docker compose down -v` also deletes its data.

## FAQ

**Can I get a Marktplaats alert for new listings?** Yes. Marktplaats' own saved searches send new results about once a day. This checks every 5 seconds and messages you on Telegram, Discord, ntfy, email or a webhook.

**Is it a Marktplaats scraper or price tracker too?** It reads search results to find new listings, watches the price of any listing you pick, and can export its finds. To query Marktplaats from an AI assistant, see [marktplaats-mcp](https://github.com/jasp-nerd/marktplaats-mcp).

**Is this allowed?** It reads the same public search results the Marktplaats website loads in your browser, as a logged-out visitor, at a polite pace. Marktplaats' terms and its robots.txt don't welcome automated visitors, so running it is your own call. More in [the rules](https://github.com/jasp-nerd/marktplaats-bot/blob/main/docs/legal.md).

**Can I get blocked?** Your Marktplaats account can't be, because none is involved. What Marktplaats can do is stop answering your internet address for a while if it's asked too often. The app then pauses and slows down by itself, and tells you. Home connections are refused far less often than cloud servers.

**Does it need my Marktplaats account?** No. No login, no password, no cookies. That is also why it doesn't buy, bid or message sellers for you: those would need your account and put it at risk.

**What does it cost?** Nothing. MIT licence, no paid tier, no sign-up. The AI verdict is optional: with OpenRouter you pay the model provider directly (about $2 a month for 100 checks a day), and a local model costs nothing.

**What does the AI see?** Only the public listing (title, description, price, photos) and the wish you wrote for that search. Never your Marktplaats account, your messages or your other settings. With a local model nothing leaves your computer. Details in [docs/ai.md](https://github.com/jasp-nerd/marktplaats-bot/blob/main/docs/ai.md).

**Does my computer have to stay on?** Yes. Alerts come from the machine it runs on, so they stop while it sleeps. A Raspberry Pi, a NAS or an old laptop left plugged in fixes that: see [Running it somewhere](https://github.com/jasp-nerd/marktplaats-bot/blob/main/docs/self-hosting.md).

**Why not WhatsApp?** WhatsApp has no free way for a personal app to send you messages. Telegram is free and takes two minutes to set up; ntfy needs no account at all.

## Docs

- [Running it somewhere](https://github.com/jasp-nerd/marktplaats-bot/blob/main/docs/self-hosting.md): your own computer, a Raspberry Pi, Docker, a NAS, a cloud server, Tailscale, backups and updates.
- [Configuration](https://github.com/jasp-nerd/marktplaats-bot/blob/main/docs/configuration.md): every setting, the command line, each kind of destination. Nothing is required to start.
- [AI verdict](https://github.com/jasp-nerd/marktplaats-bot/blob/main/docs/ai.md): providers, costs and what leaves your computer.
- [Troubleshooting](https://github.com/jasp-nerd/marktplaats-bot/blob/main/docs/troubleshooting.md): nothing arrives, 403s, and the one-line test that shows whether Marktplaats answers your connection.
- [How it works](https://github.com/jasp-nerd/marktplaats-bot/blob/main/docs/architecture.md), [the rules](https://github.com/jasp-nerd/marktplaats-bot/blob/main/docs/legal.md) and [usage statistics](https://github.com/jasp-nerd/marktplaats-bot/blob/main/docs/telemetry.md), for the curious.
- [llms.txt](https://github.com/jasp-nerd/marktplaats-bot/blob/main/llms.txt): the setup guide an AI assistant reads.

## Contributing

Bug reports with the log attached help most: the [issue form](https://github.com/jasp-nerd/marktplaats-bot/issues/new/choose) asks for what's needed. For code, see [CONTRIBUTING.md](https://github.com/jasp-nerd/marktplaats-bot/blob/main/CONTRIBUTING.md). Security problems go through [SECURITY.md](https://github.com/jasp-nerd/marktplaats-bot/blob/main/SECURITY.md).

## Support

It's free, without ads, and it stays that way. If it got you a good find, you can buy me a coffee or [sponsor it on GitHub](https://github.com/sponsors/jasp-nerd). A star helps other people find it.

[![Support me on Ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/jaspnerd)

---

<sub>Independent open-source tool. Not affiliated with Marktplaats, 2dehands, 2ememain or Adevinta. It reads public listings anonymously and doesn't buy, bid, message or list anything for you. MIT licensed.</sub>
