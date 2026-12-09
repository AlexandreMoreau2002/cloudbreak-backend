# Cloudbreak — Audit produit

_Dernière mise à jour : 2026-12-07 (story 11.4)_

---

## C'est quoi Cloudbreak

Une app iOS qui répond à une seule question :
**"Est-ce que je vais voir une mer de nuage depuis ce sommet, à cette heure ?"**

L'utilisateur cherche un sommet, choisit une date et une heure, et reçoit une probabilité (0-100%) avec un verdict (`high` / `medium` / `low` / `none`).

L'algorithme tourne côté serveur — il peut être amélioré sans mise à jour de l'app.

---

## Ce qui est fonctionnel aujourd'hui

### Backend — opérationnel en local et sur le serveur dev (`dev-api.cloudbreak-app.com`)

| Fonctionnalité | État |
|----------------|------|
| API score mer de nuage | ✅ Fonctionne en vrai |
| Provenance du backend (`GET /version`) — SHA, date du build, version et tag éventuel | Story 10.2 — backend implémenté, injection à vérifier sur le serveur dev |
| Données météo Open-Meteo | ✅ Appel réel (gratuit, sans clé) |
| Cache Redis météo 30 min (1 800 secondes) | ✅ Actif |
| Auth JWT Supabase | ✅ Validé localement |
| Dataset sommets seedé depuis `app/db/peaks_data.json` (23 782 entrées source) | ✅ |
| Index idx_peaks_name | ✅ Migration Alembic |
| Script génération Overpass API + Open-Meteo elevation | ✅ scripts/generate_peaks.py |
| Script enrichissement `region` sans régénération complète | ✅ scripts/enrich_region.py |
| Migrations DB | ✅ Alembic |
| Tests automatisés backend | ✅ `make validate` |
| CI pipeline | ✅ GitHub Actions |
| Domain layer (`app/domain/`) — logique métier pure (zero I/O) | ✅ Refactorisé |
| Contrat score présentation — `label_code`, `context_code`, `context_params`, fenêtre, stabilité | ✅ Story 3.5 |
| i18n score côté mobile — backend renvoie codes stables, traduction dans le front uniquement | ✅ Refacto i18n |
| Onboarding mobile narratif (story 7.1) : splash + transition mer de nuages + 3 écrans, gate AsyncStorage, permissions, sommet par défaut via API publique | ✅ |

| Recherche sommets (`GET /api/v1/peaks/search` + `GET /api/v1/peaks/{slug}`) | ✅ ILIKE, limit 20 — **publics depuis story 7.1** (onboarding pré-login, aucun JWT requis) |
| Favoris (`POST/DELETE/GET /api/v1/user/favorites`) | ✅ Avec peak info jointe |
| Quota freemium Redis — 1 sommet unique/jour, bypass Premium/ancien Pro uniquement si `trial`/`active` non expiré, reset minuit UTC | ✅ Story 4.1 + 4.3 |
| Abonnements Premium StoreKit 2 — mensuel/annuel, essai Apple 7 jours conditionnel, validation JWS serveur, restauration et notifications V2 | 🟡 Implémenté sur branche story 4.3 ; Sandbox réel / PR à valider |
| Invités score — UUID v4 d'installation haché, quota conservé après rotation du JWT, 60 requêtes/IP/minute | ✅ Quota invité + rate limit |
| Prévision hebdomadaire (`GET /api/v1/score/week`) — 63 cellules en une requête authentifiée, cache météo Redis 30 min (1 800 s), distinct du cache mobile AsyncStorage de 3 h ; `QUOTA_EXCEEDED` ouvre le paywall tandis que `RATE_LIMIT_EXCEEDED` reste une erreur de réessai | ✅ Maintenance 2026-10-13 |
| `make seed-test` / `make unseed-test` — users de test Supabase (freemium, pro) | ✅ Story 4.1 |
| `make clean-subscriptions` / `make reset-db` — maintenance DB dev | ✅ Story 4.1 |
| Suppression compte RGPD (`DELETE /api/v1/user/`) — suppression DB + Supabase Auth → 204, compte permanent requis | ✅ Story 2.4 |
| Suppression de compte ouverte aux sessions anonymes (`DELETE /api/v1/user`) — purge DB, events Apple liés, clés quota Redis, puis compte Supabase ; 404 Supabase idempotent seulement si `user_not_found` ; rate-limit 5/h par utilisateur (429 `RATE_LIMIT_EXCEEDED`) | ✅ Story 2.4b — voir `docs/story-2-4b-suppression-comptes-anonymes.md` |
| Purge automatique des comptes anonymes inactifs (`POST /internal/maintenance/purge-anonymous`, cron quotidien) — `user_id` sans ligne `users` ni activité depuis 30 jours (`ANON_RETENTION_DAYS`), supprimé seulement si Supabase confirme `is_anonymous`, plafond 200/appel, `?dry_run=true`, compteurs seulement | ✅ Story 2.4c — voir `docs/story-2-4c-purge-comptes-anonymes-inactifs.md` (cron VPS à poser) |
| Provisioning compte permanent (`POST /api/v1/user/provision`) — projection `users` idempotente (get-or-create) à la conversion depuis une session anonyme | ✅ Stories 2.5/2.6 — JWT permanent requis (403 `ACCOUNT_REQUIRED` si anonyme) |
| Profil / état sondage (`GET /api/v1/user/me`) — expose `is_anonymous`, `provisioned`, `survey_completed_at`, `survey_skipped_at` | ✅ Stories 2.5/2.8 |
| Email du compte conservé dans `users.email` (copie du claim JWT, nullable, rattrapée au prochain appel `provision`/`survey`/`preferences`/`notifications`) — jamais exposé par l'API ni loggué, supprimé avec le compte | ✅ PR #24 |
| Nom d'usage facultatif (`PATCH /api/v1/user/display-name`) — compte permanent requis, 1 à 24 caractères après trim (tout caractère permis sauf contrôles), `null` pour effacer, visible dans le profil et `/me` | ✅ Story 2.9 — backend |
| Infrastructure push (`POST/DELETE /api/v1/user/push-token`) — token Expo stocké sur `users` (indexé, compte permanent requis, jamais exposé ni loggué), purge du token partagé, service `send_push_to_user` (API Expo, invalide les tokens `DeviceNotRegistered`) | ✅ Story 5.1 — backend ; pas encore d'alertes envoyées, pas de rate limiting |
| Alertes push favoris Premium (`POST /internal/notifications/run-favorites`, cron du soir) — verdict `high` demain 6h (Europe/Paris) sur un favori, une alerte par utilisateur/sommet/jour (déduplication Redis 36 h), verrou anti-chevauchement, langue fr/en via `users.locale`, secret cron ≥ 32 caractères | 🟡 Story 5.2 — backend implémenté ; cron à câbler (Task 7), receipts Expo et dépendances mobile (langue du token, tap sur l'alerte) à venir |
| Migrations Alembic appliquées automatiquement au démarrage du conteneur (`CMD` du Dockerfile) ; chaîne vérifiée sur base vide (`subscriptions` créée par `a9c4e7b2d5f1`) | ✅ PR #23 |
| Mini-sondage post-création (`PATCH /api/v1/user/survey`) — `acquisition_source`, `practice`, `newsletter_opt_in` ou `skipped`, colonnes typées de `users`, terminal + idempotent | ✅ Story 2.8 — JWT permanent requis |
| Outil de dev : remise à zéro du sondage (`POST /api/v1/user/survey/reset`) — remet à NULL les colonnes `survey_*`, `acquisition_source`, `practice`, `newsletter_opt_in` du compte courant, 404 `NOT_FOUND` si `ENVIRONMENT=production` (exposé sur le backend dev) | ✅ Story 2.8 (outil de test) — JWT permanent requis |
| Retrait consentement newsletter (`PATCH /api/v1/user/preferences`) — `newsletter_opt_in` booléen, non terminal (modifiable dans les deux sens, RGPD art. 7-3) | ✅ Stories 2.5/2.8 — JWT permanent requis (403 `ACCOUNT_REQUIRED` si anonyme) |
| Préférences de notifications (`PATCH /api/v1/user/notifications`) — update partiel, 3 colonnes indépendantes (story 2.2) | ✅ |
| Favoris — refus explicite d'une session anonyme (403 `ACCOUNT_REQUIRED`) | ✅ Stories 2.5/3.3 |
| Instrumentation analytics — `track()` stub DEBUG-only sur `score_calculated`, `quota_bypassed`, `quota_exceeded`, `favorite_added/removed`, `account_deleted` (story 1.7) | ✅ Stub, aucun réseau |
| Validation terrain (`POST /api/v1/validations`) — confirmation/infirmation d'une prédiction, persistance `Prediction` best-effort à chaque `GET /api/v1/score`, table `terrain_validations` (`result`, `lat`/`lng` optionnels) (story 6.1) | ✅ Sans photo — voir story 6.2 |
| Score sans faux zéro — plus de sentinelle `cloud_base = 5000` ni de valeur par défaut : `cloud_base` nullable, champ météo critique absent = 503 `WEATHER_UNAVAILABLE` sur `/score`, cellule `available: false` / `score: null` sur `/score/week`, codes `none.clear_sky` / `none.overcast_summit`, cache `weather:*:v2` (semaine dégradée 120 s) (story 11.1) | ✅ Contrat cassé sans compatibilité (D2) ; la correction du 6/12 (0 % à tort) vient en 11.3 / 11.4 ; mobile 11.2 |
| Profil de vallée — 8 niveaux de pression (1000 à 700 hPa), `pressure_msl`, `cloud_cover`, point de rosée par Magnus, niveaux sous le sol écartés ; appel de zone (sommet + anneau de 8 points à 8 km, un seul appel Open-Meteo), vallée = maille la plus basse, cache `weather:v2:area:*` (semaine dégradée 120 s) (story 11.3) | ✅ Fournisseur et service prêts et testés ; **endpoints non câblés** (quota ×13 sans effet sur le score avant la 11.4) ; formule et table d'or V0 inchangées |
| Émergence du sommet — le score lit la couche basse en **vallée** (niveaux saturés contigus HR ≥ 88 % et T − Td < 2 °C, haut de couche) ; humidité, vent, pression (`pressure_msl`) et blocage « ciel dégagé » lus en vallée ; le sommet émerge si haut de couche ≤ sommet − 150 m et nuages bas du sommet < 30 % ; indicateur d'inversion de vallée (T850 − T 2 m : > 3 °C renforce, ≤ 0 plafonne à 39), règle du brouillard au sol (couche présente, jamais `high`) ; codes `high.summit_emerges` / `medium.ground_fog` ; `/score`, `/score/week` et alertes favoris câblés sur la zone ; vallée mémorisée 30 jours (2 points, poids ≈ 6,2 au lieu de 27,9) (story 11.4) | ✅ Le 6/12 à 12 h au Moucherotte passe de 0 à 95 / high ; le faux positif du 28/11 9 h est plafonné à 39 ; table d'or V0 inchangée via la couture `_score_from_layer` ; mobile 11.2 pour les nouveaux codes |
| JWT Supabase — vérification `issuer`/`audience` en plus de la signature ECC (2026-09-12) | ✅ `decode_supabase_jwt` prend `supabase_url`, rejette `aud`/`iss` invalides ou absents |

### Ce qui n'existe pas encore

- Test réel App Store Connect/Sandbox des abonnements StoreKit 2 — story 4.3
- Photo optionnelle sur validation terrain + calcul du taux de précision — story 6.2
- Alertes push (déclenchement et contenu) — l'infrastructure d'envoi existe depuis la story 5.1
- Déploiement **production** (le dev tourne sur le VPS ; la prod exige `ENVIRONMENT=production` + identifiants Apple complets, voir `docs/infra-serveur.md` section 8ter à la racine)
- Webhook Apple (notifications V2) testé de bout en bout : jamais prouvé, seul le chemin « l'app envoie l'achat » l'est
- Sommets saisis à la main (le seed écrase nom/GPS/altitude/région sur un `slug` existant)
- Analytics PostHog réel (le backend expose uniquement le stub d'instrumentation)

---

## Comment fonctionne le score — version non-technique

### La question de fond

Une mer de nuage se forme quand :
1. Il y a des nuages **bas** (dans les vallées)
2. Le sommet est **au-dessus** de ces nuages
3. L'air froid humide est **piégé** en bas par une couche d'air chaud au-dessus (inversion thermique)
4. Le vent est **faible** (sinon les nuages se dispersent)

L'algorithme mesure ces 4 conditions + la pression atmosphérique, les combine, et donne une probabilité.

### Les données utilisées

Toutes les données viennent de **Open-Meteo** — une API météo gratuite, sans clé, qui fournit des prévisions jusqu'à 16 jours à l'avance avec une résolution d'environ 1 à 5km.

Pour chaque sommet, on récupère une **zone** (le sommet et 8 points à 8 km autour) et on retient la maille la plus basse comme **vallée**. Dans la vallée, on lit 8 niveaux de pression (1000 à 700 hPa) pour reconstruire la colonne d'air et repérer la couche de nuages basse ; au sommet, seuls les nuages bas sont lus (story 11.4).

### Règles absolues (hard gates)

- Si `cloud_cover_low < 45%` **en vallée** → **0%, sans calcul** (ciel dégagé).
- S'il n'y a **pas de couche basse** en vallée, si elle est ouverte vers le haut, ou si son haut atteint le sommet → **0%, sans calcul** (le sommet est dans les nuages ou n'en voit pas).

Exemples :
- sommet à 1720m, couche saturée jusqu'à 2500m → l'observateur est dans les nuages → mer de nuage impossible → 0%
- nuages bas à 20% seulement en vallée → couche trop fragmentée → pas de scénario crédible → 0%

Le verdict `none` est donc un état produit distinct de `low`.

### Seuil complémentaire sur `high`

Même quand le calcul est autorisé, le verdict `high` demande une couche basse plus franche et un sommet qui la domine (haut de couche ≤ sommet − 150 m et nuages bas du sommet < 30 %) :

- sous `55%` de `cloud_cover_low`, un `high` n'est pas retourné
- entre `45%` et `54%`, le backend peut encore retourner `low` ou `medium`

### Les 5 indicateurs

| Indicateur | Poids | Ce qu'il mesure |
|------------|-------|-----------------|
| Haut de la couche de vallée | 35% | Le haut des nuages est-il bien sous le sommet ? |
| Inversion thermique | 20% | L'air chaud est-il au-dessus de la couche ? (renforcé si T 850 hPa − T 2 m en vallée > 3 °C, plafonné à 39 si ≤ 0) |
| Humidité | 20% | L'air de la vallée est-il assez humide pour former des nuages ? |
| Vent | 15% | Le vent de la vallée est-il assez faible pour laisser les nuages en place ? |
| Pression | 10% | L'anticyclone stabilise-t-il le temps ? (`pressure_msl` en vallée) |

### Malus saisonnier

Supprimé — la présence ou l'absence de nuages bas détermine le verdict directement. Pas de coefficient saisonnier dans la version actuelle.

---

## Fiabilité actuelle de l'algorithme

### Ce qui est solide

- La méthode de calcul de la base des nuages (Skew-T) est validée météorologiquement
- L'inversion thermique est le vrai signal physique des mers de nuage
- Open-Meteo est une source de données fiable et maintenue

### Ce qui est fragile

- **Les poids (35/20/20/15/10) sont arbitraires** — ils n'ont jamais été calibrés sur des observations réelles. Un score de 75% peut être faux.
- **Pas de retour terrain** — aucune donnée réelle pour valider que le score colle à la réalité.
- **Un trou de données n'est plus déguisé en score** (11.1) : le 0 % « ciel dégagé » de la V0 pouvait venir d'une donnée absente ou d'un `cloud_base` introuvable (sentinelle 5000). Désormais la donnée absente est dite absente. Le faux zéro du 6/12 au Moucherotte (couche non vue par le Skew-T) a désormais sa donnée (11.3 : la vallée est saturée de 294 m, `cloud_cover_low` 100 %) et le calcul la lit depuis la 11.4 (6/12 à 12 h : 95 / high). Reste à valider sur plus de journées (le brouillard au sol, par exemple, ne peut jamais être `high`).
- **Résolution spatiale limitée** — pour un petit sommet isolé, les données météo représentent une zone de plusieurs km², pas exactement le sommet.
- **Coût Open-Meteo d'un appel de zone** — 9 points × 31 variables = poids 27,9 contre 3,1 pour le sommet seul (story 11.3). Résolu en 11.4 : la vallée est mémorisée 30 jours, un appel sommet + vallée pèse ≈ 6,2 (seul le premier appel par sommet coûte 27,9).

### Ce qu'il faudrait pour améliorer

Collecter ~50 à 100 cas réels : photo du sommet + score prédit ce jour-là.
Recalibrer les poids en fonction des cas vrais vs faux.

**Banc de recette (11.5)** : `scripts/replay_score.py` rejoue les relevés enregistrés et compare V0,
V1 et un repère simple ; les métriques (mers ratées, fausses alertes) se calculent sur les cas
étiquetés de `scripts/replay/cases.json`. Aucun changement du score de production. Sur 14 jours au
Moucherotte (70 heures) : V0 0 alerte, V1 6, repère 11. Les étiquettes restent à fournir : tant
qu'elles manquent, le banc mesure des accords entre méthodes, pas une justesse. Détail :
`docs/story-11-5-banc-recette.md`.

- **Banc de vérité (story 12.0)** : le score est désormais jugé contre METAR, stations
  d'altitude et webcams sur 5 bassins et de J0 à J+2 (`docs/story-12-0-banc-verite.md`).
  Seuil de MEP de l'Epic 12 : 75 % de mers détectées et 85 % d'annonces justes, lus par
  horizon sur le jeu de test et le direct seulement.

---

## Les données sommets disponibles

Données issues d'OpenStreetMap (Overpass API) + enrichissement altitude Open-Meteo + entrées manuelles.

| Source | Nb entrées | Exemples |
|--------|-----------|---------|
| Pyrénées | ~6 566 | Vignemale (3298m), Pic du Midi de Bigorre (2877m) |
| Alpes Sud | ~4 185 | Mont Blanc (4807m), Aiguille du Midi (3842m) |
| Alpes Nord | ~2 479 | La Tournette (2351m), Col de la Croix-Fry (1477m) |
| Massif Central | ~765 | Puy de Sancy (1885m), Mont Aigoual (1567m) |
| Vosges | ~409 | Grand Ballon (1424m), Champ du Feu (1099m) |
| Viewpoints urbains | ~570 | La Bastille (476m), Fourvière (295m), Mont Saint-Clair (176m) |
| Autres (saddles, manuels…) | reste | — |

Pour régénérer depuis OpenStreetMap : `python scripts/generate_peaks.py`

Pour enrichir le champ `region` sans relancer Overpass : `python scripts/enrich_region.py`

---

## Prochaines étapes produit

1. **Story 6.2** — photo optionnelle + taux de précision par zone
2. **StoreKit 2** — abonnement réel (story 4.3)
3. **Mise en production** — base prod séparée, backups hors serveur, monitoring
4. **Recalibration de l'algo** — après un volume suffisant de validations terrain
