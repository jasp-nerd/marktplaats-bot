<div align="center">

[English](README.md) · **Nederlands** · [Français](README.fr.md)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/banner-dark.png">
  <img src="docs/media/banner.png" alt="marktplaats-bot: meldingen bij nieuwe Marktplaats-advertenties, op je telefoon. Rein de reiger naast een telefoon met een melding voor een racefiets." width="820">
</picture>

# marktplaats-bot: gratis Marktplaats-meldingen bij nieuwe advertenties

**Marktplaats stuurt nieuwe resultaten van je bewaarde zoekopdracht één keer per dag. Dit stuurt ze binnen een paar seconden.**

Plak een zoekopdracht van Marktplaats, 2dehands of 2ememain en krijg een seintje op Telegram, Discord of je telefoon<br>
zodra er iets nieuws staat dat erbij past, met foto, prijs en afstand. Gratis en open source, op je eigen computer,<br>
zonder Marktplaats-account. Betaalde alert-diensten vragen daar € 4 tot € 50 per maand voor.

[![CI](https://github.com/jasp-nerd/marktplaats-bot/actions/workflows/ci.yml/badge.svg?branch=main&event=push)](https://github.com/jasp-nerd/marktplaats-bot/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/jasp-nerd/marktplaats-bot?color=116db4)](https://github.com/jasp-nerd/marktplaats-bot/releases)
[![PyPI](https://img.shields.io/pypi/v/marktplaats-bot?color=116db4&label=pypi)](https://pypi.org/project/marktplaats-bot/)
[![Container image](https://img.shields.io/badge/ghcr.io-marktplaats--bot-2496ED?logo=docker&logoColor=white)](https://github.com/jasp-nerd/marktplaats-bot/pkgs/container/marktplaats-bot)
[![MIT](https://img.shields.io/badge/licentie-MIT-green)](LICENSE)

**[Installeren](#installeren)** · **[Laat een AI je helpen](#laat-een-ai-je-helpen)** · [Wat je krijgt](#wat-je-krijgt) · [Vragen](#vragen) · [Handleidingen](#handleidingen) · [Probleem melden](https://github.com/jasp-nerd/marktplaats-bot/issues/new/choose)

</div>

<table>
<tr>
<td width="45%" align="center" valign="top"><img src="docs/media/alert-telegram.png" alt="Een melding in Telegram: een foto van een racefiets, € 275 en 31% onder de gebruikelijke prijs, de plaats en de verkoper, een AI-oordeel dat hij bij de wens past met een geschatte eerlijke prijs, en knoppen om hem te openen, de prijs te volgen, te verbergen, de verkoper te blokkeren of de zoekopdracht een uur stil te zetten."><br><sub>In Telegram, met het AI-oordeel</sub></td>
<td width="55%" align="center" valign="top"><img src="docs/media/alert-discord.png" alt="Dezelfde melding als kaart in Discord: prijs, titel, foto, knoppen om de advertentie te openen, in de app te bekijken of de zoekopdracht te openen, daarna de plaats, de verkoper en het AI-oordeel."><br><sub>In Discord</sub></td>
</tr>
</table>

<p align="center"><img src="docs/media/dashboard.png" width="820" alt="Het dashboard: Rein de reiger boven de zoekopdrachten die hij in de gaten houdt en hoeveel elk vandaag vond, filters, en nieuwe vondsten als fotokaarten met prijs, plaats, zoekopdracht en een AI-regel."><br><sub>Het dashboard</sub></p>

## Hoe het werkt

<table>
<tr>
<td width="33%" align="center" valign="top"><img src="docs/media/rein/rein-ai.webp" height="150" alt="Rein de reiger kijkt door een vergrootglas"><br><br><b>1. Zoek zoals je altijd doet</b><br>op Marktplaats, 2dehands of 2ememain, met je filters, postcode en afstand. Kopieer de link.</td>
<td width="33%" align="center" valign="top"><img src="docs/media/rein/rein-watch.webp" height="150" alt="Rein de reiger staat op één poot op de uitkijk"><br><br><b>2. Plak hem erin</b><br>in het dashboard, of stuur hem naar je eigen Telegram-bot. Alle filters uit de link gaan mee.</td>
<td width="33%" align="center" valign="top"><img src="docs/media/rein/rein-alert.webp" height="150" alt="Rein de reiger houdt een telefoon met een nieuw bericht omhoog"><br><br><b>3. Krijg een seintje</b><br>bij elke nieuwe advertentie, meestal binnen 15 seconden, met knoppen om hem te openen, te verbergen of de prijs te volgen.</td>
</tr>
</table>

Rein de reiger kijkt elke 5 seconden of er iets nieuws is. Marktplaats zet een nieuwe advertentie 4 tot 8 seconden na het plaatsen in de zoekresultaten, en eerder kan geen enkel programma hem zien. Vaker kijken heeft dus geen zin. De eerste keer dat een nieuwe zoekopdracht kijkt, stuurt hij expres niets: je hoort alleen over advertenties die erbij komen nadat je hem hebt toegevoegd.

> [!NOTE]
> Versie 2.0 is helemaal opnieuw gebouwd. Gebruikte je 1.x (toen nog marktplaats-monitor, die met `config.yaml`)? Installeer hieronder en voeg je zoekopdrachten opnieuw toe door hun links te plakken: van 1.x wordt niets overgenomen.

## Installeren

| Je hebt | Gebruik | Blijft het werken als je weggaat? |
|---|---|---|
| Een Windows-pc | [Windows](#windows) | Zolang hij aan staat en niet slaapt |
| Een Mac | [macOS](#macos) | Zolang hij aan staat en niet slaapt |
| Een Raspberry Pi of Linux-computer | [Linux en Raspberry Pi](#linux-en-raspberry-pi) | Ja |
| Docker al geïnstalleerd | [Docker](#docker) | Ja, als de computer aan blijft |
| Unraid, Synology, Umbrel of CasaOS | [NAS](#nas) | Ja |
| Python al geïnstalleerd | `uvx marktplaats-bot run --open` of `pipx install marktplaats-bot` | Zolang hij aan staat en niet slaapt |

De installers hebben geen beheerdersrechten en geen Docker nodig. Ze starten het programma bij het inloggen, zetten een pictogram op je bureaublad of bij je apps en openen het dashboard op http://localhost:8090. Dezelfde opdracht nog eens uitvoeren werkt het bij.

### Windows

Open **PowerShell** (Startmenu, typ `PowerShell`, druk op Enter), plak dit en druk op Enter:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/jasp-nerd/marktplaats-bot/main/install.ps1 | iex"
```

### macOS

Open **Terminal** (druk op Cmd+Spatie, typ `Terminal`, druk op Enter), plak dit en druk op Enter:

```bash
curl -LsSf https://raw.githubusercontent.com/jasp-nerd/marktplaats-bot/main/install.sh | sh
```

### Linux en Raspberry Pi

Dezelfde opdracht werkt op elke Linux en op een Raspberry Pi met 64-bit Raspberry Pi OS:

```bash
curl -LsSf https://raw.githubusercontent.com/jasp-nerd/marktplaats-bot/main/install.sh | sh
```

Je browser sluiten stopt het niet. Wil je het dashboard later weer openen, klik dan op het pictogram **marktplaats-bot** of typ `marktplaats-bot` in een terminal. Lees je een script liever eerst? Download dan [install.sh](install.sh) of [install.ps1](install.ps1); bovenaan staat wat ze doen.

### Docker

```bash
mkdir marktplaats-bot && cd marktplaats-bot
curl -fsSLO https://raw.githubusercontent.com/jasp-nerd/marktplaats-bot/main/docker-compose.yml
docker compose up -d
```

Open daarna http://localhost:8090. De images draaien op x86 en ARM.

### NAS

Voor Unraid, Umbrel, CasaOS, Synology en Portainer is er een kant-en-klaar sjabloon of het compose-bestand: zie [On a NAS](docs/self-hosting.md#on-a-nas) (Engels). Geen computer die thuis altijd aan staat? Een kleine gehuurde server kan ook, maar [lees dit eerst](docs/self-hosting.md#on-a-vps-or-a-cloud-host): Marktplaats weigert sommige adressen van datacenters.

Gebruik je ook [vinted-bot](https://github.com/jasp-nerd/vinted-bot)? Ze kunnen naast elkaar draaien: vinted-bot op poort 8000, deze op 8090.

## Laat een AI je helpen

Nog nooit een terminal geopend? Kopieer dit naar ChatGPT, Claude of Gemini en die helpt je stap voor stap:

```text
Help me alsjeblieft marktplaats-bot te installeren en in te stellen. Dat is een gratis open-source app die mijn zoekopdrachten op Marktplaats of 2dehands in de gaten houdt en me een bericht stuurt op Telegram, Discord of mijn telefoon zodra er iets nieuws bij komt.

Lees eerst de installatiegids: https://raw.githubusercontent.com/jasp-nerd/marktplaats-bot/main/llms.txt
Kun je geen links openen? Zeg het, dan plak ik hem erin.

Zo wil ik geholpen worden:
- Ik ben niet technisch. Vraag eerst welke computer ik heb en of die altijd aan staat.
- Geef me steeds één kleine stap. Zeg precies waar ik moet klikken of wat ik moet plakken, en wat ik daarna zou moeten zien. Wacht tot ik zeg dat het gelukt is voordat je verdergaat.
- Gebruik alleen de opdrachten uit de gids. Verzin geen opdrachten of instellingen.
- Vraag me nooit om mijn Telegram-token, Discord-webhooklink, AI-sleutel of een wachtwoord in deze chat te plakken. Zeg waar ik ze in de app moet invullen.
- Als iets misgaat, vraag dan om de precieze foutmelding en help me met het deel over problemen oplossen in de gids.

Help me na de installatie mijn eerste zoekopdracht toe te voegen en te controleren of er een testbericht op mijn telefoon aankomt. Praat Nederlands met me.
```

Of open het meteen: **[Openen in Claude](https://claude.ai/new?q=Help%20me%20alsjeblieft%20marktplaats-bot%20te%20installeren%20en%20in%20te%20stellen.%20Dat%20is%20een%20gratis%20open-source%20app%20die%20mijn%20zoekopdrachten%20op%20Marktplaats%20of%202dehands%20in%20de%20gaten%20houdt%20en%20me%20een%20bericht%20stuurt%20op%20Telegram%2C%20Discord%20of%20mijn%20telefoon%20zodra%20er%20iets%20nieuws%20bij%20komt.%0A%0ALees%20eerst%20de%20installatiegids%3A%20https%3A%2F%2Fraw.githubusercontent.com%2Fjasp-nerd%2Fmarktplaats-bot%2Fmain%2Fllms.txt%0AKun%20je%20geen%20links%20openen%3F%20Zeg%20het%2C%20dan%20plak%20ik%20hem%20erin.%0A%0AZo%20wil%20ik%20geholpen%20worden%3A%0A-%20Ik%20ben%20niet%20technisch.%20Vraag%20eerst%20welke%20computer%20ik%20heb%20en%20of%20die%20altijd%20aan%20staat.%0A-%20Geef%20me%20steeds%20%C3%A9%C3%A9n%20kleine%20stap.%20Zeg%20precies%20waar%20ik%20moet%20klikken%20of%20wat%20ik%20moet%20plakken%2C%20en%20wat%20ik%20daarna%20zou%20moeten%20zien.%20Wacht%20tot%20ik%20zeg%20dat%20het%20gelukt%20is%20voordat%20je%20verdergaat.%0A-%20Gebruik%20alleen%20de%20opdrachten%20uit%20de%20gids.%20Verzin%20geen%20opdrachten%20of%20instellingen.%0A-%20Vraag%20me%20nooit%20om%20mijn%20Telegram-token%2C%20Discord-webhooklink%2C%20AI-sleutel%20of%20een%20wachtwoord%20in%20deze%20chat%20te%20plakken.%20Zeg%20waar%20ik%20ze%20in%20de%20app%20moet%20invullen.%0A-%20Als%20iets%20misgaat%2C%20vraag%20dan%20om%20de%20precieze%20foutmelding%20en%20help%20me%20met%20het%20deel%20over%20problemen%20oplossen%20in%20de%20gids.%0A%0AHelp%20me%20na%20de%20installatie%20mijn%20eerste%20zoekopdracht%20toe%20te%20voegen%20en%20te%20controleren%20of%20er%20een%20testbericht%20op%20mijn%20telefoon%20aankomt.%20Praat%20Nederlands%20met%20me.)** · **[Openen in ChatGPT](https://chatgpt.com/?q=Help%20me%20alsjeblieft%20marktplaats-bot%20te%20installeren%20en%20in%20te%20stellen.%20Dat%20is%20een%20gratis%20open-source%20app%20die%20mijn%20zoekopdrachten%20op%20Marktplaats%20of%202dehands%20in%20de%20gaten%20houdt%20en%20me%20een%20bericht%20stuurt%20op%20Telegram%2C%20Discord%20of%20mijn%20telefoon%20zodra%20er%20iets%20nieuws%20bij%20komt.%0A%0ALees%20eerst%20de%20installatiegids%3A%20https%3A%2F%2Fraw.githubusercontent.com%2Fjasp-nerd%2Fmarktplaats-bot%2Fmain%2Fllms.txt%0AKun%20je%20geen%20links%20openen%3F%20Zeg%20het%2C%20dan%20plak%20ik%20hem%20erin.%0A%0AZo%20wil%20ik%20geholpen%20worden%3A%0A-%20Ik%20ben%20niet%20technisch.%20Vraag%20eerst%20welke%20computer%20ik%20heb%20en%20of%20die%20altijd%20aan%20staat.%0A-%20Geef%20me%20steeds%20%C3%A9%C3%A9n%20kleine%20stap.%20Zeg%20precies%20waar%20ik%20moet%20klikken%20of%20wat%20ik%20moet%20plakken%2C%20en%20wat%20ik%20daarna%20zou%20moeten%20zien.%20Wacht%20tot%20ik%20zeg%20dat%20het%20gelukt%20is%20voordat%20je%20verdergaat.%0A-%20Gebruik%20alleen%20de%20opdrachten%20uit%20de%20gids.%20Verzin%20geen%20opdrachten%20of%20instellingen.%0A-%20Vraag%20me%20nooit%20om%20mijn%20Telegram-token%2C%20Discord-webhooklink%2C%20AI-sleutel%20of%20een%20wachtwoord%20in%20deze%20chat%20te%20plakken.%20Zeg%20waar%20ik%20ze%20in%20de%20app%20moet%20invullen.%0A-%20Als%20iets%20misgaat%2C%20vraag%20dan%20om%20de%20precieze%20foutmelding%20en%20help%20me%20met%20het%20deel%20over%20problemen%20oplossen%20in%20de%20gids.%0A%0AHelp%20me%20na%20de%20installatie%20mijn%20eerste%20zoekopdracht%20toe%20te%20voegen%20en%20te%20controleren%20of%20er%20een%20testbericht%20op%20mijn%20telefoon%20aankomt.%20Praat%20Nederlands%20met%20me.)**

## Wat je krijgt

<table>
<tr>
<td width="50%" valign="top">

**De goede advertenties vinden**

- Plak een zoekopdracht van Marktplaats: categorie, prijs, postcode en afstand en de andere filters gaan allemaal mee. Of maak de zoekopdracht in het dashboard en zie meteen wat hij nu zou vinden.
- Woorden die erin moeten staan (met alternatieven zoals `gazelle|batavus`) en woorden die je niet wilt zien.
- Prijstype: alleen Vraagprijs, Bieden of Gratis, bijvoorbeeld.
- Alleen particulieren, als je geen bedrijven wilt. Blokkeer een verkoper voorgoed met één tik.
- Oude betaalde advertenties (topadvertenties, dagtoppers) komen nooit terug als "nieuw".
- Stille uren: meldingen wachten tot de ochtend.

</td>
<td width="50%" valign="top">

**Een seintje krijgen**

- **Telegram-bot**, met knoppen onder elke melding: openen, verbergen, verkoper blokkeren, prijs volgen, AI-oordeel, even stil. Stuur je bot een Marktplaats-link om een zoekopdracht toe te voegen; `/lijst`, `/zoek`, `/pauze` en `/status` werken vanuit de chat.
- **Discord**-kaarten via een webhook: niets te hosten.
- **ntfy**-pushmeldingen op je telefoon, zonder account.
- E-mail, Slack, Pushover, Matrix en meer via [Apprise](https://github.com/caronc/apprise), plus RSS-feeds en ondertekende JSON-webhooks.

</td>
</tr>
<tr>
<td valign="top">

**Een AI-oordeel, als je dat wilt**

- Staat standaard uit. Zet je het aan, beschrijf dan wat je zoekt ("racefiets voor iemand van 1,80 m, max € 300") en elke melding krijgt een oordeel: de moeite waard of niet, in één regel, met een schatting van een redelijke prijs, waarschuwingen en één vraag om aan de verkoper te stellen. Het dashboard laat zien aan welke van je eisen elke vondst voldoet.
- Beschrijf wat je zoekt en de AI stelt de zoekopdracht voor, die jij nakijkt en opslaat: in het dashboard, of met `/zoek` in de Telegram-bot.
- De melding gaat eerst; het oordeel komt er een paar seconden later bij. Of, voor drukke zoekopdrachten: alleen versturen wat volgens de AI past.
- Koppel [OpenRouter](https://openrouter.ai) met één klik, gebruik een lokaal model (Ollama, LM Studio), je eigen Codex CLI, of plak een sleutel van OpenAI, Gemini, Groq of een andere OpenAI-compatibele dienst. Met Claude Haiku 5.5 kost het ongeveer $ 0,30 tot $ 0,70 per 1.000 advertenties. [Hoe het werkt](docs/ai.md) (Engels).

</td>
<td valign="top">

**Betrouwbaar**

- **Het zegt het als iets niet meer werkt.** Elke zoekopdracht vertelt in gewone woorden hoe het gaat, en je krijgt een bericht als Marktplaats niet meer antwoordt en weer als het terug is.
- Geen gemiste of dubbele meldingen: elke melding wordt eerst opgeslagen en dan één keer verstuurd.
- Volg één advertentie op prijsdaling, gereserveerd of verkocht, en volg de nieuwe advertenties van een verkoper.
- Netjes tempo: één gedeeld budget voor verzoeken, dezelfde zoekopdracht maar één keer ophalen, en pauzeren als Marktplaats zegt dat het rustiger moet.
- In het Nederlands, Engels of Frans, voor marktplaats.nl, 2dehands.be en 2ememain.be.

</td>
</tr>
</table>

### Vergeleken met de alternatieven

| | marktplaats-bot | Bewaarde zoekopdracht van Marktplaats | Betaalde alert-diensten |
|---|---|---|---|
| Prijs | Gratis | Gratis | Ongeveer € 4 tot € 50 per maand |
| Nieuwe advertenties komen | Binnen seconden | Eén keer per dag [^dagelijks] | Elke 10 seconden tot elk uur, afhankelijk van het abonnement |
| Aantal zoekopdrachten | Onbeperkt | Onbeperkt | Meestal beperkt, vaak 3 tot 50 |
| Telegram, Discord, ntfy, e-mail | Ja | Nee (app en e-mail) | Sommige |
| Oude betaalde advertenties weg | Ja | Nee | Soms |
| AI-check per advertentie | Optioneel, met je eigen sleutel of een lokaal model | Nee | Bij de duurdere abonnementen |
| Marktplaats-account nodig | Nee | Ja | Nee |
| Waar het draait | Op je eigen computer | Bij Marktplaats | Op hun servers, met jouw zoekopdrachten |

[^dagelijks]: Volgens de hulppagina's van Marktplaats krijg je bij nieuwe resultaten van een opgeslagen zoekopdracht "dagelijks een melding". Prijsdalingen van favorieten komen sneller.

## Bijwerken

- **Installer:** nieuwe versies installeren zichzelf 's nachts (uit te zetten bij Instellingen, Updates). Of klik op **Nu bijwerken** als het dashboard zegt dat er een nieuwe versie is, of voer de installatieopdracht opnieuw uit.
- **Docker:** `docker compose pull && docker compose up -d`
- **NAS:** haal de nieuwe image op met de container-update van je NAS.

Je zoekopdrachten blijven bewaard. Wat er veranderd is, staat in de [changelog](CHANGELOG.md).

## Stoppen en verwijderen

Stoppen doe je met **marktplaats-bot stoppen** bij Instellingen, of typ `marktplaats-bot stop`. Het blijft gestopt, ook na een herstart, tot je het weer opent. Verwijderen doe je met de opdracht hieronder voor jouw systeem. Je zoekopdrachten blijven bewaard voor als je terugkomt: ze staan in `%LOCALAPPDATA%\marktplaats-bot` op Windows, `~/Library/Application Support/marktplaats-bot` op macOS en `~/.local/share/marktplaats-bot` op Linux, tot je die map weggooit.

```powershell
powershell -ExecutionPolicy ByPass -c '$env:MARKTPLAATS_BOT_UNINSTALL=1; irm https://raw.githubusercontent.com/jasp-nerd/marktplaats-bot/main/install.ps1 | iex'
```

```bash
curl -LsSf https://raw.githubusercontent.com/jasp-nerd/marktplaats-bot/main/install.sh | sh -s -- --uninstall
```

Met Docker: `docker compose down` stopt het; `docker compose down -v` gooit ook de gegevens weg.

## Vragen

**Kan ik een melding krijgen bij een nieuwe advertentie op Marktplaats?** Ja. De bewaarde zoekopdracht van Marktplaats zelf stuurt nieuwe resultaten ongeveer één keer per dag. Deze bot kijkt elke 5 seconden en stuurt een bericht via Telegram, Discord, ntfy, e-mail of een webhook.

**Marktplaats-meldingen instellen, hoe werkt dat?** Zoek op Marktplaats zoals altijd, kopieer de link en plak hem in het dashboard of in je eigen Telegram-bot. Je filters, postcode en afstand gaan mee.

**Mag dit?** Het leest dezelfde openbare zoekresultaten die de website van Marktplaats in je browser laadt, als uitgelogde bezoeker en in een rustig tempo. De voorwaarden en de robots.txt van Marktplaats zien geautomatiseerde bezoekers niet graag, dus of je het gebruikt is jouw keuze. Meer in [de regels](docs/legal.md) (Engels).

**Kan ik geblokkeerd worden?** Je Marktplaats-account niet, want daar komt het niet aan. Wat Marktplaats wel kan doen, is je internetadres een tijdje niet meer antwoorden als het te vaak vraagt. Het programma pauzeert dan, gaat vanzelf langzamer en laat het je weten. Een thuisverbinding wordt veel minder vaak geweigerd dan een server in een datacenter.

**Heb ik mijn Marktplaats-account nodig?** Nee. Geen inlog, geen wachtwoord, geen cookies. Daarom koopt het ook niets voor je, biedt het niet en stuurt het geen berichten naar verkopers: daarvoor zou je account nodig zijn, en dat zou het in gevaar brengen.

**Wat kost het?** Niets. MIT-licentie, geen betaalde versie, geen aanmelding. Het AI-oordeel is optioneel: met OpenRouter betaal je de aanbieder van het model zelf (ongeveer $ 2 per maand bij 100 checks per dag), en een lokaal model is gratis.

**Wat ziet de AI?** Alleen de openbare advertentie (titel, beschrijving, prijs, foto's) en de wens die je bij die zoekopdracht hebt opgeschreven. Nooit je Marktplaats-account, je berichten of je andere instellingen. Met een lokaal model verlaat er niets je computer. Details in [docs/ai.md](docs/ai.md) (Engels).

**Moet mijn computer aan blijven?** Ja. De meldingen komen van de computer waar het op draait, dus ze stoppen als die slaapt. Een Raspberry Pi, een NAS of een oude laptop aan de stroom lost dat op: zie [Running it somewhere](docs/self-hosting.md) (Engels).

**Waarom niet via WhatsApp?** WhatsApp heeft geen gratis manier waarop een eigen programma jou berichten kan sturen. Telegram is gratis en in twee minuten ingesteld; ntfy heeft helemaal geen account nodig.

**Werkt het ook als de meldingen van Marktplaats niet binnenkomen?** Ja, het staat daar helemaal los van. Het kijkt zelf naar de zoekresultaten en stuurt je meldingen via Telegram, Discord of ntfy.

## Handleidingen

De handleidingen zijn in het Engels; de app zelf is in het Nederlands.

- [Running it somewhere](docs/self-hosting.md): op je eigen computer, een Raspberry Pi, Docker, een NAS, een gehuurde server, Tailscale, back-ups en updates.
- [Configuration](docs/configuration.md): alle instellingen, de opdrachtregel en elke soort bestemming. Niets is nodig om te beginnen.
- [AI verdict](docs/ai.md): aanbieders, kosten en wat je computer verlaat.
- [Troubleshooting](docs/troubleshooting.md): er komt niets binnen, 403-fouten, en de test van één regel die laat zien of Marktplaats je verbinding antwoordt.
- [How it works](docs/architecture.md), [de regels](docs/legal.md) en [gebruiksstatistieken](docs/telemetry.md), voor wie het wil weten.
- [llms.txt](llms.txt): de installatiegids die een AI-assistent leest.

## Meedoen

Foutmeldingen met het logbestand erbij helpen het meest: het [formulier](https://github.com/jasp-nerd/marktplaats-bot/issues/new/choose) vraagt wat nodig is (Nederlands mag). Voor code, zie [CONTRIBUTING.md](CONTRIBUTING.md). Beveiligingsproblemen gaan via [SECURITY.md](SECURITY.md).

## Steunen

Het is gratis, zonder advertenties, en dat blijft zo. Heb je er een mooie vondst mee gedaan, dan kun je een koffie doneren of [het sponsoren op GitHub](https://github.com/sponsors/jasp-nerd). Een ster helpt anderen het te vinden.

[![Steun me op Ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/jaspnerd)

---

<sub>Onafhankelijk open-source hulpmiddel. Niet verbonden aan Marktplaats, 2dehands, 2ememain of Adevinta. Het leest openbare advertenties anoniem en koopt, biedt, stuurt of plaatst niets namens jou. MIT-licentie.</sub>
