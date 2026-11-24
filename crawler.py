"""Crawler BFS avec diagnostics, exclusions explicites et reprise."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import math
import re
import sys
import threading
import time
import traceback
import uuid
import zlib
import xml.etree.ElementTree as ET
from dataclasses import asdict
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import (
    quote, unquote, urldefrag, urljoin, urlsplit, urlunsplit,
)

from playwright.async_api import (
    Error as PlaywrightError,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)

from crawl_assets import (
    SITEMAP_NS, PageRecord, atomic_write, export_results,
    image_metadata, screenshot_name, screenshot_relative_path, write_sitemap,
)
from crawl_diagnostics import (
    TRANSIENT_NETWORK_MARKERS, redact_text, sanitize_data,
)
from crawl_state import (
    LINK_TEXT_LIMIT, SITEMAP_SCOPE_LIMIT, Config, RunStore, Stats,
    empty_sitemap, read_manifest, record_key,
)
from robots_policy import BOT_AGENT, RobotsPolicy, StopRequested

LOGGER = logging.getLogger("crawler")

EXCLUDED_EXTENSIONS = frozenset("""
.pdf .zip .gz .tar .rar .7z .bz2 .xz
.png .jpg .jpeg .gif .webp .svg .ico .avif .bmp .tif .tiff
.mp3 .mp4 .webm .ogg .wav .avi .mov .m4a
.css .js .mjs .json .xml .txt .csv
.woff .woff2 .ttf .otf .eot
.doc .docx .xls .xlsx .ppt .pptx .exe .dmg .iso
""".split())

RENDER_SCRIPT = r"""
async () => {
    const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
    const deadline = performance.now() + 6000;
    let bottomChecks = 0;
    while (performance.now() < deadline) {
        window.scrollBy(0, Math.max(200, window.innerHeight * 0.8));
        await sleep(150);
        const height = document.scrollingElement.scrollHeight;
        const bottom = window.scrollY + window.innerHeight >= height - 3;
        bottomChecks = bottom ? bottomChecks + 1 : 0;
        if (bottomChecks >= 2) break;
    }
    window.scrollTo(0, 0);
    await sleep(150);
    const images = Array.from(document.images, image => {
        if (image.complete) return Promise.resolve();
        return new Promise(resolve => {
            image.addEventListener("load", resolve, {once:true});
            image.addEventListener("error", resolve, {once:true});
        });
    });
    const resources = await Promise.race([
        Promise.all([document.fonts.ready, ...images]).then(() => true),
        sleep(4000).then(() => false)
    ]);
    const dom = await new Promise(resolve => {
        let quiet, maximum, observer;
        const finish = stable => {
            clearTimeout(quiet);
            clearTimeout(maximum);
            observer.disconnect();
            resolve(stable);
        };
        observer = new MutationObserver(() => {
            clearTimeout(quiet);
            quiet = setTimeout(() => finish(true), 500);
        });
        observer.observe(document.documentElement, {
            subtree:true, childList:true, attributes:true, characterData:true
        });
        quiet = setTimeout(() => finish(true), 500);
        maximum = setTimeout(() => finish(false), 3000);
    });
    return {resources, dom, scroll:bottomChecks >= 2};
}
"""

# Collecte des formulaires dans le DOM rendu : jamais de valeur, jamais de
# soumission. Les accesseurs natifs évitent le « DOM clobbering ».
FORMS_SCRIPT = r"""
() => {
    const attr = (el, name) => Element.prototype.getAttribute.call(el, name);
    const elements = Object.getOwnPropertyDescriptor(
        HTMLFormElement.prototype, "elements").get;
    const all = Array.from(document.querySelectorAll("form"));
    return all.slice(0, 30).map(form => {
        let action;
        try {
            action = new URL(attr(form, "action") || "", document.baseURI).href;
        } catch (error) {
            action = document.URL;
        }
        const types = [];
        let count = 0, password = false;
        for (const field of Array.from(elements.call(form))) {
            let type;
            if (field instanceof HTMLInputElement) {
                type = String(field.type || "text").toLowerCase();
            } else if (field instanceof HTMLSelectElement) {
                type = "select";
            } else if (field instanceof HTMLTextAreaElement) {
                type = "textarea";
            } else {
                continue;
            }
            count += 1;
            if (type === "password") password = true;
            if (!types.includes(type) && types.length < 30) types.push(type);
        }
        const method = String(attr(form, "method") || "get")
            .trim().toLowerCase() === "post" ? "POST" : "GET";
        return {action, method, field_count: count,
                field_types: types, has_password: password};
    });
}
"""

LINKS_SCRIPT = r"""
(anchors, maxLinks) => {
    const ZONES = [
        ["nav", "nav, [role=navigation]"],
        ["header", "header, [role=banner]"],
        ["footer", "footer, [role=contentinfo]"],
        ["aside", "aside, [role=complementary]"],
    ];
    const HIDING = "[hidden], [aria-hidden=true], [inert]";
    const zoneOf = a => {
        for (let el = a.parentElement; el; el = el.parentElement) {
            for (const [zone, selector] of ZONES) {
                if (el.matches(selector)) return zone;
            }
        }
        return "main";
    };
    const hiddenOf = a => {
        if (a.getClientRects().length === 0) return true;
        let el = a;
        for (let depth = 0; el && depth < 25; depth++, el = el.parentElement) {
            const style = getComputedStyle(el);
            if (style.visibility === "hidden"
                || style.visibility === "collapse") return true;
            if (parseFloat(style.opacity) === 0) return true;
            if (el.matches(HIDING)) return true;
            if (el.tagName === "DETAILS" && !el.open) {
                const summary = a.closest("summary");
                if (!(summary && summary.parentElement === el)) return true;
            }
        }
        return false;
    };
    const valid = anchors.filter(a => typeof a.href === "string");
    const items = valid.slice(0, maxLinks).map(a => ({
        href: a.href,
        blank: String(a.getAttribute("target") || "")
            .trim().toLowerCase() === "_blank",
        text: String(a.textContent || a.getAttribute("aria-label")
            || a.getAttribute("title") || "")
            .replace(/\s+/g, " ").trim().slice(0, 200),
        zone: zoneOf(a),
        hidden: hiddenOf(a),
    }));
    return {items, total: valid.length};
}
"""

MAX_FORMS_PER_PAGE = 30
MAX_LINKS_EVALUATED = 5000
LINK_ZONES = ("aside", "footer", "header", "main", "nav")
MAX_EXTERNAL_PER_PAGE = 200
MAX_REDIRECT_CHAIN = 12          # 11 sauts + destination non suivie

SITEMAP_MAX_BYTES = 10 * 1024 * 1024
SITEMAP_MAX_FILES = 50
SITEMAP_MAX_DEPTH = 2
SITEMAP_MAX_URLS = 50_000
SITEMAP_REDIRECTS = 3


class CrawlError(Exception):
    """Erreur récupérable."""


class RobotsDenied(CrawlError):
    """Interdiction robots.txt."""


class ExternalDestination(CrawlError):
    """Redirection valide mais extérieure au périmètre."""


class ResourceExcluded(CrawlError):
    """Ressource qui n'est pas une page HTML à capturer."""


class DownloadDetected(ResourceExcluded):
    """Réponse ou événement Playwright indiquant un téléchargement."""


class HTTPResponseError(CrawlError):
    def __init__(self, response):
        self.response = response
        super().__init__(
            f"HTTP {response.status} {response.status_text} pour {response.url}"
        )


def origin(url):
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError("URL HTTP(S) absolue attendue.")
    if parts.username is not None or parts.password is not None:
        raise ValueError("Identifiants intégrés interdits.")
    return (
        parts.scheme,
        parts.hostname.encode("idna").decode("ascii").lower(),
        parts.port or (443 if parts.scheme == "https" else 80),
    )


def normalize_url(value, base):
    value = value.strip()
    if not value or value.startswith("#"):
        return None
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        return None
    if re.search(r"%(?![0-9a-fA-F]{2})", value):
        return None
    try:
        absolute = urljoin(base, value)
        parts = urlsplit(absolute)
        scheme, host, port = origin(absolute)
        if (scheme, host, port) != origin(base):
            return None
        if Path(unquote(parts.path)).suffix.lower() in EXCLUDED_EXTENSIONS:
            return None
        netloc = f"[{host}]" if ":" in host else host
        if port != (443 if scheme == "https" else 80):
            netloc += f":{port}"
        result = urlunsplit((
            scheme, netloc,
            quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~"),
            quote(parts.query, safe="/?%:@!$&'()*+,;=-._~"),
            "",
        ))
        return result if len(result) < 2048 else None
    except (ValueError, UnicodeError):
        return None


def in_origin(url, base):
    """Même origine que base (sans tenir compte des extensions exclues)."""
    try:
        return origin(url) == origin(base)
    except (ValueError, UnicodeError):
        return False


class SitemapRejected(Exception):
    """Document sitemap refusé (message affichable)."""


def parse_sitemap(data):
    """Analyse sûre d'un sitemap : (type, [loc]) ; SitemapRejected sinon.

    Refuse DOCTYPE/ENTITY, octets nuls (encodages exotiques), documents
    et contenus décompressés supérieurs à SITEMAP_MAX_BYTES. N'ajoute aucune
    dépendance ; aucun accès réseau ni fichier pendant l'analyse.
    """
    if len(data) > SITEMAP_MAX_BYTES:
        raise SitemapRejected("fichier supérieur à 10 Mio")
    if data[:2] == b"\x1f\x8b":
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        try:
            data = decoder.decompress(data, SITEMAP_MAX_BYTES + 1)
        except zlib.error as exc:
            raise SitemapRejected("archive gzip invalide") from exc
        if len(data) > SITEMAP_MAX_BYTES or decoder.unconsumed_tail:
            raise SitemapRejected("contenu décompressé supérieur à 10 Mio")
    if b"\x00" in data:
        raise SitemapRejected("encodage non pris en charge")
    lowered = data.lower()
    if b"<!doctype" in lowered or b"<!entity" in lowered:
        raise SitemapRejected("DOCTYPE/ENTITY interdit")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise SitemapRejected("XML invalide") from exc

    def local(tag):
        return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""

    kind = local(root.tag)
    if kind not in {"urlset", "sitemapindex"}:
        raise SitemapRejected("racine XML inattendue")
    wanted = "url" if kind == "urlset" else "sitemap"
    locs = []
    for entry in root:
        if local(entry.tag) != wanted:
            continue
        for child in entry:
            if local(child.tag) == "loc" and (child.text or "").strip():
                locs.append(child.text.strip())
                break
    return kind, locs


def prepare_output(directory):
    directory.mkdir(parents=True, exist_ok=True)
    for name in ("manifest.json", "sitemap.xml", "sitemap_seo.xml"):
        if (directory / name).exists():
            raise FileExistsError(f"{name} existe déjà.")
    screenshots = directory / "screenshots"
    if screenshots.exists() and (
        not screenshots.is_dir() or any(screenshots.iterdir())
    ):
        raise FileExistsError("screenshots n'est pas vide.")
    screenshots.mkdir(exist_ok=True)


async def native_user_agent(browser):
    context = await browser.new_context()
    try:
        page = await context.new_page()
        value = await page.evaluate("navigator.userAgent")
        if not isinstance(value, str) or not value:
            raise RuntimeError("User-Agent natif indisponible.")
        return value
    finally:
        await context.close()


def failure_status(exc):
    if isinstance(exc, RobotsDenied):
        return "blocked"
    if isinstance(exc, ExternalDestination):
        return "external"
    if isinstance(exc, ResourceExcluded):
        return "resource"
    return "error"


FAILURE_CATEGORIES = (
    "internal", "network", "timeout", "http_404", "http_410",
    "http_401_403", "http_429", "http_5xx", "robots",
    "external_redirect", "download", "capture_failed",
)
# Seules ces catégories justifient une nouvelle tentative automatique.
AUTO_RETRY_CATEGORIES = frozenset({"network", "timeout", "http_429", "http_5xx"})
MAX_RETRIES = 5
BACKOFF_BASE = 1.0
BACKOFF_CAP = 30.0
RETRY_AFTER_CAP = 120.0
_TIMEOUT_MARKERS = ("timeout", "timed out", "etimedout", "err_timed_out")
_NETWORK_MARKERS = tuple(m.lower() for m in TRANSIENT_NETWORK_MARKERS) + (
    "net::", "enotfound", "socket hang up", "err_name_not_resolved",
    "err_internet_disconnected", "err_network",
)


def _status_category(status):
    if status == 404:
        return "http_404"
    if status == 410:
        return "http_410"
    if status in {401, 403}:
        return "http_401_403"
    if status == 429:
        return "http_429"
    if 500 <= status < 600:
        return "http_5xx"
    return "internal"


def classify_failure(value):
    """Catégorie moteur d'une exception ou d'un statut HTTP (entier)."""
    if isinstance(value, int) and not isinstance(value, bool):
        return _status_category(value)
    if isinstance(value, HTTPResponseError):
        return _status_category(value.response.status)
    if isinstance(value, RobotsDenied):
        return "robots"
    if isinstance(value, ExternalDestination):
        return "external_redirect"
    if isinstance(value, ResourceExcluded):
        return "download"
    if isinstance(value, CrawlError):
        return "internal"
    if isinstance(value, (PlaywrightError, OSError, asyncio.TimeoutError)):
        text = str(value).lower()
        if "download is starting" in text:
            return "download"
        if isinstance(
            value, (PlaywrightTimeoutError, asyncio.TimeoutError)
        ) or any(marker in text for marker in _TIMEOUT_MARKERS):
            return "timeout"
        if isinstance(value, ConnectionError) or any(
            marker in text for marker in _NETWORK_MARKERS
        ):
            return "network"
    return "internal"


def parse_retry_after(value, now=None):
    """Retry-After (secondes ou date HTTP) -> secondes plafonnées, ou None."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        if re.fullmatch(r"[0-9]{1,9}", text):
            seconds = float(text)
        else:
            moment = parsedate_to_datetime(text)
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            now = now or datetime.now(timezone.utc)
            seconds = (moment - now).total_seconds()
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if not math.isfinite(seconds):
        return None
    return min(max(seconds, 0.0), RETRY_AFTER_CAP)


def backoff_delay(attempt, base=BACKOFF_BASE, cap=BACKOFF_CAP, key=""):
    """Backoff exponentiel plafonné, jitter déterministe dans [50 %, 100 %]."""
    raw = min(cap, base * (2 ** min(max(attempt, 0), 30)))
    digest = hashlib.sha256(f"{key}|{attempt}".encode("utf-8")).digest()
    fraction = int.from_bytes(digest[:4], "big") / 0xFFFFFFFF
    return min(cap, raw * (0.5 + 0.5 * fraction))


def effective_retries(config):
    try:
        value = int(getattr(config, "retries", 2))
    except (TypeError, ValueError):
        value = 2
    return min(max(value, 0), MAX_RETRIES)


def should_auto_retry(category, attempt, retries):
    """Vrai seulement pour une catégorie transitoire et un budget restant."""
    return (
        category in AUTO_RETRY_CATEGORIES
        and attempt < min(max(retries, 0), MAX_RETRIES)
    )


def preserve_success(store, record):
    """Règle de fusion : un échec ne remplace pas une capture réussie.

    Retourne l'enregistrement à conserver. Si le résultat courant est un
    succès avec screenshot présent et que la nouvelle tentative est un échec
    ou une capture dégradée, la tentative est archivée dans attempts et
    l'ancien résultat est conservé.
    """
    if record.status not in {
        "error", "capture_error", "degraded", "blocked"
    }:
        return record
    key = record_key(record)
    for entry in store.data["pages"]:
        if record_key(entry) != key:
            continue
        if entry.get("status") != "success" or not entry.get("screenshot"):
            return record
        try:
            valid = (store.root / entry["screenshot"]).is_file()
        except (OSError, ValueError):
            valid = False
        if not valid:
            return record
        failed = asdict(record)
        failed["error"] = sanitize_data(failed.get("error", ""))
        store.data["attempts"].append({
            "archived_at": datetime.now().astimezone().isoformat(),
            "record": failed,
            "kept_previous_success": True,
        })
        return PageRecord(**entry)
    return record


class _Retry:
    """Échec transitoire d'une tentative intermédiaire (non enregistré)."""

    def __init__(self, exc, category):
        self.exc = exc
        self.category = category


class Crawler:
    """Moteur commun au CLI et au workflow en deux phases."""

    def __init__(self, config, store, policy, emit, stop):
        self.config = config
        self.store = store
        self.policy = policy
        self.emit = emit
        self.stop = stop
        self.current_stage = "Initialisation"
        self.navigation = []
        self.link_info = {}
        self.backoff_base = BACKOFF_BASE
        self.backoff_cap = BACKOFF_CAP

    def notify(self, kind, **data):
        if self.emit:
            self.emit({"kind": kind, **data})

    def log(self, message, level="INFO"):
        message = redact_text(str(message))
        LOGGER.log(getattr(logging, level), "%s", message)
        self.notify("log", message=message, level=level)
        if level == "WARNING":
            self.store.data["warnings"] += 1

    def stage(self, name, state="en cours"):
        self.current_stage = name
        self.notify("stage", name=name, state=state)

    def redirect_chain(self):
        """[{url, status}] observé ; vide s'il n'y a eu aucune redirection.

        URL telles qu'observées. status None : destination non suivie
        (externe, interdite, refusée). Borné à MAX_REDIRECT_CHAIN.
        """
        chain = [
            {"url": info["source"], "status": info.get("status")}
            for info in self.navigation
            if isinstance(info, dict) and "source" in info
        ]
        if self.navigation and self.navigation[-1].get("target"):
            chain.append({"url": self.navigation[-1]["target"], "status": None})
        return chain[:MAX_REDIRECT_CHAIN] if len(chain) >= 2 else []

    async def collect_forms(self, page):
        """Formulaires du DOM rendu, sans valeurs ; jamais fatal."""
        try:
            raw = await asyncio.wait_for(page.evaluate(FORMS_SCRIPT), timeout=8)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - la collecte reste optionnelle
            self.log(
                f"Collecte des formulaires impossible : {type(exc).__name__}",
                "WARNING",
            )
            return []
        forms = []
        for item in raw[:MAX_FORMS_PER_PAGE] if isinstance(raw, list) else []:
            if not isinstance(item, dict):
                continue
            action = str(item.get("action") or "")[:2048]
            types = [str(t)[:40] for t in item.get("field_types", [])][:30]
            forms.append({
                "action": redact_text(action),
                "method": "POST" if item.get("method") == "POST" else "GET",
                "field_count": int(item.get("field_count") or 0),
                "field_types": list(dict.fromkeys(types)),
                "has_password": bool(item.get("has_password")),
                "internal": in_origin(action, self.config.url),
            })
        return forms

    def parse_links(self, items):
        """Liens internes (normalisés) + détails, et liens externes bornés."""
        links, internal, external = [], {}, {}
        for item in items:
            if not isinstance(item, dict) or not isinstance(
                item.get("href"), str
            ):
                continue
            text = str(item.get("text") or "")[:LINK_TEXT_LIMIT]
            blank = bool(item.get("blank"))
            zone = item.get("zone")
            zone = zone if zone in LINK_ZONES else None
            shown = item.get("hidden") is not True
            normalized = normalize_url(item["href"], self.config.url)
            if normalized:
                links.append(normalized)
                info = internal.setdefault(
                    normalized, {"text": "", "new_window": False,
                                 "zones": set(), "visible": False}
                )
                if zone:
                    info["zones"].add(zone)
                info["visible"] = info["visible"] or shown
                info["new_window"] = info["new_window"] or blank
                info["text"] = info["text"] or text
                continue
            target = urldefrag(item["href"].strip())[0]
            if (
                target and len(target) < 2048
                and urlsplit(target).scheme in {"http", "https"}
                and not in_origin(target, self.config.url)
                and (target in external or len(external) < MAX_EXTERNAL_PER_PAGE)
            ):
                try:
                    origin(target)
                except (ValueError, UnicodeError):
                    continue
                info = external.setdefault(
                    target,
                    {"target": target, "text": "", "new_window": False,
                     "zones": set(), "visible": False},
                )
                if zone:
                    info["zones"].add(zone)
                info["visible"] = info["visible"] or shown
                info["new_window"] = info["new_window"] or blank
                info["text"] = info["text"] or text
        for info in (*internal.values(), *external.values()):
            info["zones"] = sorted(info["zones"])
        return (
            list(dict.fromkeys(links)),
            {"internal": internal, "external": list(external.values())},
        )

    async def navigate(self, page, url):
        """Contrôle chaque destination principale avant son accès."""
        state = {
            "expected": url, "redirect": None, "failure": None,
            "download": None,
        }
        self.navigation = []
        page.on(
            "download",
            lambda download: state.update(
                download=redact_text(str(download.url))
            ),
        )

        async def guard(route):
            request = route.request
            main = (
                request.is_navigation_request()
                and request.frame.parent_frame is None
            )
            if not main:
                await route.continue_()
                return

            response = None
            normalized = None
            try:
                normalized = normalize_url(request.url, self.config.url)
                if normalized != state["expected"]:
                    raise CrawlError(
                        f"Navigation spontanée refusée : {request.url}"
                    )
                if not self.policy.allowed(normalized):
                    raise RobotsDenied(f"robots.txt interdit {normalized}")
                await self.policy.wait()
                response = await route.fetch(
                    max_redirects=0, timeout=30_000
                )
                headers = response.headers
                info = {
                    "source": normalized,
                    "status": response.status,
                    "content_type": headers.get("content-type", ""),
                    "content_disposition": headers.get(
                        "content-disposition", ""
                    ),
                }
                self.navigation.append(info)

                if response.status in {301, 302, 303, 307, 308}:
                    location = headers.get("location")
                    if not location:
                        raise CrawlError("Redirection sans en-tête Location.")
                    target = urljoin(normalized, location)
                    info["target"] = target
                    try:
                        target_origin = origin(target)
                    except (ValueError, UnicodeError) as exc:
                        raise CrawlError(
                            f"Destination de redirection invalide : {target}"
                        ) from exc
                    if target_origin != origin(self.config.url):
                        raise ExternalDestination(
                            f"Redirection externe exclue : {normalized} → {target}"
                        )
                    resolved = normalize_url(target, self.config.url)
                    if resolved is None:
                        raise ResourceExcluded(
                            f"Destination non HTML ou non admissible : {target}"
                        )
                    if not self.policy.allowed(resolved):
                        raise RobotsDenied(
                            f"robots.txt interdit la redirection : {resolved}"
                        )
                    state["redirect"] = resolved
                    self.log(
                        f"Redirection HTTP {response.status} : "
                        f"{normalized} → {resolved}"
                    )
                    await route.abort("aborted")
                    return

                mime = headers.get("content-type", "").split(";", 1)[0]
                attachment = headers.get(
                    "content-disposition", ""
                ).lower().startswith("attachment")
                if 200 <= response.status < 300 and (
                    attachment
                    or mime.strip().lower() not in {
                        "text/html", "application/xhtml+xml"
                    }
                ):
                    raise DownloadDetected(
                        f"Ressource exclue : {normalized} ; "
                        f"Content-Type={mime or 'absent'} ; "
                        f"Content-Disposition="
                        f"{headers.get('content-disposition', 'absent')}"
                    )
                await route.fulfill(response=response)

            except asyncio.CancelledError:
                await self._abort_route(route, "aborted")
                raise
            except Exception as exc:
                if not isinstance(
                    exc, (PlaywrightError, CrawlError, StopRequested)
                ):
                    # Exception inattendue : cause assainie, route résolue.
                    exc = CrawlError(redact_text(
                        f"Erreur interne du garde de navigation "
                        f"({type(exc).__name__}) :\n{exc}"
                    ))
                # Chaîne et destination exactes avant l'abandon de la route.
                if not any(
                    item.get("source") == (normalized or request.url)
                    for item in self.navigation
                ):
                    self.navigation.append({
                        "source": normalized or request.url,
                        "refused": classify_failure(exc),
                    })
                state["failure"] = exc
                await self._abort_route(route, "blockedbyclient")
            finally:
                if response is not None:
                    try:
                        await response.dispose()
                    except PlaywrightError:
                        pass

        await page.route("**/*", guard)
        current = url
        visited = set()
        for _ in range(11):
            if current in visited:
                raise CrawlError("Boucle de redirections.")
            visited.add(current)
            state.update(expected=current, redirect=None, failure=None)
            self.log(f"Navigation demandée : {current}")
            try:
                response = await page.goto(
                    current, wait_until="domcontentloaded", timeout=45_000
                )
            except PlaywrightError as exc:
                if state["failure"] is not None:
                    raise state["failure"]
                if state["redirect"]:
                    current = state["redirect"]
                    continue
                if state["download"] or "download is starting" in str(
                    exc
                ).lower():
                    raise DownloadDetected(
                        "Téléchargement détecté (navigation vers un "
                        f"fichier) : {state['download'] or current}"
                    ) from exc
                raise
            if state["failure"] is not None:
                raise state["failure"]
            return response, current
        raise CrawlError("Plus de dix redirections HTTP.")

    async def _abort_route(self, route, reason):
        try:
            await route.abort(reason)
        except PlaywrightError:
            pass  # route déjà résolue ou page fermée

    async def collect_diagnostic(self, page, node, exc):
        """Diagnostic borné ; ne remplace jamais l'erreur initiale."""
        try:
            return await asyncio.wait_for(
                self._collect_diagnostic(page, node, exc), timeout=25
            )
        except asyncio.CancelledError:
            raise
        except Exception as secondary:
            self.log(
                "Diagnostic secondaire échoué (erreur initiale conservée) : "
                f"{type(secondary).__name__}",
                "WARNING",
            )
            return ""

    async def _collect_diagnostic(self, page, node, exc):
        identifier = (
            datetime.now().strftime("%Y%m%d_%H%M%S")
            + "_" + uuid.uuid4().hex[:8]
        )
        folder = self.config.output_dir / "diagnostics" / identifier
        report = {
            "created_at": datetime.now().astimezone().isoformat(),
            "requested_url": node["url"],
            "browser_url": page.url,
            "depth": node["depth"],
            "stage": self.current_stage,
            "category": classify_failure(exc),
            "exception_type": type(exc).__name__,
            "message": str(exc),
            "navigation": list(self.navigation),
            "traceback": "".join(traceback.format_exception(
                type(exc), exc, exc.__traceback__
            )),
            "http": None,
            "page": None,
            "diagnostic_errors": [],
        }
        if isinstance(exc, HTTPResponseError):
            response = exc.response
            report["http"] = {
                "url": response.url,
                "status": response.status,
                "status_text": response.status_text,
                "headers": {
                    key: value for key, value in response.headers.items()
                    if key in {
                        "content-type", "content-length",
                        "retry-after", "x-request-id",
                    }
                },
            }

        # Pas d'évaluation dans une page vierge après navigation annulée.
        if not page.is_closed() and page.url != "about:blank":
            try:
                report["page"] = await asyncio.wait_for(
                    page.evaluate("""() => ({
                        title: document.title,
                        text_excerpt: (
                            document.body ? document.body.innerText : ""
                        ).slice(0, 4000)
                    })"""),
                    timeout=3,
                )
            except Exception as diagnostic_exc:
                report["diagnostic_errors"].append(
                    f"{type(diagnostic_exc).__name__}: {diagnostic_exc}"
                )

        try:
            folder.mkdir(parents=True, exist_ok=False, mode=0o700)
            if not page.is_closed() and page.url != "about:blank":
                try:
                    image = await asyncio.wait_for(page.screenshot(
                        type="png", full_page=False, timeout=5_000
                    ), timeout=8)
                    atomic_write(folder / "response.png", image)
                except Exception as diagnostic_exc:
                    report["diagnostic_errors"].append(
                        f"{type(diagnostic_exc).__name__}: {diagnostic_exc}"
                    )
            destination = folder / "report.json"
            atomic_write(
                destination,
                json.dumps(
                    sanitize_data(report), ensure_ascii=False, indent=2
                ).encode("utf-8"),
            )
            self.log(
                f"{exc}\nNavigation : "
                f"{json.dumps(self.navigation, ensure_ascii=False)}\n"
                f"Rapport : {destination.resolve()}",
                "ERROR" if failure_status(exc) == "error" else "INFO",
            )
            return str(destination.resolve())
        except OSError as diagnostic_exc:
            self.log(f"Diagnostic non enregistré : {diagnostic_exc}", "WARNING")
            return ""

    async def prepare_page(self, page):
        self.stage("Rendu")
        try:
            await page.wait_for_load_state("load", timeout=8_000)
        except PlaywrightTimeoutError:
            self.log("Événement load non atteint.", "WARNING")
        try:
            state = await asyncio.wait_for(
                page.evaluate(RENDER_SCRIPT), timeout=16
            )
            if not all(state.values()):
                self.log(f"Rendu partiellement stabilisé : {state}", "WARNING")
        except asyncio.TimeoutError:
            self.log("Préparation visuelle limitée à 16 s.", "WARNING")
        self.stage("Rendu", "terminé")

    async def capture(self, page, url, title, depth):
        relative = screenshot_relative_path(url, title, depth)
        destination = self.config.output_dir / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        self.stage("Capture")
        if not destination.exists():
            content = await page.screenshot(
                type="png", full_page=True,
                animations="disabled", timeout=20_000,
            )
            atomic_write(destination, content)
        thumbnail, width, height = await asyncio.to_thread(
            image_metadata, self.config.output_dir, relative.as_posix()
        )
        self.stage("Capture", "terminé")
        if self.emit:
            acknowledged = threading.Event()
            self.notify(
                "screenshot", path=str(destination.resolve()),
                acknowledged=acknowledged,
            )
            deadline = time.monotonic() + 10
            while not acknowledged.is_set() and not self.stop.is_set():
                if time.monotonic() >= deadline:
                    self.log("Aperçu non confirmé sous 10 s.", "WARNING")
                    break
                await asyncio.sleep(0.05)
        return relative.as_posix(), thumbnail, width, height

    def check_stop(self):
        if self.stop.is_set():
            raise StopRequested()

    def degraded_allowed(self, response, final_attempt=True):
        """Capture dégradée : option explicite, 5xx avec HTML, dernier essai."""
        mime = response.headers.get("content-type", "").split(";", 1)[0]
        return bool(
            getattr(self.config, "capture_http_errors", False)
            and final_attempt
            and 500 <= response.status < 600
            and mime.strip().lower() in {"text/html", "application/xhtml+xml"}
        )

    @staticmethod
    def degraded_message(response):
        return (
            "Catégorie : http_5xx\n"
            f"Capture dégradée : HTTP {response.status} "
            f"{response.status_text} pour {response.url} ; "
            "le contenu reçu a été capturé mais la page n'est pas en succès."
        )

    async def sleep_interruptible(self, seconds):
        deadline = time.monotonic() + max(0.0, seconds)
        while True:
            self.check_stop()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            await asyncio.sleep(min(0.05, remaining))

    async def visit(self, page, node, final_attempt=True):
        url = node["url"]
        self.stage("Robots")
        if not self.policy.allowed(url):
            raise RobotsDenied(f"robots.txt interdit {url}")
        self.stage("Robots", "terminé")
        self.stage("Navigation")
        response, final_url = await self.navigate(page, url)
        if response is None:
            raise CrawlError("Navigation sans réponse HTTP.")
        self.log(
            f"Réponse : HTTP {response.status} "
            f"{response.status_text} — {response.url}"
        )
        degraded = False
        if not 200 <= response.status < 300:
            if not self.degraded_allowed(response, final_attempt):
                raise HTTPResponseError(response)
            degraded = True
        self.stage("Navigation", "terminé")
        self.check_stop()

        previous = {
            record.url for record in self.store.records
            if record.status == "success"
            and record_key(record) != url
        }
        if final_url in previous:
            return PageRecord(
                final_url, "Redirection déjà traitée", node["depth"],
                parent=node["parent"], requested_url=url, status="duplicate",
                redirect_chain=self.redirect_chain(),
            ), []

        await self.prepare_page(page)
        title = (await page.title()).strip() or "Sans titre"
        self.notify("title", title=title, url=final_url)
        self.stage("Liens")
        raw = await page.locator("a[href]").evaluate_all(
            LINKS_SCRIPT, MAX_LINKS_EVALUATED
        )
        items = raw.get("items", []) if isinstance(raw, dict) else []
        total = raw.get("total", 0) if isinstance(raw, dict) else 0
        if isinstance(total, int) and total > MAX_LINKS_EVALUATED:
            self.log(
                f"Liens évalués limités à {MAX_LINKS_EVALUATED} sur {total} ;"
                " surplus ignoré.", "WARNING",
            )
        links, self.link_info = self.parse_links(items)
        self.stage("Liens", "terminé")
        self.stage("Formulaires")
        forms = await self.collect_forms(page)
        self.stage("Formulaires", "terminé")

        screenshot = thumbnail = None
        width = height = 0
        status, error = "success", ""
        if degraded:
            status, error = "degraded", self.degraded_message(response)
        try:
            screenshot, thumbnail, width, height = await self.capture(
                page, final_url, title, node["depth"]
            )
        except (PlaywrightError, OSError, ValueError) as exc:
            status = "capture_error"
            error = f"Catégorie : capture_failed\n{exc}"
            if degraded:
                error += "\n" + self.degraded_message(response)
            diagnostic = await self.collect_diagnostic(page, node, exc)
            if diagnostic:
                error += f"\nRapport : {diagnostic}"
        return PageRecord(
            final_url, title, node["depth"], screenshot, thumbnail,
            width, height, node["parent"], url, status, error,
            forms=forms, redirect_chain=self.redirect_chain(),
        ), links

    def retry_delay(self, exc, attempt, url):
        """Retry-After si fourni (plafonné), sinon backoff avec jitter."""
        if isinstance(exc, HTTPResponseError):
            delay = parse_retry_after(
                exc.response.headers.get("retry-after")
            )
            if delay is not None:
                return delay
        return backoff_delay(
            attempt, self.backoff_base, self.backoff_cap, key=url
        )

    async def process(self, context, node):
        """Traite une page avec retries bornés ; persistance à l'appelant."""
        url = node["url"]
        if normalize_url(url, self.config.url) != url:
            raise ValueError("URL invalide dans le manifeste.")
        retries = effective_retries(self.config)
        attempt = 0
        while True:
            outcome = await self._attempt(
                context, node, final_attempt=attempt >= retries
            )
            if isinstance(outcome, _Retry):
                delay = self.retry_delay(outcome.exc, attempt, url)
                self.log(
                    f"Tentative {attempt + 1}/{retries + 1} échouée "
                    f"({outcome.category}) : {url} — {outcome.exc} ; "
                    f"nouvelle tentative dans {delay:.1f} s"
                )
                await self.sleep_interruptible(delay)
                attempt += 1
                continue
            return outcome

    async def _attempt(self, context, node, final_attempt):
        url = node["url"]
        page = await context.new_page()
        page.set_default_timeout(10_000)
        self.navigation = []
        self.link_info = {}
        try:
            return await self.visit(page, node, final_attempt)
        except StopRequested:
            raise
        except Exception as exc:
            category = classify_failure(exc)
            if not final_attempt and category in AUTO_RETRY_CATEGORIES:
                return _Retry(exc, category)
            status = failure_status(exc)
            message = str(exc)
            if not isinstance(exc, (PlaywrightError, CrawlError)):
                message = f"{type(exc).__name__}:\n{message}"
            error = f"Catégorie : {category}\n{message}"
            if status != "blocked":
                diagnostic = await self.collect_diagnostic(page, node, exc)
                if diagnostic:
                    error += f"\nRapport : {diagnostic}"
            self.log(
                f"{status} ({category}) : {url} — {message}",
                "ERROR" if status == "error" else "INFO",
            )
            return PageRecord(
                url, url, node["depth"],
                parent=node["parent"], requested_url=url,
                status=status, error=error,
                redirect_chain=self.redirect_chain(),
            ), []
        finally:
            try:
                await page.close()
            except PlaywrightError as exc:
                self.log(f"Fermeture impossible : {exc}", "WARNING")

    async def fetch_sitemap_file(self, context, url):
        """(statut, octets, raison) ; robots.txt, délai et origine respectés."""
        current = url
        for _ in range(SITEMAP_REDIRECTS + 1):
            if not in_origin(current, self.config.url):
                return "refused", None, "origine différente du site"
            if not self.policy.allowed(current):
                return "denied", None, "interdit par robots.txt"
            await self.policy.wait()
            response = await context.request.get(
                current,
                headers={"User-Agent": BOT_AGENT},
                max_redirects=0, timeout=20_000,
            )
            try:
                status = response.status
                if status in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location", "")
                    if not location:
                        return "error", None, "redirection sans Location"
                    current = urljoin(current, location)
                    continue
                if status in {404, 410}:
                    return "absent", None, f"HTTP {status}"
                if status != 200:
                    return "error", None, f"HTTP {status}"
                try:
                    declared = int(response.headers.get("content-length", 0))
                except ValueError:
                    declared = 0
                if declared > SITEMAP_MAX_BYTES:
                    return "refused", None, "fichier supérieur à 10 Mio"
                body = await response.body()
            finally:
                await response.dispose()
            if len(body) > SITEMAP_MAX_BYTES:
                return "refused", None, "fichier supérieur à 10 Mio"
            return "ok", body, ""
        return "error", None, "trop de redirections"

    async def read_sitemaps(self, context):
        """Lit les sitemaps ; retourne le bloc manifeste. Ne lève pas d'échec
        de lecture (statut + raison par source) ; StopRequested se propage."""
        block = empty_sitemap()
        listed = self.policy.sitemaps()
        if listed:
            roots = listed
        else:
            parts = urlsplit(self.config.url)
            roots = [urlunsplit(
                (parts.scheme, parts.netloc, "/sitemap.xml", "", "")
            )]
        queue = [(url, 0) for url in roots]
        seen = set()
        sources, scope, other = [], {}, set()
        out_of_scope = denied = fetched = skipped = 0
        total = 0
        while queue:
            url, depth = queue.pop(0)
            if url in seen:
                continue
            seen.add(url)
            if fetched >= SITEMAP_MAX_FILES:
                skipped += 1
                continue
            fetched += 1
            entry = {"url": url, "status": "error", "urls": 0, "error": ""}
            sources.append(entry)
            try:
                status, body, reason = await self.fetch_sitemap_file(
                    context, url
                )
                entry.update(status=status, error=reason)
                if body is None:
                    continue
                kind, locs = parse_sitemap(body)
            except SitemapRejected as exc:
                entry.update(status="refused", error=str(exc))
                continue
            except (StopRequested, asyncio.CancelledError):
                raise
            except Exception as exc:  # noqa: BLE001 - jamais fatal pour le crawl
                entry.update(status="error", error=f"{type(exc).__name__}: {exc}")
                continue
            entry["urls"] = len(locs)
            if kind == "sitemapindex":
                if depth >= SITEMAP_MAX_DEPTH:
                    entry.update(
                        status="refused",
                        error="profondeur maximale d'index dépassée",
                    )
                    continue
                queue.extend((loc, depth + 1) for loc in locs)
                continue
            for loc in locs:
                if total >= SITEMAP_MAX_URLS:
                    entry["error"] = "tronqué à 50000 URL"
                    break
                normalized = normalize_url(loc, self.config.url)
                key = normalized or loc
                if key in scope or key in other:
                    continue
                total += 1
                if normalized is None:
                    other.add(key)
                    out_of_scope += 1
                elif not self.policy.allowed(normalized):
                    other.add(key)
                    denied += 1
                else:
                    scope[normalized] = True
        if skipped:
            sources.append({
                "url": "", "status": "refused", "urls": 0,
                "error": f"limite de {SITEMAP_MAX_FILES} fichiers : "
                         f"{skipped} ignoré(s)",
            })
        block.update(
            sources=sources, urls_total=total, urls_in_scope=len(scope),
            in_scope=list(scope)[:SITEMAP_SCOPE_LIMIT],
            out_of_scope_count=out_of_scope, robots_denied_count=denied,
            fetched_at=datetime.now().astimezone().isoformat(),
        )
        return block

    async def load_sitemap(self, context):
        """Avant le crawl : lit les sitemaps et planifie leurs URL en fin de file.

        Sans effet si désactivé, déjà lu, ou sans file d'attente. Un sitemap
        absent ou invalide ne fait jamais échouer l'exécution.
        """
        data = self.store.data
        if (
            not self.config.use_sitemap
            or data.get("sitemap", {}).get("fetched_at")
            or not data["pending"]
        ):
            return None
        self.stage("Sitemap")
        try:
            block = await self.read_sitemaps(context)
        except StopRequested:
            self.stop.set()
            return None
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            block = empty_sitemap()
            block["sources"] = [{
                "url": "", "status": "error", "urls": 0,
                "error": f"{type(exc).__name__}: {exc}",
            }]
            block["fetched_at"] = datetime.now().astimezone().isoformat()
        added = self.store.apply_sitemap(block)
        self.log(
            f"Sitemap : {block['urls_in_scope']} URL dans le périmètre, "
            f"{added} planifiée(s), {block['out_of_scope_count']} hors "
            f"périmètre, {block['robots_denied_count']} interdite(s)."
        )
        self.stage("Sitemap", "terminé")
        return block

    async def run(self, context, only_urls=None):
        for record in self.store.records:
            self.notify("record", record=asdict(record))
        while self.store.data["pending"] and not self.stop.is_set():
            if (
                only_urls is not None
                and self.store.data["pending"][0]["url"] not in only_urls
            ):
                break
            node = self.store.begin()
            self.notify(
                "page", url=node["url"], depth=node["depth"],
                attempted=len(self.store.data["pages"]) + 1,
                maximum=self.config.max_pages,
            )
            try:
                record, links = await self.process(context, node)
            except StopRequested:
                self.stop.set()
                break
            self.stage("Indexation")
            record = preserve_success(self.store, record)
            if record.status not in {"success", "degraded", "capture_error"}:
                links = []
            self.store.complete(record, links, self.link_info)
            self.stage("Indexation", "terminé")
            self.notify("record", record=asdict(record))
            self.notify("counts", **asdict(self.store.stats))


async def crawl(config, emit=None, stop=None):
    """Conserve le CLI historique : analyse et capture immédiate."""
    stop = stop if stop is not None else threading.Event()
    with RunStore(config) as store:
        try:
            async with async_playwright() as playwright:
                mobile = config.device == "mobile"
                kind = playwright.webkit if mobile else playwright.chromium
                browser = await kind.launch(headless=True)
                try:
                    options = (
                        dict(playwright.devices["iPhone 13"])
                        if mobile else
                        {"viewport": {"width": 1440, "height": 900}}
                    )
                    viewport = dict(options["viewport"])
                    if config.viewport_width is not None:
                        viewport["width"] = config.viewport_width
                    if config.viewport_height is not None:
                        viewport["height"] = config.viewport_height
                    agent = options.get("user_agent")
                    if not agent:
                        agent = await native_user_agent(browser)
                    options.update(
                        viewport=viewport, user_agent=f"{agent} {BOT_AGENT}",
                        accept_downloads=False, service_workers="block",
                    )
                    context = await browser.new_context(**options)
                    try:
                        policy = await RobotsPolicy.load(
                            context.request, config.url, config.delay,
                            config.robots, stop,
                        )
                        engine = Crawler(config, store, policy, emit, stop)
                        await engine.load_sitemap(context)
                        await engine.run(context)
                    finally:
                        await context.close()
                finally:
                    await browser.close()
            store.data["state"] = (
                "paused" if stop.is_set() else "completed"
            )
        except BaseException:
            store.data["state"] = "interrupted"
            raise
        finally:
            pending = sys.exc_info()[1]
            store.save()
            try:
                await asyncio.to_thread(
                    export_results, store.root, store.records
                )
            except Exception as export_exc:
                # L'exception initiale du crawl reste prioritaire.
                if pending is None:
                    raise
                message = redact_text(
                    f"Export final échoué : {type(export_exc).__name__}: "
                    f"{export_exc}"
                )
                LOGGER.error("%s", message)
                pending.add_note(message)
        return store.stats


def positive_int(value):
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Entier attendu.") from exc
    if number <= 0:
        raise argparse.ArgumentTypeError("Valeur positive attendue.")
    return number


def nonnegative_float(value):
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Nombre attendu.") from exc
    if not math.isfinite(number) or number < 0:
        raise argparse.ArgumentTypeError("Délai fini positif ou nul attendu.")
    return number


def bounded_retries(value):
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Entier attendu.") from exc
    if not 0 <= number <= MAX_RETRIES:
        raise argparse.ArgumentTypeError(
            f"Valeur comprise entre 0 et {MAX_RETRIES} attendue."
        )
    return number


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Web Capture")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--url")
    source.add_argument("--resume", type=Path)
    parser.add_argument("--max-pages", type=positive_int)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--viewport-width", type=positive_int)
    parser.add_argument("--viewport-height", type=positive_int)
    parser.add_argument("--device", choices=("desktop", "mobile"))
    parser.add_argument("--delay", type=nonnegative_float)
    parser.add_argument("--robots", choices=("respect", "ignore"))
    parser.add_argument(
        "--retries", type=bounded_retries,
        help="Nouvelles tentatives automatiques (0 à 5, défaut 2).",
    )
    parser.add_argument(
        "--capture-http-errors", action="store_true", default=None,
        help="Capturer les pages HTML en HTTP 5xx (statut « dégradée »).",
    )
    parser.add_argument(
        "--no-sitemap", action="store_true", default=None,
        help="Ne pas lire les sitemaps XML (robots.txt, /sitemap.xml).",
    )
    args = parser.parse_args(argv)
    try:
        if args.resume:
            if args.output_dir:
                parser.error("--output-dir incompatible avec --resume.")
            values = dict(read_manifest(args.resume)["config"])
            for key in (
                "max_pages", "viewport_width", "viewport_height",
                "device", "delay", "robots", "retries",
                "capture_http_errors",
            ):
                if getattr(args, key) is not None:
                    values[key] = getattr(args, key)
            if args.no_sitemap:
                values["use_sitemap"] = False
            config = Config(**values, output_dir=args.resume, resume=True)
        else:
            url = normalize_url(args.url, args.url)
            if url is None:
                parser.error("URL HTTP(S) valide requise.")
            config = Config(
                url=url, max_pages=args.max_pages or 50,
                output_dir=args.output_dir or Path("./output"),
                viewport_width=args.viewport_width,
                viewport_height=args.viewport_height,
                device=args.device or "desktop",
                delay=args.delay if args.delay is not None else 1.0,
                robots=args.robots or "respect",
                retries=2 if args.retries is None else args.retries,
                capture_http_errors=bool(args.capture_http_errors),
                use_sitemap=not args.no_sitemap,
            )
        if not 1 <= config.max_pages <= 50_000:
            parser.error("--max-pages doit être compris entre 1 et 50 000.")
        if normalize_url(config.url, config.url) != config.url:
            parser.error("URL invalide.")
        if config.device not in {"desktop", "mobile"}:
            parser.error("Appareil invalide.")
        if config.robots not in {"respect", "ignore"}:
            parser.error("Politique robots invalide.")
        if not math.isfinite(config.delay) or config.delay < 0:
            parser.error("Délai invalide.")
        if not 0 <= config.retries <= MAX_RETRIES:
            parser.error("Nombre de tentatives invalide.")
        return config
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.error(str(exc))


def main(argv=None):
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
    )
    arguments = list(sys.argv[1:] if argv is None else argv)
    if not arguments:
        try:
            from crawler_gui import launch_gui
            launch_gui(parse_args, crawl)
            return 0
        except (ImportError, RuntimeError):
            LOGGER.exception("Interface indisponible")
            return 1
    try:
        stats = asyncio.run(crawl(parse_args(arguments)))
        return 1 if stats.errors or not stats.crawled else 0
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, RuntimeError, PlaywrightError):
        LOGGER.exception("Erreur fatale")
        return 1


if __name__ == "__main__":
    sys.exit(main())
