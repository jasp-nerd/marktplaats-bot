# Changelog

What changed in each release, for the people running marktplaats-bot. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [2.0.1] - 2026-12-03

The first release with a Docker image and a GitHub release; 2.0.0 went to PyPI only.

### Fixed

- The project page on PyPI shows the README's pictures and its links work: they pointed
  at files inside the repository, which PyPI cannot show.

## [2.0.0] - 2026-12-03

A complete rebuild under a new name: 1.x was called marktplaats-monitor, and 2.0 shares
no code with it. It is now the sibling of [vinted-bot](https://github.com/jasp-nerd/vinted-bot), with the same
installers, dashboard and reliability, built for Marktplaats, 2dehands and 2ememain.

### Coming from 1.x

Nothing from 1.x is read: not `config.yaml`, not the `.env` file, not
`data/monitor.sqlite3`. Install 2.0 with one of the commands in the README, then add your
searches again by pasting their Marktplaats links into the dashboard or your Telegram bot,
and set up where alerts go under Alerts. Remove the old container or checkout once 2.0 runs.

### What 2.0 does

- **Alerts within seconds.** Each search is checked every 5 seconds by default (2 at the
  fastest). Marktplaats shows a new listing in its search 4 to 8 seconds after it is
  placed, so an alert usually reaches your phone within about 15 seconds.
- **Only what is really new.** Every check asks Marktplaats for listings placed in the last
  few minutes, so old Topadvertenties and dagtoppers never come back as "new", and nothing
  is missed on busy searches. The first check of a new search is silent.
- **Marktplaats, 2dehands and 2ememain.** Paste any search link from any of the three,
  with its category, price, postcode, distance and other filters; or build the search in
  the dashboard and see what it would find right now. An ad seen on both Belgian sites is
  announced once.
- **Filters** on words (must have, must not have, alternatives), price, price type
  (Vraagprijs, Bieden, Gratis and so on), private sellers only and a seller blocklist, plus
  quiet hours. Every skipped listing is kept for a week with its reason, on the search's
Skipped tab.
- **One-line installers** for Windows, macOS, Linux and Raspberry Pi: no admin rights, start
  at login, an icon to open the dashboard, updates with one click or by themselves at night.
  Docker images for x86 and ARM, and templates for Unraid, Umbrel, CasaOS, Synology,
  Portainer, Render and Coolify.
- **A setup wizard** in the dashboard that ends with a test message on your phone.
- **A Telegram bot** that is also a remote control: paste a search link to follow it, a
  listing link to watch its price, a seller link to follow their new listings. Buttons on
  every alert open it, hide it, block the seller, watch the price, ask for an AI verdict or
  mute the search for an hour. `/lijst`, `/zoek`, `/pauze`, `/hervat`, `/stil`, `/status`
  and more, in Dutch, English or French. It talks to Telegram's Bot API directly over the
  app's own HTTP client, with no bot framework (aiogram) to install.
- **Discord** cards through a webhook, **ntfy** pushes with no account, email and other
  apps through Apprise, signed JSON webhooks and RSS feeds. Each search can go to its own
  places.
- **Watches**: a listing's price drop, reservation or sale, and a seller's new listings.
- **An optional AI verdict**, off by default. Describe what you want per search, and each
  alert gets a verdict a few seconds later: worth a look or not, a fair price estimate,
  red flags and a question for the seller. The dashboard also shows how many of your
  wish's requirements each find meets, one by one. Works with OpenRouter (connected in one
  click), a local model through Ollama or LM Studio (found from Docker too), your own Codex
  CLI, an OpenAI, Gemini or Groq key, or any other OpenAI-compatible service. The alert is
  never held up for it, unless a busy search is set to send only what the AI says fits.
- **Describe what you want, get a search.** With AI on, a new search can start from a
  description ("racefiets voor iemand van 1,80 m, max € 300"): the AI fills in the words,
  category, price and wish, and you check them before saving. `/zoek` does the same in the
  Telegram bot.
- **Honest status.** Each search says in plain words how it is doing, and you get a message
  when Marktplaats stops answering and when it is back. Alerts are saved before they are
  sent, so a crash never loses or doubles one.
- **Polite by design.** One request budget for every search (4 a second by default),
  identical searches fetched once, and when Marktplaats refuses a request, a pause for all
  three sites with one probe every 10 seconds until it answers again, then a gentle ramp
  back up.
- **Dutch, English and French**, in the dashboard and in alerts.
- The dashboard runs on port 8090, so it fits next to vinted-bot on the same computer.

[Unreleased]: https://github.com/jasp-nerd/marktplaats-bot/compare/v2.0.1...HEAD
[2.0.1]: https://github.com/jasp-nerd/marktplaats-bot/releases/tag/v2.0.1
[2.0.0]: https://pypi.org/project/marktplaats-bot/2.0.0/
