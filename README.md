# Fox-Forex — agent de trading Forex autonome, d'abord conçu pour survivre

Agent Python complet : données, recherche, backtest réaliste, gestion du risque, exécution OANDA,
déploiement gratuit. Conçu pour un capital de **50 $**, avec une règle au-dessus de toutes les
autres : **ne pas faire exploser le capital**.

## Le verdict d'abord

J'ai testé, sur 18 ans de données H1 et 27 ans de données journalières, avec un modèle de coûts
retail réaliste et un protocole anti-sur-optimisation (développement, puis walk-forward, puis
holdout unique, puis paires jamais vues) :

* 458 configurations de règles (tendance, momentum, retour à la moyenne, cassures, en H1/H4/D1) ;
* le portage (carry), seul et filtré par la tendance ;
* la saisonnalité intrajournalière ;
* deux modèles de machine learning en walk-forward.

**Aucune stratégie n'a d'avantage statistiquement démontrable après coûts.** Tout l'intraday perd.
Le meilleur candidat journalier ne passe pas le Sharpe dégonflé (0,42 contre 0,95 requis) et perd
sur 2020-2026. Le ML obtient une AUC de 0,497, autrement dit pile ou face. Détails et chiffres :
[`docs/RESEARCH.md`](docs/RESEARCH.md).

Je ne fabrique pas de résultat. L'agent est donc livré **opérationnel mais verrouillé** : il trade
en compte démo et **refuse l'argent réel** tant que ses propres résultats futurs n'ont pas franchi
une barrière statistique (60 trades minimum, espérance > 0 avec p ≤ 0,10, drawdown ≤ 15 %).
Sur 50 $, un trade perdant coûte environ 0,50 $, et le risque total ouvert est plafonné à 2 $ (hors gaps de marché).

## Ce que 50 $ impose (et comment le système y répond)

| Contrainte | Conséquence | Réponse |
|---|---|---|
| Lot minimum MetaTrader = 0,01 lot = 1 000 unités | un trade de la stratégie risque ~11,50 $ = **23 % du capital** | API OANDA v20 (taille à l'unité près) si votre entité OANDA la propose ; sinon connecteur MT5 en **démo** ; le gestionnaire de risque **refuse** tout trade qu'il ne peut pas dimensionner, sans jamais arrondir à la hausse |
| Or : minimum 1 once ≈ 4 400 $ de nominal | 1 % de risque = 0,006 once, donc impossible | or exclu |
| VPS ≈ 5 $/mois | 120 % du capital par an | exécution planifiée sur **GitHub Actions (gratuit)** ; les stops sont posés côté serveur du courtier |
| Swap retail ≈ différentiel de taux − 2 %/an | détruit les stratégies toujours investies | modélisé dans toute la recherche |

## Architecture

```
foxforex/
  data.py         téléchargement, nettoyage, rééchantillonnage (D1 coupé à 20 h UTC, avant le rollover)
  indicators.py   indicateurs causaux (testés : aucune information future)
  strategies.py   6 familles ; le MÊME code sert au backtest et au live
  risk.py         risque par trade, risque cumulé, concentration par devise, marge, levier,
                  limite de perte journalière, frein en drawdown, coupe-circuit
  backtest.py     backtester événementiel de portefeuille (spread horaire, glissement, gaps, swaps, conversion USD)
  metrics.py      Sharpe, t-stat, Sharpe dégonflé, Monte-Carlo de ruine
  rates.py        historique des taux directeurs (USD, EUR, GBP, JPY, CHF, AUD) pour les swaps
  agent.py        agent autonome « une étape par barre », idempotent, journal JSONL
  broker/oanda.py adaptateur REST v20 (stop-loss attaché à chaque ordre, retries)
  broker/mt5.py   adaptateur MetaTrader 5 (Windows) : heure serveur -> UTC, lots, devise du compte, garde démo/réel
  broker/paper.py courtier simulé (replay historique / tests)
  cli.py          fetch-data | backtest | run | loop | replay | check | gate | status
research/         grille, robustesse BCE, walk-forward, holdout, ML, saisonnalité
tests/            42 tests : causalité, sizing, comptabilité, stops en gap, coupe-circuit, API OANDA simulée
```

### Couches de sécurité de l'agent

1. Chaque position porte un **stop-loss sur le serveur du courtier** dès l'exécution : si l'agent
   meurt, le risque reste borné.
2. Risque de 1 % par trade, 4 % au total, 2 % par devise, marge utilisée ≤ 50 %.
3. Frein progressif dès −10 % depuis le pic, **coupe-circuit à −25 %** ; un plancher absolu
   (capital initial −25 %) bloque l'agent même si son fichier d'état est perdu.
4. Limite de perte journalière de 3 %.
5. Fichier `state/KILL` : arrêt immédiat des nouvelles positions (`flatten_on_halt` pour tout solder).
6. Garde-fou de spread : pas d'entrée si le spread dépasse 3× la normale ; l'agent réessaie.
7. Mode `live` : exige `FOXFOREX_LIVE_CONFIRM=yes` **et** la barrière statistique ouverte.

## Démarrage

```bash
pip install -r requirements-research.txt
python -m foxforex.cli fetch-data            # ~60 Mo depuis Hugging Face, nettoyage inclus
python -m pytest -q tests
python -m foxforex.cli backtest              # stratégie configurée, 2009 -> 2026, + Monte-Carlo
python -m foxforex.cli replay                # parité agent live / backtest
./research/run_all.sh                        # reproduit tout docs/RESEARCH.md (~5 min)
```

## Déploiement (compte démo d'abord)

1. Ouvrir un compte **démo** OANDA (vérifier que votre pays est accepté) et générer un jeton API.
2. **Gratuit, sans serveur** : sur GitHub, *Settings → Secrets* : `OANDA_TOKEN`, `OANDA_ACCOUNT_ID` ;
   *Variables* : `FOXFOREX_ENABLED=true`. Le workflow `agent.yml` s'exécute après chaque clôture
   journalière ; l'état persiste via le cache Actions et le journal est téléchargeable en artefact.
3. Ou sur une machine à vous : `docker compose up -d` (fichier `.env` avec les deux variables),
   ou les unités systemd de `deploy/`.
4. Suivre : `python -m foxforex.cli status` et `python -m foxforex.cli gate`.

### Option MetaTrader 5 (Windows) — pour les comptes OANDA TMS et tout courtier MT5

Les comptes MetaTrader (dont OANDA TMS Brokers) n'ont pas l'API REST v20 : l'agent passe alors par
la bibliothèque Python officielle `MetaTrader5`, qui ne fonctionne que **sous Windows**, terminal MT5
ouvert. Le minimum MT5 (0,01 lot = 1 000 unités) exige environ 1 200 $ pour respecter 1 % de risque :
avec 50 $ réels, l'agent refuserait tous les trades. On l'utilise donc d'abord sur un **compte démo**
(100 000 $ virtuels) pour accumuler la preuve statistique, mesurée en multiples du risque, donc
valable quelle que soit la taille du compte.

#### Sans rien installer : GitHub fait tourner MT5 (recommandé)

Le workflow `agent-mt5` démarre chaque soir une machine Windows gratuite chez GitHub, y installe
MT5, se connecte au compte démo, fait un passage de l'agent puis s'arrête. Les stops restent sur le
serveur du courtier entre deux passages. La mémoire de l'agent est gardée sur la branche
`agent-state`.

L'agent ne passe pas par la bibliothèque Python officielle `MetaTrader5`, dont la liaison avec le
terminal échoue (`IPC timeout`, -10005) sur les versions récentes de MT5. Un petit script MQL5,
`deploy/mt5/FoxBridge.mq5`, tourne dans le terminal et échange des fichiers avec l'agent
(`broker/mt5_bridge.py`). Toute la logique (stratégie, risque, garde-fous) reste en Python.

1. Dans **Settings → Secrets and variables → Actions → New repository secret**, créez
   `MT5_LOGIN` (numéro du compte **démo**), `MT5_PASSWORD` (son mot de passe) et `MT5_SERVER`
   (nom du serveur, tel qu'affiché dans MT5 à la connexion).
2. Onglet **Actions → agent-mt5 → Run workflow → check** : vérification sans aucun ordre.
3. Si le verdict est OK, créez la variable `FOXFOREX_MT5_ENABLED = true` (onglet *Variables*) :
   l'agent tourne alors seul de 20 h à 23 h UTC, du dimanche au jeudi.

Pour l'arrêter : supprimez la variable `FOXFOREX_MT5_ENABLED`. Le terminal installé est celui
d'OANDA TMS (il connaît ses serveurs démo et réel) ; pour un autre courtier, mettez le lien de son
installateur MT5 dans la variable `MT5_SETUP_URL`. Le dépôt étant public, les journaux d'exécution sont visibles (pas les
secrets, masqués par GitHub).

#### Sur votre propre PC ou VPS Windows

1. Dans MT5, ouvrez un **compte démo** (solde 100 000, devise USD de préférence), connectez-vous en
   cochant **Enregistrer le mot de passe**, et activez le bouton **Algo Trading** (vert).
2. Installez Python 3.12 64 bits depuis python.org (cochez « Add python.exe to PATH »).
3. Téléchargez ce dépôt (bouton vert **Code → Download ZIP**), décompressez-le (ex. `C:\FoxForex`),
   ouvrez PowerShell dans ce dossier, puis :
   ```
   powershell -ExecutionPolicy Bypass -File deploy\windows\install.ps1
   ```
   Le script installe les paquets puis lance `check`, qui ne passe aucun ordre. `check` affiche le
   compte (doit dire `DEMO`), le décalage horaire du serveur, les symboles trouvés, la taille
   minimale, l'historique disponible, et termine par `VERDICT` et la liste `PROBLEMS` en clair.
   Si votre solde démo n'est pas 100 000, mettez la bonne valeur dans `initial_capital`
   (`config\mt5_demo.toml`) : `check` le signale.
4. Premier passage manuel : `py -3 -m foxforex.cli --config config\mt5_demo.toml run`
5. Planification horaire : `powershell -ExecutionPolicy Bypass -File deploy\windows\register_task.ps1`
6. Laissez la machine allumée avec MT5 ouvert, au minimum de 20 h à minuit UTC, du dimanche au jeudi.
   Entre deux passages, les stops sont sur le serveur du courtier ; un passage manqué fait seulement
   rater un trade.

#### Particularités d'un VPS Windows

La tâche planifiée tourne dans votre session Windows : elle doit rester ouverte.
- Quittez le Bureau à distance en **fermant la fenêtre (croix)**, jamais par « Se déconnecter » :
  la croix laisse la session ouverte, « Se déconnecter » la ferme et arrête MT5.
- Après un redémarrage du VPS (mises à jour Windows), aucune session n'est ouverte. Activez
  l'ouverture de session automatique avec l'outil Microsoft **Sysinternals Autologon** (vous saisissez
  le mot de passe Windows dans l'outil, sur le VPS ; il le stocke chiffré). Au passage suivant,
  l'agent relance lui-même le terminal MT5, qui se reconnecte grâce au mot de passe enregistré.
- 2 Go de RAM suffisent. Le fuseau horaire du VPS n'a pas d'importance : l'agent calcule en UTC.
- Mise à jour du code : téléchargez le nouveau ZIP et décompressez-le **par-dessus** le dossier.
  Le dossier `state\` (positions suivies, journal, compteur de la barrière) n'est pas dans le ZIP : il
  est conservé. Ne le supprimez jamais, sinon le compteur de trades repart de zéro.

Un VPS **Linux** ne fait pas tourner MT5 nativement : il faut Wine, plus fragile. Préférez un VPS
Windows.

Suivi : `state\task.log`, `state\mt5_journal.jsonl`, et
`py -3 -m foxforex.cli --config config\mt5_demo.toml gate`. Sécurité : si le terminal est connecté
à un compte **réel**, l'agent refuse de démarrer en mode démo.

**Passage en réel** : seulement si `gate` répond `"open": true` après au moins 60 trades en démo.
Ensuite, partez de `config/live.example.toml` (copiez-le en `config/live.toml`), utilisez des
identifiants de compte réel, puis ajoutez le secret `FOXFOREX_LIVE_CONFIRM=yes` et la variable
`FOXFOREX_CONFIG=config/live.toml`. L'option `allow_unproven_edge` existe ; l'activer revient à
parier sans preuve.

## Ce qu'il faut savoir avant de mettre de l'argent

Même un système Forex *réellement* bon (Sharpe 0,5 à 10 % de volatilité) rapporte environ 5 % par an,
soit **2,50 $ par an sur 50 $**. Aucune architecture ne change cette arithmétique : le capital
grandit avec les apports, pas avec le levier. Ce projet vaut surtout comme laboratoire rigoureux
(chaque idée nouvelle peut y être testée honnêtement en quelques minutes) et comme moteur
d'exécution sûr, prêt le jour où une stratégie franchit la barrière.
