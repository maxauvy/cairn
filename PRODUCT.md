# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

**Public prioritaire :** un épargnant particulier en France, à l'aise avec un terminal et Python, dont les placements sont dispersés entre plusieurs établissements (PEA, assurance-vie, PER, SCPI, livrets, comptes à terme, produits structurés). Il ne veut pas confier ses identifiants bancaires à un service en ligne. En cas de conflit entre deux besoins, c'est lui qui l'emporte.

Être à l'aise techniquement ne veut pas dire être expert en finance : les termes financiers et fiscaux restent à expliquer.

**Situations d'usage :**
- sur l'ordinateur, consulter, saisir, régler et simuler ;
- sur le téléphone, consulter un export, sans rien modifier.

## Product Purpose

Cairn réunit tout le patrimoine d'une personne dans un tableau de bord qui tourne sur son ordinateur. Il est réussi quand l'utilisateur peut :

1. **Savoir où il en est :** combien il a, combien il resterait après impôts, ce que ses placements ont rapporté.
2. **Savoir quoi faire :** échéances, plafonds, relevés à saisir, écarts d'allocation.
3. **Décider pour l'avenir :** projection, retraite, retrait, dates où l'impôt s'allège.
4. **Comprendre ses placements :** le sens des chiffres, des frais et de la fiscalité, sans être expert.

## Positioning

Le suivi complet d'un patrimoine français, fiscalité comprise, sans identifiant bancaire ni compte en ligne : un fichier Python, une base SQLite et un navigateur. Gratuit et open source (licence MIT).

## Operating Context

- **Lancement :** `./cairn serve` ouvre le tableau de bord sur `127.0.0.1` ; `status`, `update`, `export` et `import` s'utilisent dans le terminal ou un cron.
- **Sources des chiffres :** cours automatiques par ISIN sur des sites publics ; pour le reste, saisie à la main d'après les relevés des établissements.
- **Rythme :** actualisation des cours, relevés périodiques, bilan par année civile, révision du barème fiscal quand l'année change.
- **Téléphone :** export chiffré fait sur l'ordinateur, puis ouvert dans la version mobile. Sur Mac, l'export peut être automatique.
- **Pages :** Mon patrimoine (Ensemble, Comptes, Performance, Bilan annuel, Immobilier), Stratégie et avenir (Allocation, Repères, Projection, Calendrier, Fiscalité), Données à tenir à jour (Relevés et cours, Versements récurrents).

Le détail des fonctions et des règles de calcul est dans [README.md](README.md), qui fait référence.

## Capabilities and Constraints

**Contraintes durables :**
- Aucune dépendance : bibliothèque standard de Python (3.8+), HTML, CSS et JS sans bibliothèque ni étape de compilation.
- `cairn.py` contient le serveur et les calculs, `index.html` le tableau de bord, `mobile/` la version mobile.
- Aucune donnée patrimoniale n'est envoyée. Seules sorties réseau : les requêtes de cours, de frais, d'indices et de taux (ISIN, symboles, devises, dates).
- Le serveur n'écoute que sur `127.0.0.1` et n'a pas d'authentification : il ne doit jamais être exposé sur un réseau.
- La version mobile est en lecture seule et ne recalcule rien : elle affiche les chiffres du jour de l'export. Ses requêtes vers d'autres sites sont interdites par sa politique de sécurité.
- Aucune donnée personnelle dans le dépôt.

**Confiance dans les données :**
- Une valeur estimée, ancienne, manquante ou à vérifier est signalée comme telle.
- Les opérations peuvent être annulées, dans les limites décrites dans le README, et un aperçu précède l'enregistrement d'un mouvement, d'un revenu ou d'un cours.

**Vocabulaire :**
- « valeur enregistrée » dans l'interface, et non « photo » ;
- « versé », « plus-value », « net d'impôts », « relevé », « à traiter », « repères », « enveloppe », « support » ;
- pas de signe moins quand un mot dit déjà la baisse (« 15 € de pertes », « 200 € retirés ») ; sans ce mot, le signe reste (« −1 615 € »).

**Reporté, à ne pas proposer :** épargne salariale, arbitrages, classe crypto et or, seuil « cours ancien » propre aux fonds hebdomadaires, export `.ics` du calendrier.

## Brand Commitments

- **Nom :** Cairn.
- **Métaphore :** le patrimoine empilé pierre par pierre. Un galet représente une part du patrimoine.
- **Voix :** français simple, tutoiement, phrases courtes et factuelles.
- **Logo et icônes :** `docs/marque/` (logo et symbole en versions claire, sombre et monochrome, nom, icônes).
- **Textes de présentation existants :** `docs/marque/reseaux/textes.md`.

## Evidence on Hand

- **Base d'exemple :** `examples/exemple.json`, à utiliser pour toute démonstration ou capture.
- **Captures :** `docs/apercu-*.png`, `docs/panneau-*.png`, faites sur des données fictives.
- **Galets :** `mobile/galets/`.
- **Sources fiscales :** citées dans le guide de la page Fiscalité, vérifiées en décembre 2026.
- **Absents, à ne pas inventer :** témoignages, nombre d'utilisateurs, articles de presse, comparaisons chiffrées avec d'autres produits.

## Product Principles

1. **Les données restent chez l'utilisateur.** Une fonction qui demanderait d'envoyer son patrimoine ou ses identifiants n'a pas sa place dans Cairn.
2. **Estimer, jamais conseiller.** Les hypothèses et les limites sont affichées à côté des résultats ; les repères sont des règles courantes, pas des recommandations de placement.
3. **La réponse d'abord, l'explication à portée.** L'état du patrimoine se lit en quelques secondes ; le calcul et les termes se comprennent sans quitter Cairn.
4. **Un signalement mène à l'action.** Ce qui demande une intervention dit pourquoi et conduit là où la faire.
5. **Rester simple à faire tourner.** Pas de dépendance, pas de compte, des données lisibles et exportables.

## Accessibility & Inclusion

Norme visée : **WCAG 2.2 niveau AA**, pour le tableau de bord et la version mobile. C'est un objectif, pas une conformité constatée : aucun audit n'est consigné dans le dépôt.

- Contraste suffisant en thème clair et en thème sombre.
- Toutes les actions accessibles au clavier, avec un focus visible.
- Graphiques et cairns compréhensibles avec un lecteur d'écran.
- Aucune information portée par la couleur seule, en particulier pour les gains et les pertes : un signe ou un mot dit toujours le sens.
- Préférences du système respectées : mouvement, transparence et contraste.
