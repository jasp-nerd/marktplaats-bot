# marktplaats-monitor

A free, open-source, self-hosted Marktplaats monitor: it watches your Marktplaats, 2dehands
and 2ememain searches and sends new listings to Telegram, Discord or your phone within
seconds, with a web dashboard and an optional AI verdict. The goal is to be the best free
alternative to paid Marktplaats alert services (€4 to €50 a month) and to Marktplaats' own
once-a-day saved-search mails, and easy enough for someone who has never opened a terminal.
It is the sibling of vinted-bot (github.com/jasp-nerd/vinted-bot): same structure, same
conventions, same quality bar.

## What it stands for

- **Free and self-hosted.** No subscription, no ads, no account with us, no Marktplaats
  account. It runs on the user's own computer, NAS or server.
- **Fast, but honest.** New listings show up in Marktplaats' search 4 to 8 seconds after they
  are placed; we check often enough to be there seconds later, and never claim to be faster
  than that. It says plainly when something stops working instead of failing silently.
- **Reliable.** An alert is written before it is sent, so a crash never loses or duplicates one.
- **Anyone can set it up.** One-line installers and a setup wizard; everything a normal user
  needs is done in the dashboard or the Telegram bot, never by editing files.
- **AI that helps, never in the way.** Optional. Alerts go out first; the AI verdict follows.
  Works with OpenRouter, a local model, the user's own Codex CLI, or any OpenAI-compatible key.
- **Looks like it belongs next to Marktplaats, without pretending to be Marktplaats.** Their
  blue and calm list layout, our own fonts and Rein the heron as mascot. Never their logo or
  wordmark. Copy is plain and friendly, Dutch first: no emoji, no hype.

## How the code is organised

`src/marktplaats_monitor/`: `marktplaats/` talks to Marktplaats, `engine/` decides what is new
and what to send, `ai/` asks a model for a verdict, `deliver/` sends alerts, `db/` holds all
SQL, `web/` is the dashboard, `botctl/` is the Telegram bot, `i18n/` holds the Dutch, English
and French strings. `docs/` holds the user and contributor docs (`docs/architecture.md`
explains the design, `docs/REVIEW.md` the review checklist).

## How we work

- Every change keeps CI green: `uv run pytest`, `uv run ruff check .`,
  `uv run ruff format --check .`, `uv run mypy`, `uv run deptry src`, `uv run vulture`.
- New behaviour comes with a test that fails without it. Check UI changes in a real browser.
- No backward-compatibility shims or dead code; prefer a clean change.
- Commit messages are plain imperative sentences without prefixes or AI attribution.
- Releases are manual: bump the version and the CHANGELOG in a PR, merge, then run
  Actions → Release (see CONTRIBUTING.md).
