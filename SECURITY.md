# Security

## Reporting a problem

Please report security problems privately, through
[GitHub's private vulnerability reporting](https://github.com/jasp-nerd/marktplaats-monitor/security/advisories/new),
not in a public issue. Include what you found, how to reproduce it, and which version
(`marktplaats-monitor --version`) or image tag you ran.

You should get a first reply within a week. Fixes go out as a new release, with the advisory
published once people have had a chance to update.

## Supported versions

Only the newest release gets fixes. Marktplaats changes its site now and then, and older
versions stop working when it does; updating is the fix for most problems.

## What counts

Things worth reporting, for example:

- a way to read or change the dashboard, its webhook links, tokens or AI keys without the
  dashboard password when one is set;
- secrets (webhook links, bot tokens, AI keys, the dashboard password) ending up in logs,
  alerts, error reports or anywhere else they shouldn't;
- a way for text in a listing to make the AI verdict do anything other than give a
  verdict, or to reach anything but the provider the user chose;
- the Telegram bot answering or obeying a chat that was never paired;
- the Docker image or the install scripts doing more than they say, or doing it unsafely.

Not a vulnerability here: the dashboard having no password while it only listens on
`localhost`, which is the documented default. Anyone who can already run programs on your
computer can read its data either way.

## How the app limits what can go wrong

- It reads Marktplaats as a logged-out visitor and holds no Marktplaats credentials.
- The dashboard listens on `localhost` only unless you change it, and warns in its log when
  it is reachable from elsewhere without a password.
- It only answers to host names it was told about (localhost, IP addresses,
  `MARKTPLAATS_MONITOR_WEB_PUBLIC_URL` and `MARKTPLAATS_MONITOR_WEB_ALLOWED_HOSTS`), and only accepts
  changes from its own pages, so another website cannot use it through your browser, by DNS
  rebinding or otherwise.
- Sign-in sessions are random tokens kept on the server: signing out revokes them, and
  changing the password signs every browser out. RSS feeds use a separate random key, never
  the password.

## What the server fetches on your behalf

Whoever can change the dashboard's settings can make the server send requests: test sends
and alerts go to any webhook, ntfy server or Apprise address you enter, and the health check
pings the URL you give it, every 30 seconds. Their answers are not shown back, only
whether it worked or the status code. That is the intended feature for a self-hosted app,
and it is why the dashboard needs a password before it is reachable by anyone you would not
hand your server to.

Besides Marktplaats, the app makes these requests on its own: once a day it asks GitHub for
the latest release (unless switched off in the settings); it sends the usage statistics
described in [docs/telemetry.md](docs/telemetry.md) (unless switched off); and, only when
the AI verdict is on, it sends listing details to the provider the user chose, as
[docs/ai.md](docs/ai.md) describes.

## How the app and its builds are protected

- The Docker image runs the app as a non-root user and works with a read-only filesystem.
- AI keys and bot tokens are kept in the app's database on the user's own machine, never
  logged, and shown in the dashboard only as their last characters.
- Release images carry signed build provenance: `gh attestation verify
  oci://ghcr.io/jasp-nerd/marktplaats-monitor:latest --owner jasp-nerd`. Python packages on PyPI
  are published with trusted publishing and attestations.
