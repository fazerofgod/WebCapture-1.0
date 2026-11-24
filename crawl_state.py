"""Configuration, manifeste, historique des tentatives et verrou."""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import shutil
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from crawl_assets import PageRecord, atomic_write, safe_path
from crawl_diagnostics import redact_text, sanitize_data

SCHEMA_VERSION = 2
GRAPH_VERSION = 1
LOGGER = logging.getLogger("crawler.state")

# Chaîne de migrations : {version_source: fonction(data) -> data}.
# Chaque fonction fait passer un manifeste de la version N à N+1 sans perte.


def empty_sitemap():
    """Bloc `sitemap` vide (aucune lecture effectuée)."""
    return {
        "sources": [], "urls_total": 0, "urls_in_scope": 0,
        "in_scope": [], "out_of_scope_count": 0,
        "robots_denied_count": 0, "fetched_at": None,
    }


def _page_defaults(entry):
    if isinstance(entry, dict):
        entry.setdefault("forms", [])
        entry.setdefault("redirect_chain", [])
        entry.setdefault("discovered_via", [])


def migrate_v1_to_v2(data):
    """Ajoute les champs du schéma 2 avec leurs défauts, sans rien retirer."""
    data = copy.deepcopy(data)
    for entry in data.get("pages", []) if isinstance(
        data.get("pages"), list
    ) else []:
        _page_defaults(entry)
    for attempt in data.get("attempts", []) if isinstance(
        data.get("attempts"), list
    ) else []:
        if isinstance(attempt, dict):
            _page_defaults(attempt.get("record"))
    data.setdefault("sitemap", empty_sitemap())
    data.setdefault("external_links", [])
    return data


# Chaîne de migrations : {version_source: fonction(data) -> data}.
# Chaque fonction fait passer un manifeste de la version N à N+1 sans perte.
MIGRATIONS = {1: migrate_v1_to_v2}
SITEMAP_SCOPE_LIMIT = 5000      # URL de sitemap conservées dans le manifeste
EXTERNAL_LINKS_PER_PAGE = 50
EXTERNAL_LINKS_TOTAL = 5000
LINK_TEXT_LIMIT = 200

WORKFLOW_PHASES = ("analysis", "approval", "captures", "completed")
PHASE_ALIASES = {"capture": "captures"}


def resume_phase(workflow):
    """Phase effective : alias résolu, inconnue ou absente -> 'analysis'."""
    phase = workflow.get("phase") if isinstance(workflow, dict) else None
    phase = PHASE_ALIASES.get(phase, phase)
    return phase if phase in WORKFLOW_PHASES else "analysis"


def _validate_workflow(workflow):
    if not isinstance(workflow, dict):
        raise ValueError("Champ invalide : workflow")
    # Une phase inconnue est tolérée ici (traitée comme 'analysis' à la reprise).
    if not isinstance(workflow.get("phase", "analysis"), str):
        raise ValueError("Champ invalide : workflow.phase")
    if not isinstance(workflow.get("approved", False), bool):
        raise ValueError("Champ invalide : workflow.approved")
    for key in ("capture_done", "capture_total"):
        value = workflow.get(key, 0)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"Champ invalide : workflow.{key}")
    active = workflow.get("active_capture")
    if active is not None and not isinstance(active, str):
        raise ValueError("Champ invalide : workflow.active_capture")


def _backup_before_migration(path, old_version):
    """Copie manifest.v<N>.bak sans jamais écraser une sauvegarde existante."""
    backup = path.with_name(f"manifest.v{old_version}.bak")
    if backup.exists():
        LOGGER.info("Sauvegarde déjà présente, conservée : %s", backup)
        return
    shutil.copy2(path, backup)
    LOGGER.info("Sauvegarde avant migration : %s", backup)


@dataclass(frozen=True)
class Config:
    url: str
    max_pages: int = 50
    output_dir: Path = Path("./output")
    viewport_width: int | None = None
    viewport_height: int | None = None
    device: str = "desktop"
    delay: float = 1.0
    robots: str = "respect"
    resume: bool = False
    retries: int = 2
    capture_http_errors: bool = False
    use_sitemap: bool = True


@dataclass
class Stats:
    attempted: int = 0
    crawled: int = 0
    screenshots: int = 0
    errors: int = 0
    warnings: int = 0
    blocked: int = 0


def record_key(record):
    """Identité stable d'une tentative, avant une éventuelle redirection."""
    if isinstance(record, PageRecord):
        return record.requested_url or record.url
    return record.get("requested_url") or record["url"]


def read_manifest(directory, read_only=False):
    """Lit un manifeste compatible et vérifie ses chemins d'assets.

    Une version future est refusée, sauf en lecture seule (consultation).
    Une version ancienne est migrée en mémoire ; hors lecture seule, une
    copie manifest.v<N>.bak est créée au préalable.
    """
    path = directory / "manifest.json"
    if path.stat().st_size > 32 * 1024 * 1024:
        raise ValueError("Manifeste supérieur à 32 Mio.")
    data = json.loads(path.read_text(encoding="utf-8"))
    version = data.get("schema") if isinstance(data, dict) else None
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise ValueError("Version de manifeste non prise en charge.")
    if version > SCHEMA_VERSION:
        if not read_only:
            raise ValueError(
                f"Manifeste de version {version} créé par une version plus "
                f"récente (prise en charge : {SCHEMA_VERSION}). Mettez "
                "l'application à jour ; aucune écriture n'a été faite."
            )
    elif version < SCHEMA_VERSION:
        if any(step not in MIGRATIONS for step in range(version, SCHEMA_VERSION)):
            raise ValueError("Migration de manifeste indisponible.")
        if not read_only:
            _backup_before_migration(path, version)
        while version < SCHEMA_VERSION:
            data = MIGRATIONS[version](data)
            version += 1
            data["schema"] = version

    for key, expected in (
        ("config", dict), ("pages", list), ("pending", list),
        ("scheduled", list), ("edges", list), ("attempts", list),
    ):
        if key in {"edges", "attempts"}:
            data.setdefault(key, [])
        if not isinstance(data.get(key), expected):
            raise ValueError(f"Champ invalide : {key}")

    if "workflow" in data:
        _validate_workflow(data["workflow"])

    sitemap = data.get("sitemap")
    if sitemap is not None and (
        not isinstance(sitemap, dict)
        or not isinstance(sitemap.get("in_scope", []), list)
        or not all(isinstance(u, str) for u in sitemap.get("in_scope", []))
        or not isinstance(sitemap.get("sources", []), list)
    ):
        raise ValueError("Champ invalide : sitemap")
    if not isinstance(data.get("external_links", []), list):
        raise ValueError("Champ invalide : external_links")

    for entry in data["pages"]:
        record = PageRecord(**entry)
        if not all(
            isinstance(getattr(record, key), list)
            for key in ("forms", "redirect_chain", "discovered_via")
        ):
            raise ValueError("Champ invalide : forms/redirect_chain/discovered_via")
        for relative in (record.screenshot, record.thumbnail):
            if relative:
                safe_path(directory, relative)

    nodes = list(data["pending"])
    if data.get("active"):
        nodes.append(data["active"])
    for node in nodes:
        if (
            not isinstance(node, dict)
            or not isinstance(node.get("url"), str)
            or not isinstance(node.get("depth"), int)
            or node["depth"] < 0
        ):
            raise ValueError("Entrée de file d'attente invalide.")

    if not all(isinstance(url, str) for url in data["scheduled"]):
        raise ValueError("Liste des URL invalide.")
    if data.get("graph_version", GRAPH_VERSION) != GRAPH_VERSION:
        raise ValueError("Version du graphe non prise en charge.")
    for edge in data["edges"]:
        if not isinstance(edge, dict) or not all(
            isinstance(edge.get(key), str) for key in ("source", "target")
        ):
            raise ValueError("Relation invalide.")

    sources = data.get("links_captured_for", [])
    if not isinstance(sources, list) or not all(
        isinstance(url, str) for url in sources
    ):
        raise ValueError("Historique de collecte des liens invalide.")
    return data


def config_settings(config):
    values = asdict(config)
    values.pop("output_dir")
    values.pop("resume")
    return values


class RunStore:
    """Persistance atomique sous verrou exclusif."""

    def __init__(self, config):
        self.config = config
        self.root = config.output_dir
        self.lock = self.root / ".crawl.lock"
        self.data = {}
        self._edge_keys = set()
        self._edge_index = {}
        self._linked = set()
        self._sitemap_urls = set()

    def __enter__(self):
        self.root.mkdir(parents=True, exist_ok=True)
        self._acquire_lock()

        try:
            if self.config.resume:
                self.data = read_manifest(self.root)
                self.validate_resume()
                self.checkpoint_manifest()
                if self.data.get("active"):
                    self.data["pending"].insert(0, self.data["active"])
                    self.data["active"] = None
                self.data["config"] = config_settings(self.config)
                self.requeue_beyond_limit()
            else:
                self.prepare_new()

            self.data.setdefault("graph_version", GRAPH_VERSION)
            self.data.setdefault("edges", [])
            self.data.setdefault("links_captured_for", [])
            self.data.setdefault("attempts", [])
            self.data.setdefault("sitemap", empty_sitemap())
            self.data.setdefault("external_links", [])
            self._edge_index = {
                (edge["source"], edge["target"]): edge
                for edge in self.data["edges"]
            }
            self._edge_keys = set(self._edge_index)
            self._linked = {edge["target"] for edge in self.data["edges"]}
            self._sitemap_urls = set(
                self.data["sitemap"].get("in_scope", [])
            )
            self.refresh_discovery()
            self.save()
        except BaseException:
            self.lock.unlink(missing_ok=True)
            raise
        return self

    def _acquire_lock(self):
        for _ in range(2):
            try:
                with self.lock.open("x", encoding="utf-8") as handle:
                    handle.write(str(os.getpid()))
                return
            except FileExistsError:
                pass
            if not self._lock_is_stale():
                raise RuntimeError(
                    f"Exécution verrouillée : {self.lock}. Un crawler semble "
                    "actif (ou le fichier est illisible) : fermez-le ; si "
                    "vous êtes certain qu'aucun processus ne tourne, "
                    "supprimez ce fichier manuellement."
                )
            LOGGER.warning("Verrou périmé remplacé : %s", self.lock)
            self.lock.unlink(missing_ok=True)
        raise RuntimeError(f"Exécution verrouillée : {self.lock}.")

    def _lock_is_stale(self):
        """Vrai uniquement si le pid écrit n'existe plus."""
        try:
            pid = int(self.lock.read_text(encoding="utf-8").strip())
        except FileNotFoundError:
            return True
        except (OSError, ValueError):
            return False
        if pid <= 0:
            return False
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except (PermissionError, OSError):
            return False
        return False

    def __exit__(self, exception_type, exception, traceback):
        self.lock.unlink(missing_ok=True)

    def prepare_new(self):
        protected = (
            "manifest.json", "gallery.html", "sitemap.xml",
            "sitemap_seo.xml", "architecture.json", "architecture.svg",
        )
        if any((self.root / name).exists() for name in protected):
            raise FileExistsError(
                "Résultats présents : utilisez une reprise ou un autre dossier."
            )
        screenshots = self.root / "screenshots"
        if screenshots.exists() and (
            not screenshots.is_dir() or any(screenshots.iterdir())
        ):
            raise FileExistsError("screenshots n'est pas vide.")
        screenshots.mkdir(exist_ok=True)
        self.data = {
            "schema": SCHEMA_VERSION,
            "graph_version": 1,
            "config": config_settings(self.config),
            "scheduled": [self.config.url],
            "pending": [{
                "url": self.config.url, "depth": 0, "parent": None,
            }],
            "active": None,
            "pages": [],
            "edges": [],
            "attempts": [],
            "links_captured_for": [],
            "sitemap": empty_sitemap(),
            "external_links": [],
            "warnings": 0,
            "state": "ready",
        }

    def validate_resume(self):
        old = self.data["config"]
        for key in ("url", "device", "viewport_width", "viewport_height"):
            if old.get(key) != getattr(self.config, key):
                raise ValueError(f"Reprise incompatible : {key}.")
        if self.config.max_pages < len(self.data["scheduled"]):
            raise ValueError("Limite inférieure au nombre d'URL découvertes.")

    def requeue_beyond_limit(self):
        """Réinjecte les liens des edges écartés par une ancienne limite.

        Mêmes règles que complete() : cible normalisée dans le périmètre,
        absente de scheduled/pending/pages, bornée par max_pages. Ordre
        stable (ordre des edges), dédupliqué. Retourne le nombre ajouté.
        """
        from crawler import normalize_url  # import tardif : évite un cycle

        scheduled = set(self.data["scheduled"])
        known = set(scheduled)
        known.update(node["url"] for node in self.data["pending"])
        for entry in self.data["pages"]:
            known.add(entry["url"])
            known.add(record_key(entry))
        depths = {}
        for entry in self.data["pages"]:
            depths.setdefault(entry["url"], entry["depth"])
            depths.setdefault(record_key(entry), entry["depth"])
        for node in self.data["pending"]:
            depths.setdefault(node["url"], node["depth"])

        added = 0
        for edge in self.data["edges"]:
            if len(scheduled) >= self.config.max_pages:
                break
            target = edge["target"]
            if target in known:
                continue
            if normalize_url(target, self.config.url) != target:
                continue
            known.add(target)
            scheduled.add(target)
            self.data["scheduled"].append(target)
            self.data["pending"].append({
                "url": target,
                "depth": depths.get(edge["source"], 0) + 1,
                "parent": edge["source"],
            })
            added += 1
        # Sitemap : après les liens, parent None (aucune relation inventée).
        for url in self.data.get("sitemap", {}).get("in_scope", []):
            if len(scheduled) >= self.config.max_pages:
                break
            if url in known or normalize_url(url, self.config.url) != url:
                continue
            known.add(url)
            scheduled.add(url)
            self.data["scheduled"].append(url)
            self.data["pending"].append({
                "url": url, "depth": 1, "parent": None, "via": "sitemap",
            })
            added += 1
        if added:
            LOGGER.info(
                "%d lien(s) réinjecté(s) après extension de max_pages (%d).",
                added, self.config.max_pages,
            )
        return added

    def apply_sitemap(self, block):
        """Enregistre le bloc sitemap et planifie ses URL en fin de file.

        Les URL déjà connues sont ignorées ; max_pages reste la limite.
        Aucune relation (edge) n'est créée : parent None, via 'sitemap'.
        Les URL au-delà de la limite restent dans block['in_scope'] et sont
        réinjectées par requeue_beyond_limit lors d'une reprise.
        """
        block = dict(block)
        block["sources"] = [
            {
                **source,
                "url": redact_text(str(source.get("url", ""))),
                "error": redact_text(str(source.get("error", "") or "")),
            }
            for source in block.get("sources", [])
        ]
        self.data["sitemap"] = block
        self._sitemap_urls = set(block.get("in_scope", []))
        known = set(self.data["scheduled"])
        for entry in self.data["pages"]:
            known.add(entry["url"])
            known.add(record_key(entry))
        known.update(node["url"] for node in self.data["pending"])
        scheduled = set(self.data["scheduled"])
        added = 0
        for url in block.get("in_scope", []):
            if len(scheduled) >= self.config.max_pages:
                break
            if url in known:
                continue
            known.add(url)
            scheduled.add(url)
            self.data["scheduled"].append(url)
            self.data["pending"].append({
                "url": url, "depth": 1, "parent": None, "via": "sitemap",
            })
            added += 1
        self.refresh_discovery()
        self.save()
        return added

    def discovery(self, *urls):
        """Origine(s) d'une page : start, links, sitemap (ordre fixe)."""
        found = []
        if self.config.url in urls:
            found.append("start")
        if any(url in self._linked for url in urls):
            found.append("links")
        if any(url in self._sitemap_urls for url in urls):
            found.append("sitemap")
        return found

    def refresh_discovery(self):
        for entry in self.data["pages"]:
            entry["discovered_via"] = self.discovery(
                entry["url"], record_key(entry)
            )

    def checkpoint_manifest(self):
        """Crée SAUVEGARDE_NNN seulement si le manifeste a changé.

        Aucune purge automatique n'est faite : les checkpoints s'accumulent
        et leur suppression reste une décision manuelle.
        """
        parent = self.root / "data" / "saves"
        parent.mkdir(parents=True, exist_ok=True)
        existing = sorted(
            path for path in parent.glob("SAUVEGARDE_*") if path.is_dir()
        )
        source = self.root / "manifest.json"
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        if existing:
            last = existing[-1] / "manifest.json"
            if last.is_file() and (
                hashlib.sha256(last.read_bytes()).hexdigest() == digest
            ):
                LOGGER.info(
                    "Manifeste inchangé : pas de nouveau checkpoint "
                    "(%d au total).", len(existing),
                )
                return
        number = 1
        while (parent / f"SAUVEGARDE_{number:03d}").exists():
            number += 1
        destination = parent / f"SAUVEGARDE_{number:03d}"
        destination.mkdir()
        shutil.copy2(source, destination / "manifest.json")
        atomic_write(
            destination / "metadata.json",
            json.dumps({
                "created_at": datetime.now().astimezone().isoformat(),
                "reason": "Avant reprise ou nouvelle tentative",
                "type": "Checkpoint logique ; captures conservées",
                "tests": "non exécutés automatiquement",
                "manifest_sha256": digest,
            }, ensure_ascii=False, indent=2).encode("utf-8"),
        )
        LOGGER.info(
            "Checkpoint %s créé (%d au total).",
            destination.name, len(existing) + 1,
        )

    def save(self):
        self.data["updated_at"] = datetime.now().astimezone().isoformat()
        for entry in self.data.get("pages", []):
            if "error" in entry:
                entry["error"] = sanitize_data(entry["error"])
        for attempt in self.data.get("attempts", []):
            old = attempt.get("record")
            if isinstance(old, dict) and "error" in old:
                old["error"] = sanitize_data(old["error"])
        atomic_write(
            self.root / "manifest.json",
            json.dumps(
                self.data, ensure_ascii=False, indent=2, allow_nan=False
            ).encode("utf-8"),
        )

    @property
    def records(self):
        return [PageRecord(**entry) for entry in self.data["pages"]]

    @property
    def stats(self):
        records = self.records
        return Stats(
            attempted=len(records),
            crawled=sum(
                r.status in {"success", "capture_error", "degraded"} for r in records
            ),
            screenshots=sum(bool(r.screenshot) for r in records),
            errors=sum(
                r.status in {"error", "capture_error", "degraded"} for r in records
            ),
            warnings=self.data.get("warnings", 0),
            blocked=sum(r.status == "blocked" for r in records),
        )

    def begin(self):
        node = self.data["pending"].pop(0)
        self.data["active"] = node
        self.data["state"] = "running"
        self.save()
        return node

    def put_record(self, record):
        """Remplace un résultat sans perdre l'ancienne tentative."""
        key = record_key(record)
        entry = asdict(record)
        entry["error"] = sanitize_data(entry.get("error", ""))
        for form in entry.get("forms", []):
            if isinstance(form, dict) and "action" in form:
                form["action"] = redact_text(str(form["action"]))
        entry["discovered_via"] = self.discovery(
            entry["url"], record_key(entry)
        )
        for index, old in enumerate(self.data["pages"]):
            if record_key(old) == key:
                if old != entry:
                    self.data["attempts"].append({
                        "archived_at": datetime.now().astimezone().isoformat(),
                        "record": old,
                    })
                self.data["pages"][index] = entry
                return
        self.data["pages"].append(entry)

    def complete(self, record, links, details=None):
        """Enregistre un résultat, ses relations et ses liens à planifier.

        details (optionnel) : {"internal": {url: {"text", "new_window"}},
        "external": [{"target", "text", "new_window"}]} ; ajoute aux edges
        `new_window`/`text` et alimente `external_links`, sans changer la
        sémantique de source/target.
        """
        details = details or {}
        self.put_record(record)
        if record.status in {"success", "capture_error", "degraded"}:
            if record.url not in self.data["links_captured_for"]:
                self.data["links_captured_for"].append(record.url)
            internal = details.get("internal", {})
            for target in links:
                key = (record.url, target)
                extra = internal.get(target, {})
                edge = self._edge_index.get(key)
                if edge is None:
                    edge = {"source": record.url, "target": target}
                    self._edge_keys.add(key)
                    self._edge_index[key] = edge
                    self._linked.add(target)
                    self.data["edges"].append(edge)
                if extra.get("new_window"):
                    edge["new_window"] = True
                text = str(extra.get("text") or "")[:LINK_TEXT_LIMIT]
                if text and not edge.get("text"):
                    edge["text"] = redact_text(text)
                self._merge_context(edge, extra)
            self._store_external(record.url, details.get("external", []))

        pending = self.data["pending"]
        scheduled = set(self.data["scheduled"])
        # Un lien réel promeut une URL planifiée seulement par le sitemap.
        promoted = []
        if self._sitemap_urls:
            waiting = {
                node["url"]: node for node in pending
                if node.get("via") == "sitemap"
            }
            for url in links:
                node = waiting.pop(url, None)
                if node is not None:
                    pending.remove(node)
                    promoted.append({
                        "url": url, "depth": record.depth + 1,
                        "parent": record.url,
                    })
        fresh = list(promoted)
        for url in links:
            if url in scheduled:
                continue
            if len(scheduled) >= self.config.max_pages:
                # Les liens priment : on libère une place prise par une URL
                # du sitemap (elle reste dans sitemap.in_scope pour une reprise).
                evicted = next((
                    node for node in reversed(pending)
                    if node.get("via") == "sitemap"
                ), None)
                if evicted is None:
                    break
                pending.remove(evicted)
                scheduled.discard(evicted["url"])
                self.data["scheduled"].remove(evicted["url"])
            scheduled.add(url)
            self.data["scheduled"].append(url)
            fresh.append({
                "url": url,
                "depth": record.depth + 1,
                "parent": record.url,
            })
        # Les liens passent avant les URL issues du sitemap.
        position = next(
            (i for i, node in enumerate(pending)
             if node.get("via") == "sitemap"),
            len(pending),
        )
        pending[position:position] = fresh
        self.refresh_discovery()
        self.data["active"] = None
        self.save()

    @staticmethod
    def _merge_context(entry, info):
        """Fusion additive de `zones` (union) et `visible` (OU) ; sans
        observation, l'entrée reste inchangée (= inconnu)."""
        zones = info.get("zones")
        if isinstance(zones, (list, tuple, set)):
            merged = {z for z in zones if isinstance(z, str)}
            merged |= {
                z for z in entry.get("zones", []) if isinstance(z, str)
            }
            if merged:
                entry["zones"] = sorted(merged)
        if "visible" in info:
            entry["visible"] = bool(entry.get("visible")) or bool(
                info["visible"]
            )

    def _store_external(self, source, external):
        existing = {
            (item.get("source"), item.get("target")): item
            for item in self.data["external_links"]
            if isinstance(item, dict)
        }
        seen = set(existing)
        added = 0
        for item in external:
            if added >= EXTERNAL_LINKS_PER_PAGE or len(
                self.data["external_links"]
            ) >= EXTERNAL_LINKS_TOTAL:
                break
            target = redact_text(str(item.get("target", "")))
            if target and (source, target) in existing:
                self._merge_context(existing[(source, target)], item)
                continue
            if not target or (source, target) in seen:
                continue
            seen.add((source, target))
            entry = {"source": source, "target": target}
            text = str(item.get("text") or "")[:LINK_TEXT_LIMIT]
            if text:
                entry["text"] = redact_text(text)
            if item.get("new_window"):
                entry["new_window"] = True
            self._merge_context(entry, item)
            existing[(source, target)] = entry
            self.data["external_links"].append(entry)
            added += 1

    def queue_retry(self, urls):
        """Place les problèmes sélectionnés en tête, sans retirer leur résultat."""
        wanted = set(urls)
        nodes = []
        for record in self.records:
            key = record_key(record)
            if key in wanted and record.status in {
                "error", "capture_error", "blocked", "degraded"
            }:
                nodes.append({
                    "url": key,
                    "depth": record.depth,
                    "parent": record.parent,
                })
        selected = {node["url"] for node in nodes}
        self.data["pending"] = nodes + [
            node for node in self.data["pending"]
            if node["url"] not in selected
        ]
        self.save()
        return selected
