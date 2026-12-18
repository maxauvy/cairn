# Cairn

Suivi de patrimoine local

Suivi de placements (PEA, PER, assurance-vie, SCPI, livrets…) sans identifiants bancaires : base SQLite locale, cours récupérés par ISIN, versements mensuels automatiques, tableau de bord web sur `127.0.0.1`. Python 3.8+, aucune dépendance.

**Le code et les données sont séparés** : ce dépôt ne contient aucune donnée personnelle. Ta base vit dans `data/` (ignoré par git) et se transporte par import/export JSON.

## Démarrage

Le lanceur `./cairn` équivaut à `python3 cairn.py` (`./cairn serve`, `./cairn update`…).

```
python3 cairn.py init                       # base vide
python3 cairn.py init examples/exemple.json # ou : base d'exemple
python3 cairn.py serve                      # http://127.0.0.1:8765
```

Pour tes propres données : `python3 cairn.py import mon-cairn.json` (fichier gardé hors du dépôt, voir ci-dessous), ou saisie directe dans l'interface (« + Opération », « Mettre à jour d'après un relevé »).

## Import / export

| Commande | Effet |
|---|---|
| `export [fichier]` | écrit toute la base en JSON (par défaut `data/export-AAAA-MM-JJ.json`) |
| `import fichier` | charge un export ou un seed dans une base **vide** ; refuse sinon |
| `import fichier --replace` | remplace la base ; copie `.bak-<date>` faite avant |

Deux formats acceptés par `import` :
- **export** (`"format": "cairn-export"`) : restauration fidèle de toutes les tables, historique et cours compris. À utiliser pour sauvegarder, changer d'ordinateur, migrer entre versions (champs inconnus ignorés, version vérifiée).
- **seed** : saisie simplifiée à la main (comptes, actifs, positions, versements, récurrents). Voir `examples/exemple.json`.

La base peut aussi se copier telle quelle (`data/cairn.db`) ou être placée ailleurs avec `CAIRN_DB=/chemin/cairn.db`, par exemple dans un dossier synchronisé et chiffré.

### Où mettre ses données ?
- Jamais dans le dépôt public. Le `.gitignore` exclut `data/`, `*.db`, `export-*.json`, `mon-*.json` et `private/`.
- Pour les versionner quand même : un **dépôt privé séparé** pour les exports, de préférence chiffrés (`age`, `gpg`). Un export est du JSON lisible, donc diffable.
- Sauvegarde type : `python3 cairn.py export ~/Sync/cairn-$(date +%F).json` dans un cron.

## Utilisation courante

- **Opérations** : bouton « + Opération » (versement, retrait, dividendes/intérêts, cours manuel, nouvel actif, nouveau compte).
- **Relevé** : onglet Comptes → « Mettre à jour d'après un relevé » (parts, cours, PRU).
- **Versements récurrents** : onglet dédié ; ajoutés seuls à chaque `serve`/`update`, au dernier cours connu, selon une répartition : `prorata`, `cash`, `asset:<id>` ou cible en %. Les SCPI (`whole_units`) accumulent un « latent » converti en parts entières.
- **Cours** : actifs `auto` avec ISIN → Yahoo Finance, puis FT Markets en secours. Actifs `manual` (produits structurés, fonds euro, SCPI, livrets) : cours saisi à chaque relevé.

`python3 cairn.py update` fait tout sans interface (cours, récurrents, photo du jour). Exemple cron : `0 19 * * 1-5 cd /chemin/repo && python3 cairn.py update`.

## Objectifs : allocation, projection

Deux onglets. Leurs réglages sont enregistrés dans la base (table `meta`, clés `settings:*`), donc inclus dans les exports.

- **Allocation** : tu fixes tes pourcentages cibles par classe d'actifs. Une classe sans cible (un livret de précaution, par exemple) est laissée de côté. Cairn affiche l'écart en euros et répartit le prochain versement (par défaut, l'épargne mensuelle programmée) sans rien vendre : les classes les plus en retard sont remplies d'abord, puis l'argent suit les cibles.
- **Projection** : simulation mois par mois et par classe, à rendement annuel constant (hypothèses modifiables). Elle prend en compte les versements récurrents actifs jusqu'à leur date de fin et un éventuel versement mensuel en plus, réparti selon la cible. Elle affiche une fourchette de ± N points sur les classes non garanties, le résultat en euros d'aujourd'hui (inflation au choix) et la date à laquelle un objectif serait atteint. Ce n'est pas une prévision.

## Règles de calcul
- Versé = somme des versements datés. Plus-value = valeur − versé.
- Performance annualisée (XIRR) seulement avec ≥ 1 an d'historique par compte ; global si la moitié du capital a plus d'un an.
- Livrets/espèces : dans le patrimoine, hors plus-values (`track_perf: 0`).
- Compte `status != "ok"` : versements comptés, pas d'achats automatiques, exclu des plus-values.

## Limites
Les cours Yahoo/FT n'ont pas été testés en conditions réelles lors de l'écriture (mode simulé uniquement) : en cas d'échec sur un ISIN, passer l'actif en source `manual` ou ajuster `fetch_yahoo`/`fetch_ft`.

## Tests
```
python3 -m unittest discover -s tests     # sans réseau (cours simulés)
```
`CAIRN_MOCK=1` simule les cours ; `CAIRN_TODAY=AAAA-MM-JJ` force la date.

## Sécurité
Le serveur n'écoute que sur 127.0.0.1 et n'a pas d'authentification : ne l'expose jamais sur un réseau. Seules sorties réseau : requêtes de cours (ISIN) vers Yahoo/FT.
