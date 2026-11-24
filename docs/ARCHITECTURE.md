# Architecture

## Modules

| Module | Responsabilité |
| --- | --- |
| `run.sh`, `web_capture.command` | Lanceurs : venv, dépendances, Tkinter, Playwright, puis `crawler.py` |
| `crawler.py` | Moteur `Crawler` (navigation, retries, diagnostic, capture), `classify_failure`, `parse_args`, ancien `crawl()`, `main()` |
| `crawl_workflow.py` | `run_workflow` : analyse, validation, captures, retries ciblés, capture ciblée (`capture_only_urls`) ; `AnalysisCrawler` (sans capture) |
| `crawl_state.py` | `Config`, `RunStore` (verrou, manifeste atomique, checkpoints), `read_manifest`, migrations |
| `crawl_assets.py` | `PageRecord`, écriture atomique, `safe_path`, noms, miniatures, sitemaps, galerie, `export_results` |
| `crawl_diagnostics.py` | Masquage (`redact_text`, `sanitize_data`), filtres, classification, texte de diagnostic |
| `robots_policy.py` | Politique robots.txt, délai, `StopRequested` |
| `site_map.py` | Graphe (`build_site_map`), SVG, rendu HTML via `templates/site_report.html` |
| `figma_bundle.py` | Paquet Figma (`create_figma_bundle`, `validate_bundle`, lots) |
| `figma_plugin/` | Plugin Figma (`code.js`, `ui.html`, `manifest.json`) ; contrat : `docs/FIGMA_CONTRACT.md` |
| `crawler_gui.py` | Interface Tkinter (CrawlerApp, MapView, Inspector) |
| `ui_theme.py`, `ui_preferences.py`, `preview_cache.py` | Thème et statuts visuels ; préférences (historique URL/dossiers) ; cache d'aperçus |
| `web_report/` | Sources et `build.mjs` : rapport galerie (React Flow, `report.jsx`) et carte Web_Map (Canvas 2D + d3-zoom, `webmap.jsx`, `webmap/*.js`) |

Fichiers sans rôle : `c_geom.py` (vide) et `web_report/{` (fichier parasite) ; à supprimer
manuellement si confirmé (non touchés ici).

## Chemin d'appel réel (interface)

`run.sh` -> `crawler.py main()` (sans argument) -> `crawler_gui.launch_gui` ->
`CrawlerApp.start/resume/retry` -> `launch()` démarre un thread `work()` ->
`asyncio.run(crawl_workflow.run_workflow(config, emit=queue.put, stop, retry_urls))` ->
`RunStore` (verrou, manifeste) -> Playwright -> `AnalysisCrawler.run` -> panneau de
validation (`analysis_ready`) -> `capture_record` pour chaque candidate ->
`export_results` -> événements dans `queue.Queue` -> `CrawlerApp.poll/handle`
(thread Tk). Le thread de travail n'appelle jamais Tk directement.

En CLI avec arguments, `crawler.main` appelle `crawler.crawl` (pas de phase de
validation). `crawl_workflow.main` est un point d'entrée distinct.

## Phases du workflow

`analysis` -> `approval` -> `captures` -> `completed` (`WORKFLOW_PHASES`). Alias
`capture` -> `captures`. Phase inconnue ou absente : traitée comme `analysis`
(`resume_phase`), avec avertissement. En phase `captures` avec `pending` vide,
l'analyse n'est pas rejouée. Refus ou arrêt pendant la validation : état `paused`.
`state` du manifeste : `ready`, `running`, `paused`, `completed`, `interrupted`.

## Manifeste (`manifest.json`)

Champs écrits par `RunStore.prepare_new` : `schema` (2), `graph_version` (1),
`config` (url, max_pages, viewport_width, viewport_height, device, delay, robots,
retries, capture_http_errors, use_sitemap ; ni `output_dir` ni `resume`), `scheduled` (URL
planifiées), `pending` (`{url, depth, parent}`), `active`, `pages` (PageRecord),
`edges` (`{source, target}`), `attempts`, `links_captured_for`, `warnings`,
`state`, `sitemap` et `external_links` (schéma 2, voir ci-dessous), puis `updated_at` à chaque sauvegarde, et `workflow` ajouté par
`run_workflow` : `{schema:1, phase, approved, active_capture, capture_done,
capture_total}`.

`PageRecord` : url, title, depth, screenshot, thumbnail, width, height, parent,
requested_url, status, error, et (schéma 2, listes, défaut `[]`) `forms`,
`redirect_chain`, `discovered_via`. Clé d'identité d'une tentative : `requested_url`
sinon `url`. `attempts[]` : `{archived_at, record, kept_previous_success?}`.

Validation à la lecture : taille <= 32 Mio, types des listes, chemins
d'assets via `safe_path` (pas d'évasion du dossier), profondeur >= 0,
`graph_version` égale à 1, workflow typé. `edges`/`attempts` absents sont
créés vides ; `workflow` optionnel (manifestes antérieurs lisibles).

## Versions et migrations

- `SCHEMA_VERSION = 2`, `GRAPH_VERSION = 1`, `workflow.schema = 1`.
- `MIGRATIONS = {1: migrate_v1_to_v2}` : ajoute `pages[].forms/redirect_chain/
  discovered_via = []` (et idem dans `attempts[].record`), un bloc `sitemap` vide
  et `external_links = []`, sans rien retirer. Un manifeste plus ancien sans
  migration disponible est refusé ; un manifeste v2 est refusé par un code v1. Avant migration hors lecture seule : copie
  `manifest.v<N>.bak`, jamais écrasée.
- Version future : refusée (aucune écriture), sauf `read_only=True`.
- Checkpoints : `data/saves/SAUVEGARDE_NNN/` (manifeste + `metadata.json`) créés
  avant une reprise ou un retry si le manifeste a changé ; jamais purgés.
- Paquet Figma : `schema` 1 et `graph_schema` 1 (voir `docs/FIGMA_CONTRACT.md`).

## Schéma 2 : formulaires, redirections, ouvertures, sitemaps

- `forms[]` (max 30/page, DOM rendu, jamais de valeur ni de soumission) :
  `{action, method: GET|POST, field_count, field_types[], has_password,
  internal}`. `action` est absolue (vide -> URL de la page) et masquée
  (`redact_text`) à l'écriture.
- `redirect_chain[]` : `[{url, status}]` dans l'ordre observé (max 12 entrées),
  URL non réécrites ; `status: null` = destination non suivie (externe,
  interdite). Vide s'il n'y a eu aucune redirection (une page directe ne stocke
  rien). Les échecs (404, 410, externe) conservent leur chaîne.
- `discovered_via[]` : sous-ensemble ordonné de `start` (page de départ),
  `links` (cible d'une relation observée), `sitemap`. Recalculé à chaque
  enregistrement depuis les `edges` et `sitemap.in_scope`.
- `edges[]` : `{source, target}` inchangé ; ajouts optionnels `new_window: true`
  (au moins un lien `target=_blank`), `text` (<= 200 caractères),
  `zones` (liste triée sans doublon parmi `nav`, `header`, `footer`, `aside`,
  `main` : premier ancêtre correspondant, sinon `main`) et `visible` (booléen :
  au moins une occurrence non cachée ; cachée = sans rectangle rendu,
  `visibility` hidden/collapse, opacité 0, ancêtre `[hidden]`/`[aria-hidden=true]`
  /`[inert]`, `<details>` fermé hors `<summary>` ; remontée bornée à 25
  niveaux, 5000 liens évalués par page). Absence de `zones`/`visible` =
  inconnu (anciens manifestes) ; fusion d'une arête existante : union des
  zones, `visible` = OU. `SCHEMA_VERSION` reste 2.
- `external_links[]` : `{source, target, text?, new_window?, zones?, visible?}`
  (mêmes `zones`/`visible` ; liens hors
  périmètre, max 50/page, 5000 au total, `target` masqué). Alimente les exits.
- `sitemap` : `{sources:[{url, status, urls, error}], urls_total,
  urls_in_scope, in_scope[] (max 5000), out_of_scope_count,
  robots_denied_count, fetched_at}`. `status` : ok, absent (404/410), denied
  (robots.txt), refused (DOCTYPE/ENTITY, > 10 Mio, profondeur, origine,
  limite), error. Sources : lignes `Sitemap:` de robots.txt, sinon
  `<origine>/sitemap.xml` ; même origine uniquement ; robots.txt et délai
  respectés ; max 50 fichiers, profondeur d'index 2, 50 000 URL, 10 Mio par
  fichier (décompressé aussi). Lecture avant le crawl (`Crawler.load_sitemap`),
  désactivable (`Config.use_sitemap`, `--no-sitemap`), jamais bloquante.
- Les URL du sitemap dans le périmètre sont ajoutées en fin de `pending`
  (`{url, depth: 1, parent: null, via: "sitemap"}`), sans edge. Les liens
  réels passent avant (insertion avant les noeuds `via: sitemap`, promotion
  d'une URL aussi trouvée par lien, éviction d'une place sitemap si la limite
  est atteinte). Les URL laissées hors limite sont réinjectées par
  `requeue_beyond_limit` lors d'une reprise avec `max_pages` augmenté.
- Graphe (`site_map`) : chaque noeud expose `forms`, `redirect_chain`,
  `discovered_via` ; clé `exits` : `[{source, kind: form|redirect|external_link|
  new_window, target, label}]` (masquée, max 5000), sans nouveau `kind` dans
  `edges` (le plugin Figma ne connaît que `tree`/`cross`). `redirect` : source =
  première URL de la chaîne, target = dernière destination.

## Contrat d'événements

Dictionnaires `{"kind": ..., ...}` émis par le moteur/workflow :

| kind | Émetteur | Contenu |
| --- | --- | --- |
| `record` | Crawler, workflow | `record` (dict PageRecord) |
| `graph` | workflow | `graph` (build_site_map) |
| `phase` | workflow | `phase` (analysis, approval, captures), `total?` |
| `analysis_ready` | workflow | `summary` (+ `sitemap_urls_in_scope`, `sitemap_only`, `links_only`, `in_both`, `sitemap_not_analyzed`, `suggested_max_pages` ; suggestion plafonnée à 5000, jamais appliquée), `decision` (`{event, approved}` ; l'UI renseigne puis `event.set()`) |
| `page` | Crawler, workflow | url, depth, attempted, maximum |
| `stage` | Crawler | name, state |
| `title` | Crawler | title, url |
| `log` | Crawler, workflow | level, message (masqué) |
| `screenshot` | Crawler.capture | path, `acknowledged` (Event) |
| `counts` | Crawler, workflow | champs de `Stats` ; NON géré par l'interface |

Émis par l'interface vers elle-même (queue) : `thumb`, `preview`,
`preview_error`, `finished` (stats, stopped, elapsed), `figma` (path, ok,
problems, lots), `fatal` (message masqué). `CrawlerApp.handle` traite : record,
graph, phase, analysis_ready, page, stage, title, log, screenshot, thumb, preview,
preview_error, finished, figma, fatal.

## Statuts

| Statut | Sens réel |
| --- | --- |
| `success` | Page HTML 2xx analysée. `screenshot` vide tant que la phase captures n'est pas passée |
| `error` | Échec de navigation ou HTTP (404, 410, 401/403, 429, 5xx, réseau, délai, interne) |
| `capture_error` | Page accessible, mais la capture a échoué (ou échec en phase captures) |
| `blocked` | Interdit par robots.txt ; aucune navigation |
| `external` | Redirection vers une destination hors périmètre (conservée telle quelle) |
| `resource` | Ressource non HTML ou téléchargement |
| `degraded` | HTTP 5xx avec HTML capturé, option `capture_http_errors`, dernier essai uniquement ; pas un succès |
| `duplicate` | Redirection vers une page déjà traitée (existe dans le code, non listé dans les filtres) |

Dans `Stats` : `crawled` = success + capture_error + degraded ; `errors` = error +
capture_error + degraded ; `blocked` = blocked. `PROBLEM_STATUSES` (retentables
et filtre « Erreurs + bloquées ») = error, capture_error, degraded, blocked.
Dans l'UI (`ui_theme.status_info`), `capture_error` est affiché comme
« Capture dégradée », comme `degraded` : ne pas confondre avec le statut brut.

## Politique de retries

- Automatiques (phase d'analyse uniquement, `Crawler.process`) : catégories
  `network`, `timeout`, `http_429`, `http_5xx` (`AUTO_RETRY_CATEGORIES`). Budget
  `config.retries` borné à 0 à 5 (défaut 2). Attente : `Retry-After` (plafonné
  à 120 s) sinon backoff exponentiel base 1 s, plafond 30 s, jitter
  déterministe ; interruptible par l'arrêt.
- Jamais automatiques : 404, 410, 401/403, robots (`blocked`), redirection
  externe, téléchargement, `capture_failed`, erreur interne. Aucun retry automatique
  en phase de captures (`capture_record`).
- Capture dégradée : seulement au dernier essai, 5xx, MIME HTML/XHTML,
  option activée.
- Retry manuel : `RunStore.queue_retry` accepte les statuts error,
  capture_error, blocked, degraded, sans filtre de catégorie (un 404 peut donc être
  relancé à la main). robots.txt est rechargé et reste applicable. Un résultat
  successif avec capture valide n'est pas écrasé par un échec
  (`preserve_success` archive la tentative échouée avec `kept_previous_success`).
  L'historique est dans `attempts` ; aucun écran ne l'affiche.

## Capture ciblée d'une page (« Retenter la capture »)

`run_workflow(config, emit, stop, retry_urls=None, capture_only_urls=None)` :
`capture_only_urls` (liste, additif ; `SCHEMA_VERSION` inchangé) reprend
l'exploration existante (`config.resume` forcé : verrou, checkpoint comme une
reprise), relit robots.txt, puis capture UNIQUEMENT ces pages via
`capture_record`. Aucune analyse, aucun sitemap, aucune approbation : le clic de
l'utilisateur vaut accord (`workflow.approved` n'est pas consulté). Les retries
bornés (`config.retries`, catégories network, timeout, http_429, http_5xx,
`Retry-After`/backoff) et la capture dégradée (`capture_http_errors`, dernier
essai) s'appliquent ; `capture_record(..., retries=0)` reste à un seul essai par
défaut (phase de captures normale). Résultat via `put_record` (ancienne
tentative archivée dans `attempts`, pas de doublon) et `preserve_success`.
Une page absente, non éligible, hors origine ou interdite par robots.txt n'est
pas capturée (résultat inchangé, message `log`). `workflow` (phase, approved,
capture_done/total) est restauré, `active_capture` remis à None, y compris
après un arrêt ; `state` = `paused` si `pending` n'est pas vide, sinon
`completed`. Événements : `record`, `graph`, `screenshot`, `page`, `log`.

Éligibilité (`crawl_diagnostics.capture_retry_state(record) -> (état, raison)`,
fonction pure, dict ou PageRecord) : `enabled` si pas de screenshot et statut
`success` (analysée seulement), `capture_error`, `degraded` sans image, ou
`error` de catégorie network, timeout, http_429, http_5xx, capture_failed,
internal ; `disabled` + raison pour 404, 410, 401/403 ; `None` (pas de bouton)
pour blocked/robots, external, resource, download, duplicate, ou screenshot
présent. Interface : icône ronde dans la zone d'aperçu de la carte (placeholder
« Aucune capture ») et dans la colonne d'actions de la liste ; clics regroupés
(150 ms) dans une opération `capture`, sinon file pour l'opération suivante ;
désactivé pendant une autre opération (« Une opération est en cours ») ; en
consultation seule, confirmation intégrée puis `resume_directory(...,
capture_only_urls=...)`.

## Sécurité des diagnostics

Appliquée dans : `RunStore.save/put_record` (champ `error` du manifeste et des
`attempts`), `preserve_success`, `Crawler.log`, rapport `diagnostics/<id>/report.json`
(`sanitize_data` avant écriture), `read_diagnostic`/`format_*` (relecture masquée,
fichier original intact), `site_map` (champ error du graphe/galerie), paquet Figma
(`redact_text` sur id, url, titre ; erreurs non transmises), messages `fatal`, logs et
copie dans l'interface. `diagnostic_path` n'accepte qu'un `report.json` sous
`diagnostics/`.

Masqué : en-têtes cookie, set-cookie, authorization, proxy-authorization,
x-api-key, api-key (texte et dict quoté) ; clés JSON sensibles (token, secret,
password...) ; paramètres de requête (token, key, sig, session, sid, code, auth,
etc.) remplacés par `[MASQUÉ]`.

Limites : liste de motifs connus, pas une anonymisation. Le contenu des pages
et des images (screenshots, `response.png`) n'est pas filtré. Les URL crawlées
(`url`, `pending`, `scheduled`, `edges`, `requested_url`) sont conservées telles
quelles dans le manifeste ; `gallery.html` et le graphe embarquent aussi des URL
brutes. Seuls les paquets Figma masquent les URL. Un secret hors des motifs
connus passera.
