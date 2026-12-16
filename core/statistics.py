import logging
import threading
from collections import Counter, defaultdict
from time import monotonic

_lock = threading.Lock()
_counts = defaultdict(Counter)


def record(site, outcome, started):
    with _lock:
        stats = _counts[site]
        stats[outcome] += 1
        stats['seconds'] += monotonic() - started


def report():
    with _lock:
        for site, stats in sorted(_counts.items()):
            seconds = stats.pop('seconds')
            count = sum(stats.values())
            logging.getLogger('main').info('%s 共%d次 成功率%.1f%% 平均%.2fs %s', site, count,
                100 * (stats['ok'] + stats['cached']) / count, seconds / count, dict(stats))
        _counts.clear()
