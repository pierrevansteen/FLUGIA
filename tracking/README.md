# Tracking marketing et commercial Flugia

Plateforme automatisée, sans abonnement à des outils tiers. Chaque nuit :

1. **Des collecteurs** (un par source) récupèrent les chiffres via les API officielles.
2. Les chiffres sont stockés dans **une base** (Postgres/Supabase gratuit, ou SQLite).
3. Les **KPIs** sont calculés par le code : Visibilité → Intérêt → Acquisition → Rétention.
4. **Le moteur d'alertes** applique les règles de `config/alerts.yaml` et envoie les nouvelles alertes sur Slack ou par e-mail.
5. **Le tableau de bord** (une page HTML) est régénéré.
6. Le lundi, **un agent IA (Claude)** rédige la synthèse de la semaine et les 3 priorités.

Les chiffres ne passent jamais par l'IA : ils sont calculés par le code, donc exacts et reproductibles. L'IA ne fait que commenter des agrégats, sans nom ni e-mail de client.

## Ce que mesure chaque étape

| Étape | Indicateurs | Sources |
|---|---|---|
| **Visibilité** | Vues par canal + total, recherches « flugia », taux de citation par les IA (GEO), trafic venant des IA, dépenses, coût pour 1000 impressions | Google Ads, Meta, LinkedIn, Search Console, GA4, agent GEO, saisie manuelle |
| **Intérêt** | Inscriptions (essais), démos réservées et tenues, visites par canal (dont Referral), taux visite → inscription | GA4 (puis base de l'app), Google Agenda |
| **Acquisition** | Conversion essai → payant (28 j), nouveaux clients, taux d'activation, inscriptions, clients et coût par client **par canal** | Base de l'app / Stripe |
| **Rétention** | Clients payants, MRR, churn 30 j, part des clients qui prolongent après 1 et 3 mois, paiements échoués | Base de l'app / Stripe |

Listes d'actions générées chaque jour : **essais chauds** à appeler (jour ≥ 10 et usage fort), **essais bloqués** (rien activé après 3 jours), **clients à risque** (usage −50 %) et **renouvellements** à venir.

## Démarrage rapide (en local)

```bash
cd tracking
pip install -r requirements.txt
python -m flugia_tracking demo        # données fictives → site/demo.html
cp .env.example .env                  # puis remplir les accès
python -m flugia_tracking status      # quelles sources sont prêtes
python -m flugia_tracking run --days 90 --no-notify   # 1re collecte avec 90 jours d'historique
```

Le tableau de bord est écrit dans `site/index.html`, avec les chiffres bruts dans `site/snapshot.json`.

## Mise en production (GitHub Actions, gratuit)

Le workflow `.github/workflows/tracking.yml` tourne chaque matin vers 6h20 (heure de Bruxelles) pour le marketing, et chaque jour à 18h pour la veille presse, le fichier presse et la veille X. Au lancement manuel, choisissez « marketing », « presse » ou « les deux ». On peut aussi le lancer à la main depuis l'onglet **Actions** (bouton « Run workflow », avec `days = 90` la première fois).

Dans **Settings → Secrets and variables → Actions** :
- **Secrets** : les jetons et mots de passe (`GOOGLE_SERVICE_ACCOUNT_JSON`, `META_ACCESS_TOKEN`, `LINKEDIN_ACCESS_TOKEN`, `GOOGLE_ADS_*`, `ANTHROPIC_API_KEY`, `SLACK_WEBHOOK_URL`, `DATABASE_URL`…).
- **Variables** : les identifiants non secrets (`GA4_PROPERTY_ID`, `SEARCH_CONSOLE_SITE`, `GOOGLE_CALENDAR_ID`, `META_AD_ACCOUNT_ID`…).

La liste complète est dans `.env.example`. **Une source sans accès est simplement ignorée** : on peut brancher les sources une par une.

**Base de données :**
- Recommandé : un projet **Supabase gratuit** (Postgres), dont l'URL va dans le secret `DATABASE_URL`.
- Sans `DATABASE_URL`, une base SQLite est conservée dans le cache GitHub. C'est suffisant pour démarrer, mais un cache inutilisé pendant 7 jours est effacé.

## Brancher chaque source

| Source | Ce qu'il faut faire | Délai |
|---|---|---|
| **GA4, Search Console, Google Agenda** | 1 compte de service Google Cloud (API « Google Analytics Data », « Search Console », « Calendar » activées). L'ajouter comme *Lecteur* dans GA4 et comme *utilisateur* dans Search Console. Partager l'agenda des démos avec son adresse (« voir tous les détails »). | 30 min |
| **Google Agenda (démos)** | Les rendez-vous sont reconnus par un mot dans le titre (`DEMO_KEYWORDS`, par défaut « démo »). Si vous utilisez les *agendas de réservation* Google, mettez « Démo » dans le nom du créneau. | — |
| **Google Ads** | Demander un *developer token* (Centre API du compte administrateur), créer un client OAuth et générer un *refresh token*. | Quelques jours (validation Google) |
| **Meta** | App Meta for Developers + *utilisateur système* dans Business Manager avec `ads_read` et `instagram_basic` / `instagram_manage_insights`. Le jeton n'expire pas. | 1 h |
| **LinkedIn** | App LinkedIn avec accès *Advertising API* et *Community Management API* : **à demander en premier**, la validation peut prendre plusieurs semaines. Le jeton expire après 60 jours ; le tableau de bord signale l'échec. | Semaines |
| **GEO** | Clé API Anthropic. Les questions testées sont dans `config/geo_prompts.yaml` (FR, EN, NL). Mesure hebdomadaire. | 5 min |
| **Referral** | Automatique via GA4 (canal « Referral »). Pour un programme de parrainage, saisir les chiffres dans `data/manual_visibility.csv` ou faire passer `utm_medium=referral` dans les liens. | — |
| **Salons, presse** | Saisie manuelle dans `data/manual_visibility.csv`. | — |
| **Base de l'app** *(plus tard)* | Créer un utilisateur **en lecture seule**, adapter la requête de `config/app_queries.yaml`, renseigner `APP_DATABASE_URL`. | 1 h |
| **Facturation** *(plus tard)* | Stripe : clé restreinte en lecture seule. Pour un autre outil, ajouter un collecteur sur le même modèle. | 30 min |

### Indispensable pour l'attribution : enregistrer la source à l'inscription

Pour savoir quel canal amène des **clients payants** (et pas seulement des visites), l'app doit enregistrer au moment de l'inscription sur `app.flugia.com/register` :
- `utm_source`, `utm_medium`, `utm_campaign`, et le *referrer* si pas d'UTM ;
- le tout dans des colonnes du compte, et dans les *metadata* du client Stripe.

Il faut aussi :
- **mettre des UTM sur tous les liens** (annonces, posts, signatures, QR codes de salon) ;
- **déclencher l'événement GA4 `sign_up`** à la fin de l'inscription. En attendant le branchement de la base de l'app, c'est lui qui alimente les inscriptions par canal.

## Régler les alertes

Tout se règle dans `config/alerts.yaml` :
- les seuils de variation ;
- les objectifs hebdomadaires (démos, inscriptions, conversions) ;
- la définition d'un essai chaud ou d'un client à risque.

Une même alerte n'est renvoyée qu'au bout de 7 jours.

## Ajouter une source

Créer `flugia_tracking/collectors/ma_source.py` avec une classe qui hérite de `Collector`, puis l'ajouter à la liste de `collectors/__init__.py`. Elle renvoie des lignes `(jour, canal, métrique, valeur)`.

## Tests

```bash
python -m pytest -q tests
```

Les tests simulent les réponses de chaque API : ils tournent sans aucun accès.

## Relations presse (veille IA et communiqués)

Section « Relations presse » du Pilotage : repérer dans l'actualité mondiale de l'IA les sujets sur lesquels le CEO peut
prendre la parole dans la presse belge, choisir une position tranchée, puis obtenir un communiqué de presse d'une page A4.

1. **Veille** (chaque jour à 18h, ou bouton « Lancer la veille maintenant ») : GDELT (presse mondiale, plus de 100 langues),
   Google Actualités (Belgique FR/NL, France, Europe, États-Unis, ce que publie déjà la presse belge) et flux RSS de médias.
   Les sources se règlent dans `config/presse.yaml`. Aucune clé n'est nécessaire pour la lecture.
2. **Notation** : Claude regroupe les articles en sujets et les note sur 100 (actualité, intérêt pour la Belgique,
   potentiel de débat, légitimité de FLUGIA, + 5 si un mot-clé suivi apparaît). Les nouveaux sujets notés au-dessus du seuil
   (`seuil_alerte`, 70 par défaut) sont envoyés sur Slack / par e-mail.
3. **Prises de position** : pour un sujet sélectionné, deux positions nettement opposées (thèse, arguments, citation,
   objections attendues, risque d'image, médias à viser). On en choisit une.
4. **Communiqué** : rédaction en français, néerlandais ou anglais, selon les règles du genre (titre informatif, chapô 5W,
   prise de position du porte-parole plutôt que revue de presse, 2 sources nommées au maximum — une pour l'actualité, une
   chiffrée et reconnue qui valide la position —, une citation, « À propos », contact, ###, 350 mots maximum pour tenir sur une page A4), contrôle
   automatique des règles, édition, téléchargement Word, PDF, page A4 (HTML) et texte. Le porte-parole s'exprime en son nom,
   comme expert ; FLUGIA n'apparaît que dans sa fonction et dans « À propos », sauf si l'option « Mettre en avant FLUGIA » est activée.
5. **LinkedIn** : une fois le communiqué validé, post personnel aux codes du réseau (accroche avant « voir plus », paragraphes
   courts, question finale, 3 à 5 hashtags, lien en premier commentaire), 3 accroches au choix, idée de visuel, contrôle
   automatique, bouton « Ouvrir LinkedIn » avec le texte prérempli.
6. **Veille X** (chaque jour à 18h) : posts des grands comptes X de l'IA (OpenAI, Anthropic, Google DeepMind, Meta AI,
   Mistral AI, NVIDIA…, liste dans `config/x.yaml`). Page « Veille X » : posts les plus engageants, formats qui marchent,
   comparatif des comptes et, à la demande, enseignements et idées de posts pour FLUGIA (Claude). L'API X est payante à
   l'usage (crédits prépayés sur console.x.com, environ 10 à 20 $ par mois avec les réglages par défaut) : secret GitHub
   `X_BEARER_TOKEN`. Sans jeton, l'étape est simplement ignorée.

Réglages (Paramétrages › Relations presse) : nom du porte-parole, fonction, contact presse, « À propos », mots-clés suivis.
Il faut la clé `ANTHROPIC_API_KEY` dans les secrets GitHub (veille de 18h) et dans ceux de l'application Streamlit
(boutons de l'interface). Avec Postgres et un utilisateur restreint pour l'interface :
`GRANT SELECT, INSERT, UPDATE, DELETE ON ui_presse_articles, ui_presse_sujets TO <utilisateur_interface>;` (la veille X
n'a besoin que de la lecture : `GRANT SELECT ON ui_x_comptes, ui_x_posts TO <utilisateur_interface>;`)

## Automatisations DM (façon ManyChat)

Section « Automatisations » du Pilotage : quand quelqu'un commente un mot-clé, il reçoit un message privé avec un lien suivi.

- **Instagram** (automatique) : réponse publique facultative (plusieurs variantes), puis réponse privée au commentaire. Option
  « abonnement exigé » : un premier message demande de s'abonner, avec un bouton ; le lien n'est envoyé qu'une fois l'abonnement
  vérifié (`is_user_follow_business`).
- **Facebook** (automatique) : même chose, sans vérification d'abonnement (l'API ne le permet pas pour une Page).
- **LinkedIn** (assisté) : LinkedIn n'autorise pas les messages automatiques. On colle les personnes qui ont commenté, le message et
  son lien suivi sont prêts, on l'envoie soi-même puis on le marque comme envoyé.
- **TikTok** : non proposé, TikTok bloque les DM par API pour les comptes de l'Espace économique européen.
- **Rapport** : chaque personne reçoit un lien unique ; on voit qui a cliqué, combien de fois, et le taux de clic par automatisation.
  Les aperçus de lien générés par les réseaux ne sont pas comptés. La redirection ajoute `utm_source=<réseau>&utm_medium=dm`.

Le moteur tourne sur Supabase (projet *FLUGIA - Data Marketing*), car Streamlit ne peut pas recevoir de webhooks :
`supabase/functions/meta-webhook` (commentaires et réponses en DM envoyés par Meta) et `supabase/functions/r` (liens suivis).
Tables : `ui_dm_automations`, `ui_dm_contacts`, `ui_dm_liens`, `ui_dm_clics`, `ui_dm_evenements`
(`supabase/migrations/20261206_automatisations_dm.sql`). Secrets des fonctions : `META_PAGE_TOKEN`, `META_PAGE_ID`, `META_IG_ID`,
`META_APP_SECRET`, `META_VERIFY_TOKEN`. La marche à suivre côté Meta est affichée dans l'interface
(Automatisations › « Connecter Instagram et Facebook »). Pour des liens plus courts (ex. `go.flugia.com/…`), définir le secret
Streamlit `DM_LINK_BASE` une fois le domaine redirigé vers la fonction `r`.

## Création vidéo (studio adapté de video-shotcraft)

Section « Création vidéo » de l'interface : **Nouvelle vidéo** (choix du mode, brief, storyboard, rendu), **Mes vidéos**
(lecture, téléchargement MP4, déclinaison 16:9 / 9:16 / 1:1, relance) et **Bibliothèque de plans** (les 150 animations
de référence de [video-shotcraft](https://github.com/Vincentwei1021/video-shotcraft), avec une sélection « Ajouter à ma
sélection » qui alimente la réalisation sur mesure).

Deux modes au choix dans « Nouvelle vidéo » :

| | Studio rapide | Réalisation sur mesure |
|---|---|---|
| Qui réalise | Claude compose un storyboard JSON, le moteur `video/` l'anime | Claude Code + skill video-shotcraft complet écrit un projet Remotion dédié |
| Animations | 12 scènes, dont 6 « signature » portées de shotcraft | les 150 plans de la bibliothèque |
| Validation | éditeur scène par scène | storyboard rédigé à valider (avec retours) avant réalisation |
| Durée, coût | 3 à 6 min de rendu, quelques centimes | 20 à 60 min, plafond 12 $ (Essentiel) ou 30 $ (Spectaculaire) + 4 $ par storyboard |
| Workflow | `.github/workflows/video.yml` | `.github/workflows/video-agent.yml` |

Scènes signature du studio (`video/src/scenes/`) : ouverture de marque (brand-ink-open), demande tapée
(glass-pill-dictation-typing), barres de chiffres (value-stagger-gradient), avant / après (before-after-slider-scrub),
cartes distribuées (deck-deal-flyin), carte des connexions (integration-hub-map).

Réalisateur IA (`flugia_tracking/video_agent.py`) : deux phases lancées par l'interface. *Storyboard* : Claude lit le
brief, les plans choisis et la charte FLUGIA, et écrit `storyboard.md` (sans rien réaliser) ; la vidéo passe « à
valider ». *Réalisation* : après validation, Claude écrit le projet, vérifie des images fixes, rend le MP4, déposé avec le
projet source (zip). Garde-fous : budget plafonné par phase (`--max-budget-usd`), coût enregistré, Claude travaille dans
un dossier temporaire avec un environnement réduit à `ANTHROPIC_API_KEY` (ni base, ni Supabase, ni jeton GitHub ;
checkout sans identifiants persistés), version du skill épinglée. Limite connue : le processus Python parent détient
les secrets de la base pendant l'exécution ; un agent qui fouillerait volontairement `/proc` pourrait les lire. Les
briefs étant écrits par l'équipe, le risque est jugé faible ; pour l'éliminer, séparer la réalisation dans un job sans
secrets.

- **Storyboard** : `flugia_tracking/video.py`. Claude suit la méthode shotcraft : une idée par scène, ouverture calme,
  démonstrations et respirations en alternance, clôture logo ≥ 1 s, et jamais de chiffre ni de citation inventés.
- **Moteur de rendu** : dossier `video/` (Remotion), adapté de video-shotcraft (Apache-2.0, voir `video/NOTICE`).
  Six scènes aux couleurs FLUGIA (titre, capture animée, chiffre clé, liste, citation, clôture logo), transitions
  fondu, glissement, éclair et coupe. Musiques Mixkit libres de droits, téléchargées au moment du rendu.
- **Rendu** : workflow `.github/workflows/video.yml`, lancé par l'interface. Il faut 3 à 6 minutes par vidéo, ce qui est
  trop lourd pour Streamlit Cloud.
- **Fichiers** : bucket privé Supabase Storage `videos` (`inputs/<id>/` pour les captures, `outputs/<id>.mp4` pour les
  vidéos). L'interface les affiche par des liens signés.

Mise en place (une fois) :

1. Appliquer `supabase/migrations/20261209_creation_video.sql`, qui crée la table `ui_videos`, accorde les droits et
   crée le bucket privé `videos`.
2. Secrets de l'interface (Streamlit) :
   - `SUPABASE_URL` et `SUPABASE_SERVICE_ROLE_KEY`, pour envoyer les captures et lire les vidéos ;
   - `GITHUB_DISPATCH_TOKEN`, un jeton GitHub à granularité fine limité au dépôt FLUGIA, avec la permission
     *Actions : lecture et écriture*, pour lancer le rendu d'un clic ;
   - facultatifs : `GITHUB_REPOSITORY` et `GITHUB_REF`.
3. Secrets GitHub du dépôt : `SUPABASE_URL` (secret ou variable) et `SUPABASE_SERVICE_ROLE_KEY`. `DATABASE_URL` existe déjà.
   Pour la réalisation sur mesure : `ANTHROPIC_API_KEY` (de préférence une clé dédiée, avec une limite de dépense
   mensuelle dans la console Anthropic).

Sans `GITHUB_DISPATCH_TOKEN`, la vidéo est mise en file d'attente. On lance alors le rendu depuis GitHub, onglet
Actions, « Création vidéo (rendu) », « Run workflow ». En local, sans Supabase, les fichiers vont dans
`tracking/data/videos/` et le rendu se lance ainsi :

```bash
cd video && npm ci && cd ../tracking
DATABASE_URL=... python -m flugia_tracking video-render
# réalisation sur mesure (Claude Code et le skill dans ~/.claude/skills/video-shotcraft) :
DATABASE_URL=... ANTHROPIC_API_KEY=... python -m flugia_tracking video-agent --id <id> --phase storyboard
```

## Publicité (Meta, Google Ads : rapport du matin, méthode claude-ads)

Onglet **Publicité** du Pilotage : une **vue d'ensemble** (dépense, conversions et coût de toutes les plateformes, dépense
par jour, décisions du matin), puis une page par plateforme (**Meta**, **Google Ads** ; TikTok et autres à ajouter sur le même
modèle) et une page **Historique et réglages**. Chaque matin vers 6h40, chaque compte est analysé (7 jours comparés à
28 jours) avec la méthode de [claude-ads](https://github.com/AgriciDaniel/claude-ads) (MIT, voir `flugia_tracking/NOTICE-publicite`).

| | Meta | Google Ads |
|---|---|---|
| Décisions | par pub : à couper, à pousser, visuel fatigué, à surveiller… | par campagne et par mot-clé |
| Actions proposées | mettre une pub en pause, budget d'un ensemble +15 % | budget d'une campagne +15 %, pause d'un mot-clé, mot-clé négatif (expression au niveau campagne ou exact au niveau groupe), retrait d'un négatif qui bloque un mot-clé |
| Score de santé (moteur claude-ads) | M01 à M05, M13, M35 | G-CT1, G14, G16, G37, G39, G42, G43, G45, G54, G-KW1 |
| Contrôles hors score | M25, M26, M37, démarrage à froid | G21, démarrage à froid ; **audit complet hebdomadaire** (~90 contrôles, Claude) |
| Analyses avancées | apprentissage limité, attribution 1 j vue / 7 j clic, pixel et API Conversions | mots qui gaspillent sur plusieurs requêtes (n-grammes), négatifs qui bloquent vos mots-clés (groupe, campagne, listes partagées), Performance Max par canal, Shopping par produit |
| Rédigé par Claude | synthèse et nouvelle série de pubs | synthèse, tri des termes de recherche, nouvelles annonces (RSA) |

Une action n'est proposée que si cinq garde-fous passent (délai de conversion, volume, hypothèse contraire, conditions
limites, retour arrière) ; hausse de budget plafonnée à 20 %, jamais pendant l'apprentissage. **Rien n'est appliqué sans
validation dans la page**, jamais de suppression d'un objet existant, retour arrière en un clic. Un mot-clé négatif n'est
proposé que pour un terme de recherche sans conversion, jugé hors sujet par Claude, et qui n'est pas aussi un mot-clé positif.
Avant d'écrire, l'état est relu : s'il a changé depuis la proposition, rien n'est modifié. Chaque action est ensuite **testée à blanc** par la plateforme (Meta `validate_only`, Google Ads `validateOnly` : droits et valeur contrôlés sans rien changer), puis appliquée, puis **relue** : elle n'est marquée « vérifiée sur la plateforme » que si le nouvel état est bien visible, sinon elle passe en erreur avec l'état relu. Le bouton « Tester l'accès en écriture » (Historique et réglages, ou `python -m flugia_tracking pubs verifier`) fait ces essais à blanc sur des objets réels et sur les actions en attente.
Sans coût par conversion cible (fixé par plateforme dans « Historique et réglages »), aucune coupe ni hausse n'est proposée.

**Score de santé** : note sur 100 par plateforme, pondérée par catégorie (mesure, mots-clés, enchères…), affichée sur la vue
d'ensemble et sur chaque page. Il est calculé uniquement par le moteur `claude_ads_core` (intégré dans
`flugia_tracking/vendor/`). Ce que l'API ne donne pas (mode consentement, conversions avancées, API Conversions de Meta,
dédoublonnage, domaine vérifié, qualité de correspondance) se déclare dans « Historique et réglages » ; sinon le contrôle
reste en « information manquante » et la note est marquée provisoire.

**Atelier** (menu Publicité) : chaque outil applique une compétence claude-ads avec Claude et garde ses résultats.

| Page | Outils |
|---|---|
| Création | profil de marque (lu sur le site, puis validé), rédaction d'annonces Google / Meta / LinkedIn avec contrôle des longueurs, audit des visuels en cours, images publicitaires, shooting produit |
| Stratégie | plan de campagne (modèles claude-ads), budget entre plateformes (calculs d'économie unitaire), concurrents (pages publiques et liens vers les bibliothèques publicitaires), préparation d'un lancement, test A/B (taille d'échantillon et durée calculées) |
| Pages d'arrivée | mesures de la page (vitesse, mobile, formulaire, confiance), captures ordinateur et mobile, cohérence avec les annonces |
| Mesure et attribution | conversions annoncées par Meta et Google comparées à la mesure interne, suivi côté serveur (API Conversions, conversions avancées, consentement) |

Les images ne sont générées que si un fournisseur et un modèle sont choisis dans les réglages (aucun par défaut) et que sa
clé est dans les secrets Streamlit : `GOOGLE_API_KEY` (Gemini) ou `OPENAI_API_KEY`. Sans cela, l'outil rend les briefs et
prompts. Captures et images sont rangées dans Supabase Storage (même bucket que les vidéos).

Configuration (workflow `publicite.yml`) :

| Où | Quoi |
|---|---|
| Meta (secrets GitHub) | `META_ACCESS_TOKEN` (`ads_read`, et `ads_management` pour appliquer), `META_AD_ACCOUNT_ID` ; variable facultative `META_ADS_API_VERSION` (défaut `v27.0` ; si Meta retire une version, l'app passe d'elle-même à celle qu'il indique) |
| Google Ads | les mêmes accès que le tracking : `GOOGLE_ADS_CUSTOMER_ID` et le compte de service (connexion sans clé) ou OAuth. Pour **appliquer** les actions, le compte de service doit avoir l'accès **Standard** (et non « Lecture seulement ») dans Google Ads, et le projet Google Cloud un niveau d'accès à l'API autre que « Test » |
| Commun | `ANTHROPIC_API_KEY`, `DATABASE_URL` (déjà présents) ; `GITHUB_DISPATCH_TOKEN` dans les secrets Streamlit pour lancer l'application d'une action dès sa validation |
| Supabase | migration `supabase/migrations/20261210_publicite.sql` (tables `ui_pubs_rapports`, `ui_pubs_actions` et `ui_pubs_atelier`) |
| Atelier (secrets Streamlit) | `ANTHROPIC_API_KEY`, `SUPABASE_URL` et `SUPABASE_SERVICE_ROLE_KEY` (captures et images) ; facultatif `GOOGLE_API_KEY` ou `OPENAI_API_KEY` |

### Connexion des comptes depuis l'app

Paramétrages › **Comptes publicitaires** : boutons « Connecter Google » / « Connecter Facebook », choix du compte
publicitaire dans la liste des comptes accessibles, « Changer de compte » et « Déconnecter » (révoque l'accès chez Google
ou Meta et désactive la plateforme, même si des accès restent dans GitHub ; « Revenir aux accès GitHub » annule cela).
Les jetons sont chiffrés (`flugia_tracking/connexions.py`) dans la table `ui_connexions`
(`supabase/migrations/20261211_connexions.sql`). La collecte et le workflow Publicité les appliquent avant les secrets GitHub.

| Où | Quoi |
|---|---|
| Streamlit et GitHub | `CONNEXIONS_KEY` (même valeur des deux côtés ; l'app en propose une) |
| Streamlit | `APP_URL` (adresse de l'app ; l'adresse de retour est `APP_URL/parametrages`) |
| Google (Streamlit et GitHub) | `GOOGLE_ADS_CLIENT_ID`, `GOOGLE_ADS_CLIENT_SECRET` : client OAuth « Application Web » avec l'adresse de retour |
| Meta (Streamlit) | `META_ADS_APP_ID`, `META_ADS_APP_SECRET` (app Entreprise avec Facebook Login for Business, adresse de retour déclarée) ; facultatif `META_ADS_CONFIG_ID` |

Le jeton Meta dure environ 60 jours : l'app affiche sa date de fin et prévient 10 jours avant.

Une plateforme sans accès configuré est simplement ignorée. En ligne de commande :

```bash
python -m flugia_tracking pubs rapport --plateforme toutes   # analyse + rapport + propositions
python -m flugia_tracking pubs appliquer --plateforme google  # applique les actions validées dans l'interface
python -m flugia_tracking pubs rapport --plateforme google --audit  # rapport + audit complet immédiat
```

Ajouter une plateforme : un module `flugia_tracking/pubs_<nom>.py` sur le modèle de `pubs_meta.py` (voir l'en-tête de
`pubs.py`), une entrée dans `pubs.PLATFORMS`, une page dans le menu « Publicité » et dans `PUB_PAGES`.

## Interface de pilotage (consultation à la demande)

`app_pilotage.py` est une application web (Streamlit) branchée en direct sur la base : vue d'ensemble, visibilité par canal,
GEO, intérêt (visites, sites référents, démos), acquisition et rétention, alertes et explorateur libre avec export CSV.
Filtres : période (7 jours à 12 mois ou dates libres), regroupement jour / semaine / mois, canaux.

En local :

```bash
pip install -r tracking/requirements.txt
DATABASE_URL=... streamlit run tracking/app_pilotage.py
```

En ligne (gratuit) : Streamlit Community Cloud → *Create app* → dépôt FLUGIA, branche principale,
fichier `tracking/app_pilotage.py` → *Advanced settings* → secret `DATABASE_URL = "postgresql://…"`
(utilisateur en lecture seule recommandé) → *Deploy*. Puis *Share* → limiter l'accès aux adresses e-mail autorisées.
