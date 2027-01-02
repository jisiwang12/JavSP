"""Bounded shared worker pools and independent site admission controls."""
import threading
from contextvars import ContextVar
from urllib.parse import urlsplit

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from time import monotonic

import requests

from core.config import cfg


class Site:
    def __init__(self):
        self.slots = threading.BoundedSemaphore(cfg.Crawler.site_workers)
        self.lock = threading.Lock()
        self.next_start = self.blocked_until = 0
        self.failures = 0

    @contextmanager
    def admit(self, deadline, stop):
        if not self.slots.acquire(timeout=max(0, deadline-monotonic())):
            yield False
            return
        try:
            with self.lock:
                now = monotonic()
                start = max(now, self.next_start)
                allowed = now >= self.blocked_until and start < deadline and not stop.is_set()
                if allowed:
                    self.next_start = start + cfg.Crawler.site_interval
            yield allowed and not stop.wait(start-now) and monotonic() < deadline
        finally:
            self.slots.release()

    def finish(self, healthy):
        with self.lock:
            self.failures = 0 if healthy else self.failures + 1
            if self.failures >= cfg.Crawler.failure_limit:
                self.blocked_until = monotonic() + cfg.Crawler.cooldown
                self.failures = 0


class Scheduler:
    def __init__(self):
        self.pool = ThreadPoolExecutor(cfg.Crawler.workers, thread_name_prefix='crawl')
        self.sites = {}
        self.lock = threading.Lock()

    def site(self, name):
        with self.lock:
            if name not in self.sites:
                self.sites[name] = Site()
            return self.sites[name]


scheduler = Scheduler()
_budget = ContextVar('crawl_budget', default=None)
_network = threading.BoundedSemaphore(cfg.Crawler.workers)


@contextmanager
def crawl_budget(deadline, stop):
    token = _budget.set((deadline, stop))
    try:
        yield
    finally:
        _budget.reset(token)


@contextmanager
def request_slot(url, timeout, *, shared=True):
    """Bound HTTP transfers; isolated callers supply their own concurrency cap."""
    deadline, stop = _budget.get() or (monotonic() + timeout, threading.Event())
    host = scheduler.site('host:' + (urlsplit(url).hostname or ''))
    network = _network if shared else None
    with host.admit(deadline, stop) as allowed:
        if not allowed:
            raise requests.Timeout('站点请求等待超时')
        if network is not None and not network.acquire(timeout=max(0, deadline - monotonic())):
            raise requests.Timeout('全局请求等待超时')
        try:
            left = deadline - monotonic()
            if left <= 0 or stop.is_set():
                raise requests.Timeout('抓取已结束')
            yield min(timeout, left)
        finally:
            if network is not None:
                network.release()


def send(method, url, **kwargs):
    with request_slot(url, kwargs.get('timeout', cfg.Network.timeout)) as timeout:
        kwargs['timeout'] = timeout
        return method(url, **kwargs)
