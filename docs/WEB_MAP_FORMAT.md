# Format de données du pack Web_Map (v2)

Pack : `index.html`, `assets/{app.js,app.css,data.js,links.js}`,
`assets/cards|previews|tiles/`, `Web_Map_<site>.xlsx` (si `include_excel`),
`LISEZMOI.txt`, `compression_report.txt`. Les PNG sources ne sont jamais modifiés.

## assets/data.js

`window.__WEB_MAP__ = {...};` (JSON sûr dans un script : `<`, `>`, `&`, U+2028,
U+2029 échappés ; toutes les chaînes passent par `redact_text`).

- `meta` : `format` (2), `site`, `root` (index du nœud racine, -1 si vide),
  `generated_at`, `pages`, `quality`, `link_context` (au moins une arête avec
  `zones`/`visible`), `counts` {`tree`, `cross`, `menu`, `menu_hidden`,
  `redirect`, `form`, `external`, `new_window`}, `excel` (nom du .xlsx ou
  `null`), `links_file` (`assets/links.js`). `redirect/form/external/new_window`
  comptent des liens agrégés (groupes), `tree`/`cross` des arêtes.
- `nodes` : tableau indexé ; nœud = `{id, url, title, status, http, depth,
  parent, branch, color, card, preview, tiles:[{src,w,h}], img_w, img_h, error,
  analyzed, via, chain, forms, deg_in, deg_out}`.
  `parent` = index (-1 racine/orphelin) ; l'arborescence se déduit de ce champ
  (aucune arête `tree` stockée). `branch` = index de l'ancêtre de niveau 1 de la
  racine (-1 pour la racine et les orphelins). `card`/`preview` = chemin relatif
  ou `null`. `tiles` = tranches de l'image complète (`[]` si aucune ou si
  `include_full_images=False`) ; `img_w`/`img_h` = taille de l'image complète
  (`null` si pas d'image). `deg_in`/`deg_out` = arêtes distinctes tree+cross
  entre pages. Pas de x/y : la disposition est calculée en JS.
- `exits` : `[{host, n}]`. Une cible « sortie » est encodée `N + i`
  (N = nombre de nœuds).
- `edges` : liens légers (hors cross), tableau plat d'entiers par groupes de 5
  `[s, t, kind, flags, n, ...]` ; `kind` 2 redirect, 3 form, 4 external,
  5 new_window ; `flags` bit0 menu, bit1 menu caché, bit2 observé (0 pour ces
  liens légers) ; `n` = occurrences agrégées (une entrée par source/cible/type).
- `edge_items` : `{"<indice du groupe>": [{u, l}, ...]}` (indice = position/5
  dans `edges`, 10 éléments max, assainis) pour l'inspecteur.

## assets/links.js

`window.__WEB_MAP_LINKS__ = {cross: [s, t, flags, s, t, flags, ...]};` chargé à la
demande. `flags` : bit0 menu, bit1 menu caché, bit2 observé, bit3 nouvelle
fenêtre.

## Règle « menu »

Si le manifeste fournit `zones` pour l'arête : menu = toutes ses zones dans
{nav, header, footer} (zones d'occurrences multiples réunies) ; menu caché =
menu ET `visible == false` (`visible` fusionné : vrai si une occurrence l'est).
Sinon, repli : menu = cible liée en cross depuis au moins
`max(5, 30 % des pages)` sources ; menu caché = 0.

## Images (JPG, qualité réglable 60-95)

| Dossier | Contenu |
|---|---|
| `assets/cards/<id>.jpg` | 260x160 max, haut de page (recadrage) |
| `assets/previews/<id>.jpg` | 480 de large, hauteur <= 720 (haut de page) |
| `assets/tiles/<id>_NN.jpg` | image complète, largeur d'origine, tranches <= 1600 px |

`<id>` = 16 premiers hex du SHA-256 de l'URL. Le rapport de compression porte sur
les tranches (ou sur les aperçus sans images complètes).

## Excel (`xlsx_export.write_site_workbook`)

Feuilles « Arborescence » (lignes groupées, `outlineLevel` = niveau dans l'arbre
plafonné à 7, `summaryBelow=0` : parent au-dessus), « Pages » (filtre, volet
figé), « Liens » (toutes les arêtes, en flux). Toutes les chaînes sont masquées ;
tout texte commençant par `= + - @ TAB CR` est préfixé de `'` ; seule formule
émise : `HYPERLINK` pour les URL http(s) saines de 255 caractères au plus.
Le plan de « Arborescence » est repliable (jusqu'à 7 niveaux). Classeur écrit à la
main (zip + XML) ; non testé dans un Excel réel.
