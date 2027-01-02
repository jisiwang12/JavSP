"""封面专用的 FANZA 查询，不参与元数据抓取或字段合并。"""

import logging
import os
import re
import threading
from io import BytesIO
from time import monotonic
from typing import NamedTuple, Optional
from urllib.parse import parse_qs, urljoin, urlsplit

import requests
from lxml import html
from PIL import Image

from core.avid import get_cid
from core.config import cfg
from core.scheduler import crawl_budget, request_slot
from web.base import headers

logger = logging.getLogger(__name__)
_MAX_SECONDS = 3.0
_MAX_IMAGE_BYTES = 12 * 1024 * 1024
_SEARCH_HOST = 'www.dmm.co.jp'
_CDN_HOST = 'pics.dmm.co.jp'
_CDN = 'https://' + _CDN_HOST
_DIGITAL = 'digital/video'
_MONO = 'mono/movie/adult'
_CID = r'[a-z0-9][a-z0-9_]{3,30}[a-z0-9]'
_NUMERIC_CID = re.compile(r'[0-9]{3}_[0-9]{4,5}')
_FILE_TAG = re.compile(r'[-_](?:UC|U|C)$', re.I)
_DVDID = re.compile(r'([a-z]{2,10})[-_]([0-9]{2,5})')
_NUMBERED_CID = re.compile(r'(h_[0-9]{1,5}|[0-9]{0,5})([a-z]{2,10})([0-9]{2,8})')
_ASSET = re.compile(
    rf'/({_DIGITAL}|mono/movie(?:/adult)?)/({_CID})/\2(pl|ps|[a-z]{{0,2}}-[0-9]{{1,3}})\.jpg'
)
_LEGACY_PRODUCT = re.compile(rf'/(digital/videoa|mono/dvd)/-/detail/=/cid=({_CID})(?:/|/&.*)?')

# requests 的超时是连接/读超时，不是墙钟截止时间（例如 DNS 卡住时）。
# 等待到截止时间即回退；晚到的请求限流、不接触输出文件，也不阻塞程序退出。
_slots = threading.BoundedSemaphore(2)
_REJECTED = object()


class CoverAttempt(NamedTuple):
    url: Optional[str]
    data: Optional[bytes]
    retry_legacy: bool = False


def deadline():
    return monotonic() + min(_MAX_SECONDS, cfg.Network.timeout)


def _bounded(end, action, *args):
    if end <= monotonic() or not _slots.acquire(blocking=False):
        return None
    completed = threading.Event()
    result = []

    def run():
        try:
            result.append(action(*args, end))
        except Exception as exc:
            logger.debug('FANZA 封面请求未成功: %s', type(exc).__name__)
            result.append(None if isinstance(exc, requests.RequestException) else _REJECTED)
        finally:
            _slots.release()
            completed.set()

    try:
        threading.Thread(target=run, name='fanza-cover', daemon=True).start()
    except RuntimeError:
        _slots.release()
        return None
    if not completed.wait(max(0, end - monotonic())):
        logger.debug('FANZA 封面请求超出等待预算')
    elif result and (result[0] is _REJECTED or monotonic() < end):
        return result[0]
    return None


def _split(url):
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url)
        # 仅接受普通 HTTP(S) 或协议相对链接；不使用页面提供的认证信息或端口。
        if parts.scheme in ('', 'http', 'https') and parts.netloc.lower() == parts.hostname:
            return parts
    except ValueError:
        pass
    return None


def _asset(url):
    parts = _split(url)
    if parts and parts.hostname == _CDN_HOST:
        match = _ASSET.fullmatch(parts.path)
        if match:
            return match.groups()
    return None


def _cover(kind, cid):
    return f'{_CDN}/{kind}/{cid}/{cid}pl.jpg'


def canonical_cover(url):
    """仅归一化已知的官方原图，用于去除回退列表里的同图 HTTP/HTTPS 变体。"""
    asset = _asset(url)
    if asset and asset[2] == 'pl':
        return _cover(*asset[:2])
    return None


def _dvdid(movie):
    match = _DVDID.fullmatch((movie.dvdid or '').strip().lower())
    if match and match[1] not in {'getchu', 'gyutto', 'sky', 'red', 'ex'} and int(match[2]):
        return match[1], int(match[2])
    return None


def _explicit_cid(movie):
    cid = (movie.cid or '').strip().lower()
    if _NUMERIC_CID.fullmatch(cid):
        return cid
    if (re.fullmatch(_CID, cid) and re.search('[0-9]', cid) and re.search('[a-z]', cid)
            and not cid.startswith('d_')):
        return cid
    return None


def cid_hint(movie):
    """给封面保留抓取前的 CID，不更改用于元数据的番号或数据源。"""
    if movie.data_src not in ('normal', 'cid'):
        return None
    if movie.cid or movie.data_src == 'cid':
        return _explicit_cid(movie)
    number = _dvdid(movie)
    if not number or not movie.files:
        return None
    # 元数据扫描不剥离 -UC 等版本标记；这里只接受与原番号吻合、形状明确的 h_ 厂商 CID。
    hints = set()
    for path in movie.files:
        basename = os.path.splitext(os.path.basename(path))[0]
        stem = _FILE_TAG.sub('', basename)
        cid = get_cid(stem)
        identity = _cid_parts(cid)
        if not (cid.startswith('h_') and identity and identity[1:] == number):
            return None
        hints.add(cid)
    return hints.pop() if len(hints) == 1 else None


def applicable(movie, all_info, *, cover_cid=None):
    # Movie.uncensored 是文件名的 -U/-UC 版本标记，不是原片的分类。
    if movie.data_src not in ('normal', 'cid'):
        return False
    if cover_cid or movie.cid or movie.data_src == 'cid':
        return bool(cover_cid or _explicit_cid(movie))
    return bool(_dvdid(movie)) and not any(info.uncensored is True for info in all_info.values())


def _cid_parts(cid):
    match = _NUMBERED_CID.fullmatch(cid)
    if match:
        return match[1], match[2], int(match[3])
    return None


def _pick(assets):
    """同一媒体类型须有唯一 CID；不同厂商的同号不是同一部影片。"""
    digital = {cid for kind, cid in assets if kind == _DIGITAL}
    mono = {(kind, cid) for kind, cid in assets if kind != _DIGITAL}
    if len(digital) == 1:
        cid = next(iter(digital))
        if all(_cid_parts(other) == _cid_parts(cid) for _, other in mono):
            return _cover(_DIGITAL, cid)
    elif not digital and len({cid for _, cid in mono}) == 1:
        # 同一物理版 CID 若两种 CDN 路径都有，优先站点常用的 /adult/ 路径。
        return _cover(*max(mono))
    return None


def _get(url, media_type, limit, end):
    age_cookie = {'age_check_done': '1'} if media_type == 'text/html' else {}
    site_headers = {**headers, 'Accept-Language': 'ja,en-US;q=0.9'}
    if media_type == 'image/jpeg':
        site_headers['Referer'] = _CDN + '/'
    with requests.Session() as session, crawl_budget(end, threading.Event()):
        # 保留 requests 的代理/CA 环境和项目的代理设置，但不读取 .netrc。
        session.auth = lambda req: req
        # _bounded 有独立并发上限；共享主机节流，但不占用其他域名的全局下载槽。
        with request_slot(url, cfg.Network.timeout, shared=False) as timeout, session.get(
                url, headers=site_headers, cookies=age_cookie, proxies=cfg.Network.proxy,
                timeout=timeout, allow_redirects=False, stream=True) as response:
            if response.status_code in (408, 429) or response.status_code >= 500:
                response.raise_for_status()
            size = int(response.headers.get('Content-Length', 0))
            mime = response.headers.get('Content-Type', '').partition(';')[0].strip().lower()
            if response.status_code != 200 or size > limit or mime != media_type:
                return None
            data = bytearray()
            for chunk in response.iter_content(64 * 1024):
                if monotonic() >= end:
                    raise requests.Timeout('FANZA 封面请求超出等待预算')
                if len(data) + len(chunk) > limit:
                    return None
                data.extend(chunk)
            return bytes(data)


def _search(number, end):
    label, serial = number
    url = f'https://{_SEARCH_HOST}/search/=/searchstr={label}{serial:05d}/sort=ranking/'
    data = _get(url, 'text/html', 2 * 1024 * 1024, end)
    if not data:
        return None
    root = html.fromstring(data, parser=html.HTMLParser(encoding='utf-8'))
    assets = set()
    for link in root.xpath('//a[@href]'):
        parts = _split(urljoin(url, link.get('href')))
        if not parts:
            continue
        params = parse_qs(parts.query)
        if params.get('i3_ref') != ['search'] and not link.xpath('ancestor::*[@id="list"]'):
            continue
        ids = params.get('id', [])
        if parts.hostname == 'video.dmm.co.jp' and parts.path == '/av/content/' and len(ids) == 1:
            kind, cid = _DIGITAL, ids[0].lower()
        elif parts.hostname == _SEARCH_HOST:
            match = _LEGACY_PRODUCT.fullmatch(parts.path)
            if not match:
                continue
            kind, cid = (_DIGITAL if match[1] == 'digital/videoa' else _MONO), match[2]
        else:
            continue
        identity = _cid_parts(cid)
        if identity and identity[1:] == number:
            # 列表内的物理版缩略图可确认 /mono/movie/ 是否带 /adult/。
            paths = set()
            if kind != _DIGITAL:
                for src in link.xpath('.//img/@src | .//img/@data-src | .//img/@data-lazy'):
                    asset = _asset(src)
                    if asset and asset[0] != _DIGITAL and asset[1] == cid:
                        paths.add((asset[0], cid))
            assets.update(paths or {(kind, cid)})
    return _pick(assets)


def find_cover(movie, all_info, end, *, cover_cid=None):
    if not applicable(movie, all_info, cover_cid=cover_cid):
        return None
    explicit, number = cover_cid or _explicit_cid(movie), _dvdid(movie)
    assets = set()
    for info in all_info.values():
        # Jav321 等站的裸 CID 可能是自编 ID。只采用与原始番号吻合的官方素材路径。
        for url in (info.cover, info.big_cover, *(info.preview_pics or ())):
            asset = _asset(url)
            if not asset:
                continue
            kind, cid, _ = asset
            identity = _cid_parts(cid)
            matches = (cid == explicit) if explicit else (identity and identity[1:] == number)
            if matches:
                assets.add((kind, cid))
    if assets:
        return _pick(assets)
    if explicit:
        return _cover(_DIGITAL, explicit)
    result = _bounded(end, _search, number)
    return result if result is not _REJECTED else None


def _valid_original(stream):
    """首选与同源回流使用同一套 JPEG 完整性、尺寸和占位图校验。"""
    try:
        if stream.seek(0, os.SEEK_END) > _MAX_IMAGE_BYTES:
            return False
        stream.seek(0)
        with Image.open(stream) as image:
            width, height = image.size
            if image.format != 'JPEG' or width < 240 or height < 180 or width * height > 25_000_000:
                return False
            image.load()
            # 拒绝单色或近空白占位 JPEG；其他占位一般由非原图路径、重定向或尺寸拦截。
            image.thumbnail((32, 32))
            histogram = image.convert('L').histogram()
            return max(histogram) / sum(histogram) < 0.98
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return False


def valid_legacy_cover(path):
    with open(path, 'rb') as stream:
        return _valid_original(stream)


def _image(url, end):
    data = _get(url, 'image/jpeg', _MAX_IMAGE_BYTES, end)
    return data if data and _valid_original(BytesIO(data)) else _REJECTED


def fetch_cover(url, end):
    """在内存中校验图片，区分确定拒绝与可能恢复的网络或预算失败。"""
    if not url or canonical_cover(url) != url:
        return CoverAttempt(None, None)
    data = _bounded(end, _image, url)
    if data is _REJECTED:
        return CoverAttempt(url, None)
    return CoverAttempt(url, data, retry_legacy=data is None)


def prepare_cover(movie, all_info, *, cover_cid=None):
    """查找与下载共用截止时间。"""
    end = deadline()
    return fetch_cover(find_cover(movie, all_info, end, cover_cid=cover_cid), end)
