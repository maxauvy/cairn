---
name: Cairn
description: Le patrimoine empilé pierre par pierre, dans une lumière minérale et calme.
colors:
  vert-cairn: "#2D6A5C"
  vert-cairn-sombre: "#74BAA6"
  sur-vert: "#FFFFFF"
  sur-vert-sombre: "#0F1A17"
  ocre-sommet: "#C98A35"
  brume: "#E8ECE7"
  brume-sombre: "#101819"
  craie: "#F9FBF8"
  craie-sombre: "#1A2525"
  pastille: "#FCFDFB"
  pastille-sombre: "#4A605C"
  encre: "#1B2624"
  encre-sombre: "#E6ECE8"
  lichen: "#45554F"
  lichen-sombre: "#B4C2BE"
  repere: "#93A09A"
  repere-sombre: "#7F8E8A"
  filet: "rgba(69,85,79,.2)"
  filet-sombre: "rgba(180,194,190,.2)"
  creux: "rgba(46,72,64,.1)"
  creux-sombre: "rgba(0,0,0,.3)"
  verre: "rgba(250,252,249,.7)"
  verre-sombre: "rgba(30,44,43,.76)"
  gain: "#226540"
  gain-sombre: "#74C897"
  perte: "#993621"
  perte-sombre: "#F0917A"
  attention: "#74490A"
  attention-sombre: "#E6B95F"
  attention-fond: "#EFDDB6"
  attention-fond-sombre: "#3D3420"
  galet-sauge: "#5E8577"
  galet-sable: "#A08860"
  galet-ardoise: "#6E7F92"
  galet-argile: "#97705F"
  galet-bruyere: "#7C7783"
  galet-gravier: "#8A8A7F"
typography:
  display:
    fontFamily: "Geologica, -apple-system, BlinkMacSystemFont, 'Segoe UI', system-ui, Roboto, sans-serif"
    fontSize: "clamp(52px, 7.6vw, 98px)"
    fontWeight: 500
    lineHeight: 1.05
    letterSpacing: "-0.045em"
  headline:
    fontFamily: "Geologica, -apple-system, BlinkMacSystemFont, 'Segoe UI', system-ui, Roboto, sans-serif"
    fontSize: "38px"
    fontWeight: 500
    lineHeight: 1.1
    letterSpacing: "-0.03em"
  section:
    fontFamily: "Geologica, -apple-system, BlinkMacSystemFont, 'Segoe UI', system-ui, Roboto, sans-serif"
    fontSize: "28px"
    fontWeight: 500
    lineHeight: 1.25
    letterSpacing: "-0.02em"
  title:
    fontFamily: "Geologica, -apple-system, BlinkMacSystemFont, 'Segoe UI', system-ui, Roboto, sans-serif"
    fontSize: "20px"
    fontWeight: 500
    lineHeight: 1.25
    letterSpacing: "-0.01em"
  body:
    fontFamily: "Geologica, -apple-system, BlinkMacSystemFont, 'Segoe UI', system-ui, Roboto, sans-serif"
    fontSize: "15.5px"
    fontWeight: 400
    lineHeight: 1.5
  label:
    fontFamily: "Geologica, -apple-system, BlinkMacSystemFont, 'Segoe UI', system-ui, Roboto, sans-serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: 1.4
rounded:
  s: "12px"
  nav: "14px"
  m: "20px"
  carte: "24px"
  l: "28px"
  panneau: "36px"
  capsule: "999px"
spacing:
  marge-page: "32px"
  marge-page-etroite: "16px"
  marge-mobile: "20px"
components:
  button-primary:
    backgroundColor: "{colors.vert-cairn}"
    textColor: "{colors.sur-vert}"
    typography: "{typography.body}"
    rounded: "{rounded.capsule}"
    padding: "0 20px"
    height: "44px"
  button-secondary:
    backgroundColor: "{colors.pastille}"
    textColor: "{colors.encre}"
    rounded: "{rounded.capsule}"
    padding: "9px 16px"
    height: "40px"
  button-quiet:
    textColor: "{colors.lichen}"
    rounded: "{rounded.capsule}"
    padding: "9px 16px"
    height: "40px"
  button-icon:
    textColor: "{colors.lichen}"
    rounded: "{rounded.capsule}"
    size: "44px"
  segmented:
    backgroundColor: "{colors.creux}"
    textColor: "{colors.encre}"
    rounded: "{rounded.capsule}"
    padding: "4px"
  segmented-selected:
    backgroundColor: "{colors.pastille}"
    textColor: "{colors.encre}"
    rounded: "{rounded.capsule}"
    padding: "0 16px"
    height: "38px"
  nav-item:
    textColor: "{colors.encre}"
    rounded: "{rounded.nav}"
    padding: "0 14px"
    height: "40px"
  nav-item-selected:
    backgroundColor: "{colors.pastille}"
    textColor: "{colors.encre}"
    rounded: "{rounded.nav}"
  input:
    backgroundColor: "{colors.craie}"
    textColor: "{colors.encre}"
    rounded: "{rounded.s}"
    padding: "7px 9px"
  tag:
    backgroundColor: "{colors.creux}"
    textColor: "{colors.lichen}"
    rounded: "{rounded.capsule}"
    padding: "1px 8px"
  tag-attention:
    backgroundColor: "{colors.attention-fond}"
    textColor: "{colors.attention}"
    rounded: "{rounded.capsule}"
    padding: "1px 8px"
  card-glass:
    backgroundColor: "{colors.verre}"
    textColor: "{colors.encre}"
    rounded: "{rounded.panneau}"
    padding: "28px 32px 14px"
  dialog:
    backgroundColor: "{colors.craie}"
    textColor: "{colors.encre}"
    rounded: "{rounded.l}"
    padding: "24px"
---

# Design System: Cairn

## Overview

**Creative North Star: "Le cairn dans la lumière"**

Des pierres réelles, posées l'une sur l'autre, sur un fond minéral éclairé d'en haut à gauche. Cette image commande tout le reste : le patrimoine est un objet que l'on regarde avant d'être une série de chiffres, et chaque galet représente une part réelle du patrimoine. La scène principale n'a pas de cadre : le grand chiffre et le cairn sont posés directement sur le fond.

Le caractère est calme, minéral et précis. Beaucoup d'air autour d'un grand chiffre, puis des listes nettes, séparées par de simples filets. Trois matières suffisent à dire ce que fait chaque élément : le verre flotte, le creux se remplit, la pastille est choisie. Le relief reste doux et vient toujours de la même lumière.

Le tableau de bord (`index.html`) et la version mobile (`mobile/`) partagent ce système ; les écarts voulus sont signalés plus bas. Cairn refuse deux esthétiques : la plateforme de trading (fond noir, chiffres qui clignotent, rouge et vert partout, urgence) et le jeu à récompenses (badges, confettis, séries, félicitations pour avoir épargné).

**Key Characteristics:**
- Un grand chiffre par page de synthèse, sans cadre autour.
- Des galets photoréalistes, seules images matricielles de l'interface.
- Un fond de brume traversé de trois halos : blanc, vert d'eau, sable.
- Une seule police, Geologica, avec des chiffres de largeur égale.
- Un seul accent, le vert du cairn.
- Des thèmes clair et sombre de même valeur, choisis par le système.

## Colors

Une palette de paysage, peu saturée : brume, craie, lichen et pierre, avec un vert profond pour agir. Chaque jeton a une variante `-sombre`, appliquée par `prefers-color-scheme`.

### Primary
- **Vert cairn** (#2D6A5C ; sombre #74BAA6) : actions principales, courbe du patrimoine, jauges, focus et titres des groupes du menu. Les boutons et les jauges du calendrier utilisent sa version éclairée, un dégradé vertical (#38796A vers #265C4F ; sombre #8CCDBA vers #5FA692). Le texte posé dessus est blanc en clair, presque noir en sombre (#0F1A17).

### Secondary
- **Ocre du sommet** (#C98A35) : la pierre du haut dans le logo, et rien d'autre dans l'interface.

### Tertiary
Les teintes des galets, pour les jauges et les courbes qui prolongent le cairn. Dans l'ordre des images `galet-0` à `galet-5` :
- **Sauge** (#5E8577), **Sable** (#A08860), **Ardoise** (#6E7F92), **Argile** (#97705F), **Bruyère** (#7C7783), **Gravier** (#8A8A7F).
- Dans les comparaisons, le Livret A est en Sable et l'ETF Monde en Ardoise.
- La version mobile a des valeurs très proches pour trois d'entre elles (#5F7A70, #73848F, #9B9B90) et une palette plus vive, `--s0` à `--s5`, réservée à la répartition par enveloppe dans le temps.

### Neutral
- **Brume** (#E8ECE7 ; sombre #101819) : le fond de page, sous les trois halos.
- **Craie** (#F9FBF8 ; sombre #1A2525) : champs, dialogues et panneau latéral, toujours opaques.
- **Pastille** (#FCFDFB ; sombre #4A605C) : élément choisi et bouton secondaire. En sombre, le texte secondaire et les couleurs de sens s'y éclaircissent (#D3DDDA, #A9E6C1, #FFCDC0, #F4D48F) pour garder 4,5:1.
- **Encre** (#1B2624 ; sombre #E6ECE8) : texte et chiffres.
- **Lichen** (#45554F ; sombre #B4C2BE) : texte secondaire, légendes, icônes au repos.
- **Repère** (#93A09A ; sombre #7F8E8A) : part restant à rembourser. Jamais pour du texte.
- **Filet** (encre verte à 20 %) : séparations de 1px.

### Sens
- **Gain** (#226540 ; sombre #74C897) et **Perte** (#993621 ; sombre #F0917A) : variations d'argent, et au plus une urgence ou une erreur pour la seconde.
- **Attention** (#74490A sur #EFDDB6 ; sombre #E6B95F sur #3D3420) : donnée ancienne, échéance proche, point à traiter.

### Named Rules
**The Accent Unique Rule.** Le vert cairn est le seul accent d'action. Une nouvelle couleur vive n'entre pas dans l'interface : une donnée à distinguer prend une teinte de galet.

**The Signe Rule.** Une variation ne se lit jamais par sa seule couleur. Elle porte un signe (+1 200 €, −1 615 €) ou un mot qui dit le sens (15 € de pertes, 200 € retirés), jamais les deux pour une baisse.

**The Texte Lisible Rule.** Encre, Lichen, Vert cairn, Gain, Perte et Attention dépassent 4,5:1 sur Brume et sur Craie, dans les deux thèmes. Le plus juste est le Vert cairn sur Brume, à 5,3:1. Tout nouveau couple de texte respecte ce seuil.

## Typography

**Display / Body / Label Font:** Geologica (repli : -apple-system, BlinkMacSystemFont, Segoe UI, system-ui, Roboto, sans-serif)

**Character:** Une seule police, ronde et stable comme les galets, servie localement en graisses 400 à 600. La hiérarchie vient de la taille et de la couleur, rarement de la graisse. Le tableau de bord utilise partout des chiffres de largeur égale (`tabular-nums`).

### Hierarchy
- **Display** (500, clamp(52px, 7.6vw, 98px), 1.05, -0.045em) : le patrimoine, sur l'Ensemble. Versions réduites : clamp(46px, 6.4vw, 84px) dans Projection, clamp(38px, 5vw, 64px) pour la retraite, clamp(38px, 4.4vw, 54px) dans la fiche d'un compte, 50px sur mobile.
- **Headline** (500, 38px, 1.1, -0.03em) : le titre de chaque page ; 34px sur mobile.
- **Section** (500, 28px, 1.25, -0.02em) : les parties d'une page.
- **Title** (500, 20px, 1.25, -0.01em) : titres de panneau et de dialogue ; 17px pour un sous-titre de liste.
- **Chiffre secondaire** (500, 25px, 1.3, -0.02em) : Versé, Net d'impôts et les autres statistiques.
- **Body** (400, 15.5px, 1.5) : texte des pages, 72 à 80 caractères par ligne au plus. La base héritée du document est à 14px.
- **Label** (400, 14px, 1.4) : légendes et précisions sous un chiffre, en Lichen. Des réglages et des notes descendent à 12,5px.

### Named Rules
**The Grand Chiffre Rule.** Une page de synthèse a un seul très grand chiffre. Les autres ne dépassent pas 25px, hors total de panneau.

**The Casse Simple Rule.** Titres, boutons et étiquettes s'écrivent en minuscules avec une majuscule initiale. Pas de capitales espacées.

## Layout

Le contenu tient dans une colonne de 1240px au plus, avec 32px de marge de page (16px sous 860px). Au-dessus de 1180px, un menu fixe de 264px occupe la gauche ; en dessous, il devient une barre en capsule qui défile horizontalement. Seuls les grands graphiques sortent de la colonne, d'un bord à l'autre de la fenêtre.

- **Scène d'ouverture :** deux colonnes 5/6, le chiffre à gauche et le cairn à droite, 64px entre elles ; une seule colonne sous 860px.
- **Liste et fiche :** deux colonnes 5/6, 36px entre elles, la liste restant visible au défilement ; une seule colonne sous 920px.
- **Rythme :** 56 à 64px avant une nouvelle partie, 24 à 34px entre deux groupes, 12 à 16px dans une ligne.
- **Densité :** des lignes de 52 à 80px, séparées par un filet, sans cadre.
- **Seuils :** 1180, 1000, 920, 860, 560 et 480px. Le menu se resserre aussi quand la fenêtre fait moins de 950 puis 730px de haut.
- **Mobile :** une colonne de 560px au plus, 20px de marge, une barre d'onglets flottante de 70px en bas.

### Named Rules
**The Filet Rule.** Dans une page, les éléments d'une même liste sont séparés par un filet de 1px, pas enfermés chacun dans une carte.

## Elevation & Depth

La profondeur dit la fonction. Trois matières, éclairées d'en haut, forment un relief doux ; les ombres sont teintées de vert sombre, jamais d'un noir neutre en thème clair. Les galets portent leur propre ombre, et le cairn repose sur une ombre de sol.

### Shadow Vocabulary
- **Verre** (`inset 0 1px 0 rgba(255,255,255,.95), 0 12px 32px rgba(34,58,50,.16), 0 2px 6px rgba(34,58,50,.08)`) : la barre de navigation étroite et la fiche d'un compte.
- **Pastille** (`0 3px 10px rgba(34,58,50,.2), inset 0 1px 0 #fff`) : bouton secondaire, élément choisi, panneau « À traiter ».
- **Creux** (`inset 0 1px 3px rgba(34,58,50,.2), inset 0 -1px 0 rgba(255,255,255,.7)`) : sélecteurs et jauges.
- **Posé** (`0 1px 2px rgba(34,58,50,.06), 0 8px 24px rgba(34,58,50,.07)`) : filtres et recherche ; aucune ombre en thème sombre.
- **Dialogue** (`0 24px 60px rgba(10,20,20,.28)`) : au-dessus d'un voile sombre, flouté de 2px.
- **Galet** (`drop-shadow(0 3px 3px rgba(14,30,26,.3))`) : suit le contour de la pierre.

Le verre du tableau de bord est une simple transparence, sans flou. Sur mobile, il floute ce qui passe dessous (`blur(22px) saturate(1.7)`). Dans les deux cas, il devient opaque si le système demande moins de transparence ou plus de contraste.

### Named Rules
**The Trois Matières Rule.** Le verre flotte, le creux se remplit, la pastille est choisie. Un élément qui ne fait rien de cela reste à plat sur le fond.

**The Lumière Unique Rule.** La lumière vient d'en haut à gauche pour les galets et le fond, d'en haut pour les commandes : reflet sur le bord supérieur, ombre en dessous.

## Shapes

Des formes usées par l'eau : pas d'angle vif sur ce qui se touche. Les commandes sont des capsules (999px), les lignes du menu sont arrondies à 14px et les champs à 12px. Les surfaces s'arrondissent avec leur taille : 20px pour un encart, 24px pour « À traiter », 28px pour un dialogue, 36px pour une fiche. Les jauges ont des extrémités rondes. Le panneau latéral, collé au bord de la fenêtre, reste droit.

Les icônes sont au trait (1.9px, extrémités rondes, grille de 24), dans la couleur du texte voisin.

### Named Rules
**The Pierre Fidèle Rule.** Dans un cairn, la surface d'un galet est proportionnelle au montant qu'il représente. Ailleurs, un galet de taille fixe peut servir de repère. Une classe d'actifs garde la même pierre d'une page à l'autre.

## Components

### Buttons
Des galets plats que l'on presse : en capsule, avec un léger reflet en haut.
- **Principal :** dégradé vert cairn, graisse 500, une seule fois par zone. Au survol, il s'éclaircit de 8 %.
- **Secondaire :** pastille claire et texte encre ; au survol, un filet apparaît.
- **Discret :** texte lichen sans fond (« Plus tard ») ; encre au survol.
- **Icône :** cercle de 44px, lichen ; fond creux et encre au survol.
- **Taille :** 40px de haut, 44 à 48px pour les actions principales, 56px sur mobile.
- **États :** focus par un contour vert de 2px décalé de 2px ; désactivé à 55 % d'opacité.

### Segmented Control
Un creux en capsule où glisse une pastille. Pour changer de vue sans changer de page (Classes, Enveloppes, Disponibilité). Options de 38px, 44px sous le cairn. Elle défile horizontalement si la place manque.

### Chips and Tags
- **Étiquette :** capsule sur fond creux, texte lichen (« manuel »). Version attention pour ce qui demande un contrôle.
- **Filtre :** capsule craie de 40px ; choisi, il s'inverse en encre sur brume.

### Cards / Containers
Peu de cartes, et jamais identiques en série.
- **Fiche :** verre, 36px d'arrondi, 28px 32px de marge intérieure. Le détail d'un élément choisi dans une liste.
- **À traiter :** verre et ombre de pastille, 24px d'arrondi. Chaque ligne dit quoi, pourquoi, et finit par le bouton qui y mène.
- **Encart d'attention :** fond attention, 20px d'arrondi.

### Inputs / Fields
- **Style :** fond craie, filet de 1px, 12px d'arrondi, montants alignés à droite.
- **Focus :** bord vert et halo de 3px à 22 %.
- **Erreur :** bord perte, avec un message à côté.
- **Interrupteur :** 44 × 26px, vert quand il est actif.

### Navigation
- **Large :** menu fixe à gauche, trois groupes titrés en vert, lignes de 40px avec icône. La page courante est une pastille.
- **Étroit :** capsule de verre défilante, estompée au bord où il reste des pages.
- **Mobile :** quatre onglets dans une capsule de verre flottante ; la pastille glisse d'un onglet à l'autre.

### Le cairn (signature)
Une pile de galets photoréalistes (`mobile/galets/`), de la plus grande part en bas à la plus petite en haut, avec nom, montant et pourcentage alignés à droite. Chaque pierre est un bouton : la choisir estompe les autres à 42 % et nomme les comptes qui la composent. Il revient en petit pour comparer la répartition actuelle à la cible, et se monte pierre par pierre pendant l'actualisation des cours.

### Jauges
Un creux de 13px (calendrier) ou 22px (allocation) qui se remplit. Dans le calendrier, le galet du compte est posé à l'endroit atteint. Dans l'allocation, un trait encre de 3px marque la cible.

### Graphiques
- **Patrimoine :** trait plein vert. Les galets marquent les dates à venir.
- **Estimation et projection :** pointillés, toujours nommés en légende.
- **Incertitude :** bande verte transparente.
- **Axes :** filets horizontaux et étiquettes lichen ; pas de grille verticale.

### Mouvement
Bref et utile : 150 à 240ms pour un changement d'état ou l'ouverture d'un panneau. Seul le galet qui se pose rebondit à peine (450ms, `cubic-bezier(.3,1.3,.6,1)`), comme la pastille des onglets mobiles (280ms). Tout s'arrête si le système demande moins de mouvement.

## Do's and Don'ts

### Do:
- **Do** poser la scène principale directement sur le fond, sans carte autour du grand chiffre ni du cairn.
- **Do** utiliser les jetons CSS existants (`--acc`, `--glass`, `--dent`, `--psh`) pour qu'un élément suive les deux thèmes.
- **Do** accompagner chaque variation d'un signe ou d'un mot, en plus de la couleur.
- **Do** tracer en pointillés ce qui est estimé ou projeté, et le dire en légende.
- **Do** garder la même pierre pour la même classe d'actifs, sur toutes les pages.
- **Do** garder au moins 44px de haut pour une nouvelle commande tactile.
- **Do** vérifier chaque écran en clair, en sombre et à 390px de large.

### Don't:
- **Don't** imiter une plateforme de trading : pas de chiffres qui clignotent, pas de rouge et vert partout, pas d'urgence mise en scène.
- **Don't** récompenser l'épargne : pas de badges, de confettis, de séries ni de félicitations.
- **Don't** ajouter une deuxième police ou des capitales espacées.
- **Don't** utiliser l'ocre du sommet (#C98A35) hors du logo.
- **Don't** écrire un signe moins devant un montant déjà qualifié de perte ou de retrait.
- **Don't** empiler du verre sur du verre, ni ajouter une ombre hors du vocabulaire ci-dessus.
- **Don't** semer des galets décoratifs dans les pages : une pierre représente un montant, une classe, un compte, une date ou un avancement. Seul l'écran d'accueil de la version mobile fait exception.
