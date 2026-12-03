# Rules, risks, and other people's data

Not legal advice. This is what the project assumes and why, so you can decide for yourself.

## Marktplaats' terms and robots.txt

marktplaats-monitor reads the same public search results the Marktplaats, 2dehands and
2ememain websites load in your browser: a JSON request to `/lrp/api/search`, as a
logged-out visitor. It does not log in, does not open pages a visitor can't, and does not
get round any protection.

Two things say Marktplaats would rather you didn't:

- **Its terms of use** restrict automated use of the site and reuse of its database of
  listings, and forbid automated placing of ads.
- **Its `robots.txt` disallows `/lrp/api/search`**, the endpoint this app reads. robots.txt
  is a request to crawlers, not a law or a contract, but it is a clear statement of what
  the site wants, and we would rather tell you than have you find out.

Breaking a site's terms is a matter between you and Marktplaats, not a crime. In the EU,
reading publicly available pages is not in itself unlawful. What the terms do give
Marktplaats is the right to stop serving you. It has blocked metasearch sites by their
internet address before.

**Running it is your choice, and how you use it is your responsibility.**

## What that means in practice

No account is involved, so there is no account to restrict, no password stored and no
purchase history at stake. The realistic worst case is that Marktplaats stops answering
your internet address for a while, which the app notices, tells you about and waits out.

That is a very different risk from tools that log in to buy, bid or message automatically.
Those spend money or make binding bids on your behalf, need your session, and put your
account on the line. This is why buying, bidding and messaging are not features here and
will not become ones.

## Being a reasonable guest

The defaults keep the load small even though checks are frequent:

- One request per search every 5 seconds by default, never more often than every 2.
  Marktplaats shows a new ad in its search 4 to 8 seconds after it is placed, so checking
  faster gains almost nothing.
- Each request asks only for ads placed in the last few minutes, 30 at most, so answers are
  small. More pages are fetched only when more than 30 new ads arrived since the last check.
- At most 4 requests a second leave the computer, all searches together (a setting, 10 at
  most). The same search added twice is fetched once.
- When Marktplaats refuses a request (403) or says slow down (429), every request to that
  site pauses: 15 seconds, then longer each time, up to 10 minutes.
- A listing's own page is read only when a filter, a watch or the AI verdict needs it, and
  only for listings that passed every cheaper filter.
- Watches share a small budget of a few requests a minute.

If you run many searches, raise their interval rather than the request budget. The point
is to be a slightly unusual visitor, not a load test.

## Other people's data

Listings contain personal data: a seller's name, sometimes a place, how long they have been
on Marktplaats. Under the GDPR you become a controller of that data once you store it, even
for personal use. The personal-use exemption is narrower than people assume, and it does
not survive publishing or sharing.

How the project keeps that small:

- Only what an alert or a filter needs is stored, not full profiles.
- Full API payloads are off by default (`KEEP_RAW_JSON=false`).
- Listings are deleted after thirty days, and the list of skipped listings after a week.
- Blocking a seller stores their id and name, on your machine only.
- Everything stays in a file on your machine. Nothing is sent anywhere except the alerts
  you set up, and, if you turn the AI verdict on, the listing details described in
  [ai.md](ai.md) to the provider you chose.
- No seller profiling, no cross-referencing, no datasets.

If you change these (raw payloads, longer retention, exporting your finds) you take on more
responsibility for that data. If you make anything public, you need a lawful basis, and "it
was already public" is not one.

Do not use this to build a dataset about sellers, to resell listing data, or to target
anyone. That is a different activity from waiting for the right racing bike.

## Sharing what you find

Alerts are for you. Republishing listing photos or descriptions at scale runs into
copyright (the seller took those photos) as well as the concerns above. A link is fine. A
mirror is not.

## The name

"Marktplaats", "2dehands" and "2ememain" are trademarks of their owners and are used here
only to say which sites the app works with. marktplaats-monitor is an independent open-source
project, not affiliated with or endorsed by Marktplaats, 2dehands, 2ememain or Adevinta, and
it does not use their logos.

## If Marktplaats asks you to stop

Then stop. This project has no interest in being adversarial; it exists because the
built-in alerts arrive once a day, not because anyone wants a fight. If you receive a
notice, comply with it, and please open an issue so other people know.
