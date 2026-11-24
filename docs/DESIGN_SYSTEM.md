# Design system — Web Capture

Source d'inspiration : captures du shot Dribbble « Acti — Modern SaaS App
Settings Dashboard » déposées par l'utilisateur dans `docs/design_ref/`
(4 écrans : Settings, My Acts, Clips, Dictation). Les valeurs ci-dessous sont
**estimées visuellement** à partir de ces captures (aucun fichier source du
design n'est disponible). Ce document est la référence unique pour
l'application Tkinter, le plugin Figma et le pack Web_Map.

## Principes
- Neutre et quasi monochrome : le contenu (captures, carte) porte la couleur.
- Noir « encre » pour l'action principale, violet réservé aux petites
  pastilles d'information (marque), couleurs sémantiques seulement pour les
  statuts — jamais la couleur seule (toujours un libellé texte).
- Beaucoup d'air, bordures fines, ombres presque invisibles.

## Couleurs
| Jeton | Valeur | Usage |
|---|---|---|
| `canvas` | `#F5F5F6` | fond de fenêtre / zone de carte |
| `sidebar` | `#FAFAFA` | barre latérale |
| `surface` | `#FFFFFF` | contenu, cartes, champs |
| `surface_muted` | `#F5F5F5` | pastilles, boutons d'action de carte, en-tête de tableau |
| `border` | `#E9EAEB` | bordures de cartes, séparateurs |
| `border_strong` | `#D5D7DA` | champs, boutons secondaires |
| `ink` | `#0A0D12` | texte principal, bouton principal, interrupteurs actifs |
| `text_secondary` | `#535862` | sous-titres, descriptions |
| `text_tertiary` | `#717680` | libellés de section, métadonnées |
| `accent` | `#7F56D9` | texte des pastilles de marque, focus |
| `accent_soft` | `#F4F3FF` / bordure `#D9D6FE` | fond des pastilles de marque |
| `success` | `#067647` sur `#ECFDF3` | Capturée |
| `warning` | `#B54708` sur `#FFFAEB` | Capture dégradée, limite atteinte |
| `danger` | `#B42318` sur `#FEF3F2` | Erreur, échec de capture |
| `info` | `#175CD3` sur `#EFF8FF` | Analysée seulement, ressource |
| `neutral_status` | `#414651` sur `#F5F5F5` | Bloquée par robots, destination externe |
| `dot_ok` | `#17B26A` | pastille « ● Prêt » |

Couleurs de branche de la carte : conserver `site_map.PALETTE`, utilisées
seulement en liseré fin (haut de carte) et sur la mini-carte.

## Typographie
Police système macOS (`.AppleSystemUIFont`, repli `Helvetica Neue`) ;
`Menlo` pour la console et les URL longues dans les journaux.

Échelle unique, en **pixels**, pour l'application, le pack Web_Map et le
plugin Figma (révisée le 2026-11-19 : les tailles précédentes s'affichaient
trop grandes dans Tk, qui multiplie les tailles en points par ~1,33 sur macOS ;
l'application passe désormais des tailles négatives = pixels).

| Rôle | Taille / graisse |
|---|---|
| Titre de page | 20 / semibold |
| Chiffre de statistique | 22 / semibold |
| Titre de section, titre de carte | 14 / semibold |
| Corps, description, sous-titre | 13 / regular (`text_secondary` pour les descriptions) |
| Libellé de section latérale, métadonnée, pastille, console | 11 |

## Formes et espacements
- Espacements : 4, 8, 12, 16, 24, 32.
- Rayons : cartes 12, boutons et champs 8, pastilles 6, pastilles « pilule » complètes.
- Ombre : `0 1px 2px rgba(10,13,18,0.05)` (élément actif de la barre latérale, cartes).
- Bordure : 1 px `border`.

## Structure de l'écran
1. **Barre latérale** (≈ 260 px, `sidebar`, bordure droite) :
   logo + « Web Capture » + badge de version ; bouton de repli ;
   sections libellées :
   - *Exploration* : Configurer, Cartographie (statut à droite : « ● En cours » / « Prêt »), Pages, Diagnostics (compteur) ;
   - *Résultats* : Galerie, Exporter ;
   - *Projets récents* : explorations récentes (domaine + date), « + Ouvrir une exploration… » ;
   - *Aide* : Documentation ↗.
   En bas : carte du projet courant (pastille avec initiales du domaine, domaine, dossier, menu ⋮).
   Élément actif : fond `surface`, bordure `border`, ombre, rayon 8.
2. **Barre de fil d'Ariane** (hauteur ≈ 56, bordure basse) : ⌂ › Web Capture › domaine › page.
3. **En-tête de page** : titre + sous-titre à gauche ; à droite, champ de recherche avec indication `⌘F`, bouton secondaire « Ouvrir le projet ▾ », bouton principal noir (« Analyser », « Lancer les captures »… selon l'étape).
4. **Contenu** selon la page :
   - Configurer : lignes de réglages « libellé + description | contrôle » séparées par des filets (URL, dossier, profil desktop/mobile en contrôle segmenté, limites, sitemap, robots, nouvelles tentatives, capture dégradée…) ;
   - Cartographie : cartes de statistiques en haut (pages découvertes, captures, erreurs, exclusions — avec pastille de tendance), carte du site dans une grande carte blanche, inspecteur à droite ;
   - Pages / Diagnostics : onglets segmentés avec compteurs (Tout, Réussies, Erreurs, Bloquées, Ressources, Externes), tri, tableau à lignes riches (icône ronde, titre + URL, pastille de statut, niveau, actions) ;
   - Exporter : cartes d'action (Web_Map, Figma) avec guide en étapes numérotées.
5. **Console** repliable en bas, discrète.

## Composants
- Bouton principal : fond `ink`, texte blanc, rayon 8, icône à gauche.
- Bouton secondaire : fond `surface`, bordure `border_strong`, texte `ink`.
- Bouton d'action de carte : fond `surface_muted`, icône au-dessus du libellé.
- Contrôle segmenté : conteneur `surface_muted` rayon 8 ; segment actif `surface` + ombre ; compteur en petite pastille.
- Interrupteur (forme iOS, noir/gris) : canvas 48 × 30 (marge 2 px, rien n’est rogné), piste 44 × 26 en pilule `ink` `#0A0D12` (actif) / `#E9E9EA` bordée de `#DCDCE0` (inactif), pastille blanche de 22 px (marge 2 px) avec ombre douce et liseré ; glissement animé ≈ 120–200 ms.
- Barre de défilement (`ThinScrollbar`) : 10 px, sans flèches, piste transparente, curseur en pilule `#C7C7CC` (survol `#A9A9AF`, glissement `#8E8E93`), marge 2 px ; vide quand tout le contenu est visible.
- Pastille de statut : texte + point ou glyphe, couleurs sémantiques ci-dessus.
- Touche de raccourci : fond `surface`, bordure `border_strong`, rayon 6, 12 px.
- Icônes : traits fins 1,5 px, 16–20 px, couleur `text_secondary` (SVG dessinés pour le projet, pas de police d'icônes externe).

## Accessibilité
Contraste texte ≥ 4,5:1 ; statut jamais transmis par la couleur seule ;
navigation clavier (Tab, Entrée, Échap, ⌘F pour la recherche).
