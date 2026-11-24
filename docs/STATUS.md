# État réel (2026-11-19)

Valeurs : oui / partiel / non / non vérifié. « Testée » = couverte par un test
du dépôt. Les tests ont été exécutés le 2026-11-19 (202 tests, 0 échec) avec le
runner `/tmp/run_all.py`, shim hors dépôt, pytest n'étant pas installé dans le
`.venv`. Une case « oui » en « Testée » signifie qu'un test existe et a été
exécuté ; elle ne garantit pas le rendu visuel.

## Critères d'acceptation

| Fonctionnalité | Présente | Branchée | Testée | Limites |
| --- | --- | --- | --- | --- |
| Historiques URL / dossiers | oui | oui | partiel | `ui_preferences` + listes déroulantes ; test = dossier de sortie seulement |
| Interface refondue | oui | oui | partiel | Design system (`docs/DESIGN_SYSTEM.md`) : barre latérale à sections, fil d'Ariane, recherche ; ⌘F focalise la recherche (Ctrl+F hors macOS) ; ⌘1–⌘6 changent de page ; rendu visuel non vérifié ; fumée Tk seulement |
| Analyse avant captures | oui | oui (GUI, `crawl_workflow`) | oui | La CLI `crawler.py --url` capture immédiatement, sans cette étape |
| Bilan et validation | oui | oui (GUI) ; stdin `[o/N]` via `crawl_workflow.py` | oui | Refus = pause, résultats sauvegardés |
| Couverture partielle annoncée | partiel | oui | non | `analysis_outcome` + message final ; « limite atteinte » déduit de `attempted >= max` ; fonction non testée directement |
| Graphe complet | oui | oui | oui | Pages non découvertes marquées `not_analyzed` ; bornée par `max_pages` ; arêtes `tree` et `cross` |
| Cartographie en direct | oui | oui | partiel | Événement `graph` ; test de positions stables, pas de test bout en bout |
| Captures / aperçus séparés | oui | oui | partiel | Miniature (carte) distincte de la capture pleine page ; `PreviewCache` testé |
| Filtres / diagnostics cumulés | oui | oui | oui | 5 filtres (Tout, Erreurs, Bloquées, Erreurs + bloquées, Exclues) + recherche ; texte cumulé multi-sélection |
| Copie assainie | oui | oui | oui | Masque les motifs connus (cookies, en-têtes sensibles y compris en milieu de ligne, jetons Bearer) ; avertissement avant copie |
| Retries ciblés avec historique | partiel | partiel | oui | Retry manuel branché ; `attempts` écrit mais affiché nulle part |
| Consultation seule | oui | oui | oui | Bouton « Ouvrir une exploration… » ; `read_manifest(read_only=True)`, sans verrou ni écriture ; « Reprendre cette exploration » relance ; `tests/test_gui_smoke.py` |
| Galerie web | oui | oui | oui | `gallery.html` via React Flow local ; ouverture par bouton ; rendu navigateur non vérifié |
| Export léger + lots | oui | oui | oui | Case « planches détaillées » ; lots <= 40 Mio ; validation interne `validate_bundle` |
| Import Figma compatible | partiel | partiel | partiel | Simulateur Node seulement ; jamais testé dans Figma ; repli manuel (`bundle.json`) ; import automatique : ligne « Pont local » |
| Menu « Ouvrir le projet ▾ » (Carte HTML, Dans Figma) | oui | oui | partiel | Carte : dernier pack `exports/Web_Map_*` ou création ; Figma : paquet, pont, ouverture ; lien mémorisé par exploration (préférences) ; tests Tk d'activation et d'ouverture, pas de clic dans Figma |
| Pont local Figma (import automatique) | oui | oui (menu « Dans Figma ») | oui | 127.0.0.1 / ::1, ports 47815–47817, lecture seule, liste blanche, Host/Origin, arrêt après récupération ou 5 min ; plugin et `devAllowedDomains` non vérifiés dans Figma réel ; risque résiduel documenté (`docs/FIGMA_CONTRACT.md`) |
| Titres / URL éditables dans Figma | partiel | partiel | partiel | Simulateur seulement ; connecteurs attachés non vérifiés |
| Aucun secret connu dans les sorties | partiel | oui | oui | Motifs connus seulement ; URL crawlées brutes dans manifeste et galerie ; images non filtrées |
| Pack Web_Map hors ligne | oui | oui | oui | Carte Canvas 2D (d3-zoom ; clusters/arbre, L et H, niveaux, menus, liens à la demande, galerie virtualisée, visionneuse en tranches), `index.html` en `file://` ; perf mesurée sur pack synthétique 1024 pages / 64 000 liens : 1er rendu 0,29 s, frame 46-58 ms, tas JS < 10 Mo, <= 250 images décodées ; test Chromium réel (ignoré si Chromium absent) ; assets dans `templates/web_map/` (rebuild : `node web_report/build.mjs webmap`) ; tokens du design system présents, rendu visuel non vérifié |
| Optimisation JPEG (`image_optimize.py`) | oui | oui (pack Web_Map) | oui | Qualité 60–95, défaut 75 ; PNG originaux intacts ; `optimize_jpeg` refuse les non-JPEG |
| Formulaires, redirections, « nouvelle fenêtre » | oui | oui | oui | Formulaires collectés sans valeur, jamais soumis ; couches de la carte Web_Map |
| Lecture des sitemaps | oui | oui | oui | `robots.txt` (`Sitemap:`) puis `/sitemap.xml` ; parsing sûr : DOCTYPE/ENTITY refusés, 10 Mio, 50 fichiers, 50 000 URL |
| Bilan sitemap / limite suggérée | oui | oui (GUI) | oui | Jamais automatique ; « Utiliser N comme limite » ne remplit que le champ ; « Poursuivre l’analyse avec N pages » |
| Migration de manifeste (schéma 2) | oui | oui | oui | Migration 1→2 additive ; sauvegarde `manifest.v1.bak` ; version future refusée hors consultation |
| Tests / documentation | partiel | n/a | partiel | 16 modules, 202 tests exécutés le 2026-11-19 (0 échec) ; pytest non installé dans `.venv` (accord requis) |

## Autres éléments vérifiés dans le code

| Fonctionnalité | Présente | Branchée | Testée | Limites |
| --- | --- | --- | --- | --- |
| Retenter la capture d'une page (carte et liste) | oui | oui | oui | `run_workflow(capture_only_urls=...)` + `capture_retry_state` ; sans analyse ni approbation (le clic vaut accord) ; 404/410/401/403 désactivé avec raison ; `tests/test_capture_retry.py` (serveur local) et `tests/test_gui_smoke.py` ; rendu visuel non vérifié |
| Retries automatiques bornés (network, timeout, 429, 5xx) | oui | oui (analyse) | oui | Pas en phase de captures ; jamais 404/410/robots |
| Capture dégradée HTTP 5xx | oui | oui | oui | Case « Capturer les pages en erreur serveur » (réglages avancés, défaut : non) ; dernier essai, HTML uniquement ; jamais un succès |
| Réglage `retries` dans l'interface | oui | oui | oui | Spinbox « Nouvelles tentatives (0–5) », défaut 2 ; CLI `--retries` |
| Reprise (verrou, checkpoints, file active) | oui | oui | oui | Réécrit le manifeste ; la consultation seule ne passe pas par ce chemin |
| Migrations de manifeste | oui | oui | oui | `MIGRATIONS = {1: migrate_v1_to_v2}` ; schéma 2 |
| robots.txt (respect, relecture, ignore explicite) | oui | oui | oui | `--robots ignore` demande confirmation dans l'UI |
| Arrêt propre | oui | oui | oui | Interrompt aussi les attentes de retry et la validation |
| Profondeur, domaines autorisés, chemins inclus/exclus | non | non | non | Annoncé « non pris en charge » par l'interface elle-même |
| Rapport React Flow (build local sans CDN) | oui | oui | partiel | Test : échappement des données seulement |
| Plugin Figma : idempotence, connecteurs | oui | non vérifié | partiel | Simulateur ; connecteurs : repli statique non vérifié en Figma réel ; identifiant du manifeste provisoire |

## Non faits / non vérifiés

- Rendu dans Figma réel (import, connecteurs, aspect des planches).
- Plugin, pont local et `devAllowedDomains` (localhost:47815-47817) dans Figma réel ; raccourci ⌘⌥P.
- Aspect visuel de l'application Tkinter : captures d'écran impossibles dans cet environnement (autorisation « Enregistrement de l'écran » requise).
- Sélection de pages ou de branches avant capture : le moteur n'accepte qu'un oui/non.
- Fichiers parasites non supprimés : `web_report/{` et `c_geom.py` (vide) : accord requis.
- pytest non installé dans `.venv` (`requirements-dev.txt`) : accord requis.
- Recherche concurrentielle : impossible (accès web bloqué par la politique de l'organisation).

## Suites de tests

| Fichier | Couvre |
| --- | --- |
| `tests/test_crawler.py` | URL, noms, `safe_path`, sitemap, galerie, cache d'aperçu, robots, verrou, reprise, max-pages, scénario navigateur |
| `tests/test_engine_errors.py` | Classification, retries, backoff, Retry-After, fusion de succès, dégradé, CLI/approbation, serveur local (404/410/429/5xx, cycles, redirections, téléchargements, robots), arrêt, non-fuite de secrets |
| `tests/test_engine_exits_sitemap.py` | Formulaires, redirections, « nouvelle fenêtre » ; lecture et comparaison des sitemaps, parsing sûr, reprise au-delà de la limite, sitemap cassé sans échec ; migration v1→v2 réelle ; manifeste v2 refusé en v1 ; consultation en lecture seule |
| `tests/test_workflow.py` | Préférences, analyse sans screenshot, candidats de capture, approbation/arrêt |
| `tests/test_persistence.py` | Schéma v1, version future, migration/backup, workflow invalide, verrou périmé, extension max-pages, checkpoints |
| `tests/test_diagnostic_redaction.py` | Masquage cookie/authorization/query/rapports, en-têtes en milieu de ligne, jetons Bearer ; classification 410/réseau ; cumul |
| `tests/test_secret_boundaries.py` | Motifs, URL de crawl inchangées, manifeste/attempts/galerie/Figma sans secret fictif |
| `tests/test_history_filters.py`, `tests/test_retry_diagnostics.py` | Filtres, recherche, rapports, périmètre `diagnostics/`, remplacement avec historique |
| `tests/test_site_map.py` | Graphe, cycles, données historiques, échappement HTML, SVG, exports |
| `tests/test_figma_bridge.py` | Pont local : ports et repli, liste blanche et traversée, Host/Origin, CORS, arrêt après service complet ou délai, cohérence de statut, `devAllowedDomains` du manifeste, UI via le vrai pont (harness Node) |
| `tests/test_figma_chain.py` + `tests/figma_harness.mjs` | Paquet réel valide, originaux intacts, lots, budgets, injection, plugin dans simulateur Node, 300 nœuds |
| `tests/test_pipeline_e2e.py` | Bout en bout : statuts et relations du crawl, retry ciblé, bundles Figma valides et simulateur Node, absence de faux cookie dans les sorties, arrêt pendant captures puis reprise |
| `tests/test_image_optimize.py` | Plage de qualité (défaut 75), poids et dimensions, EXIF/GPS et ICC, orientation, PNG refusé par `optimize_jpeg`, écrasement refusé, gain insignifiant, dérivés et vignettes, rapport de lot |
| `tests/test_web_map.py` | Contenu et sécurité du pack, dossiers uniques, racine de destination, chargement réel en `file://` (Chromium) |
| `tests/test_gui_smoke.py` | Tk réel : ligne unique par page, approbation, filtres, secret fatal/copie, positions stables, consultation seule, réglages retries / capture dégradée / sitemap (ignoré sans affichage) |

Exécution : voir `README.md` (section Tests). Les tests Playwright exigent Chromium.
