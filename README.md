# Cairn

**Ton patrimoine, empilé pierre par pierre, sur ta machine.**

Cairn suit tes placements (PEA, PER, assurance-vie, SCPI, livrets, comptes à terme, produits structurés…) dans un tableau de bord web local. Pas d'identifiants bancaires, pas de compte en ligne, pas de dépendance : un fichier Python, une base SQLite, et ton navigateur.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/apercu-dark.png">
  <img alt="Page Ensemble de Cairn, avec le menu à gauche : patrimoine, versé, montant net d'impôts, performance et écart avec un Livret A ; répartition par classe d'actifs en cairn de galets ; liste « À traiter » ; courbe du patrimoine passé et projeté sur trois ans, avec les dates fiscales." src="docs/apercu-light.png">
</picture>

<sub>Capture faite sur la base d'exemple (`examples/exemple.json`) avec un an de cours simulés : aucune donnée réelle.</sub>

<!--
Pour refaire la capture : base d'exemple dans un fichier à part (CAIRN_DB=…), puis
`CAIRN_MOCK=1 CAIRN_TODAY=<date> python3 cairn.py update` une fois par semaine sur un an pour l'historique,
`export` vers un fichier temporaire (sinon un rappel de sauvegarde décale la page),
`serve` sur cette base, et Chrome headless à 1400×1478, échelle 2, réduit à 1920 px de large
(--blink-settings=preferredColorScheme=1 pour le clair, 0 pour le sombre).
-->

## En bref

- **Tout le patrimoine sur une page** : total, versé, plus-value, performance annualisée, montant net d'impôts si tout était retiré aujourd'hui.
- **Patrimoine net** : biens immobiliers et crédits à côté des placements, avec le capital restant dû calculé mois par mois.
- **Performance et frais** : tes gains comparés à ceux du même argent sur un Livret A ou un ETF Monde, sur l'année ou depuis le début, et le coût annuel de tes supports et contrats.
- **Revenus perçus** : dividendes, intérêts et revenus de SCPI, par année et par compte, comptés dans la performance.
- **Cours automatiques par ISIN** (Financial Times, Boursorama, Euodia, Yahoo), avec garde-fous contre les cours aberrants ; saisie manuelle pour le reste.
- **Versements mensuels programmés** ajoutés tout seuls, selon la répartition choisie.
- **Allocation cible** : écart par classe d'actifs, ventilation des versements programmés et répartition d'un versement ponctuel, sans rien vendre.
- **Projection** mois par mois, avec fourchette, inflation, échéances et produits structurés modélisés.
- **Fiscalité française** (barème 2026) : impôt estimé à la clôture de chaque compte, calendrier des dates où elle s'adoucit (PEA 5 ans, assurance-vie 8 ans…), guide des règles.
- **Tes données restent chez toi** : le serveur n'écoute que sur `127.0.0.1`, la base vit dans `data/` (ignoré par git), import/export en JSON lisible.

Python 3.8+, aucune dépendance à installer.

## Sommaire

- [Démarrage](#démarrage)
- [Utilisation courante](#utilisation-courante)
- [Objectifs : allocation, projection, fiscalité](#objectifs--allocation-projection-fiscalité)
- [Performance et frais](#performance-et-frais)
- [Revenus perçus](#revenus-perçus)
- [Immobilier et crédits](#immobilier-et-crédits)
- [Produits structurés](#produits-structurés)
- [Échéances et calendrier fiscal](#échéances-et-calendrier-fiscal)
- [Import / export](#import--export)
- [Export automatique (Mac)](#export-automatique-mac)
- [Version mobile (lecture seule)](#version-mobile-lecture-seule)
- [Règles de calcul](#règles-de-calcul) · [Limites](#limites) · [Tests](#tests) · [Sécurité](#sécurité) · [Licence](#licence)

## Démarrage

```bash
git clone https://github.com/maxauvy/cairn.git && cd cairn
python3 cairn.py init examples/exemple.json   # base d'exemple pour découvrir (ou `init` seul : base vide)
python3 cairn.py serve                        # ouvre http://127.0.0.1:8765
```

Le lanceur `./cairn` équivaut à `python3 cairn.py` (`./cairn serve`, `./cairn update`…).

### Ligne de commande

`./cairn --help` liste les commandes, `./cairn help <commande>` détaille les options de l'une d'elles.

| Commande | Effet |
|---|---|
| `init [fichier]` | crée la base, vide ou à partir d'un fichier |
| `serve` | ouvre le tableau de bord (`-p N` : port précis, `--no-browser` : sans ouvrir le navigateur) |
| `status` | résumé dans le terminal : valeur, part et plus-value de chaque compte, total, cours trop anciens |
| `update` | actualise cours, versements récurrents et photo du jour (`-q` : n'affiche que ce qui est à vérifier) |
| `export`, `import` | voir [Import / export](#import--export) |

Toutes acceptent `--db FICHIER` pour utiliser une autre base (prioritaire sur `CAIRN_DB`).

Dans un terminal, l'affichage est mis en page : logo, couleurs (`NO_COLOR=1` les retire), progression des cours sur une seule ligne pendant `update`. Redirigé vers un fichier, dans un tube ou dans un cron, il reste en texte simple, avec le détail de chaque cours.

Pour taper `cairn` depuis n'importe quel dossier, lie le lanceur dans un dossier de ton `PATH`, par exemple : `ln -s "$PWD/cairn" ~/.local/bin/cairn`.

Pour tes propres données : saisie directe dans l'interface (« + Opération », « Mettre à jour d'après un relevé »), ou `python3 cairn.py import mon-cairn.json` (fichier gardé hors du dépôt, voir [Import / export](#import--export)).

**Le code et les données sont séparés** : ce dépôt ne contient aucune donnée personnelle. Ta base vit dans `data/` et se transporte par import/export JSON.

### Port du tableau de bord

Par défaut, `serve` écoute sur `127.0.0.1:8765` ; si ce port est déjà pris (un autre projet en cours), il essaie les suivants (8766, 8767…) et affiche l'URL retenue. Pour changer le port par défaut : `CAIRN_PORT=8790 ./cairn serve`. Avec `--port N`, cairn utilise ce port précis ou s'arrête s'il est occupé, sans repli.

Le fichier `.claude/launch.json` fixe la commande lancée par l'aperçu de l'éditeur (`serve --port 8765 --no-browser`). Si ce port entre en conflit avec un autre de tes projets, change-le là (les deux occurrences).

## Utilisation courante

Le menu donne accès à toutes les pages, en trois groupes : **Mon patrimoine** (Ensemble, Comptes, Performance, Bilan annuel, Immobilier), **Stratégie et avenir** (Allocation, Repères, Projection, Calendrier, Fiscalité) et **Données à tenir à jour** (Relevés et cours, Versements récurrents). « Relevés et cours » a deux vues, « Relevés » et « Actifs et cours ». Il est à gauche, ou en haut dans une fenêtre étroite. L'adresse suit la page affichée (`#perf`, `#acc:pea`) : recharger, revenir en arrière ou mettre une page en favori fonctionne. Dans l'Ensemble, une pierre du cairn est une classe, une enveloppe ou une disponibilité, de surface proportionnelle au montant ; un clic dessus donne les comptes qui la composent.

- **Masquer les montants** : le bouton œil, à côté du nom, remplace les euros et les nombres de parts par des points ; les pourcentages et les cours restent lisibles. Le choix est gardé dans ce navigateur. Les montants saisis dans une fenêtre d'opération restent visibles.
- **Variation sur 30 jours** : sous le patrimoine, ce que tu as versé est séparé de ce que les placements ont gagné ou perdu. Si un mouvement plus ancien a été ajouté ou corrigé entre-temps, seul le total est affiché.
- **Sauvegarde et téléphone** : dans le menu, avec l'ancienneté du dernier export (en orange s'il est à refaire : plus de 90 jours, ou aucun au bout de 30). Le panneau demande une phrase de passe, télécharge un fichier chiffré, puis montre comment l'ouvrir sur le téléphone, avec un QR code vers la version mobile.

  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/panneau-export-dark.png">
    <img alt="Panneau « Sauvegarde et téléphone ». À gauche, l'export à la main : une phrase de passe, le bouton « Exporter » et la proposition d'export automatique. À droite, l'export automatique activé vers iCloud Drive, et les étapes pour ouvrir le fichier sur le téléphone, avec un QR code." src="docs/panneau-export-light.png" width="720">
  </picture>

- **Réglages** : le bouton à côté de l'œil, ou le lien en bas de page. On y restaure un export (chiffré ou non) ou une des copies automatiques. Cairn compare d'abord les données actuelles et celles à restaurer, puis copie la base avant de la remplacer.
- **Rechercher** : ⌘K (Ctrl K hors Mac), ou le bouton du menu, ouvre une page, un compte, un actif ou un bien, et lance une action. Elle trouve aussi les règles par placement, les repères et les notions (« plus-value », « flat tax », « PRU »), dont la définition se lit dans la liste. Une phrase ouvre la saisie préremplie : « versement 200 pea », « retrait 1 250,50 livret », « dividende 12 pea », « cours scpi 205 ». Rien n'est enregistré sans validation.
- **Opérations** : bouton « + Opération » (versement, retrait, revenu perçu, cours manuel, nouvel actif, nouveau compte). Pour un mouvement, un revenu, un cours ou le relevé d'un compte, un aperçu montre avant d'enregistrer la valeur du compte, des supports touchés et du patrimoine. Il est calculé sur une copie de la base en mémoire, avec les mêmes règles que l'enregistrement, et signale sans bloquer un montant déjà saisi à trois jours près, un plafond dépassé ou un cours inhabituel. Un retrait au prorata prend dans les supports, puis dans les liquidités. Un retrait supérieur à ce que contient le compte, ou l'actif choisi, est refusé : si la valeur a changé depuis, saisis d'abord un relevé.
- **Annuler** : la dernière opération est rappelée sous l'en-tête, avec un lien « Annuler », aussi proposé dix secondes dans le message de confirmation ; on peut remonter ainsi les 50 dernières, une par une (réglages compris). Seules les valeurs changées par l'opération sont rétablies : les cours reçus depuis sont gardés. Si ces valeurs ont changé entre-temps (parts achetées par un versement récurrent, par exemple), l'annulation est refusée et rien n'est modifié. La photo du jour est refaite, pas celles des jours précédents. L'annulation ne s'annule pas, mais une copie de la base est faite avant.
- **Comptes** : la liste, du plus gros au plus petit, et la fiche du compte choisi (plus-value, net d'impôts, contenu, prochaine date). L'historique des versements et les réglages s'ouvrent en bas de la fiche.
- **Relevés** : la vue « Relevés » réunit tout ce que Cairn ne trouve pas seul : cours des actifs `manual`, soldes des livrets, espèces, comptes à terme et tontines. Une date, une valeur par ligne (laisser vide ce qui n'a pas été reçu), l'effet sur le patrimoine avant d'enregistrer, et une seule annulation pour l'ensemble. Le cours d'un actif vaut pour tous les comptes qui le détiennent. Un actif dont le cours est de 1 € (un euro par part) se saisit en solde, compte par compte : l'écart avec le solde précédent compte comme un gain, pas comme un versement. Un cours plus de 2 fois plus haut ou plus bas que le précédent demande une confirmation.
- **Relevé détaillé d'un compte** : Comptes → choisir le compte → « Mettre à jour d'après un relevé » (parts, cours, PRU).
- **Renommer un compte ou changer son type** : Comptes → choisir le compte → « Réglages du compte ». Les positions et l'historique sont conservés ; changer le type remet le plafond en automatique et, pour un livret, des espèces ou un compte à terme, coupe le suivi de performance.
- **Clôturer un compte** : « Réglages du compte » → « Clôturer ce compte », avec la date et le montant retiré avant impôts (la valeur connue est proposée ; l'écart devient un gain ou une perte). Le compte est vidé, ses versements récurrents sont mis en pause, et il quitte le patrimoine, l'allocation, les repères et la projection. Il reste sous « Clôturés », en bas de la liste des comptes, avec sa plus-value finale et son historique ; ses mouvements comptent toujours dans la performance globale et dans la comparaison à l'indice. La clôture est refusée si un mouvement est daté d'après. « Rouvrir le compte » le rend vide, à compléter par un relevé ; pour une erreur immédiate, « Annuler » rétablit tout. La version mobile ne montre pas les comptes clôturés.
- **Corriger un mouvement** : le crayon, dans l'historique des versements d'un compte ou dans la liste des revenus (Performance), modifie le montant, la date et le type. Comme pour une suppression, seul l'historique change : les parts et les liquidités se corrigent avec un relevé.
- **Versements récurrents** : page « Versements récurrents » (déplier un versement pour le modifier, l'interrupteur le met en pause) ; ajoutés seuls à chaque `serve`/`update`, selon une répartition : `prorata`, `cash`, `asset:<id>` ou cible en %. L'achat se fait d'abord au dernier cours connu, puis l'actualisation le refait à la clôture du jour du versement (la précédente si la bourse était fermée), lue sur le Financial Times : après deux semaines sans ouvrir Cairn, les parts et le PRU sont ceux du bon jour. L'achat reste au dernier cours connu pour un actif `manual`, si les cours passés sont introuvables, ou si les parts ont été modifiées entre-temps (un relevé prime). Les SCPI (`whole_units`) accumulent un « latent » converti en parts entières.
- **Supprimer une erreur** : un compte sans mouvement, support, solde ni versement récurrent se supprime dans « Réglages du compte » ; un actif que rien n'utilise, dans sa ligne d'« Actifs et cours ». « Annuler » rétablit les deux.
- **Cours enregistrés** : dans la ligne d'un actif, la liste de ses cours passés, à corriger ou à supprimer. Les photos passées du patrimoine ne sont pas recalculées.
- **Cours** : actifs `auto` avec ISIN → Financial Times (markets.ft.com), puis Boursorama, Euodia et Yahoo Finance en secours. Actifs `manual` (produits structurés, fonds euro, SCPI, livrets) : cours saisi à chaque relevé, dans « Relevés ».
  - L'ISIN est d'abord contrôlé (clé de contrôle), puis cherché sur FT ; la page retenue est mémorisée dans le champ `ticker` (`ft:…`) pour les actualisations suivantes.
  - Un ETF ou un fonds n'est retenu que si sa page FT cite l'ISIN : la recherche FT renvoie un titre approchant quand elle ne trouve pas. FT n'affiche pas l'ISIN des actions : une action n'est retenue que si sa place de cotation correspond au pays de l'ISIN, et son nom est affiché dans « Actifs et cours » pour vérification.
  - Les cotations en euros sont préférées ; sinon le cours est converti au taux de change FT.
  - Boursorama sert surtout pour les fonds français, souvent absents de FT : la recherche par ISIN mène directement à la page de cotation, retenue seulement si elle affiche l'ISIN de l'actif. Le cours est daté par la page (dernière cotation, ou dernière valeur liquidative d'un fonds). Quand Boursorama a fourni le dernier cours d'un actif (`ticker` en `bourso:…`), il est essayé en premier. Usage personnel uniquement, comme prévu par les conditions d'utilisation du site.
  - Euodia sert pour les supports d'assurance vie non cotés (SCI, SC comme Iroko Next), absents de FT et de Boursorama : la fiche `euodia.fr/assurance-vie/support-<ISIN>/` donne la dernière valeur liquidative datée, retenue seulement si la fiche affiche l'ISIN de l'actif et si la valeur a moins de 45 jours. Quand Euodia a fourni le dernier cours (`ticker` en `euodia:…`), il est essayé en premier. Quantalys n'est pas utilisé : ses pages bloquent les requêtes automatiques.
  - Garde-fous : une page Boursorama dont le dernier cours a plus de 45 jours (place de cotation abandonnée) est écartée, tout comme une cotation en devise dont la conversion ne correspond pas à la « valeur indicative » en euros affichée par Boursorama. Quelle que soit la source, un cours plus de 2 fois plus haut ou plus bas que le précédent n'est pas enregistré (erreur d'unité ou de place) ; après une division d'actions, saisir le nouveau cours à la main.
  - Yahoo refuse souvent les requêtes automatiques (HTTP 429) : après un premier refus, il n'est plus interrogé jusqu'à la fin de l'actualisation. De même pour Boursorama s'il répond 403 ou 429.
- **À traiter** : dans l'Ensemble, sous le cairn, la liste de ce qui attend une action, avec un bouton qui mène là où la faire. Elle est triée par urgence : d'abord, en rouge, ce qui est à faire (échéance dépassée, compte à compléter, compte plein qui reçoit encore un versement, montant au-delà d'une garantie), puis ce qui arrive bientôt (relevés de plus de 3 mois, cours automatiques anciens, échéance ou plafond dans les six mois), enfin les repères dépassés (concentration, allocation, valeur d'un bien de plus d'un an). « Plus tard » masque un point pendant 30 jours dans ce navigateur ; il revient avant si son urgence augmente, et reste accessible sous la liste. Le menu affiche le nombre de points restants.
- **Actualisation** : « Actualiser les cours » lance la tâche en arrière-plan et ouvre un panneau où un cairn se monte à mesure que les cours arrivent, avec l'ancien et le nouveau cours de chaque actif. La base reste utilisable pendant ce temps : chaque cours est enregistré dès sa réception. À la fin, le panneau montre l'effet des nouveaux cours sur tes placements, puis les actifs, de celui qui a le plus pesé à celui qui a le moins pesé. Les cours à vérifier passent en premier : actifs sans cours (avec la raison donnée par chaque site), cours obtenus après le rejet d'une page ou d'un cours, et sites qui ont refusé les requêtes. Le journal complet est replié en bas ; `update` affiche ce journal et un récapitulatif dans le terminal.

  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/panneau-cours-dark.png">
    <img alt="Panneau de mise à jour des cours. À gauche, pendant la mise à jour : un cairn à quatre galets sur six et, pour chaque actif, l'ancien et le nouveau cours. À droite, une fois terminé : l'effet sur les placements, puis celui de chaque actif." src="docs/panneau-cours-light.png" width="720">
  </picture>

  <sub>Actifs et cours fictifs.</sub>

Quand un cours est écarté parce qu'il a plus que doublé ou été divisé par plus de deux depuis la veille, le récapitulatif propose de trancher :

- **division (ou regroupement) d'actions** : proposée quand le rapport est proche d'un facteur usuel (2, 3, 4, 5, 8, 10, 20, 25, 50, 100) ; le cours est enregistré, les parts multipliées et le PRU divisé d'autant ;
- **le cours précédent était faux** : le cours est enregistré et les cours précédents incohérents avec lui sont retirés de l'historique, jusqu'au premier cours cohérent ;
- **le cours a vraiment changé** : le cours est enregistré, sans rien modifier d'autre.

Sans décision, rien n'est modifié et le cours est vérifié de nouveau à la prochaine actualisation. Les photos du patrimoine déjà prises ne sont pas recalculées.

`python3 cairn.py update` fait tout sans interface (cours, récurrents, photo du jour). Exemple cron : `0 19 * * 1-5 cd /chemin/repo && python3 cairn.py update --quiet` (n'écrit que s'il y a quelque chose à vérifier).

## Objectifs : allocation, projection, fiscalité

Quatre pages : Allocation, Repères, Projection et Fiscalité. Leurs réglages sont enregistrés dans la base (table `meta`, clés `settings:*`), donc inclus dans les exports. Une valeur illisible ou hors bornes est refusée, avec la raison sous le champ.

- **Allocation** : deux petits cairns à la même échelle, aujourd'hui et ta cible, puis une jauge par classe. Tu fixes tes pourcentages cibles par classe d'actifs, à la main ou en partant d'un profil type (prudent, équilibré, dynamique). Une classe sans cible (un livret de précaution, par exemple) est laissée de côté. Un total supérieur à 100 % est signalé et n'est pas enregistré. Cairn affiche l'écart en euros. Les versements récurrents, déjà fléchés, sont ventilés par classe d'après leurs supports et comparés à la cible. Pour un versement ponctuel, saisis un montant : Cairn le répartit sans rien vendre, les classes les plus en retard d'abord, puis selon les cibles.
- **Repères** : des règles courantes, pas des conseils. Un point « À traiter » ouvre directement le repère concerné.
  - *Épargne de précaution* : ce qui est sur les comptes à disponibilité « Immédiat », en mois de dépenses mensuelles (à saisir), avec les repères de 3 et 6 mois. Au-delà du nombre de mois à garder (6 par défaut, réglable), Cairn indique la part qui pourrait être placée ailleurs ; en dessous, ce qu'il manque.
  - *Part d'actions selon l'horizon* : d'après l'année où l'argent servira (saisie, sinon l'échéance du PER la plus proche), moins de 3 ans → profil prudent (0 à 20 % d'actions), 3 à 8 ans → équilibré (30 à 60 %), plus de 8 ans → dynamique (60 à 100 %). Actions et non coté comptent comme actions. Trois boutons remplissent les cibles d'un profil type, à ajuster.
  - *Concentration* : une ligne non diversifiée (action en direct, repérée par sa page FT, produit structuré, non coté) qui dépasse 10 % du patrimoine, tous comptes confondus, et un non coté au-delà de 10 % du patrimoine. Seuils réglables (0 désactive) ; les fonds et ETF ne sont pas concernés.
  - *Plafonds* : Livret A (22 950 €), LDDS (12 000 €), LEP (10 000 €) et Livret Enfant du Crédit Mutuel (1 600 €) sur le solde, PEA (150 000 €) et PEA-PME (225 000 €, avec le PEA) sur les versements cumulés. Le plafond se devine d'après le type et le nom du compte (un Livret Bleu compte comme un Livret A), ou se choisit dans sa fiche (champ `ceiling` dans un seed : `livretA`, `ldds`, `lep`, `enfant`, `pea`, `peapme` ou `none`). Un livret dont le plafond n'est pas reconnu est signalé. Cairn indique la place restante et la date où les versements récurrents l'atteindront ; l'encadré « À traiter » prévient six mois avant, ou si un compte plein reçoit encore un versement récurrent.
  - *Garanties en cas de faillite*, par personne et par établissement (saisi dans la fiche du compte, comparé sans tenir compte des majuscules) : FGDR 100 000 € pour les dépôts (livrets, comptes à terme, espèces d'un PEA ou d'un compte-titres), 100 000 € de plus pour Livret A, LDDS et LEP ensemble, 70 000 € pour les titres ; FGAP 70 000 € pour tous les contrats d'un même assureur (assurance-vie, PER, tontine). La garantie se déduit du type de compte (PER : assurantiel ; SCPI : aucune) et se corrige dans la fiche, par exemple pour un PER bancaire. L'encadré « À traiter » signale les montants non couverts ; pas pour les titres, garantis seulement s'ils ne peuvent pas être restitués. Sans établissement saisi, un compte est compté seul. Les plafonds s'appliquent par personne : le titulaire se choisit dans la fiche (toi, ton conjoint, ou vous deux pour un compte joint ou un contrat co-souscrit, réparti à parts égales ou selon ta part saisie dans la fiche si la convention prévoit une autre clé, chaque part s'ajoutant aux autres comptes de chacun chez le même établissement). Dans un seed : champs `institution`, `guarantee` (`fgdr`, `fgap` ou `none`), `holder` (`partner` ou `joint` ; vide : toi) et `joint_share` (ta part d'un compte joint, en % ; vide : 50).
  - Ces plafonds et garanties sont ceux de décembre 2026 ; ils se règlent dans Fiscalité, « Barème et paramètres ».
  - *Seuil de rééquilibrage* « 5/25 » : une classe est hors tolérance si elle s'écarte de sa cible de plus de 5 points, ou de plus de 25 % de sa cible si c'est moins. Les deux seuils sont réglables (0 désactive) ; l'encadré « À traiter » signale l'écart.
- **Projection** : simulation mois par mois et par classe, à rendement annuel constant (hypothèses modifiables). Elle prend en compte les versements récurrents actifs jusqu'à leur date de fin et un éventuel versement mensuel en plus, réparti selon la cible. Elle affiche une fourchette de ± N points sur les classes non garanties, le résultat en euros d'aujourd'hui (inflation au choix) et la date à laquelle un objectif serait atteint. L'objectif est un montant saisi, ou la règle des 4 % : 25 fois les dépenses annuelles (taux de retrait réglable), en euros d'aujourd'hui. Ce n'est pas une prévision.
  *À la retraite* : la projection continue après le départ, avec des retraits mensuels, en euros d'aujourd'hui. Tu règles l'année de départ (par défaut la date du PER, sinon l'horizon), les dépenses, la pension et l'année où elle commence, les autres revenus nets (dès le départ), la durée à couvrir (30 ans) et le rendement après le départ (3 %). Cairn donne la date d'épuisement et la dépense possible sur la durée, dans quatre scénarios : central, rendements bas, rendements hauts, et baisse de 30 % de toute l'épargne au départ. L'impôt est un taux moyen, estimé d'après le barème actuel et la part de gains de chaque compte au départ ; le PER est supposé sorti en capital, et l'immobilier n'est pas compté. *Départ anticipé* : l'épargne couvre seule les dépenses jusqu'à la pension, et un PER, une tontine ou un compte à terme ne sert qu'à partir de sa date de déblocage ; l'épargne ne tient plus dès que la part disponible ne suffit pas, même s'il reste des sommes bloquées.
  Les supports et comptes à durée limitée sont suivis à part : à leur échéance, leur capital est réinvesti selon la cible (ou la répartition actuelle), ou laissé en liquidités, au choix. Une marque sur le graphique signale chaque échéance.
  Un produit structuré dont les conditions sont saisies (voir ci-dessous) sort au premier rappel ou à l'échéance selon ses barrières, et non à sa date maximale.
- **Fiscalité** : ce que rapporterait la clôture de chaque compte aujourd'hui, impôts déduits ; la page réunit aussi la tranche d'imposition, le barème et le guide des règles. « Retirer une somme » part du montant net dont tu as besoin et compare les comptes : somme à retirer, impôt, reste, conséquences (plan fermé, réserve entamée) et impôt à la prochaine date favorable. C'est une simulation, compte par compte : rien n'est enregistré. Barème 2026 : prélèvements sociaux 18,6 % (17,2 % sur l'assurance-vie et l'immobilier), flat tax 31,4 %.
  - PEA : prélèvements sociaux seuls après 5 ans.
  - Assurance-vie : après 8 ans, abattement de 4 600 € (9 200 € en couple) réparti entre les contrats, puis 7,5 % d'impôt (12,8 % sur la part des versements au-delà de 150 000 €).
  - PER : sortie en capital, versements déduits imposés à la tranche marginale.
  - SCPI en direct : plus-value immobilière avec abattements pour durée de détention.
  - Livrets : aucun impôt déduit à la clôture (intérêts exonérés, ou déjà imposés chaque année pour un livret bancaire).
  - Compte à terme : intérêts imposés à la flat tax quand la banque les verse, donc aucun impôt déduit à la clôture ; les intérêts courus ne sont pas estimés.

  **Barème à jour** : taux, plafonds et garanties se modifient dans « Barème et paramètres », et « C'est vérifié » enregistre la date du contrôle. « À traiter » demande de les revoir quand l'année change et, si tu as un Livret A, un LDDS ou un LEP, après chaque révision possible (1er février, 1er août). Cairn ne va pas chercher ces valeurs lui-même. Seules les valeurs que tu as changées sont enregistrées : les autres suivent les mises à jour de Cairn (`DEFAULTS` et `RATES_DATE` dans `cairn.py`).

  Estimation simplifiée : gain = valeur − versements nets, pas de report de moins-values, prélèvements sociaux déjà payés sur le fonds euros non déduits, surtaxe immobilière ignorée.

## Performance et frais

Onglet **Performance**.

- **Bilan annuel** : pour chaque année civile, versements, retraits, gains, revenus perçus et valeur au 31 décembre, au total et par compte suivi. La performance rapporte les gains au capital moyen placé dans l'année. Une valeur relevée à moins de 15 jours du 31 décembre en tient lieu, corrigée des mouvements entre les deux. Avant la première photo, seuls les versements et les revenus sont connus, sauf si l'historique a été reconstitué (valeurs marquées « estimé »).
- **Tes gains face à deux placements simples** : la page compare tes gains à ceux du même argent, versé et retiré aux mêmes dates, sur un Livret A (ou LDDS) et sur un ETF Monde. Trois périodes : depuis le début, l'année passée, cette année. Une année part de la valeur des comptes au 31 décembre précédent ; si elle est inconnue, « Reconstituer le passé » peut l'estimer. Seuls les comptes dont la performance est suivie comptent, hors livrets, espèces et comptes à terme. Un compte clôturé s'arrête à sa clôture. Les gains sont avant impôts, alors que le livret n'est pas imposé.
- **Livret A** : taux officiels successifs depuis 1998 (`LIVRET_RATES` dans `cairn.py`, à compléter à chaque révision avec `LIVRET_UNTIL` ; passé cette date, le dernier taux est prolongé et la page le dit). Les intérêts courent au jour le jour et s'ajoutent au capital chaque 31 décembre. La règle des quinzaines et les plafonds de versement sont ignorés.
- **ETF Monde** : iShares Core MSCI World (IWDA, capitalisant, coté en euros, 0,20 % de frais compris dans son cours). Chaque mouvement prend la clôture du jour, ou la dernière connue. L'historique (table `benchmark`) vient du Financial Times et se complète à chaque actualisation. La cotation a commencé fin 2009 : avec des versements plus anciens, la comparaison à l'ETF n'est donnée que pour les autres comptes, pas au total.
- **Même dosage d'actions que toi** (replié en bas de page) : seule la part en actions de chaque compte suit l'ETF ; ses autres classes progressent au rendement supposé dans Projection. La répartition est celle d'aujourd'hui, même pour les anciens versements. Un compte clôturé prend celle de l'ensemble.
- **Courbe des gains** : construite sur les valeurs enregistrées ou estimées, en ne gardant que les jours où celle de tous les comptes est connue.
- **Valeur et versements** : valeur de tes placements, hors livrets et espèces, face à ce que tu as versé. Chaque photo du jour ajoute un point par compte (table `account_history`). « Reconstituer le passé » estime les valeurs antérieures au premier relevé, d'après les versements datés et les cours passés du Financial Times ; seuls les ISIN et les dates sont envoyés. L'estimation est tracée en pointillés, ne modifie ni les relevés ni les photos du patrimoine, et s'efface d'un clic. Ses limites :
  - chaque versement est supposé avoir acheté les lignes actuelles, dans les mêmes proportions : les arbitrages et les lignes vendues sont inconnus ;
  - un support sans cours passés suit une ligne droite entre son prix d'achat et ses cours saisis ; un compte sans lignes saisies suit la répartition de ses versements récurrents, sinon une ligne droite ;
  - les devises sont converties au taux du jour, et les dividendes passés ne sont pas ajoutés ;
  - les livrets et espèces en sont absents, faute de mouvements datés.

  Quand plus de 7 jours séparent deux photos, l'actualisation estime les jours manquants d'après les cours passés du Financial Times, la composition actuelle et les mouvements datés, sans modifier les photos. L'écart que les cours n'expliquent pas (arbitrage, par exemple) est réparti régulièrement, et les livrets et espèces vont d'une photo à l'autre en ligne droite. Ces périodes sont en pointillés, ici et dans l'Ensemble. « Effacer l'estimation » les retire aussi ; « Reconstituer le passé » les refait.

  La même évolution, empilée par enveloppe, se trouve plus bas sur la même page, sous « Par enveloppe ». Les enveloppes estimées surtout sans vrais cours y sont hachurées.
- **Frais des supports** : frais courants (ou de gestion, pour un ETF lu sur Boursorama) relevés pendant l'actualisation sur la page FT ou Boursorama, au plus une recherche par mois si rien n'est trouvé. Une saisie est prioritaire ; vider le champ revient à la valeur trouvée. Ils sont déjà déduits des cours. Fonds euros, actions en direct et produits structurés sont comptés sans frais de support.
- **Frais des contrats** : à saisir, en % par an ; appliqués à tous les supports sauf le fonds euros (rendement annoncé net) et les liquidités.
- **Coût sur l'horizon** : écart entre la projection des supports détenus et des versements actuels avec et sans ces frais, en prenant les rendements supposés comme des rendements avant frais. L'onglet Projection, lui, n'en déduit aucun. Un frais inconnu compte pour 0 et est signalé.

Frais d'entrée, de courtage, d'arbitrage et commissions de performance ne sont pas suivis. Dans un seed : champ `fee` (% par an) d'un compte ou d'un actif.

## Revenus perçus

« + Revenu » dans l'onglet **Performance**, ou « + Opération » → « Revenu perçu ». Saisir le montant réellement reçu, sa date, son type et, si besoin, le support. Trois cas, proposés d'après le type du compte :

- **Resté dans les liquidités du compte** (dividende sur un PEA) : le montant est ajouté aux liquidités.
- **Versé hors du compte** (loyers de SCPI sur le compte courant) : la valeur du compte ne change pas. Le revenu compte dans la plus-value et la performance annualisée, et il est aussi retiré des placements auxquels Cairn te compare, à la même date.
- **Déjà compris dans la valeur** (intérêts d'un fonds euros, revenu ancien déjà dans un relevé) : simple suivi, rien n'est ajouté.

L'onglet montre le total par année et par type, les douze derniers mois et, pour un compte de plus d'un an, le rendement : revenus des douze derniers mois rapportés à la valeur actuelle. Supprimer un revenu le retire de l'historique sans toucher aux liquidités ; « Annuler » rétablit les deux.

Les revenus se saisissent à la main et leur impôt annuel n'est pas calculé. La projection suppose que les revenus sont réinvestis. Les loyers d'un bien immobilier ne sont pas suivis. Les dividendes saisis avant l'arrivée de ce suivi n'ont pas laissé de trace : les ressaisir en « déjà compris ». Dans un seed : liste `incomes` (`account`, `date`, `amount`, `kind` : `dividend`, `interest`, `scpi`, `coupon` ou `other`, et `asset`, `dest: "out"` facultatifs ; sans `dest`, le revenu est supposé déjà compris).

## Immobilier et crédits

Onglet **Immobilier**. Dès qu'un bien ou un crédit est saisi, l'Ensemble affiche le patrimoine net : placements + biens − capital restant dû. Les montants se saisissent pour le bien ou le crédit entier, avec ta quote-part en %.

- **Bien** : usage, valeur estimée à la main et date de l'estimation (rappel dans « À traiter » au bout d'un an), prix et date d'achat facultatifs pour la plus-value. Impôt estimé en cas de vente : aucun pour la résidence principale, sinon plus-value immobilière avec abattements pour durée de détention, sans compter frais d'achat, travaux ni surtaxe.
- **Crédit amortissable** : le capital restant dû est la valeur actuelle des mensualités restantes, d'après le taux, les mensualités hors assurance et la dernière échéance. Taux fixe supposé : un prêt à taux variable n'est pas suivi exactement.
- **Prêt à paliers** : la mensualité principale vaut jusqu'au premier palier ; ajouter ensuite chaque palier (date de début et nouvelle mensualité). Les changements à venir apparaissent dans le calendrier et, six mois avant, dans « À traiter ».
- **Différé et remboursement anticipé** : pour un différé, saisir la première mensualité ; les intérêts de la période de différé sont supposés payés au fur et à mesure (jusque-là, la mensualité affichée se limite aux intérêts et à l'assurance). Après un remboursement anticipé, corriger la date de fin ou les mensualités.
- **Crédit in fine** : tout le capital reste dû jusqu'à la dernière échéance.
- **Hors placements** : le total des comptes, l'allocation, les repères, la courbe, l'objectif et la règle des 4 % ne comptent ni les biens (même loués) ni les crédits. Les SCPI restent des placements.
- **Projection** : une carte à part montre le patrimoine net année par année. Les biens évoluent à un taux réglable (1 % par an par défaut) ; une mensualité qui prend fin n'est pas supposée placée. La fin de chaque crédit apparaît dans le calendrier.

Les loyers, charges et taxes ne sont pas suivis. Dans un seed : listes `properties` (`name`, `usage` : `principale`, `secondaire`, `locatif` ou `autre`, `value`, et `value_date`, `share`, `bought`, `price` facultatifs) et `loans` (`name`, `rate`, `payment`, `end`, et `insurance`, `share`, `first`, `property`, `steps` facultatifs : `property` est le nom du bien, `steps` la liste des paliers, `[{"from": "2030-01-05", "payment": 1200}]` ; in fine : `kind` = `infine` et `amount` au lieu de `payment`).

## Produits structurés

Déplier le produit dans « Actifs et cours », puis « Saisir les conditions », d'après le DIC ou la brochure. Deux exemples réels :

| Champ | Athena sur indice à décrément | Produit de taux à objectif de coupons |
|---|---|---|
| Type | Athena : gain versé seulement à la sortie | Phoenix : coupons en cours de vie |
| Sous-jacent | code d'indice SGX : `EZMS10DG` | `EURIBOR12M` (ou `EURIBOR6M`, `EURIBOR3M`) |
| Niveaux en | % du niveau initial | valeur (taux en %) |
| Niveau initial | 900 (le plus bas des niveaux aux dates de constatation initiale) | — |
| Décrément | 50 points par an | — |
| Départ des gains, première observation, fréquence | 03/07/2026, 05/07/2027, tous les mois | 30/10/2026, 17/01/2028, tous les 3 mois |
| Évaluation finale | 03/07/2036 (paiement à l'échéance, le 17/07/2036) | 18/10/2038 |
| Barrière de rappel, baisse par observation, plancher | 100 %, 0,25 point, 73,25 % | vide : pas de rappel sur le niveau |
| Gain par mois | 0,8334 % (10 % par an) | 0,5 % (1,5 % par trimestre) |
| Barrière et condition du coupon | — | 2,95 %, au niveau ou en dessous, sans effet mémoire |
| Coupons garantis, objectif de coupons | — | 4, et remboursement dès 9 % de coupons versés |
| Gain à l'échéance au-dessus de, perte en capital sous | 50 %, 50 % | vide : capital rendu |

Avec ces conditions :
- **Actifs et cours** et **calendrier** : niveau du sous-jacent, prochaine observation avec sa barrière, prochain coupon garanti, coupons reçus par rapport à l'objectif. « Rappel probable » si le niveau du jour déclencherait le remboursement (seulement alors dans l'encadré « À traiter »).
- **Projection** : un indice ou une action progresse au rendement supposé de la classe Actions (dividendes compris), moins son décrément ; un taux reste à son niveau du jour, et les scénarios bas et haut le décalent d'un point. Le produit garde sa valeur du jour jusqu'à sa sortie ; ses coupons et son remboursement sont réinvestis comme une échéance. Le tableau des échéances donne l'issue de chaque scénario, et pour un indice, sans aucune hausse des actions : avec un indice à décrément, c'est souvent une perte à l'échéance.
- Les observations déjà passées sont supposées sans rappel. Les coupons conditionnels déjà reçus se saisissent dans les conditions (ils comptent pour l'objectif de coupons).

Un sous-jacent saisi par son code devient un actif suivi, actualisé avec les autres cours tant qu'un produit détenu en dépend :
- code SGX : actif de classe « Indice », niveau en points, depuis l'API publique de SGX (`api.sgx.com`). Elle date chaque clôture de la veille : Cairn ajoute un jour.
- Euribor : actif de classe « Taux », depuis l'API de données de la BCE (`data-api.ecb.europa.eu`). C'est la **moyenne du mois** précédent, pas le taux du jour de l'observation : une approximation, suffisante pour suivre la tendance.

Les conditions sont incluses dans les exports ; dans un seed, champ `terms` d'un actif (voir `examples/exemple.json`). Ce suivi ignore les frais d'entrée intégrés au prix (souvent 5 à 10 % : ils expliquent une valeur de relevé sous le nominal au début) et le risque de défaut de l'émetteur.

## Échéances et calendrier fiscal

- **Échéances** : date facultative sur un support (« Actifs et cours », par exemple l'échéance maximale d'un produit structuré) ou sur un compte (fiche du compte : échéance d'un compte à terme, dénouement d'une tontine, départ à la retraite pour un PER). Pour un PER, la date marque seulement le déblocage possible : la projection garde l'argent investi.
- **Calendrier** : dates où la fiscalité devient plus douce, calculées depuis l'ouverture du compte (PEA à 5 ans, assurance-vie à 8 ans, SCPI en direct à 6, 22 et 30 ans), et échéances à venir. Une jauge par date montre le chemin parcouru depuis l'ouverture du compte, ou depuis le début du produit ou du crédit ; elle est absente si ce départ n'est pas connu. Une échéance dépassée d'un support encore détenu reste affichée, pour penser à mettre le compte à jour. Les dates à moins de six mois apparaissent dans l'encadré « À traiter ».
- **Guide** (page Fiscalité) : règles principales par placement (PEA, assurance-vie, PER, SCPI, livrets, compte à terme, compte-titres, produits structurés, tontine), vérifiées en décembre 2026, avec leurs sources. La fiscalité de la tontine n'est pas décrite faute de source fiable.

Les bases existantes sont mises à niveau automatiquement (colonnes `maturity` ajoutées aux tables `accounts` et `assets`, colonne `terms` à `assets`, colonnes `ceiling`, `institution`, `guarantee`, `holder`, `joint_share` et `rate` à `accounts`). Dans un seed, `maturity` est facultatif sur un compte ou un actif.

## Import / export

| Commande | Effet |
|---|---|
| `export [fichier]` | écrit toute la base en JSON (par défaut `data/export-AAAA-MM-JJ.json`) ; aussi par « Sauvegarde et téléphone » → « Exporter sans chiffrement » dans le tableau de bord |
| `export --encrypt [fichier]` | idem, chiffré par une phrase de passe (par défaut `data/export-AAAA-MM-JJ-chiffre.json`) ; même fichier que « Exporter » du tableau de bord |
| `import fichier` | charge un export (chiffré ou non) ou un seed dans une base **vide** ; sinon, propose de la remplacer si la commande est tapée dans un terminal, et refuse dans un script |
| `import fichier --replace` | remplace la base ; copie `.bak-<date>` faite avant |

Deux formats acceptés par `import` :
- **export** (`"format": "cairn-export"`) : restauration fidèle de toutes les tables, historique et cours compris. À utiliser pour sauvegarder, changer d'ordinateur, migrer entre versions (champs inconnus ignorés, version vérifiée). Il contient aussi, sous `view`, le tableau de bord calculé le jour de l'export, lu par la [version mobile](#version-mobile-lecture-seule) et ignoré par `import`.
- **export chiffré** (`"format": "cairn-chiffre"`) : le même export, chiffré ; `import` demande la phrase de passe.
- **seed** : saisie simplifiée à la main (comptes, actifs, positions, versements, récurrents). Voir `examples/exemple.json`.

La base peut aussi se copier telle quelle (`data/cairn.db`) ou être placée ailleurs avec `CAIRN_DB=/chemin/cairn.db` ou `--db /chemin/cairn.db`, par exemple dans un dossier synchronisé et chiffré.

### Copies automatiques

Avant chaque opération (sauf les réglages d'allocation, de projection et de fiscalité), la base est copiée dans `data/sauvegardes/`, à côté d'elle ; les 20 dernières copies sont gardées. Pour en reprendre une : page Réglages, « Copies automatiques » (ou, sans l'interface, arrêter `serve` puis `cp data/sauvegardes/cairn-<date>.db data/cairn.db`). Ces copies sont sur le même disque que la base et ne sont pas chiffrées : elles ne remplacent pas un export gardé ailleurs. Cairn affiche la date du dernier export en bas de page et le rappelle dans « À traiter » au bout de 90 jours, ou d'un mois si aucun n'a été fait.

### Où mettre ses données ?
- Jamais dans le dépôt public. Le `.gitignore` exclut `data/`, `*.db`, `export-*.json`, `mon-*.json` et `private/`.
- Pour les versionner quand même : un **dépôt privé séparé** pour les exports. Un export en clair est du JSON lisible, donc diffable ; un export chiffré ne l'est pas.
- Sauvegarde type : `python3 cairn.py export --encrypt ~/Sync/cairn-$(date +%F).json` dans un cron, avec la phrase de passe dans `CAIRN_PASSPHRASE` (sinon elle est demandée au clavier, sans écho). Ne mets pas la phrase de passe dans la ligne de commande elle-même : elle resterait dans l'historique du shell.

### Chiffrement

PBKDF2-SHA256 (600 000 itérations, sel aléatoire) puis AES-256-GCM, qui détecte aussi toute modification du fichier. Phrase de passe de 12 caractères au moins, débarrassée des espaces de début et de fin ; elle n'est enregistrée nulle part, sauf dans le trousseau de macOS si tu actives l'[export automatique](#export-automatique-mac) : perdue, l'export est illisible. Le même format est produit par `export --encrypt` et par le tableau de bord, et lu par `import` et par la version mobile.

- Tableau de bord et version mobile : WebCrypto, le chiffrement natif du navigateur. Le serveur Python ne voit pas la phrase de passe, sauf pour l'export automatique.
- `./cairn` : la bibliothèque standard de Python n'a pas AES ; il est implémenté dans `cairn.py` d'après sa spécification (FIPS-197, NIST SP 800-38D), vérifié par les vecteurs de test officiels et par un aller-retour avec WebCrypto (`tests/test_cairn.py`). Environ 1 s par Mo d'export.

## Export automatique (Mac)

« Sauvegarde et téléphone », puis « Le mettre en place » : après chaque mise à jour des cours (tableau de bord ou `./cairn update`), Cairn réécrit le même fichier chiffré, `Cairn.json`, dans `iCloud Drive/Cairn` ou dans le dossier de ton choix. « Exporter maintenant » le réécrit à la demande. Sur le téléphone, rouvre ce fichier dans la version mobile pour voir les derniers chiffres.

- **Phrase de passe** : gardée dans le trousseau de macOS, jamais dans la base ni dans le réglage. Tout programme lancé dans ta session peut l'y lire, comme il peut déjà lire la base, qui n'est pas chiffrée. Note-la aussi ailleurs : sans elle, le fichier ne s'ouvre pas sur un autre ordinateur.
- **Réglage** : dans `cairn-export-auto.json`, à côté de la base ; il est propre à cet ordinateur, donc ni exporté ni restauré.
- **Échec** (dossier supprimé, accès refusé par macOS, trousseau verrouillé dans une tâche planifiée) : la mise à jour des cours aboutit quand même, et l'échec est signalé dans « À traiter » et dans le menu.
- **Arrêter** : dans le même panneau. La phrase de passe est retirée du trousseau, le fichier déjà écrit reste.

## Version mobile (lecture seule)

[maxauvy.github.io/cairn](https://maxauvy.github.io/cairn/) affiche un export sur le téléphone : patrimoine, biens et crédits, points « À traiter », courbe et projection avec les jalons, valeur face aux versements, répartition et son évolution par enveloppe, comptes et supports (établissement, titulaire, plafond, garantie), allocation et tolérance, repères (épargne de précaution, horizon, concentration, plafonds, garanties), fiscalité, calendrier, variation sur 30 jours, bilan annuel et simulation de retraite (réglée sur l'ordinateur). Le cairn de l'accueil se touche ou se parcourt du doigt : chaque pierre est une classe, une enveloppe ou une disponibilité, de surface proportionnelle au montant ; avec un bien immobilier, les placements sont posés sur un rocher dont la part enterrée est ce qui reste dû à la banque. La courbe porte un galet à chaque date à venir ; « Versé » ouvre le gain ou la perte par rapport aux versements et la valeur par enveloppe ; « Performance » trace tes placements face à l'indice ; le calendrier montre le chemin déjà fait vers chaque date. L'œil, en haut, masque les montants. Rien ne s'y modifie : les réglages (cibles, dépenses, année du besoin…) se font sur l'ordinateur.

1. Sur l'ordinateur : « Sauvegarde et téléphone » dans le menu, une phrase de passe (12 caractères au moins, ou « Proposer une phrase »), puis « Exporter ».
2. Envoyer le fichier sur le téléphone (AirDrop, iCloud Drive, câble…), scanner le QR code affiché pour aller sur la page, et l'y ouvrir avec « Ouvrir un export Cairn », puis saisir la phrase de passe.
3. Pour mettre à jour : refaire un export et l'ouvrir à la place (menu « … »).

- **Chiffrement** : voir [Chiffrement](#chiffrement). `./cairn export --encrypt` produit aussi un fichier lisible par la version mobile. Phrase de passe perdue : il suffit de refaire un export avec une nouvelle.
- **Données** : la page est un lecteur vide ; elle n'envoie rien (sa politique de sécurité interdit toute requête vers un autre site). Un export chiffré reste chiffré dans le stockage du navigateur ; le contenu déchiffré n'est gardé que le temps de la session, et la phrase de passe est redemandée à chaque ouverture de l'app (ou après « Verrouiller »). Un export en clair est accepté aussi, et gardé tel quel. « Effacer les données de ce téléphone » dans le menu « … ».
- **Rien n'est recalculé** : les chiffres sont ceux du desktop le jour de l'export (date affichée en haut, en orange après 30 jours). Un export fait avant la version mobile n'a pas de `view` : la page demande d'en refaire un. Un export plus ancien que la page s'ouvre, sans les parties qu'il ne contient pas (repères, par exemple). La reconstitution du passé se lance sur l'ordinateur, avant l'export.
- **Comme une app** : « Sur l'écran d'accueil » (Safari : Partager) ou « Installer l'application » (Chrome). La page marche ensuite hors connexion.
- **Code** : dossier `mobile/` (HTML, CSS et JS sans dépendance ; police Geologica incluse, sous licence SIL OFL), publié sur GitHub Pages par `.github/workflows/pages.yml` à chaque modification sur `main`. En local : `python3 -m http.server 8770 --directory mobile`. Après une modification, changer `VERSION` dans `mobile/sw.js` pour que les téléphones prennent la nouvelle version. Pour publier ta propre copie, remplace dans `mobile/index.html` l'adresse des balises `og:url` et `og:image` par la tienne : elles servent à l'aperçu affiché quand on partage le lien (image `mobile/partage.jpg`). Les champs de l'export lus par la page sont listés dans `MOBILE_READS` (tests) : un test échoue si `build()` en renomme un.

## Règles de calcul
- Versé = somme des versements datés. Plus-value = valeur + revenus versés hors du compte − versé.
- Performance annualisée (XIRR) seulement avec ≥ 1 an d'historique par compte ; global si la moitié du capital a plus d'un an.
- Livrets/espèces : dans le patrimoine, hors plus-values (`track_perf: 0`).
- Livret à taux propre : le « taux annuel brut » de la fiche (champ `rate` dans un seed) remplace, dans la projection, le rendement de la classe Livrets jusqu'à l'échéance du compte, s'il y en a une. La flat tax en est déduite, sauf pour un Livret A, un LDDS ou un LEP. Les intérêts ne sont pas ajoutés au solde : les saisir quand la banque les verse.
- Compte à terme (type `CAT`) : capital saisi en liquidités, compté dans sa propre classe « Compte à terme » (garantie, taux réglable dans la projection, 2 % par défaut), hors plus-values. À son échéance, la projection le réinvestit comme les autres échéances. Pour un contrat renouvelé chaque année dont on peut sortir sans pénalité à chaque anniversaire (option `anniv_exit` dans la fiche du compte), le calendrier affiche le prochain anniversaire ; l'échéance saisie est alors la fin de la durée maximale.
- Compte `status != "ok"` : versements comptés, pas d'achats automatiques, exclu des plus-values.

## Limites
Beaucoup d'OPCVM français ne sont pas référencés sur FT : Boursorama prend le relais. Un actif introuvable sur ces sites (fonds euros, produits non cotés…) se passe en source `manual`. Les cours dépendent de pages publiques dont la mise en forme peut changer : en cas d'échecs généralisés, ajuster `ft_quote`, `bourso_quote` ou `euodia_quote`.

## Tests
```
python3 -m unittest discover -s tests     # sans réseau (cours simulés)
```
`CAIRN_MOCK=1` simule les cours ; `CAIRN_TODAY=AAAA-MM-JJ` force la date.

## Sécurité
Le serveur n'écoute que sur 127.0.0.1 et n'a pas d'authentification : ne l'expose jamais sur un réseau. Il refuse les requêtes envoyées par un autre site ouvert dans ton navigateur (en-tête `Origin`) et celles adressées à un autre nom que `127.0.0.1` ou `localhost` (en-tête `Host`). Seules sorties réseau : requêtes de cours, de frais et d'historique de l'indice (ISIN, symboles, taux de change, date du premier versement suivi, date des versements récurrents à investir, début des périodes sans photo) vers FT, Boursorama, Euodia et Yahoo, niveaux d'indices vers SGX (`api.sgx.com`) et taux vers la BCE (`data-api.ecb.europa.eu`).

## Licence
[MIT](LICENSE) : réutilisation, modification et redistribution libres, à condition de conserver la mention de copyright. Logiciel fourni sans garantie : les calculs (performance, projection, fiscalité) sont des estimations, pas des conseils financiers ou fiscaux.
