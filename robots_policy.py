"""Lecture prudente de robots.txt et temporisation des navigations."""

from __future__ import annotations

import asyncio
import math
import threading
import time
from urllib.parse import urljoin, urlsplit, urlunsplit

from playwright.async_api import APIRequestContext
from protego import Protego

BOT_NAME = "WebCapture"
BOT_AGENT = "WebCapture/1.0"


class RobotsUnavailable(RuntimeError):
    """robots.txt temporairement indisponible (429/5xx) : échec récupérable."""


class StopRequested(Exception):
    """Arrêt coopératif demandé pendant une temporisation."""


def same_origin(first: str, second: str) -> bool:
    """Compare protocole, hôte et port effectif."""
    def key(url: str):
        parts = urlsplit(url)
        return (
            parts.scheme,
            parts.hostname,
            parts.port or (443 if parts.scheme == "https" else 80),
        )

    return key(first) == key(second)


class RobotsPolicy:
    """Politique de crawl chargée une fois par exécution."""

    def __init__(
        self, parser: Protego, delay: float, stop: threading.Event
    ):
        self.parser = parser
        self.delay = delay
        self.stop = stop
        self.next_navigation = time.monotonic() + delay

    @classmethod
    async def load(
        cls,
        request: APIRequestContext,
        url: str,
        delay: float,
        mode: str,
        stop: threading.Event,
    ) -> RobotsPolicy:
        """Charge robots.txt sans suivre de redirection externe."""
        if mode == "ignore":
            return cls(Protego.parse(""), delay, stop)

        parts = urlsplit(url)
        robots_url = urlunsplit(
            (parts.scheme, parts.netloc, "/robots.txt", "", "")
        )
        current = robots_url

        for _ in range(6):
            response = await request.get(
                current,
                headers={"User-Agent": BOT_AGENT},
                max_redirects=0,
                timeout=15_000,
            )
            try:
                status = response.status
                if status in {301, 302, 303, 307, 308}:
                    target = urljoin(current, response.headers.get("location", ""))
                    target_parts = urlsplit(target)
                    if (
                        target == current
                        or target_parts.scheme not in {"http", "https"}
                        or target_parts.username is not None
                        or target_parts.password is not None
                        or not same_origin(url, target)
                    ):
                        raise RuntimeError(
                            "Redirection robots.txt refusée ou invalide."
                        )
                    current = target
                    continue

                if status in {404, 410}:
                    parser = Protego.parse("")
                elif status in {401, 403}:
                    parser = Protego.parse(
                        "User-agent: *\nDisallow: /\n"
                    )
                elif status == 200:
                    body = await response.body()
                    if len(body) > 2 * 1024 * 1024:
                        raise RuntimeError("robots.txt dépasse 2 Mio.")
                    parser = Protego.parse(
                        body.decode("utf-8-sig", errors="replace")
                    )
                else:
                    retry_after = response.headers.get("retry-after")
                    hint = (
                        f" (Retry-After : {retry_after})"
                        if retry_after else ""
                    )
                    raise RobotsUnavailable(
                        f"robots.txt indisponible : HTTP {status}{hint}. "
                        "Aucune page n'a été analysée par prudence ; "
                        "robots.txt n'est ni ignoré ni contourné. "
                        "Réessayez plus tard : la reprise ou la nouvelle "
                        "tentative relira robots.txt."
                    )
                break
            finally:
                await response.dispose()
        else:
            raise RuntimeError("Trop de redirections de robots.txt.")

        configured = parser.crawl_delay(BOT_NAME)
        effective = max(delay, float(configured or 0))
        rate = parser.request_rate(BOT_NAME)

        if rate and rate.requests > 0:
            effective = max(effective, rate.seconds / rate.requests)

        if not math.isfinite(effective) or effective < 0:
            raise RuntimeError("Temporisation robots.txt invalide.")

        return cls(parser, effective, stop)

    def allowed(self, url: str) -> bool:
        return self.parser.can_fetch(url, BOT_NAME)

    def sitemaps(self) -> list[str]:
        """URL des lignes `Sitemap:` de robots.txt (dédupliquées, ordre conservé)."""
        return list(dict.fromkeys(self.parser.sitemaps))

    async def wait(self) -> None:
        """Attend sans bloquer l'interface et réagit à une demande d'arrêt."""
        while time.monotonic() < self.next_navigation:
            if self.stop.is_set():
                raise StopRequested()
            await asyncio.sleep(
                min(0.1, max(0, self.next_navigation - time.monotonic()))
            )
        if self.stop.is_set():
            raise StopRequested()
        self.next_navigation = time.monotonic() + self.delay
