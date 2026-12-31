import hashlib
import os
import sys
from email.utils import format_datetime
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit
from unittest.mock import Mock

import pytest
import requests
from lxml import html as lxml_html

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
import web.javdb as javdb
import web.base as web_base
from web.exceptions import SiteBlocked
from web.javdb_score import fetch_score_web, parse_score_web


@pytest.fixture
def search_results():
    return '''
    <section>
      <a class="box"><div class="video-title"><strong>OMG-004</strong></div>
        <div class="score"><span class="value">4.9分, 由12人評價</span></div></a>
      <a class="box"><div class="video-title"><strong>OMG-0440</strong></div>
        <div class="score"><span class="value">4.8分, 由2人評價</span></div></a>
      <a class="tile box"><div class="video-title"><strong>OMG-044</strong></div>
        <div class="score"><span class="value"><span class="score-stars"></span>
          4.5分,
          由24人評價
        </span></div></a>
      <a class="box"><div class="video-title"><strong>OMG-045</strong></div>
        <div class="score"><span class="value">0.0分, 由0人評價</span></div></a>
    </section>
    '''


@pytest.mark.parametrize(('dvdid', 'expected'), [
    (' omg_ 044\n', 4.5), ('OMG-045', None), ('OMG-046', None),
    ('OMG-04', None), ('OMG044', None),
])
def test_parse_anonymous_score(search_results, dvdid, expected):
    assert parse_score_web(search_results, dvdid) == expected


def test_fetch_anonymous_score_uses_official_site(search_results, monkeypatch):
    # A .netrc entry, configured crawler cookies and JWT must not reach this request.
    auth = Mock(return_value=('username', 'password'))
    monkeypatch.setattr(requests.sessions, 'get_netrc_auth', auth)
    monkeypatch.setattr(javdb, 'manual_cookies', {'_jdb_session': 'session'})
    monkeypatch.setenv('JAVDB_TOKEN', 'jwt')
    monkeypatch.setattr(javdb, 'base_url', 'https://mirror.invalid')

    response = requests.Response()
    response.status_code = 200
    response._content = search_results.encode('utf-8')
    send = Mock(return_value=response)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, 'send', send)

    assert fetch_score_web('omg_ 044') == 4.5
    send.assert_called_once()
    request = send.call_args.args[0]
    assert request.method == 'GET'
    url = urlsplit(request.url)
    assert (url.scheme, url.netloc, url.path) == ('https', 'javdb.com', '/search')
    assert parse_qs(url.query) == {'q': ['omg_ 044'], 't': ['movie']}
    assert request.headers['Accept-Language'] == 'zh-TW,zh;q=0.9'
    assert 'Chrome/' in request.headers['User-Agent']
    assert 'Cookie' not in request.headers
    assert 'Authorization' not in request.headers
    auth.assert_not_called()


def test_parse_cookie_string():
    cookies = javdb._parse_cookie_string(
        'Cookie: locale=zh; _jdb_session="abc=="; remember_me_token=xyz'
    )

    assert cookies == {
        'locale': 'zh',
        '_jdb_session': 'abc==',
        'remember_me_token': 'xyz',
    }


def test_new_web_request_uses_cookie_and_language():
    request = javdb._new_web_request({'locale': 'zh', '_jdb_session': 'abc'})

    assert request.cookies['_jdb_session'] == 'abc'
    assert 'zh-CN' in request.headers['Accept-Language']


def test_info_value_supports_simplified_and_traditional_labels():
    node = lxml_html.fromstring(
        '''
        <nav>
          <div><strong>时长:</strong><span class="value">170 分钟</span></div>
          <div><strong>導演:</strong><span class="value">导演名</span></div>
        </nav>
        '''
    )

    assert javdb._info_value(node, '时长:', '時長:') == '170 分钟'
    assert javdb._info_value(node, '导演:', '導演:') == '导演名'


def test_parse_retry_after_supports_seconds_and_http_date():
    assert javdb._parse_retry_after('10') == 10.0
    future = datetime.now(timezone.utc).replace(microsecond=0)
    future = future.fromtimestamp(future.timestamp() + 30, timezone.utc)
    assert 28 <= javdb._parse_retry_after(format_datetime(future)) <= 30


def test_web_get_retries_429(monkeypatch):
    class FakeResponse:
        def __init__(self, status_code):
            self.status_code = status_code
            self.headers = {'Retry-After': '0'} if status_code == 429 else {}

    class FakeRequest:
        def __init__(self):
            self.calls = 0

        def get(self, url, delay_raise=False):
            self.calls += 1
            return FakeResponse(429 if self.calls == 1 else 200)

    monkeypatch.setattr(javdb, '_WEB_MIN_INTERVAL', 0)
    monkeypatch.setattr(javdb, '_WEB_COOLDOWN_BASE', 0)
    monkeypatch.setattr(javdb, '_WEB_COOLDOWN_MAX', 0)
    monkeypatch.setattr(javdb, '_web_next_start', 0)
    monkeypatch.setattr(javdb, '_web_cooldown_until', 0)
    monkeypatch.setattr(javdb, '_web_rate_limit_streak', 0)
    fake = FakeRequest()

    response = javdb._web_get('https://javdb.com/test', req=fake)

    assert response.status_code == 200
    assert fake.calls == 2


def test_web_get_stops_after_repeated_429(monkeypatch):
    class FakeResponse:
        status_code = 429
        headers = {'Retry-After': '0'}

    class FakeRequest:
        calls = 0

        def get(self, url, delay_raise=False):
            self.calls += 1
            return FakeResponse()

    monkeypatch.setattr(javdb, '_WEB_MIN_INTERVAL', 0)
    monkeypatch.setattr(javdb, '_WEB_RATE_LIMIT_ATTEMPTS', 2)
    monkeypatch.setattr(javdb, '_WEB_COOLDOWN_BASE', 0)
    monkeypatch.setattr(javdb, '_WEB_COOLDOWN_MAX', 0)
    monkeypatch.setattr(javdb, '_web_next_start', 0)
    monkeypatch.setattr(javdb, '_web_cooldown_until', 0)
    monkeypatch.setattr(javdb, '_web_rate_limit_streak', 0)
    fake = FakeRequest()

    try:
        javdb._web_get('https://javdb.com/test', req=fake)
    except SiteBlocked:
        pass
    else:
        raise AssertionError('连续 429 后应抛出 SiteBlocked，避免外层立即重试')

    assert fake.calls == 2


def test_v2_canonical_matches_app_format():
    empty_hash = hashlib.sha256(b'').hexdigest()
    canonical = javdb._v2_canonical(
        'get', '/api/v2/search', 'q=ABP-001&type=movie', b'',
        '1797260554', 'Nonce123', 'dev.id')
    assert canonical == (
        'JD2\nGET\n/api/v2/search\nq=ABP-001&type=movie\n'
        f'{empty_hash}\n1797260554\nNonce123\ndev.id'
    )


def test_fix_img_keeps_mllsh_and_rewrites_legacy_c0():
    mllsh = 'https://tp.mllsh.com/rhe951l4q/covers/4d/4DOAwR.jpg'
    spfcas = 'https://tp.spfcas.com/rhe951l4q/covers/4d/4DOAwR.jpg'
    assert javdb._fix_img(mllsh) == mllsh
    assert javdb._fix_img(spfcas) == spfcas
    assert javdb._fix_img('https://c0.jdbstatic.com/covers/4d/4DOAwR.jpg') == spfcas


def test_deobfuscate_cdn_image():
    plain = b'\xff\xd8\xff\xe0\x00\x10JFIF'
    for key in (0x0D, 0x66, 0xFF, 0x00):
        blob = bytes([key]) + bytes(b ^ key for b in plain)
        assert web_base.deobfuscate_cdn_image(blob) == plain
    assert web_base.deobfuscate_cdn_image(plain) == plain
    html = b'<html>403</html>'
    assert web_base.deobfuscate_cdn_image(html) == html
    assert web_base.is_obfuscated_image_url(
        'https://tp.mllsh.com/rhe951l4q/covers/4d/4DOAwR.jpg')
    assert not web_base.is_obfuscated_image_url('https://javdb.com/v/4DOAwR')


def test_api_get_uses_bearer_and_v2_headers(monkeypatch):
    monkeypatch.setattr(javdb, '_api_login_required_until', 0)
    monkeypatch.setattr(javdb, '_api_token', lambda: 'jwt-token')
    monkeypatch.setattr(javdb, '_ensure_device', lambda force_refresh=False: {
        'device_id': 'dev.example',
        'device_secret': 'secret-example',
    })
    captured = {}

    class FakeResponse:
        status_code = 200

        def json(self):
            return {'success': 1, 'data': {'movies': []}}

    class FakeRequest:
        def __init__(self):
            self.headers = {}
            self.cookies = {}

        def get(self, url, delay_raise=True):
            captured['url'] = url
            captured['headers'] = dict(self.headers)
            return FakeResponse()

    monkeypatch.setattr(javdb, 'api_request', FakeRequest())
    assert javdb._api_get('/v2/search', q='ABP-001', type='movie') == {'movies': []}
    headers = captured['headers']
    assert headers['Authorization'] == 'Bearer jwt-token'
    assert headers['X-JD-Device'] == 'dev.example'
    assert len(headers['X-JD-Nonce']) == javdb.API_V2_NONCE_LEN
    assert len(headers['X-JD-Sign']) == 64
    assert 'jdsignature' not in headers
    assert captured['url'].startswith('https://jdforrepam.com/api/v2/search?q=ABP-001')
