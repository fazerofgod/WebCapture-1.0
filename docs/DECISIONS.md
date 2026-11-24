# Journal des décisions

Date : 2026-11-19. Décisions récentes, courtes ; aucune n'a été revalidée en ligne.

## Interface : Tkinter conservé (pas de PySide6)

Tkinter est déjà dans le Python standard (aucune dépendance ajoutée, aucun
binaire Qt à embarquer ni à signer), l'interface existe et est testée en
fumée. Coût accepté : thème à la main (`ui_theme.py`, thème ttk `clam`, Canvas
pour la carte). Condition : `run.sh` vérifie Tkinter et guide l'utilisateur.

## Persistance : JSON conservé (pas SQLite)

Le manifeste `manifest.json` est écrit atomiquement, validé à la lecture,
sauvegardé par checkpoints et lisible à la main. Volume attendu : jusqu'à 50 000
pages au maximum de la CLI, taille de manifeste bornée à 32 Mio en lecture.
Limite assumée : réécriture complète à chaque sauvegarde ; à revoir si les
manifestes approchent cette borne.

Versionnement : `schema` = 2 (`SCHEMA_VERSION`), `MIGRATIONS = {1:
migrate_v1_to_v2}`. La migration 1→2 ajoute des champs avec leurs défauts, sans
rien retirer ; une copie `manifest.v1.bak` est faite avant (jamais écrasée). Un
manifeste de version future est refusé, sauf en consultation seule.

## Consultation seule : lecture sans verrou

« Ouvrir une exploration… » lit le dossier avec `read_manifest(read_only=True)`,
sans écrire, sans prendre `.crawl.lock` et sans migrer sur disque. Choix : un
dossier ancien doit pouvoir être regardé sans risque de le modifier. Pour
relancer, l'utilisateur passe explicitement par « Reprendre cette exploration ».

## Rapport web : React Flow intégré (galerie)

Vérifié dans le code : `web_report/build.mjs` (esbuild) bundle `report.jsx` avec
`@xyflow/react` et écrit `templates/site_report.html` avec JS et CSS inline,
sans balise `<script src>` ni `<link>`, et une CSP `default-src 'none'`. Aucun
CDN. `site_map.render_report` y injecte les données échappées. Non vérifié :
rendu de `gallery.html` dans un navigateur lors de cette documentation.

La carte Web_Map n'utilise plus React Flow (voir la décision du 2026-11-19
ci-dessous). Ses assets construits sont livrés dans `templates/web_map/` (`app.js`,
`app.css`) ; reconstruction : `node web_report/build.mjs webmap`. Le pack est
chargeable en `file://` ; ce point est testé dans Chromium réel
(`tests/test_web_map.py`).

## 2026-11-19 — Carte Web_Map : React Flow remplacé par Canvas 2D

Décision : la carte du pack Web_Map est dessinée en Canvas 2D
(`web_report/webmap/*.js`, d3-zoom) ; React reste pour l'interface
(`web_report/webmap.jsx`). Raisons chiffrées, mesurées sur une exploration
réelle : 58 797 liens, image de 221 380 px de haut, vignettes de 1,26 Go au total ;
un DOM par nœud et par lien ne tenait pas. Mesures du nouveau rendu, sur pack
synthétique de 1024 pages et 64 000 liens : 1er rendu 0,29 s, frame 46-58 ms
toutes couches, tas JS < 10 Mo, <= 250 images décodées. La galerie
`site_report.html` garde React Flow.

## Figma : architecture légère puis lots de planches

`bundle.json` contient toutes les cartes avec aperçus JPEG compressés ;
les planches PNG en tuiles sont dans des lots `details_NNN.json` (<= 40 Mio),
importables un par un. Import idempotent côté plugin (`pluginData` `wc_export_id` /
`wc_site_id`, mise à jour ou nouvelle version). Les originaux ne sont jamais
modifiés. L'import est manuel (pas d'API d'automatisation). L'identifiant du
manifeste du plugin (`REMPLACER_PAR_UN_ID_GENERE_PAR_FIGMA`) est provisoire :
Figma le génère à l'import. Le plugin n'a été testé que contre un simulateur Node.

## Optimisation JPEG : qualité 75, 4:4:4, copies pour le pack

`image_optimize.py` :

- Qualité 60–95, défaut 75 (choix utilisateur). Encodage progressif, 4:4:4
  (sous-échantillonnage 0) : évite halos et couleurs baveuses autour du texte des
  captures, au prix d'un fichier ~10–30 % plus lourd qu'en 4:2:0.
- ICC conservé ; EXIF et GPS supprimés ; orientation EXIF appliquée aux pixels
  avant suppression.
- `optimize_jpeg` n'écrit jamais plus lourd que l'original et refuse les non-JPEG.
  Pas d'écrasement sans `overwrite=True`.
- `jpeg_derivative` crée les copies JPG du pack Web_Map ; les PNG originaux restent
  intacts.

## Capture dégradée HTTP 5xx : optionnelle

Par défaut un 5xx est une erreur sans capture. Avec `--capture-http-errors` (CLI)
ou la case « Capturer les pages en erreur serveur » (réglages avancés, défaut :
non), une page HTML 5xx est capturée au dernier essai uniquement et marquée
`degraded` (jamais un succès).

## Sitemap : lecture sûre, bilan non automatique

Sources : lignes `Sitemap:` de `robots.txt`, puis `/sitemap.xml`. Parsing refusant
DOCTYPE et ENTITY, avec limites : 10 Mio par document, 50 fichiers, 50 000 URL.
Un sitemap cassé n'arrête jamais l'exploration. Le bilan propose de fixer une
limite (« Utiliser N comme limite », qui remplit seulement le champ) ou de
poursuivre l'analyse ; rien n'est modifié sans action de l'utilisateur.

## Formulaires : collectés, jamais soumis

Les formulaires sont relevés dans le DOM rendu (action, méthode, types de champs)
sans aucune valeur, et ne sont jamais soumis.

## Recherche web concurrentielle : impossible

L'accès web pour comparer des outils concurrents est bloqué par la politique de
l'organisation. Le design (parcours en étapes, carte, diagnostics, export Figma)
n'est donc PAS sourcé sur une étude de l'existant.

## Tests : runner hors dépôt, pytest en attente

Résultat rapporté le 2026-11-19 : 173 tests, 0 échec, exécutés avec un runner
hors dépôt (`/tmp/run_all.py`, shim pytest). pytest n'est pas installé dans
`.venv` : son installation (`requirements-dev.txt`) attend un accord.

## Versions non vérifiées en ligne

Les bornes de `requirements.txt` et les versions observées dans le `.venv`
(Python 3.15.2, Playwright 1.65.2, Pillow 13.0.0, Protego 0.7.0) n'ont pas été
confrontées aux publications officielles. Elles sont documentées comme
observées, non recommandées.
