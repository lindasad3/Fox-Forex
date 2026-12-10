# Rapport de recherche — Fox-Forex

Tous les chiffres ci-dessous sont **reproductibles** : `python -m foxforex.cli fetch-data` puis
`./research/run_all.sh`. Les sorties brutes sont dans `reports/`.

## 1. Données

| Source | Contenu | Usage |
|---|---|---|
| Dukascopy (miroir Hugging Face) | H1, 2008-01 → 2026-08 : EURUSD, GBPUSD, USDJPY (dès 2010-10), EURGBP, XAUUSD | recherche principale |
| OANDA M30 (miroir HF) | 2020-01 → 2026-07 : AUDUSD, USDCHF (+ majeures) | paires **jamais vues** pendant la recherche + contrôle qualité |
| BCE (cours de référence) | quotidien, 1999 → 2026, 9 paires G10 | robustesse longue période |

Contrôle qualité : Dukascopy vs OANDA sur 2020-2026 → corrélation des rendements journaliers
0,9986–0,9992, écart médian 0,2–0,5 pip. Nettoyage : barres plates de week-end supprimées,
trou de 9 mois sur USDJPY (2010) exclu. Rien n'est interpolé ni inventé.

## 2. Modèle de coûts (volontairement pessimiste)

* Spread retail : EURUSD 1,4 · GBPUSD 2,0 · USDJPY 1,6 · EURGBP 2,0 · AUDUSD 1,6 · USDCHF 2,0 pips,
  ×4 pendant le rollover (21–22 h UTC), ×1,8 à 23–00 h, ×1,3 en séance asiatique.
* Glissement : 0,3–0,4 pip par ordre ; stop franchi en gap → exécuté à l'ouverture (pire prix).
* Financement (swap) : différentiel de taux directeurs historiques − **2 %/an de marge courtier**,
  ×3 le mercredi.
* Exécution : signal à la clôture de la barre t, exécution à l'**ouverture** de t+1. Si stop et
  objectif sont touchés dans la même barre, on suppose le stop.
* Tailles entières, minimum courtier, marge (1:30) et levier plafonnés.

## 3. Protocole (anti-sur-optimisation)

1. **Développement** 2009–2019 uniquement : grille large, chaque essai est journalisé.
2. **Robustesse** : 27 ans de données BCE sur 9 paires.
3. **Walk-forward** : « choisir le meilleur sur 4 ans, le tenir 1 an », 2013→2019.
4. **Holdout unique** 2020-01 → 2026-08, candidats figés **avant** le premier lancement, sur les
   paires de recherche **et** sur 2 paires jamais utilisées.
5. **Machine learning** avec critère de succès fixé à l'avance.

## 4. Résultats

### 4.1 Grille de développement — 458 configurations, 6 familles, 3 unités de temps

Sharpe net (2009–2019, 4 paires, 1 % de risque par trade) :

| Famille | n | médiane | max | % > 0 |
|---|---|---|---|---|
| Donchian (Turtle) D1 / H4 | 42 / 42 | −0,19 / −0,66 | −0,00 / −0,55 | 0 % / 0 % |
| Croisement EMA D1 / H4 | 27 / 27 | −0,13 / −0,45 | 0,23 / −0,07 | 30 % / 0 % |
| Momentum série temporelle D1 / H4 | 16 / 16 | −0,27 / −0,82 | 0,12 / −0,54 | 25 % / 0 % |
| Ensemble multi-horizons D1 / H4 | 12 / 12 | −0,10 / −0,61 | 0,07 / −0,32 | 17 % / 0 % |
| Retour à la moyenne D1 / H4 / H1 | 108 / 108 / 32 | −0,15 / −1,02 / −1,88 | 0,48 / −0,18 / −1,11 | 18 % / 0 % / 0 % |
| Cassure de range asiatique H1 | 16 | −0,74 | −0,53 | 0 % |

**Tout l'intraday (H1/H4) perd après coûts. Aucune exception.**

Meilleure configuration : retour à la moyenne D1 (n=20, z=2, ADX<25), Sharpe 0,44.
Sur 205 essais D1, **Sharpe dégonflé (Bailey & López de Prado) = 0,42** (seuil usuel : 0,95).
Ce résultat est compatible avec le hasard.

### 4.2 Robustesse BCE (1999–2026, 9 paires G10, net de coûts)

| Stratégie | Sharpe 2000–08 | 2009–19 | 2020–26 |
|---|---|---|---|
| Tendance EMA 200 j | +0,44 | −0,49 | −0,61 |
| Momentum 250 j | +0,35 | −0,70 | −0,21 |
| Cassure 55 j | +0,22 | −0,38 | −0,46 |
| Retour à la moyenne 10 j | −1,13 | −0,41 | −0,35 |
| Carry (portage) | −0,27 | +0,19 | +0,12 |
| Carry filtré par la tendance | −0,03 à +0,16 | −0,03 à +0,10 | −0,25 à +0,13 |

La tendance en Forex a payé jusqu'en 2008, puis plus du tout. Le portage est neutralisé par la
marge de financement retail. Même sans aucune marge (Sharpe brut), la tendance EMA 100 j fait
+0,54 / +0,12 / −0,33 : le problème n'est pas seulement le coût.

### 4.3 Walk-forward du processus de sélection

Choisir chaque année la meilleure configuration des 4 années précédentes : **3 années positives
sur 7**, rendement moyen +0,07 %/an. Choisir « le meilleur du passé » n'a aucune valeur prédictive.

### 4.4 Holdout 2020-01 → 2026-08 (un seul passage)

| Candidat | Paires de recherche | Paires jamais vues (AUDUSD, USDCHF) |
|---|---|---|
| Retour à la moyenne D1 | 50 $ → 46,74 $ (Sharpe −0,15, DD max 17 %) | 50 $ → 48,16 $ (Sharpe −0,14) |
| Tendance EMA 50/200 D1 | 50 $ → 38,61 $ (Sharpe −0,89, DD max 23 %) | 50 $ → 45,96 $ (Sharpe −0,35) |

### 4.5 Machine learning (walk-forward à fenêtre croissante, purge de 10 jours, 2013–2026)

26 variables causales (rendements multi-horizons normalisés, volatilité, z-scores, RSI, ADX,
efficience, distances aux extrêmes, portage et variations de taux, facteur dollar, or, calendrier).

| Modèle | AUC hors échantillon | p (permutation) | Sharpe net 2013–19 | 2020–26 | Verdict |
|---|---|---|---|---|---|
| Régression logistique L2 | 0,497 | 0,75 | −0,70 | −0,46 | rejeté |
| Gradient boosting peu profond | 0,497 | 0,73 | −0,78 | −0,14 | rejeté |

Une AUC de 0,497 revient à pile ou face.

### 4.6 Saisonnalité intrajournalière (Ranaldo 2009)

Effets réels et persistants : EURUSD perd en moyenne 1,0 point de base (pb) entre 11 h et 12 h UTC (t = −4,5 sur la
période de développement, −4,2 sur le holdout). Mais un aller-retour coûte environ 1,8 pb à un particulier :
**l'effet est réel mais pas exploitable en retail.**

## 5. Configuration déployée et ce qu'elle vaut vraiment

Retour à la moyenne D1 (le « moins mauvais »), règles de risque de production, 2009 → 2026 :
50 $ → 61,78 $ en 17,6 ans (+1,2 %/an), Sharpe 0,24, **t = 1,02 (non significatif)**, drawdown max 16 %.
Ces chiffres incluent la période où la stratégie a été choisie : ils sont donc optimistes. Elle
perd sur le holdout.

Monte-Carlo (2 000 tirages de la séquence de trades) : probabilité de perdre 50 % du capital = 0 % ;
drawdown au 95e centile = 30 % ; probabilité de finir en perte = 15 %.

**Conclusion : le moteur de risque fonctionne (le capital ne peut pas exploser), mais aucune
stratégie testée n'a d'avantage démontrable.** C'est pourquoi l'agent est livré en mode
démo avec une barrière statistique (*edge gate*) qui interdit l'argent réel tant que ses propres
résultats futurs n'ont pas prouvé un avantage.

## 6. Parité recherche ↔ production

`python -m foxforex.cli replay` fait tourner le **code de l'agent live** (avec un courtier simulé)
sur l'historique et le compare au backtester : sur 2023-01 → 2026-08, **147 des 149** trades de
l'agent sont identiques à ceux du backtest. Les écarts restants viennent de refus de concentration
de devises en limite de budget, liés à l'arrondi à l'unité.
Deux écarts ont été trouvés et corrigés grâce à ce test : le prix d'ouverture du dimanche (spread
du rollover) et une barre D1 tronquée le vendredi soir chez OANDA.
