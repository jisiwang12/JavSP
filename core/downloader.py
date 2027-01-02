"""Ordered covers and bounded, independent backdrop downloads."""
import logging
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

import requests

from core.config import cfg
from core.file import get_fmt_size
from core.image import valid_pic, get_pic_size
from web import fanza_cover
from web.base import download

logger = logging.getLogger('main')
_images = ThreadPoolExecutor(4, thread_name_prefix='backdrops')


def get_pic_path(fanart_path, url):
    suffix = Path(urlsplit(url).path).suffix.lower()
    if suffix not in ('.jpg', '.jpeg', '.png', '.webp', '.bmp', '.gif'):
        suffix = '.jpg'
    return os.path.splitext(fanart_path)[0] + suffix


def _fetch(url, path, *, fanza_original=False):
    for _ in range(cfg.Network.retry):
        with tempfile.TemporaryDirectory(dir=os.path.dirname(path) or '.') as tmp:
            output = os.path.join(tmp, os.path.basename(path))
            try:
                download(url, output)
                valid = fanza_cover.valid_legacy_cover(output) if fanza_original else valid_pic(output)
                if valid:
                    os.replace(output, path)
                    return True
                if fanza_original:
                    break  # 成功传输但内容无效；不要再请求这张图。
            except requests.HTTPError as exc:
                if exc.response is None or exc.response.status_code < 500:
                    break
            except Exception:
                logger.debug('图片下载失败', exc_info=True)
    return False


def download_cover(covers, fanart_path, big_covers=None, *, official=None):
    seen = set()
    legacy_fanza = None
    if official and official.data:
        url = official.url
        path = get_pic_path(fanart_path, url)
        try:
            with tempfile.TemporaryDirectory(dir=os.path.dirname(path) or '.') as tmp:
                output = Path(tmp) / os.path.basename(path)
                output.write_bytes(official.data)
                os.replace(output, path)
            logger.info('已下载 FANZA 官方封面')
            return url, path
        except OSError:
            logger.debug('FANZA 官方封面保存失败', exc_info=True)

    def fetch(url, large, *, fanza_original=False):
        path = get_pic_path(fanart_path, url)
        downloaded = _fetch(url, path, fanza_original=True) if fanza_original else _fetch(url, path)
        if downloaded:
            if large:
                logger.info('已下载高清封面: %s, %s', get_pic_size(path), get_fmt_size(path))
            return url, path

    for large, urls in ((True, big_covers), (False, covers)):
        for url in urls or ():
            if not url or url in seen:
                continue
            seen.add(url)
            if official and official.url and fanza_cover.canonical_cover(url) == official.url:
                # 只保留原列表首个同源地址；已确认无效的图片不再回流。
                if legacy_fanza is None and official.retry_legacy:
                    legacy_fanza = (url, large)
                continue
            result = fetch(url, large)
            if result:
                return result
    if legacy_fanza:
        result = fetch(*legacy_fanza, fanza_original=True)
        if result:
            return result
    logger.error('下载封面图片失败')
    return None


def download_backdrops(movie):
    jobs = []
    for i, url in enumerate(dict.fromkeys(movie.info.preview_pics or []), 1):
        path = get_pic_path(os.path.join(movie.save_dir, f'fanart{i}'), url)
        jobs.append(_images.submit(_fetch, url, path))
    logger.info('已下载 %d 张剧照', sum(job.result() for job in jobs))
