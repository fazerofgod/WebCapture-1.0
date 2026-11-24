"""Analyse, validation, captures et nouvelles tentatives ciblées."""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
from dataclasses import asdict, replace

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

from crawl_assets import export_results
from crawl_state import RunStore, record_key, resume_phase
from crawl_diagnostics import capture_retry_state, redact_text
from crawler import (
    Crawler, CrawlError, HTTPResponseError, RobotsDenied,
    ResourceExcluded, classify_failure, native_user_agent, parse_args,
    preserve_success, effective_retries, should_auto_retry, in_origin,
)
from robots_policy import BOT_AGENT, RobotsPolicy, StopRequested
from site_map import build_site_map

LOGGER = logging.getLogger("crawler.workflow")


class AnalysisCrawler(Crawler):
    """Même moteur, sans capture finale pendant l'analyse."""

    async def capture(self, page, url, title, depth):
        return None, None, 0, 0


def capture_candidates(store):
    indices, seen = [], set()
    for index, record in enumerate(store.records):
        if (
            record.status in {"success", "capture_error", "degraded"}
            and not record.screenshot
            and record.url not in seen
        ):
            seen.add(record.url)
            indices.append(index)
    return indices


SUGGESTED_MAX_PAGES_CAP = 5000


def sitemap_comparison(store):
    """Comparaison sitemap / liens (URL normalisées, dans le périmètre).

    'Trouvées par liens' = cibles de relations observées + page de départ.
    Pure lecture du manifeste ; ne modifie jamais max_pages.
    """
    data = store.data
    block = data.get("sitemap") or {}
    listed = set(block.get("in_scope", []))
    in_scope_total = max(int(block.get("urls_in_scope", 0) or 0), len(listed))
    by_links = {edge["target"] for edge in data.get("edges", [])}
    by_links.add(store.config.url)
    known = set()
    for entry in data.get("pages", []):
        known.add(entry["url"])
        known.add(record_key(entry))
    links_only = len(by_links - listed)
    return {
        "sitemap_urls_in_scope": in_scope_total,
        "sitemap_only": len(listed - by_links),
        "links_only": links_only,
        "in_both": len(listed & by_links),
        "sitemap_not_analyzed": len(listed - known)
        + (in_scope_total - len(listed)),
        "suggested_max_pages": max(1, min(
            in_scope_total + links_only, SUGGESTED_MAX_PAGES_CAP
        )),
    }


def analysis_summary(store):
    graph = build_site_map(
        store.root, [asdict(record) for record in store.records]
    )
    return {
        "pages": len(graph["nodes"]),
        "relations": sum(bool(e["observed"]) for e in graph["edges"]),
        "captures": len(capture_candidates(store)),
        "errors": store.stats.errors,
        "blocked": store.stats.blocked,
        "not_analyzed": graph["metadata"]["not_analyzed"],
        **sitemap_comparison(store),
    }


async def _read_answer(prompt, stop):
    """Lit stdin sans bloquer la boucle ; None si EOF ou arrêt demandé."""
    outcome = {}
    done = threading.Event()

    def reader():
        try:
            outcome["answer"] = input(prompt)
        except (EOFError, OSError, KeyboardInterrupt):
            outcome["answer"] = None
        finally:
            done.set()

    # Thread démon : un input() bloqué ne doit pas empêcher la sortie.
    threading.Thread(target=reader, daemon=True).start()
    while not done.is_set():
        if stop.is_set():
            return None
        await asyncio.sleep(0.05)
    if outcome.get("answer") is None:
        LOGGER.warning(
            "Entrée standard indisponible : captures refusées, "
            "exécution en pause."
        )
    return outcome.get("answer")


async def request_capture_approval(summary, emit, stop):
    if stop.is_set():
        return False
    if not summary["captures"]:
        return True
    if emit is None:
        answer = await _read_answer(
            f"{summary['captures']} captures proposées. Continuer ? [o/N] ",
            stop,
        )
        return answer is not None and answer.strip().lower() in {
            "o", "oui", "y", "yes"
        } and not stop.is_set()
    decision = {"event": threading.Event(), "approved": False}
    emit({
        "kind": "analysis_ready", "summary": summary,
        "decision": decision,
    })
    while not decision["event"].is_set():
        if stop.is_set():
            return False
        await asyncio.sleep(0.1)
    return bool(decision["approved"]) and not stop.is_set()


async def capture_record(engine, context, store, index, retries=0):
    """Capture une page ; `retries` borne les nouvelles tentatives transitoires.

    `retries=0` (défaut) : comportement historique, un seul essai.
    """
    record = store.records[index]
    node = {
        "url": record.url, "depth": record.depth, "parent": record.parent
    }
    workflow = store.data["workflow"]
    workflow["active_capture"] = record_key(record)
    store.save()
    engine.notify(
        "page", url=record.url, depth=record.depth,
        attempted=workflow["capture_done"] + 1,
        maximum=workflow["capture_total"],
    )
    attempt = 0
    while True:
        retry_exc = None
        page = await context.new_page()
        try:
            if not engine.policy.allowed(record.url):
                raise RobotsDenied(f"robots.txt interdit {record.url}")
            engine.stage("Navigation")
            response, final_url = await engine.navigate(page, record.url)
            if response is None:
                raise CrawlError("Navigation sans réponse.")
            degraded = False
            if not 200 <= response.status < 300:
                if not engine.degraded_allowed(
                    response, final_attempt=attempt >= retries
                ):
                    raise HTTPResponseError(response)
                degraded = True
            if final_url != record.url:
                raise CrawlError(
                    f"Adresse changée depuis l'analyse : {final_url}"
                )
            await engine.prepare_page(page)
            title = (await page.title()).strip() or record.title
            screenshot, thumbnail, width, height = await engine.capture(
                page, record.url, title, record.depth
            )
            updated = replace(
                record, title=title, screenshot=screenshot,
                thumbnail=thumbnail, width=width, height=height,
                status="degraded" if degraded else "success",
                error=engine.degraded_message(response) if degraded else "",
            )
        except StopRequested:
            raise
        except (
            PlaywrightError, CrawlError, OSError, ValueError,
        ) as exc:
            if should_auto_retry(classify_failure(exc), attempt, retries):
                retry_exc = exc
            else:
                diagnostic = await engine.collect_diagnostic(page, node, exc)
                error = f"Catégorie : {classify_failure(exc)}\n{exc}"
                if not isinstance(exc, (PlaywrightError, CrawlError)):
                    error = f"Catégorie : capture_failed\n{exc}"
                if diagnostic:
                    error += f"\nRapport : {diagnostic}"
                # Une page précédemment accessible reste une erreur de capture.
                updated = replace(record, status="capture_error", error=error)
        finally:
            await page.close()
        if retry_exc is None:
            break
        delay = engine.retry_delay(retry_exc, attempt, record.url)
        engine.log(
            f"Capture, tentative {attempt + 1}/{retries + 1} échouée "
            f"({classify_failure(retry_exc)}) : {record.url} ; "
            f"nouvelle tentative dans {delay:.1f} s"
        )
        await engine.sleep_interruptible(delay)
        attempt += 1

    store.put_record(preserve_success(store, updated))
    workflow["active_capture"] = None
    workflow["capture_done"] += 1
    store.save()
    engine.notify("record", record=asdict(updated))
    engine.notify("counts", **asdict(store.stats))


async def capture_only_pages(engine, context, store, urls, graph):
    """Capture uniquement `urls` (pages éligibles), sans analyse ni approbation.

    Le clic de l'utilisateur vaut accord : `workflow.approved` n'est pas
    consulté. Une page absente, non éligible, hors périmètre ou interdite par
    robots.txt n'est pas capturée (résultat inchangé, message journalisé).
    Les compteurs de workflow sont restaurés ensuite : l'état de
    l'exploration (phase, approbation) n'est pas modifié.
    """
    config, workflow = store.config, store.data["workflow"]
    by_key = {}
    for index, record in enumerate(store.records):
        by_key.setdefault(record_key(record), index)
        by_key.setdefault(record.url, index)
    candidates = []
    for url in dict.fromkeys(urls):
        index = by_key.get(url)
        reason = None
        if index is None:
            reason = "page inconnue dans cette exploration"
        else:
            record = store.records[index]
            state, why = capture_retry_state(record)
            if state != "enabled":
                reason = why or "capture non applicable à ce résultat"
            elif not in_origin(record.url, config.url):
                reason = "hors périmètre"
            elif not engine.policy.allowed(record.url):
                reason = "interdite par robots.txt"
        if reason:
            engine.log(
                f"Capture non lancée pour {redact_text(str(url))} : {reason}."
            )
        elif index not in candidates:
            candidates.append(index)
    saved = {
        key: workflow.get(key)
        for key in ("phase", "approved", "capture_done", "capture_total")
    }
    try:
        workflow.update(capture_done=0, capture_total=len(candidates))
        store.save()
        for index in candidates:
            if engine.stop.is_set():
                break
            try:
                await capture_record(
                    engine, context, store, index,
                    retries=effective_retries(config),
                )
            except StopRequested:
                engine.stop.set()
                break
            graph()
    finally:
        workflow.update(saved)
        workflow["active_capture"] = None
        store.save()


async def run_workflow(
    config, emit=None, stop=None, retry_urls=None, capture_only_urls=None
):
    """Lance les deux phases ; retry_urls restreint une nouvelle tentative.

    capture_only_urls (additif) : reprend l'exploration existante et capture
    UNIQUEMENT ces pages, sans analyse ni approbation (le clic vaut accord).
    """
    stop = stop if stop is not None else threading.Event()
    capture_only = capture_only_urls is not None
    if capture_only:
        if retry_urls is not None:
            raise ValueError("retry_urls et capture_only_urls exclusifs.")
        config = replace(config, resume=True)

    def send(kind, **data):
        if emit:
            emit({"kind": kind, **data})

    with RunStore(config) as store:
        workflow = store.data.setdefault("workflow", {
            "schema": 1, "phase": "analysis", "approved": False,
            "active_capture": None, "capture_done": 0, "capture_total": 0,
        })
        if workflow.get("schema") != 1:
            raise ValueError("Workflow non pris en charge.")
        # Garde-fou de reprise : phase inconnue -> 'analysis'.
        if workflow.get("phase") != resume_phase(workflow):
            LOGGER.warning(
                "Phase de workflow %r inconnue ou ancienne : traitée comme %r.",
                workflow.get("phase"), resume_phase(workflow),
            )
            workflow["phase"] = resume_phase(workflow)

        targets = None
        if retry_urls is not None:
            targets = store.queue_retry(retry_urls)
            workflow["approved"] = False

        def graph():
            send(
                "graph",
                graph=build_site_map(
                    store.root,
                    [asdict(record) for record in store.records],
                ),
            )

        def relay(event):
            if emit:
                emit(event)
            if event["kind"] == "record":
                graph()

        try:
            for record in store.records:
                send("record", record=asdict(record))
            store.save()
            graph()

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
                        # Toujours rechargé, y compris pour les retries.
                        policy = await RobotsPolicy.load(
                            context.request, config.url, config.delay,
                            config.robots, stop,
                        )
                        send(
                            "log", level="INFO",
                            message=f"Délai effectif : {policy.delay:.2f} s",
                        )
                        if config.robots == "ignore":
                            send(
                                "log", level="WARNING",
                                message="robots.txt explicitement ignoré.",
                            )

                        # pending peut contenir des liens réinjectés par
                        # RunStore (extension de max_pages) : le test les voit.
                        # Phase 'captures' + pending vide : pas d'analyse.
                        if capture_only:
                            if not stop.is_set():
                                send("phase", phase="captures")
                                await capture_only_pages(
                                    Crawler(
                                        config, store, policy, relay, stop
                                    ),
                                    context, store, capture_only_urls, graph,
                                )
                        elif store.data["pending"] and not stop.is_set():
                            workflow.update(
                                phase="analysis", approved=False
                            )
                            store.save()
                            send("phase", phase="analysis")
                            analysis = AnalysisCrawler(
                                config, store, policy, relay, stop
                            )
                            if targets is None:
                                await analysis.load_sitemap(context)
                            await analysis.run(context, only_urls=targets)

                        if not capture_only and not stop.is_set():
                            candidates = capture_candidates(store)
                            if targets is not None:
                                candidates = [
                                    index for index in candidates
                                    if record_key(store.records[index]) in targets
                                ]
                            summary = analysis_summary(store)
                            summary["captures"] = len(candidates)
                            workflow["phase"] = "approval"
                            store.save()
                            await asyncio.to_thread(
                                export_results, store.root, store.records
                            )
                            send("phase", phase="approval")

                            approved = (
                                workflow.get("approved", False)
                                or await request_capture_approval(
                                    summary, emit, stop
                                )
                            )
                            if approved:
                                workflow.update(
                                    approved=True, phase="captures",
                                    capture_total=len(candidates),
                                    capture_done=0,
                                )
                                store.save()
                                send(
                                    "phase", phase="captures",
                                    total=len(candidates),
                                )
                                engine = Crawler(
                                    config, store, policy, relay, stop
                                )
                                for index in candidates:
                                    if stop.is_set():
                                        break
                                    try:
                                        await capture_record(
                                            engine, context, store, index
                                        )
                                    except StopRequested:
                                        stop.set()
                                        break
                                    graph()
                                if not stop.is_set():
                                    workflow["phase"] = "completed"
                            else:
                                stop.set()
                    finally:
                        await context.close()
                finally:
                    await browser.close()

            store.data["state"] = (
                "paused"
                if (stop.is_set() and not capture_only)
                or store.data["pending"]
                else "completed"
            )
        except BaseException:
            store.data["state"] = "interrupted"
            raise
        finally:
            pending = sys.exc_info()[1]
            store.save()
            # Un échec d'export ne masque jamais l'exception initiale.
            try:
                await asyncio.to_thread(
                    export_results, store.root, store.records
                )
                graph()
            except Exception as export_exc:
                if pending is None:
                    raise
                message = redact_text(
                    f"Export final échoué : {type(export_exc).__name__}: "
                    f"{export_exc}"
                )
                LOGGER.error("%s", message)
                pending.add_note(message)
        return store.stats


def main():
    logging.basicConfig(level=logging.INFO)
    try:
        stats = asyncio.run(run_workflow(parse_args()))
        return 1 if stats.errors or not stats.screenshots else 0
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, RuntimeError, PlaywrightError):
        LOGGER.exception("Échec du workflow")
        return 1


if __name__ == "__main__":
    sys.exit(main())
