# Contrat paquet Web Capture -> plugin Figma

Producteur : `figma_bundle.py` (`create_figma_bundle`, `validate_bundle`).
Consommateur : `figma_plugin/` (`code.js`, `ui.html`, `manifest.json`).

**Etat de test : verifie contre un simulateur (`tests/figma_harness.mjs`,
faux objet `figma`), NON teste dans Figma reel.** Le simulateur ne prouve
ni le rendu, ni les connecteurs attaches, ni la disponibilite des polices.

## Versions et compatibilite

- `schema` (entier) : version du paquet. Actuellement `1`.
- `graph_schema` (entier, optionnel) : version du graphe. Actuellement `1`.
- Evolution : les ajouts de champs restent en `schema: 1` (le plugin ignore
  les champs inconnus). Un changement incompatible passera a `schema: 2` ; le
  plugin devra alors accepter `[1, 2]`.
- Le plugin refuse tout `schema` / `graph_schema` inconnu avec un message
  clair (« Version de paquet non prise en charge : schema N... »), sans rien
  creer dans le document.

## Fichiers d'un export

Dossier unique `figma/<AAAAMMJJ_HHMMSS>_<8 hex>/` (= `export_id`) :

| Fichier | Role |
| --- | --- |
| `bundle.json` | Architecture legere (index 1) : cartes, aretes, apercus JPEG |
| `details_001.json`... | Lots de planches detaillees (mode detaille), <= 40 Mio |
| `export_manifest.json` | Liste des lots, ordre d'import, compatibilite |
| `architecture.svg` | Vue statique (aretes `tree` seulement) |
| `IMPORT_FIGMA.txt` | Instructions et resultat de `validate_bundle` |

Les captures PNG originales ne sont jamais modifiees ni copiees : les tuiles
sont recalculees en memoire et ecrites directement dans les lots.

## Champs d'un paquet

```
schema: 1, graph_schema: 1
export_id: str      unique par export (nom du dossier)
site_id:   str      STABLE pour un meme site (sha1 de l'URL racine masquee)
bundle_id: {index, total, kind: "architecture"|"details"}   # additif
pages: [ {id, title, url, depth, width, height, map_x, map_y,
          sheet_x, tiles:[{x, y, width, height, base64}]} ]
graph: {schema, root, width, height, card_width, card_height,
        nodes:[{id, url, title, status, depth, x, y, color,
                preview_base64?, links?:{in, out, menu_in, menu_out}, ...}],
        edges:[{source, target, kind: "tree"|"cross", observed}],
        metadata}
export_info: {mode, previews, links?, details?, original_screenshots_modified}
  links: {tree, cross_total, cross_menu, cross_included, cross_omitted}

```

- `graph.nodes[].id` est l'identifiant stable d'une carte (URL canonique
  masquee ; suffixe `#<sha1:8>` si le masquage fusionnerait deux URL).
- Liens (champs additifs, schema reste 1) : `graph.edges` = TOUTES les aretes
  `tree` + les liens `cross` hors menu, plafonnes a
  `MAX_FIGMA_CROSS_EDGES = 1500` (priorite : liens observes, puis cibles les
  plus referencees, ordre stable). Les liens de menu (regle partagee
  `link_rules.py` : zones nav/header/footer, sinon cible liee depuis
  >= max(5, 30 % des pages)) ne sont JAMAIS dessines. Invariant :
  `cross_total = cross_menu + cross_included + cross_omitted`, et
  `len(graph.edges) = tree + cross_included`. `graph.nodes[].links` donne,
  sur le graphe complet, les liens entrants/sortants (`in`, `out`) et ceux de
  menu (`menu_in`, `menu_out`). `validate_bundle` refuse un paquet produit de
  plus de 5000 aretes ; le plugin rejette au-dela de 50000 (message invitant
  a regenerer le paquet).
- pluginData par carte : `relations` (<= 50 aretes dessinees),
  `relations_more` (nombre d'aretes au-dela), `link_counts` (JSON de
  `nodes[].links`, menu inclus).
- `pages[].id` = id du nœud correspondant. Une meme page peut apparaitre dans
  plusieurs lots avec des tuiles differentes. Cle de tuile = `page.id` + `x:y`.
- Un lot de details porte `graph.nodes = []` et `graph.edges = []` plus
  `width`/`height` (pour positionner les planches sous la carte).
- `bundle_id.total` est le nombre total de fichiers (architecture incluse).
- Secrets : `url`, `title`, `id`, `pages[].title/url` passent par
  `redact_text` ; les erreurs ne sont pas transmises.

## Limites (producteur ; non officielles de Figma)

| Limite | Valeur | Mesure |
| --- | --- | --- |
| Fichier | 150 Mio | octets du JSON final |
| Lot detaille | 40 Mio | base64 reel + marge |
| Apercus | 20 Mio | longueur base64 reelle |
| Tuiles (total) | 512 Mio | longueur base64 reelle |

Depassement des apercus ou des tuiles : omissions comptees dans
`export_info`, jamais d'erreur globale ; l'architecture est toujours
ecrite en premier. Une miniature illisible est comptee (`unavailable`).
Plugin : 5000 cartes, 50000 aretes, 5000 planches, 2000 tuiles/page,
titre 300 car., URL 2048 car., image 60 Mio base64.

## Regles du plugin

- Validation stricte ; elements invalides ignores et comptes (jamais
  d'exception) : aretes dont une extremite est inconnue, doublons, types.
- Seules les URL `http(s)://` sans identifiants sont cliquables ;
  `javascript:`, `data:`, `file:` restent du texte inerte.
- Import idempotent : le conteneur est retrouve par `pluginData`
  (`wc_export_id`, `wc_site_id`). Choix explicite dans l'UI :
  - « Mettre a jour l'import existant » : cartes retrouvees par id de nœud,
    tuiles par cle ; rien n'est supprime ; un titre/URL/statut modifie
    a la main dans Figma est CONSERVE (compare a la valeur importee) ;
    les positions deplacees sont conservees.
  - « Creer une nouvelle version » : nouveau conteneur.
  Les fichiers d'indice > 1 rejoignent toujours le conteneur de leur
  `export_id`. Ordre d'import libre ; plusieurs fichiers selectionnables.
- Lots : un fichier a la fois, progression affichee, base64 libere apres
  usage (images traitees une a une).
- Aretes `tree` (trait plein) ET `cross` (pointilles) sont dessinees.
  Si `figma.createConnector()` existe, des connecteurs attaches aux cartes
  sont crees (ils suivent les cartes deplacees). Sinon (cas probable dans
  Figma Design : l'API est documentee pour FigJam) repli sur des vecteurs
  STATIQUES qui ne suivent PAS les cartes deplacees. Non verifie dans
  Figma reel.
- Cartes 260x184 : apercu 236x118 en mode FIT (pas de rognage), titre et URL
  a largeur fixe avec ellipsis, textes editables, URL en hyperlien, couleur
  de branche en bandeau, statut lisible.

## Installation du plugin (manuelle)

Figma n'importe rien automatiquement. Figma desktop > Plugins >
Development > Import plugin from manifest... > `figma_plugin/manifest.json`.
Le champ `id` du manifeste est un placeholder a remplacer par un id genere
par Figma.

## Pont local (import automatique)

Producteur : `figma_bridge.py` (`FigmaBridge`, `BRIDGE_PORTS`,
`BridgeUnavailable`). Consommateur : `figma_plugin/ui.html`.

Figma ne permet PAS de lancer un plugin depuis l'exterieur. Au clic
« Ouvrir le projet > Figma », l'app prepare le paquet, ouvre Figma et sert
le paquet sur localhost ; l'utilisateur lance lui-meme le plugin
(Cmd+Option+P ou Plugins > Development > Web Capture), qui sonde les ports
et importe seul. Sans pont : choix de fichier inchange.

- Ports `47815`, `47816`, `47817` (premier libre) ; liaison `127.0.0.1` et
  `::1` si possible (jamais `0.0.0.0`).
- `GET /session` -> `{schema:1, site, pages, files:[{name, bytes}],
  expires_in}` ; `GET /files/<name>` pour `bundle.json` et `details_NNN.json`
  uniquement (liste blanche, comparaison exacte du nom : pas de traversee) ;
  tout le reste 404 ; autres methodes 405 (`GET`/`OPTIONS` seulement).
- En-tete `Host` controle (localhost, 127.0.0.1, [::1] + port) contre le DNS
  rebinding : 400/403 sinon. `Origin` accepte : absent, `null` (iframe du
  plugin), `https://www.figma.com`, `https://figma.com`, sinon 403. CORS :
  l'origine acceptee est renvoyee ; ni cookie ni credentials.
- Arret automatique 5 s apres que tous les fichiers ont ete servis une fois,
  ou au delai (300 s par defaut). Fichiers lus en flux (blocs de 64 Kio),
  max 200 Mio chacun. Journal sans chemin ni contenu.
- Plugin : `manifest.json` garde `allowedDomains: ["none"]` et declare
  `devAllowedDomains` (3 ports localhost) ; sonde sequentielle (800 ms par
  port), import en mode « update » (retrouve l'import du meme `site_id`,
  sinon cree), memes messages et memes controles (`schema === 1`, taille
  max) que l'import par fichier.

**Risque residuel** : l'iframe du plugin a l'origine `null` ; pendant la
fenetre d'exposition, une autre page locale a origine `null` (iframe sandbox,
fichier local) peut lire le paquet. Aucun jeton n'est possible cote plugin
sans rallonger l'exposition ; on limite donc ports, fichiers, duree.

**Non verifie dans Figma reel** : forme exacte et effet de
`devAllowedDomains`, acces reseau d'un plugin charge via « Import plugin from
manifest », fetch depuis l'iframe vers `http://localhost`, resolution de
`localhost` en `::1`. Tests : `tests/test_figma_bridge.py` (serveur reel +
`ui.html` dans un vm Node avec faux DOM/`figma`).
