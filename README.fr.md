<div align="center">

[English](README.md) · [Nederlands](README.nl.md) · **Français**

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/banner-dark.png">
  <img src="docs/media/banner.png" alt="marktplaats-monitor : des alertes pour les nouvelles annonces, sur votre téléphone. Rein le héron à côté d'un téléphone qui affiche une alerte pour un vélo de course." width="820">
</picture>

# marktplaats-monitor : alertes gratuites pour 2ememain et Marktplaats, en quelques secondes

**Une recherche sauvegardée sur 2ememain ou Marktplaats vous envoie les nouveautés une fois par jour. Ceci vous les envoie en quelques secondes.**

Collez une recherche de 2ememain, 2dehands ou Marktplaats et recevez un message sur Telegram, Discord ou votre téléphone<br>
dès qu'une annonce correspondante est publiée, avec la photo, le prix et la distance.<br>
Gratuit et open source, sur votre propre ordinateur, sans compte. Les services payants demandent 4 à 50 € par mois.

[![CI](https://github.com/jasp-nerd/marktplaats-monitor/actions/workflows/ci.yml/badge.svg?branch=main&event=push)](https://github.com/jasp-nerd/marktplaats-monitor/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/jasp-nerd/marktplaats-monitor?color=116db4)](https://github.com/jasp-nerd/marktplaats-monitor/releases)
[![PyPI](https://img.shields.io/pypi/v/marktplaats-monitor?color=116db4&label=pypi)](https://pypi.org/project/marktplaats-monitor/)
[![Container image](https://img.shields.io/badge/ghcr.io-marktplaats--monitor-2496ED?logo=docker&logoColor=white)](https://github.com/jasp-nerd/marktplaats-monitor/pkgs/container/marktplaats-monitor)
[![MIT](https://img.shields.io/badge/licence-MIT-green)](LICENSE)

**[Installer](#installer)** · **[Se faire aider par une IA](#se-faire-aider-par-une-ia)** · [Questions](#questions) · [Signaler un problème](https://github.com/jasp-nerd/marktplaats-monitor/issues/new/choose)

</div>

<table>
<tr>
<td width="45%" align="center" valign="top"><img src="docs/media/alert-telegram.png" alt="Une alerte sur Telegram : la photo d'un vélo de course, 275 € et 31 % sous le prix habituel, le lieu et le vendeur, l'avis de l'IA selon lequel il correspond au souhait avec une estimation du juste prix, et des boutons pour l'ouvrir, suivre son prix, la masquer, bloquer le vendeur ou mettre la recherche en sourdine pendant une heure."><br><sub>Sur Telegram, avec l'avis de l'IA (interface en néerlandais)</sub></td>
<td width="55%" align="center" valign="top"><img src="docs/media/alert-discord.png" alt="La même alerte en carte Discord : prix, titre, photo, boutons pour ouvrir l'annonce, l'ouvrir dans l'application ou ouvrir la recherche, puis le lieu, le vendeur et l'avis de l'IA."><br><sub>Sur Discord</sub></td>
</tr>
</table>

<p align="center"><img src="docs/media/dashboard.png" width="820" alt="Le tableau de bord en néerlandais : Rein le héron au-dessus des recherches qu'il surveille et du nombre de trouvailles du jour, des filtres, et les nouvelles trouvailles en cartes avec photo, prix, lieu, recherche et une ligne de l'IA."><br><sub>Le tableau de bord, ici en néerlandais (il existe aussi en français)</sub></p>

## Comment ça marche

<table>
<tr>
<td width="33%" align="center" valign="top"><img src="docs/media/rein/rein-ai.webp" height="150" alt="Rein le héron regarde à travers une loupe"><br><br><b>1. Cherchez comme d'habitude</b><br>sur 2ememain, 2dehands ou Marktplaats, avec vos filtres, votre code postal et la distance. Copiez le lien.</td>
<td width="33%" align="center" valign="top"><img src="docs/media/rein/rein-watch.webp" height="150" alt="Rein le héron fait le guet sur une patte"><br><br><b>2. Collez-le</b><br>dans le tableau de bord, ou envoyez-le à votre propre bot Telegram. Tous les filtres du lien sont repris.</td>
<td width="33%" align="center" valign="top"><img src="docs/media/rein/rein-alert.webp" height="150" alt="Rein le héron montre un téléphone avec un nouveau message"><br><br><b>3. Recevez un message</b><br>pour chaque nouvelle annonce, en général en moins de 15 secondes, avec des boutons pour l'ouvrir, la masquer ou suivre son prix.</td>
</tr>
</table>

Rein le héron vérifie chaque recherche toutes les 5 secondes. Le site ajoute une nouvelle annonce à ses résultats 4 à 8 secondes après sa publication, et aucun outil ne peut la voir avant : vérifier plus souvent ne sert à rien. La première vérification d'une nouvelle recherche n'envoie rien, exprès : vous n'entendez parler que des annonces publiées après l'ajout.

## Installer

Les installateurs ne demandent ni droits d'administrateur ni Docker. Ils lancent l'application à l'ouverture de session, ajoutent une icône et ouvrent le tableau de bord sur http://localhost:8090. Relancer la même commande met à jour.

**Windows :** ouvrez **PowerShell** (menu Démarrer, tapez `PowerShell`, Entrée), collez ceci et appuyez sur Entrée :

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/jasp-nerd/marktplaats-monitor/main/install.ps1 | iex"
```

**macOS, Linux et Raspberry Pi :** ouvrez le **Terminal** (sur Mac : Cmd+Espace, tapez `Terminal`), collez ceci et appuyez sur Entrée :

```bash
curl -LsSf https://raw.githubusercontent.com/jasp-nerd/marktplaats-monitor/main/install.sh | sh
```

**Docker :**

```bash
mkdir marktplaats-monitor && cd marktplaats-monitor
curl -fsSLO https://raw.githubusercontent.com/jasp-nerd/marktplaats-monitor/main/docker-compose.yml
docker compose up -d
```

**NAS** (Unraid, Synology, Umbrel, CasaOS) et serveurs : voir [Running it somewhere](docs/self-hosting.md) (en anglais). Avec Python déjà installé : `uvx marktplaats-monitor run --open`.

Les alertes partent de l'ordinateur où l'application tourne : elles s'arrêtent quand il dort. Un Raspberry Pi, un NAS ou un vieux portable branché en permanence règle ce problème.

## Se faire aider par une IA

Jamais ouvert un terminal ? Copiez ceci dans ChatGPT, Claude ou Gemini, qui vous guidera pas à pas :

```text
Aide-moi s'il te plaît à installer et configurer marktplaats-monitor, une application gratuite et open source qui surveille mes recherches sur 2ememain (ou Marktplaats) et m'envoie un message sur Telegram, Discord ou mon téléphone dès qu'une nouvelle annonce correspond.

Lis d'abord son guide d'installation : https://raw.githubusercontent.com/jasp-nerd/marktplaats-monitor/main/llms.txt
Si tu ne peux pas ouvrir de liens, dis-le-moi et je le collerai ici.

Comment je veux être aidé :
- Je ne suis pas technicien. Commence par me demander quel ordinateur j'ai et s'il reste allumé.
- Donne-moi une petite étape à la fois. Dis-moi exactement où cliquer ou quoi coller, et ce que je devrais voir ensuite. Attends que je confirme avant l'étape suivante.
- N'utilise que les commandes du guide. N'invente ni commandes ni réglages.
- Ne me demande jamais de coller mon jeton Telegram, mon lien webhook Discord, ma clé d'IA ou un mot de passe dans cette conversation. Dis-moi où les saisir dans l'application.
- En cas de problème, demande-moi le message d'erreur exact, puis aide-moi avec la partie dépannage du guide.

Une fois installé, aide-moi à ajouter ma première recherche et à vérifier qu'un message de test arrive sur mon téléphone. Parle-moi en français.
```

Ou ouvrez-le directement : **[Ouvrir dans Claude](https://claude.ai/new?q=Aide-moi%20s%27il%20te%20pla%C3%AEt%20%C3%A0%20installer%20et%20configurer%20marktplaats-monitor%2C%20une%20application%20gratuite%20et%20open%20source%20qui%20surveille%20mes%20recherches%20sur%202ememain%20%28ou%20Marktplaats%29%20et%20m%27envoie%20un%20message%20sur%20Telegram%2C%20Discord%20ou%20mon%20t%C3%A9l%C3%A9phone%20d%C3%A8s%20qu%27une%20nouvelle%20annonce%20correspond.%0A%0ALis%20d%27abord%20son%20guide%20d%27installation%20%3A%20https%3A%2F%2Fraw.githubusercontent.com%2Fjasp-nerd%2Fmarktplaats-monitor%2Fmain%2Fllms.txt%0ASi%20tu%20ne%20peux%20pas%20ouvrir%20de%20liens%2C%20dis-le-moi%20et%20je%20le%20collerai%20ici.%0A%0AComment%20je%20veux%20%C3%AAtre%20aid%C3%A9%20%3A%0A-%20Je%20ne%20suis%20pas%20technicien.%20Commence%20par%20me%20demander%20quel%20ordinateur%20j%27ai%20et%20s%27il%20reste%20allum%C3%A9.%0A-%20Donne-moi%20une%20petite%20%C3%A9tape%20%C3%A0%20la%20fois.%20Dis-moi%20exactement%20o%C3%B9%20cliquer%20ou%20quoi%20coller%2C%20et%20ce%20que%20je%20devrais%20voir%20ensuite.%20Attends%20que%20je%20confirme%20avant%20l%27%C3%A9tape%20suivante.%0A-%20N%27utilise%20que%20les%20commandes%20du%20guide.%20N%27invente%20ni%20commandes%20ni%20r%C3%A9glages.%0A-%20Ne%20me%20demande%20jamais%20de%20coller%20mon%20jeton%20Telegram%2C%20mon%20lien%20webhook%20Discord%2C%20ma%20cl%C3%A9%20d%27IA%20ou%20un%20mot%20de%20passe%20dans%20cette%20conversation.%20Dis-moi%20o%C3%B9%20les%20saisir%20dans%20l%27application.%0A-%20En%20cas%20de%20probl%C3%A8me%2C%20demande-moi%20le%20message%20d%27erreur%20exact%2C%20puis%20aide-moi%20avec%20la%20partie%20d%C3%A9pannage%20du%20guide.%0A%0AUne%20fois%20install%C3%A9%2C%20aide-moi%20%C3%A0%20ajouter%20ma%20premi%C3%A8re%20recherche%20et%20%C3%A0%20v%C3%A9rifier%20qu%27un%20message%20de%20test%20arrive%20sur%20mon%20t%C3%A9l%C3%A9phone.%20Parle-moi%20en%20fran%C3%A7ais.)** · **[Ouvrir dans ChatGPT](https://chatgpt.com/?q=Aide-moi%20s%27il%20te%20pla%C3%AEt%20%C3%A0%20installer%20et%20configurer%20marktplaats-monitor%2C%20une%20application%20gratuite%20et%20open%20source%20qui%20surveille%20mes%20recherches%20sur%202ememain%20%28ou%20Marktplaats%29%20et%20m%27envoie%20un%20message%20sur%20Telegram%2C%20Discord%20ou%20mon%20t%C3%A9l%C3%A9phone%20d%C3%A8s%20qu%27une%20nouvelle%20annonce%20correspond.%0A%0ALis%20d%27abord%20son%20guide%20d%27installation%20%3A%20https%3A%2F%2Fraw.githubusercontent.com%2Fjasp-nerd%2Fmarktplaats-monitor%2Fmain%2Fllms.txt%0ASi%20tu%20ne%20peux%20pas%20ouvrir%20de%20liens%2C%20dis-le-moi%20et%20je%20le%20collerai%20ici.%0A%0AComment%20je%20veux%20%C3%AAtre%20aid%C3%A9%20%3A%0A-%20Je%20ne%20suis%20pas%20technicien.%20Commence%20par%20me%20demander%20quel%20ordinateur%20j%27ai%20et%20s%27il%20reste%20allum%C3%A9.%0A-%20Donne-moi%20une%20petite%20%C3%A9tape%20%C3%A0%20la%20fois.%20Dis-moi%20exactement%20o%C3%B9%20cliquer%20ou%20quoi%20coller%2C%20et%20ce%20que%20je%20devrais%20voir%20ensuite.%20Attends%20que%20je%20confirme%20avant%20l%27%C3%A9tape%20suivante.%0A-%20N%27utilise%20que%20les%20commandes%20du%20guide.%20N%27invente%20ni%20commandes%20ni%20r%C3%A9glages.%0A-%20Ne%20me%20demande%20jamais%20de%20coller%20mon%20jeton%20Telegram%2C%20mon%20lien%20webhook%20Discord%2C%20ma%20cl%C3%A9%20d%27IA%20ou%20un%20mot%20de%20passe%20dans%20cette%20conversation.%20Dis-moi%20o%C3%B9%20les%20saisir%20dans%20l%27application.%0A-%20En%20cas%20de%20probl%C3%A8me%2C%20demande-moi%20le%20message%20d%27erreur%20exact%2C%20puis%20aide-moi%20avec%20la%20partie%20d%C3%A9pannage%20du%20guide.%0A%0AUne%20fois%20install%C3%A9%2C%20aide-moi%20%C3%A0%20ajouter%20ma%20premi%C3%A8re%20recherche%20et%20%C3%A0%20v%C3%A9rifier%20qu%27un%20message%20de%20test%20arrive%20sur%20mon%20t%C3%A9l%C3%A9phone.%20Parle-moi%20en%20fran%C3%A7ais.)**

## Ce que vous obtenez

- **Tous les filtres de votre lien** : catégorie, prix, code postal et distance. Ou créez la recherche dans le tableau de bord et voyez tout de suite ce qu'elle trouverait.
- **Des filtres en plus** : mots obligatoires ou interdits, type de prix (prix fixe, enchères, gratuit...), vendeurs particuliers uniquement, vendeurs bloqués, heures calmes.
- **Pas de vieilles annonces payantes** qui reviennent comme « nouvelles ».
- **Telegram**, avec des boutons sous chaque alerte : ouvrir, masquer, bloquer le vendeur, suivre le prix, demander l'avis de l'IA, mettre en sourdine. Envoyez un lien à votre bot pour ajouter une recherche ; `/liste`, `/cherche`, `/pause` et `/statut` fonctionnent depuis la conversation.
- **Discord**, **ntfy** (notifications sans compte), e-mail et d'autres applications via Apprise, flux RSS et webhooks JSON signés.
- **Suivi** d'une annonce (baisse de prix, réservée, vendue) et des nouvelles annonces d'un vendeur.
- **Un avis d'IA, si vous le souhaitez** : désactivé par défaut. Décrivez ce que vous cherchez et chaque alerte reçoit un avis quelques secondes plus tard : intéressante ou non, en une ligne, avec une estimation du juste prix, les signaux d'alerte et une question à poser au vendeur, et le tableau de bord montre à quelles exigences chaque trouvaille répond. Vous pouvez aussi simplement dire ce que vous cherchez : l'IA propose la recherche, que vous vérifiez avant de l'enregistrer : dans le tableau de bord, ou avec `/cherche` dans le bot Telegram. Pour les recherches très actives, l'application peut n'envoyer que ce qui correspond selon l'IA. Avec OpenRouter (connexion en un clic), un modèle local (Ollama, LM Studio), votre Codex CLI, ou une clé OpenAI, Gemini, Groq ou d'un autre service compatible OpenAI. Environ 0,30 à 0,70 $ pour 1 000 annonces avec Claude Haiku 5.5. [Détails](docs/ai.md) (en anglais).
- **Fiable** : chaque recherche dit en mots simples comment elle va, et vous êtes prévenu si le site ne répond plus. Aucune alerte perdue ni envoyée deux fois.
- **En français, néerlandais ou anglais**, pour 2ememain.be, 2dehands.be et marktplaats.nl. Une annonce vue sur 2ememain et 2dehands n'est annoncée qu'une fois.

## Questions

**Est-ce permis ?** L'application lit les mêmes résultats de recherche publics que le site charge dans votre navigateur, sans être connectée, à un rythme raisonnable. Les conditions d'utilisation et le robots.txt du site n'aiment pas les visiteurs automatiques : l'utiliser est votre choix. Plus de détails dans [les règles](docs/legal.md) (en anglais).

**Puis-je être bloqué ?** Votre compte, non : aucun compte n'est utilisé. Le site peut cesser de répondre à votre adresse internet pendant un moment si elle demande trop souvent. L'application fait alors une pause, ralentit d'elle-même et vous le dit.

**Faut-il un compte 2ememain ou Marktplaats ?** Non. Ni connexion, ni mot de passe, ni cookies. C'est aussi pour ça qu'elle n'achète rien, n'enchérit pas et n'écrit pas aux vendeurs à votre place.

**Combien ça coûte ?** Rien. Licence MIT, pas de version payante, pas d'inscription. L'avis d'IA est optionnel : avec OpenRouter vous payez le fournisseur du modèle directement (environ 2 $ par mois pour 100 avis par jour), un modèle local est gratuit.

**Que voit l'IA ?** Seulement l'annonce publique (titre, description, prix, photos) et le souhait que vous avez écrit pour cette recherche. Jamais votre compte, vos messages ou vos autres réglages. Avec un modèle local, rien ne quitte votre ordinateur.

**Pourquoi pas WhatsApp ?** WhatsApp n'offre aucun moyen gratuit pour qu'une application personnelle vous envoie des messages. Telegram est gratuit et se configure en deux minutes ; ntfy ne demande même pas de compte.

## Documentation

La documentation détaillée est en anglais : [installation sur un Pi, un NAS ou un serveur](docs/self-hosting.md), [réglages](docs/configuration.md), [avis d'IA](docs/ai.md), [dépannage](docs/troubleshooting.md), [fonctionnement](docs/architecture.md). Les signalements de problèmes en français sont les bienvenus.

---

<sub>Outil open source indépendant. Sans lien avec 2ememain, 2dehands, Marktplaats ou Adevinta. Il lit les annonces publiques anonymement et n'achète, n'enchérit, n'écrit ni ne publie rien pour vous. Licence MIT.</sub>
