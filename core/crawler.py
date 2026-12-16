import json
import logging
import sys
import threading
from concurrent.futures import wait, FIRST_COMPLETED
from time import monotonic

import requests

from core.config import cfg, args
from core.datatype import MovieInfo
from core.scheduler import scheduler, crawl_budget
from core.statistics import record
from web.exceptions import (MovieNotFoundError, MovieDuplicateError, SiteBlocked,
                            SitePermissionError, CredentialError)

logger = logging.getLogger('main')


def fetch(mod, seed, deadline, stop, store):
    started = monotonic()
    key = json.dumps([mod, seed.dvdid, seed.cid, cfg.Crawler.hardworking_mode])
    ttl = cfg.Crawler.cache_ttl
    if store and ttl and not args.refresh_cache:
        try:
            data = store.load(key, ttl)
        except Exception:
            logger.warning('缓存读取失败: %s', mod, exc_info=True)
            data = None
        if data:
            vars(seed).update({k: v for k, v in data.items() if k in vars(seed)})
            record(mod, 'cached', started)
            return seed
    site = scheduler.site(mod)
    module = sys.modules[mod]
    attempts = 1 if hasattr(module, 'parse_data_raw') else cfg.Network.retry
    outcome = 'timeout'
    for index in range(attempts):
        if stop.is_set() or monotonic() >= deadline:
            break
        with site.admit(deadline, stop) as allowed:
            if not allowed:
                outcome = 'skipped'
                break
            info = MovieInfo(seed.dvdid) if seed.dvdid else MovieInfo(cid=seed.cid)
            info.cid = seed.cid
            try:
                with crawl_budget(deadline, stop):
                    module.parse_data(info)
            except (MovieNotFoundError, MovieDuplicateError):
                site.finish(True)
                outcome = 'miss'
                break
            except (CredentialError, SitePermissionError, SiteBlocked) as exc:
                logger.warning('%s: %s', mod, exc)
                site.finish(False)
                outcome = 'blocked'
                break
            except requests.RequestException as exc:
                status = getattr(exc.response, 'status_code', None)
                outcome = 'timeout' if isinstance(exc, requests.Timeout) else 'network'
                if status and status < 500 and status not in (408, 429):
                    outcome = 'http_error'
                    break
                if status == 429:
                    outcome = 'limited'
                    break
            except Exception:
                logger.exception('%s 抓取失败', mod)
                outcome = 'error'
                break
            else:
                site.finish(True)
                if stop.is_set() or monotonic() >= deadline:
                    return None
                if store and ttl and not args.dry_run and info.title:
                    try:
                        store.save(key, vars(info))
                    except Exception:
                        logger.warning('缓存写入失败: %s', mod, exc_info=True)
                record(mod, 'ok', started)
                return info
        if index+1 < attempts and stop.wait(min(0.25 * 2**index, max(0, deadline-monotonic()))):
            break
    if outcome in ('network', 'timeout', 'limited') and not stop.is_set():
        site.finish(False)
    record(mod, outcome, started)
    return None


def enough(seeds, results):
    # Only consider a complete priority prefix. Explicit field preferences take precedence.
    prefix = []
    for name in seeds:
        if name not in results:
            break
        if results[name]:
            prefix.append(results[name])
    for key in set(cfg.Crawler.required_keys) | {'cover'}:
        if not any(getattr(info, key, None) for info in prefix):
            return False
    for key, sources in cfg.priorities.items():
        for source in sources:
            name = 'web.' + source
            if name in seeds and name not in results:
                return False
    if cfg.Crawler.ignore_javdb_cover != 'no' and not any(
            info.cover and info is not results.get('web.javdb') for info in prefix):
        return False
    return True


def parallel_crawler(movie, tqdm_bar=None, store=None):
    primary = cfg.CrawlerSelect[movie.data_src]
    dual = movie.data_src == 'cid' and movie.dvdid
    seeds = {mod: MovieInfo(movie) for mod in primary}
    if dual:
        for info in seeds.values():
            info.dvdid = None
        for mod in cfg.CrawlerSelect['normal']:
            seeds.setdefault(mod, MovieInfo(movie.dvdid))
    limit = cfg.Crawler.movie_timeout or cfg.Network.retry * cfg.Network.timeout
    deadline = monotonic() + limit
    stop = threading.Event()
    pending = {scheduler.pool.submit(fetch, mod, seed, deadline, stop, store): mod
               for mod, seed in seeds.items()}
    results = {}
    try:
        while pending:
            done, _ = wait(pending, timeout=max(0, deadline-monotonic()), return_when=FIRST_COMPLETED)
            if not done:
                logger.warning('%s 抓取超时: %s', movie.dvdid or movie.cid, list(pending.values()))
                break
            for future in done:
                mod = pending.pop(future)
                try:
                    results[mod] = future.result()
                except Exception:
                    results[mod] = None
                    logger.exception('%s 任务失败', mod)
            if cfg.Crawler.early_stop and not dual and enough(seeds, results):
                break
    finally:
        stop.set()
        for future in pending:
            future.cancel()
    selected = seeds
    if dual:
        if any(results.get(mod) and results[mod].title for mod in primary):
            movie.dvdid = None
            selected = primary
        else:
            movie.data_src, movie.cid = 'normal', None
            selected = [mod for mod in seeds if mod not in primary]
    return {mod[4:]: results[mod] for mod in selected if results.get(mod)}
