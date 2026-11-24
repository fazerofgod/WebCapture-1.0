# Web Capture

Application macOS (Tkinter) qui explore un site, cartographie ses pages, capture
des screenshots pleine page après validation, produit un diagnostic des échecs,
une galerie locale, une carte HTML hors ligne (Web_Map) et un paquet d'import
pour Figma.

Documentation associée : `docs/ARCHITECTURE.md` (modules, manifeste, événements,
statuts, retries, sécurité), `docs/DECISIONS.md` (journal), `docs/STATUS.md`
(matrice de ce qui existe réellement), `docs/FIGMA_CONTRACT.md` (contrat du
paquet Figma, non réécrit ici).

## Installation (macOS)

Il n'y a rien à installer à la main : `run.sh` prépare tout au premier lancement.

1. Python 3.10 ou plus récent est requis (`run.sh` le vérifie). Il utilise
   `WEB_CAPTURE_PYTHON` si défini, sinon `python3` du PATH (Homebrew en tête).
2. `run.sh` crée `.venv` s'il n'existe pas. Il ne recrée ni ne supprime jamais un
   `.venv` existant ; si son Python est inutilisable, il s'arrête avec une erreur.
3. Il installe `requirements.txt` (Playwright, Pillow, Protego) quand la
   signature (requirements + interpréteur) change ou que les imports échouent.
4. Il exécute `python -m playwright install chromium webkit` à chaque lancement
   (rapide si déjà présents). Chromium sert au profil « desktop », WebKit au
   profil « mobile ».

Version OBSERVÉE (non imposée) : le `.venv` présent a été créé avec Python 3.15.2
(Homebrew `python@3.15`, d'après `.venv/pyvenv.cfg`), avec Playwright 1.65.2,
Pillow 13.0.0 et Protego 0.7.0. Les bornes réellement exigées sont celles de
`requirements.txt` (`playwright>=1.56,<2`, `Pillow>=11.3,<14`, `Protego>=0.4,<1`)
et Python >= 3.10. Ces versions n'ont pas été vérifiées en ligne.

### Tkinter

Tkinter fait partie du Python, ce n'est pas un paquet pip : ne tentez pas
`pip install tkinter`. Pour l'interface graphique, `run.sh` teste
`import tkinter, _tkinter` avec le Python source puis avec celui du `.venv`. En cas
d'échec, il affiche le chemin du Python réellement utilisé, la commande
suggérée pour un Python Homebrew, puis `python -m tkinter` pour vérifier.
Suivez ce message : il désigne le Python réel, qui peut différer de celui que
vous croyez. Le mode ligne de commande n'a pas besoin de Tkinter.

## Lancement

- Double-clic sur `web_capture.command` (ouvre un Terminal ; délègue à `run.sh`).
  Au premier lancement, macOS peut demander une autorisation (clic droit > Ouvrir).
- Ou en terminal : `/Users/valentinmillet/Documents/Perso/scripts/web_capture/run.sh`.

Sans argument : interface graphique. Avec arguments : ligne de commande, par
exemple `./run.sh --url https://example.com --max-pages 20`.

Attention, deux parcours existent :

- L'interface graphique utilise `crawl_workflow.run_workflow` (analyse, puis
  validation, puis captures).
- La CLI `crawler.py --url ...` (et donc `run.sh --url ...`) appelle l'ancien
  `crawler.crawl` : analyse ET capture immédiates, sans étape de validation.
  Seul `python crawl_workflow.py --url ...` (non appelé par `run.sh`) applique le
  parcours en deux phases en ligne de commande, avec confirmation `[o/N]` sur stdin.
- Options CLI : `--max-pages` (1 à 50000), `--output-dir`, `--device
  desktop|mobile`, `--viewport-width/-height`, `--delay`, `--robots
  respect|ignore`, `--retries` (0 à 5, défaut 2), `--capture-http-errors`,
  `--resume <dossier>`.

## Parcours normal (interface)

L'interface suit `docs/DESIGN_SYSTEM.md` (inspiration : captures de
`docs/design_ref/`). Barre latérale à sections : Exploration (Configurer,
Cartographie, Pages, Diagnostics), Résultats (Galerie, Exporter), Projets
récents, Aide. En haut : fil d'Ariane, recherche (⌘F, ou Ctrl+F hors
macOS), menu « Ouvrir le projet ▾ ». ⌘1 à ⌘6 changent de page. Rendu réel non vérifié visuellement.

Étapes affichées : Configurer, Analyser, Valider, Capturer, Examiner, Exporter.

1. Configurer : adresse du site, dossier des résultats (les derniers URL et
   dossiers sont mémorisés), réglages avancés (voir plus bas). Chaque exécution
   crée un sous-dossier `<dossier>/<domaine>/<AAAAMMJJ_HHMMSS>_<profil>_<8 hex>/`.
2. « Analyser le site » : découverte des pages et des liens, SANS capture. La
   cartographie se dessine en direct.
3. Validation : un panneau donne le bilan (pages découvertes, captures
   proposées, erreurs, bloquées, non analysées, limite atteinte). « Lancer les
   captures » ou « Refuser et sauvegarder ». La couverture est partielle si des
   pages sont en erreur, bloquées, non analysées ou si la limite est atteinte.
4. Captures : screenshots pleine page des pages accessibles, avec aperçu.
5. Diagnostics : onglets Historique (filtres Tout, Erreurs, Bloquées, Erreurs +
   bloquées, Exclues + recherche) et Diagnostics (détail cumulé des pages
   sélectionnées, « Copier les détails » après avertissement de confidentialité).
6. Exporter : « Galerie & architecture » ouvre `gallery.html` ; carte « Carte
   interactive Web_Map (HTML hors ligne) » ; carte « Paquet Figma » (voir plus bas).

Le résultat d'un dossier contient notamment `manifest.json`, `screenshots/`,
`gallery.html`, `architecture.json/.svg`, `sitemap.xml`, `sitemap_seo.xml`,
`diagnostics/`, `figma/`, `data/saves/SAUVEGARDE_NNN/`.

## Réglages avancés

- Limite de pages, délai minimal, profil, viewport.
- « Respecter robots.txt » (défaut : oui ; `--robots ignore` demande confirmation).
- « Lire le sitemap du site » (défaut : oui) : voir « Sitemap et bilan ».
- « Nouvelles tentatives (0–5) » (défaut : 2) : retries automatiques de l'analyse.
- « Capturer les pages en erreur serveur (capture dégradée) » (défaut : non) :
  une page HTML 5xx est capturée au dernier essai seulement et marquée
  `degraded`, jamais comptée comme succès.

Une reprise relit la configuration du manifeste.

## Consultation seule

Le bouton « 📂 Ouvrir une exploration… » (colonne de gauche) ouvre un dossier
d'exploration en lecture seule : `read_manifest(dossier, read_only=True)`
(`crawl_state.py`). Aucune écriture, aucun verrou `.crawl.lock`, aucune migration
sur disque. Une bannière « Consultation seule — aucune modification de
l’exploration » s'affiche ; les exports restent disponibles.

Pour relancer cette exploration, utilisez « Reprendre cette exploration » (passe
par le chemin de reprise normal). Un manifeste d'une version plus récente que
celle de l'application ne peut pas être repris, mais reste consultable.

Sans l'interface : ouvrez directement `gallery.html` dans un navigateur.

## Reprise et nouvelles tentatives

- « Reprendre… » : choisir le dossier de session qui contient `manifest.json`.
  URL, profil et viewport doivent rester identiques ; `max_pages` ne peut pas
  descendre sous le nombre d'URL déjà découvertes. Un checkpoint
  `SAUVEGARDE_NNN` du manifeste est créé avant reprise s'il a changé. La page en
  cours est remise en tête de file. Un verrou `.crawl.lock` empêche deux
  exécutions simultanées (supprimé seul s'il est périmé).
- « Retenter les problèmes… » : retente les pages sélectionnées (ou tous les
  problèmes) de statut error, capture_error, blocked ou degraded. robots.txt est
  relu ; les anciennes tentatives sont archivées dans `attempts`.

## Sitemap et bilan

- Sources lues : lignes `Sitemap:` de `robots.txt`, puis `/sitemap.xml`.
- Analyse sûre : DOCTYPE et ENTITY refusés ; 10 Mio par document (décompressé
  compris) ; 50 fichiers au maximum ; 50 000 URL au maximum. Un sitemap invalide
  ou absent n'interrompt jamais l'exploration.
- Le bilan compare sitemap et liens découverts (URL normalisées, dans le
  périmètre). Il propose « Utiliser N comme limite » (remplit seulement le champ
  « Limite de pages ») et « Poursuivre l'analyse avec N pages ». Rien n'est
  modifié automatiquement.
- Un sitemap n'est pas une garantie d'exhaustivité : il complète les liens.

## Formulaires, redirections, liens « nouvelle fenêtre »

- Formulaires : collectés dans le DOM rendu (action, méthode, types de champs).
  Aucune valeur n'est lue ni conservée ; les formulaires ne sont jamais soumis.
- Redirections : chaînes observées (jusqu'à 12 entrées), URL masquées dans les
  sorties texte.
- Liens `target=_blank` : enregistrés comme liens « nouvelle fenêtre », internes
  ou externes.

Ces relations apparaissent comme couches dans la carte Web_Map.

## Export : carte Web_Map (HTML hors ligne)

Onglet Exporter, carte « Carte interactive Web_Map (HTML hors ligne) ». Réglages :
qualité JPEG (60 à 95, défaut 75), « Inclure les images complètes », dossier de
destination. « Créer le pack Web_Map » produit un dossier unique :

    <destination>/Web_Map_<domaine>_<AAAAMMJJ-HHMMSS>/
        index.html          (double-clic : fonctionne hors ligne en file://)
        assets/app.js, app.css, data.js
        assets/images/*.jpg (captures, si « images complètes »)
        assets/thumbs/*.jpg (vignettes)
        LISEZMOI.txt
        compression_report.txt

Contenu de la carte (rendu Canvas 2D avec d3-zoom, sans dépendance externe ;
React reste utilisé pour l'interface) : zoom, « Vue lisible », « Tout voir »,
mini-carte, deux dispositions (clusters ou arbre) réglables par L et H, niveaux
qui réorganisent la carte, couches (arborescence, liens transversaux,
redirections, formulaires, liens externes, nouvelle fenêtre), liens de menu et
menus masqués (nouvelles explorations seulement), liens transversaux chargés à
la demande (`assets/links.js`), galerie virtualisée, visionneuse en tranches
chargées à la demande, inspecteur, recherche, filtre de statut, export des
positions (`web_map_positions.json`). Onglets : Carte et Galerie.

Performance (mesurée sur pack synthétique, 1024 pages et 64 000 liens) : premier rendu 0,29 s, image (frame) de 46 à 58 ms toutes couches actives, tas JS
inférieur à 10 Mo, 250 images décodées au plus. Non mesuré sur d'autres packs.

Fichier Excel (case « Générer le fichier Excel », cochée par défaut ; bouton
« Ouvrir le fichier Excel » après création) : `Web_Map_<site>.xlsx` à la racine
du pack, 3 feuilles : « Arborescence » (plan repliable par niveau, parent au-dessus
de ses enfants), « Pages » (table filtrable) et « Liens » (toutes les arêtes).
Les textes sont masqués et neutralisés : tout texte débutant par `= + - @`
(ou tabulation/retour chariot) est préfixé de `'`, seule formule émise :
`HYPERLINK` pour les URL http(s) saines. Non testé dans un Excel réel (écriture
XML à la main, vérifiée par les tests du module seulement).

Les images du pack sont des COPIES JPG ; les PNG d'origine ne sont pas modifiés.
Testé dans Chromium réel en `file://` (`tests/test_web_map.py`, ignoré si
Chromium est absent).

Reconstruire les assets de la carte (utile seulement pour modifier
`web_report/webmap.jsx`, `web_report/webmap/*.js` ou `webmap.css`) :

    cd /Users/valentinmillet/Documents/Perso/scripts/web_capture && node web_report/build.mjs webmap

Les assets livrés sont `templates/web_map/app.js` et `templates/web_map/app.css`.

## Optimisation JPEG (`image_optimize.py`)

- Qualité 60 à 95 (défaut 75). Encodage progressif, sous-échantillonnage 4:4:4
  (meilleur rendu du texte des captures, fichier ~10–30 % plus lourd qu'en 4:2:0).
- Profil ICC conservé ; EXIF et GPS supprimés (l'orientation est appliquée aux
  pixels avant suppression).
- `optimize_jpeg` n'écrit jamais plus lourd que l'original : sans gain (ou gain
  < 5 %), l'original est conservé.
- Jamais d'écrasement sans `overwrite=True`. `optimize_jpeg` refuse les non-JPEG.
- `jpeg_derivative` crée les copies JPG du pack ; les originaux restent intacts.

## Figma

Figma ne permet pas de lancer un plugin depuis l'extérieur : il reste un geste
à faire dans Figma.

### Chemin le plus court

1. Dans Web Capture : « Ouvrir le projet ▾ » › « Dans Figma ». Pour une
   exploration, la première fois, collez le lien Figma du fichier (Figma :
   Partager › Copier le lien). Il est mémorisé dans les préférences, jamais
   dans le dossier de l'exploration. Le menu permet aussi de le modifier ou de
   l'oublier.
2. Web Capture prépare le paquet, démarre le pont local et ouvre Figma sur le
   fichier mémorisé.
3. Dans Figma, lancez le plugin Web Capture : ⌘⌥P, ou Plugins › Development ›
   Web Capture. Il importe automatiquement le paquet.

### Installation du plugin (une seule fois)

Figma Desktop › Plugins › Development › Import plugin from manifest…, puis
choisissez `figma_plugin/manifest.json` du dépôt. L'identifiant du manifeste
est provisoire : Figma le génère à l'import.

### Repli manuel

Si le pont est indisponible, ou pour importer sans pont : onglet Exporter ›
« Préparer le paquet seulement ». Dans le plugin (Plugins › Development › Web
Capture), choisissez `bundle.json`, puis les `details_NNN.json` un par un.
« Inclure les planches détaillées (par lots) » ajoute les captures découpées
en tuiles. Le dossier `<session>/figma/<AAAAMMJJ_HHMMSS>_<8 hex>/` contient
`bundle.json`, éventuellement `details_NNN.json`, `export_manifest.json`,
`architecture.svg` et `IMPORT_FIGMA.txt`.

### Pont local

- Liaison 127.0.0.1 et ::1 uniquement, ports 47815 à 47817 ; GET et OPTIONS
  seulement ; liste blanche de fichiers.
- En-têtes Host et Origin contrôlés.
- Arrêt dès que tous les fichiers ont été récupérés, ou au bout de 5 min.
- Risque résiduel documenté dans `docs/FIGMA_CONTRACT.md`.

### Limites

- Plugin, pont et `devAllowedDomains` (localhost:47815-47817 dans
  `manifest.json`) non vérifiés dans Figma réel. Le plugin a été testé contre
  un simulateur Node (`tests/figma_harness.mjs`), le pont contre un serveur
  réel (`tests/test_figma_bridge.py`).
- Le raccourci ⌘⌥P est indiqué par l'interface et non vérifié dans Figma.

## Masquage des secrets

`crawl_diagnostics.py` masque cookies, en-têtes sensibles (y compris en milieu de
ligne) et jetons `Bearer`, ainsi que les paramètres de requête sensibles, dans
les diagnostics et la copie assainie. Les motifs connus seulement : les URL
crawlées restent brutes dans le manifeste et la galerie.

## Tests

Le dépôt compte 16 modules de test. Résultat rapporté le 2026-11-19 : 202 tests,
0 échec, exécutés avec le runner `/tmp/run_all.py` (shim hors dépôt).

pytest n'est pas installé dans le `.venv`, et son installation n'a pas été faite :
elle est en attente d'accord. Commande prévue, non exécutée :

    /Users/valentinmillet/Documents/Perso/scripts/web_capture/.venv/bin/python -m pip install -r /Users/valentinmillet/Documents/Perso/scripts/web_capture/requirements-dev.txt

(`requirements-dev.txt` : `-r requirements.txt` et `pytest>=8,<10`.) Puis, depuis
la racine du projet (indispensable : les modules sont importés depuis la racine) :

    cd /Users/valentinmillet/Documents/Perso/scripts/web_capture
    .venv/bin/python -m pytest tests

Suites autonomes (sans pytest) : `.venv/bin/python -I tests/test_gui_smoke.py`
(fenêtre Tk réelle ; ignoré sans affichage). Prérequis : Chromium Playwright
(tests moteur et Web_Map, ignorés s'il manque), `node` (simulateur Figma).

## Rapport web React Flow

`templates/site_report.html` (base de `gallery.html`) est généré par
`node web_report/build.mjs report` depuis `web_report/report.jsx` (dépendances
locales dans `web_report/node_modules`). Reconstruire n'est utile que pour
modifier le rapport. La cible `webmap` est décrite plus haut.
