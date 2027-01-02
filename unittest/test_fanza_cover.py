from io import BytesIO
from pathlib import Path
import subprocess
import sys
from threading import BoundedSemaphore, Event
from time import monotonic
from urllib.parse import urlsplit

import pytest
import requests
from PIL import Image

from core import downloader, scheduler
from core.config import cfg
from core.datatype import Movie, MovieInfo
from web import fanza_cover


CDN = 'https://pics.dmm.co.jp'
IPX = CDN + '/digital/video/ipx00177/ipx00177pl.jpg'
STARS = CDN + '/digital/video/1stars00213/1stars00213pl.jpg'
SEARCH_STARS = '/search/=/searchstr=stars00213/sort=ranking/'
SEARCH_IPX = '/search/=/searchstr=ipx00177/sort=ranking/'


def picture(size=(540, 380), fill=False):
    image = Image.new('RGB', size, 'white')
    if not fill:
        image.paste('black', (0, 0, size[0] // 2, size[1]))
    buf = BytesIO()
    image.save(buf, format='JPEG')
    return buf.getvalue()


def search_results(*cids):
    return ('<ul id="list">' + ''.join(
        f'<li><a href="https://video.dmm.co.jp/av/content/?id={cid}">item</a></li>'
        for cid in cids) + '</ul>').encode()


@pytest.fixture
def transport(monkeypatch):
    monkeypatch.setitem(cfg.Crawler, 'site_interval', 0)
    requests_seen, routes = [], {}

    def send(self, request, **kwargs):
        requests_seen.append((request.url, kwargs))
        route = routes.get(request.url, routes.get(urlsplit(request.url).path))
        assert route is not None, request.url
        if isinstance(route, Exception):
            raise route
        status, content, headers = route
        response = requests.Response()
        response.status_code, response.url = status, request.url
        response.request = request
        response.headers.update(headers)
        response._content = content
        response._content_consumed = True
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, 'send', send)
    return requests_seen, routes


def test_explicit_cid_has_priority_without_search(tmp_path, monkeypatch, transport):
    seen, routes = transport
    monkeypatch.setitem(cfg.Network, 'proxy', {'https': 'http://127.0.0.1:1080'})
    routes[IPX] = (200, picture(), {'Content-Type': 'image/jpeg'})
    movie = Movie(cid='ipx00177')
    movie.data_src = 'cid'
    info = MovieInfo(movie)
    info.cover = CDN + '/digital/video/ipx00178/ipx00178pl.jpg'
    target = str(tmp_path / 'fanart.jpg')
    official = fanza_cover.prepare_cover(movie, {'fanza': info})
    assert downloader.download_cover(['other.jpg'], target, ['big.jpg'], official=official) == (IPX, target)
    assert [u for u, _ in seen] == [IPX]
    assert seen[0][1]['proxies']['https'] == cfg.Network.proxy['https']
    assert 0 < seen[0][1]['timeout'] <= fanza_cover._MAX_SECONDS
    assert Path(target).read_bytes() == routes[IPX][1]


@pytest.mark.parametrize('asset', [
    '/digital/video/1stars00213/1stars00213jp-4.jpg',
    '/mono/movie/1stars213/1stars213pl.jpg',
    '/mono/movie/adult/1stars213/1stars213pl.jpg',
])
def test_official_assets_verify_cid_without_search(asset, transport):
    movie = Movie('STARS-0213')
    info = MovieInfo(movie)
    info.preview_pics = ['http://pics.dmm.co.jp' + asset]
    expected = STARS if asset.startswith('/digital') else CDN + asset
    assert fanza_cover.find_cover(movie, {'javbus': info}, fanza_cover.deadline()) == expected
    assert not transport[0]


@pytest.mark.parametrize(('cids', 'expected'), [
    (('1stars02130', '1stars00213', '1stars00213'), STARS),
    (('h_213stars00213', '1stars00213'), None),
    (('superstars00213', '1stars00213r', '1stars02130'), None),
])
def test_no_cid_search_requires_unique_whole_number(cids, expected, transport):
    seen, routes = transport
    routes[SEARCH_STARS] = (200, search_results(*cids), {'Content-Type': 'text/html'})
    assert fanza_cover.find_cover(Movie('stars_0213'), {}, fanza_cover.deadline()) == expected
    assert len(seen) == 1
    parsed = urlsplit(seen[0][0])
    assert parsed.hostname == 'www.dmm.co.jp'
    assert parsed.path == SEARCH_STARS


@pytest.mark.parametrize('id_', ['FC2-123456', 'GETCHU-1234', 'GYUTTO-1234',
                               '123456-789', '259LUXU-593', 'heydouga-1234-567', 'SKY-247'])
def test_non_applicable_number_does_not_request(id_, transport):
    assert fanza_cover.find_cover(Movie(id_), {}, fanza_cover.deadline()) is None
    assert not transport[0]


@pytest.mark.parametrize(('cid', 'suffix'), [(False, '-U'), (True, '-UC')])
def test_filename_uncensored_tag_does_not_exclude_official_cover(cid, suffix, transport):
    seen, routes = transport
    if cid:
        movie = Movie(cid='ipx00177')
        movie.data_src = 'cid'
    else:
        movie = Movie('IPX-177')
        routes[SEARCH_IPX] = (200, search_results('ipx00177'), {'Content-Type': 'text/html'})
    movie.files = [('ipx00177' if cid else 'IPX-177') + suffix + '.mp4']
    assert movie.uncensored and movie.attr_str == suffix
    assert fanza_cover.find_cover(movie, {}, fanza_cover.deadline()) == IPX
    assert len(seen) == int(not cid)


def test_uncensored_source_metadata_still_excludes_official_cover(transport):
    movie = Movie('IPX-177')
    info = MovieInfo(movie)
    info.uncensored = True
    assert fanza_cover.find_cover(movie, {'javbus': info}, fanza_cover.deadline()) is None
    assert not transport[0]


def test_conflicting_official_assets_are_not_used(transport):
    movie = Movie('STARS-213')
    info = MovieInfo(movie)
    info.cover = STARS
    info.preview_pics = [CDN + '/digital/video/h_123stars00213/h_123stars00213jp-1.jpg']
    assert fanza_cover.find_cover(movie, {'javbus': info}, fanza_cover.deadline()) is None
    assert not transport[0]


def test_search_ignores_untrusted_links(transport):
    seen, routes = transport
    routes[SEARCH_IPX] = (200, search_results('ipx00177').replace(
        b'https://video.dmm.co.jp/', b'https://video.dmm.co.jp@other.invalid/'), {'Content-Type': 'text/html'})
    info = MovieInfo('IPX-177')
    info.cover = IPX.replace('pics.dmm.co.jp', 'pics.dmm.co.jp.other.invalid')
    assert fanza_cover.find_cover(Movie('IPX-177'), {'fake': info}, fanza_cover.deadline()) is None
    assert len(seen) == 1


@pytest.mark.parametrize(('product', 'expected'), [
    ('/digital/videoa/-/detail/=/cid=h_123ipx00177/', CDN + '/digital/video/h_123ipx00177/h_123ipx00177pl.jpg'),
    ('/mono/dvd/-/detail/=/cid=ipx177/&i3_ref=search', CDN + '/mono/movie/adult/ipx177/ipx177pl.jpg'),
])
def test_search_accepts_legacy_official_product_links(product, expected, transport):
    seen, routes = transport
    markup = f'<ul id="list"><li><a href="{product}">item</a></li></ul>'.encode()
    routes[SEARCH_IPX] = (200, markup, {'Content-Type': 'text/html'})
    assert fanza_cover.find_cover(Movie('IPX-177'), {}, fanza_cover.deadline()) == expected
    assert len(seen) == 1


def test_mono_search_preserves_verified_cdn_path(transport):
    _, routes = transport
    base = CDN + '/mono/movie/ipx177/ipx177'
    markup = (f'<ul id="list"><li><a href="/mono/dvd/-/detail/=/cid=ipx177/">'
              f'<img src="{base}ps.jpg"></a></li></ul>').encode()
    routes[SEARCH_IPX] = (200, markup, {'Content-Type': 'text/html'})
    assert fanza_cover.find_cover(Movie('IPX-177'), {}, fanza_cover.deadline()) == base + 'pl.jpg'


def test_non_fanza_path_keeps_legacy_alias_order(tmp_path, monkeypatch):
    http = IPX.replace('https:', 'http:')
    calls = []

    def fetch(url, _):
        calls.append(url)
        return url == 'fallback.jpg'

    monkeypatch.setattr(downloader, '_fetch', fetch)
    assert downloader.download_cover([http, IPX, 'fallback.jpg'], str(tmp_path / 'out.jpg'))[0] == 'fallback.jpg'
    assert calls == [http, IPX, 'fallback.jpg']


@pytest.mark.parametrize('failure', ['timeout', '403', 'redirect', 'html', 'small', 'blank', 'broken'])
def test_failed_official_download_keeps_order_and_dedup(tmp_path, monkeypatch, transport, failure):
    seen, routes = transport
    routes[IPX] = {
        'timeout': requests.Timeout(), '403': (403, b'', {}),
        'redirect': (302, b'', {'Location': 'https://other.invalid/'}),
        'html': (200, picture(), {'Content-Type': 'text/html'}),
        'small': (200, picture((80, 80)), {'Content-Type': 'image/jpeg'}),
        'blank': (200, picture(fill=True), {'Content-Type': 'image/jpeg'}),
        'broken': (200, picture()[:-100], {'Content-Type': 'image/jpeg'}),
    }[failure]
    first, second = tmp_path / 'big.jpg', tmp_path / 'normal.jpg'
    second.write_bytes(picture())
    calls = []
    legacy_fetch = downloader._fetch

    def fetch(url, target):
        calls.append(url)
        return legacy_fetch(url, target) if url == str(second) else False

    monkeypatch.setattr(downloader, '_fetch', fetch)
    movie = Movie(cid='ipx00177')
    movie.data_src = 'cid'
    official = fanza_cover.prepare_cover(movie, {})
    assert downloader.download_cover(
        [IPX.replace('https:', 'http:'), str(first), str(second), IPX],
        str(tmp_path / 'out.jpg'), [IPX, str(first)], official=official,
    )[0] == str(second)
    assert calls == [str(first), str(second)]
    assert [url for url, _ in seen] == [IPX]


@pytest.mark.parametrize(('mode', 'rescue'), [
    ('timeout', True), ('connection', True), ('503', True), ('429', True), ('budget', True),
    ('403', False), ('404', False), ('redirect', False), ('html', False),
    ('small', False), ('blank', False), ('broken', False),
])
def test_same_fanza_asset_gets_one_legacy_chance_only_on_transient_failure(
        tmp_path, monkeypatch, transport, mode, rescue):
    seen, routes = transport
    http = IPX.replace('https:', 'http:')

    def response(data):
        return (200, data, {'Content-Type': 'image/jpeg'})

    routes[IPX] = {
        'timeout': requests.Timeout(), 'connection': requests.ConnectionError(),
        '503': (503, b'', {}), '429': (429, b'', {}),
        '403': (403, b'', {}), '404': (404, b'', {}),
        'redirect': (302, b'', {'Location': 'https://other.invalid/'}),
        'html': (200, b'<html></html>', {'Content-Type': 'text/html'}),
        'small': response(picture((80, 80))), 'blank': response(picture(fill=True)),
        'broken': response(picture()[:-100]), 'budget': None,
    }[mode]
    if mode == 'budget':
        monkeypatch.setattr(fanza_cover, '_MAX_SECONDS', 0)
    movie = Movie('IPX-177')
    info = MovieInfo(movie)
    info.cover = http  # Jav321 已经提供同一张图的旧地址
    official = fanza_cover.prepare_cover(movie, {'jav321': info})
    calls = []

    def fetch(url, path, **kwargs):
        calls.append(url)
        if url != http:
            return False
        Path(path).write_bytes(picture())
        return True

    monkeypatch.setattr(downloader, '_fetch', fetch)
    path = str(tmp_path / 'out.jpg')
    assert downloader.download_cover([IPX, 'normal.jpg'], path, [http, 'big.jpg'], official=official) == (
        (http, path) if rescue else None)
    assert calls == ['big.jpg', 'normal.jpg'] + ([http] if rescue else [])
    assert [url for url, _ in seen] == ([] if mode == 'budget' else [IPX])


@pytest.mark.parametrize('invalid', ['small', 'blank', 'broken'])
def test_same_fanza_legacy_image_is_validated_before_replace(tmp_path, monkeypatch, transport, invalid):
    _, routes = transport
    routes[IPX] = requests.Timeout()
    http = IPX.replace('https:', 'http:')
    file_data = {'small': picture((80, 80)), 'blank': picture(fill=True), 'broken': picture()[:-100]}[invalid]
    calls = []

    def download(url, path):
        calls.append(url)
        Path(path).write_bytes(file_data)

    monkeypatch.setattr(downloader, 'download', download)
    target = tmp_path / 'fanart.jpg'
    target.write_bytes(b'existing')
    movie = Movie(cid='ipx00177')
    movie.data_src = 'cid'
    official = fanza_cover.prepare_cover(movie, {})
    assert downloader.download_cover([http, IPX], str(target), official=official) is None
    assert target.read_bytes() == b'existing'
    assert calls == [http]
    if invalid != 'broken':  # 普通旧候选仍只做原来的完整性检查
        assert downloader.download_cover(['https://legacy.invalid/cover.jpg'], str(target))[0].endswith('cover.jpg')
        assert target.read_bytes() == file_data


def test_stalled_official_session_get_leaves_legacy_network_slot(tmp_path, monkeypatch, transport):
    seen, routes = transport
    legacy = 'https://legacy.invalid/cover.jpg'
    routes[legacy] = (200, picture(), {'Content-Type': 'image/jpeg'})
    monkeypatch.setattr(scheduler, '_network', BoundedSemaphore(1))
    monkeypatch.setattr(scheduler.scheduler, 'sites', {})
    monkeypatch.setitem(cfg.Network, 'timeout', 0.15)
    monkeypatch.setitem(cfg.Network, 'retry', 1)
    monkeypatch.setitem(cfg.Crawler, 'site_workers', 1)
    monkeypatch.setattr(fanza_cover, '_MAX_SECONDS', 0.1)
    started, release, returned = Event(), Event(), Event()

    def hang(self, url, **kwargs):
        assert url == IPX
        started.set()
        release.wait(5)
        returned.set()
        raise requests.Timeout()

    monkeypatch.setattr(requests.Session, 'get', hang)
    try:
        official = fanza_cover.prepare_cover(Movie(cid='ipx00177'), {})
        assert started.is_set() and not returned.is_set()
        # FANZA 仍持有自己的主机限流位，但不能占用其他域名的下载通道。
        host = scheduler.scheduler.site('host:pics.dmm.co.jp')
        assert not host.slots.acquire(blocking=False)
        target = str(tmp_path / 'out.jpg')
        assert downloader.download_cover([legacy], target, official=official) == (legacy, target)
        assert Path(target).read_bytes() == routes[legacy][1] and not returned.is_set()
        assert [url for url, _ in seen] == [legacy]
    finally:
        release.set()
        assert returned.wait(2)


def test_slow_official_request_does_not_block_fallback(tmp_path, monkeypatch):
    started, stop, done = Event(), Event(), Event()

    def slow(*args):
        started.set()
        stop.wait(2)
        done.set()

    monkeypatch.setattr(fanza_cover, '_get', slow)
    monkeypatch.setattr(fanza_cover, '_MAX_SECONDS', 0.1)
    movie = Movie(cid='ipx00177')
    movie.data_src = 'cid'
    fallback = tmp_path / 'fallback.jpg'
    fallback.write_bytes(picture())
    then = monotonic()
    try:
        official = fanza_cover.prepare_cover(movie, {})
        assert downloader.download_cover([str(fallback)], str(tmp_path / 'out.jpg'),
                                         official=official)[0] == str(fallback)
        assert started.is_set() and monotonic() - then < 0.7
        assert not done.is_set()
    finally:
        stop.set()
        assert done.wait(2)


def test_stalled_transport_does_not_delay_process_exit():
    program = f'''
from threading import Event
from web import fanza_cover
stall = Event()
def slow(*args):
    stall.wait(30)
fanza_cover._get = slow
fanza_cover._MAX_SECONDS = 0.1
result = fanza_cover.fetch_cover({IPX!r}, fanza_cover.deadline())
assert result.url == {IPX!r} and result.data is None and result.retry_legacy
'''
    subprocess.run([sys.executable, '-c', program], cwd=Path(__file__).resolve().parents[1],
                   check=True, timeout=10)
