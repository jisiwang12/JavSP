import errno
import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from xml.etree import ElementTree

import pytest
import requests
from PIL import Image

import JavSP
from core import downloader, organizer
from core.cache import Store
from core.config import args, cfg
from core.crawler import parallel_crawler
from core.datatype import Movie, MovieInfo
from core.merger import info_summary
from core.scheduler import scheduler
from web import fanza_cover, javdb


@pytest.fixture
def movie(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(JavSP, 'STATE_PATH', str(tmp_path / 'tasks.db'))
    monkeypatch.setitem(cfg.Crawler, 'site_interval', 0)
    monkeypatch.setitem(cfg.Crawler, 'sleep_after_scraping', 0)
    monkeypatch.setitem(cfg.Crawler, 'parallel_movies', 2)
    monkeypatch.setattr(scheduler, 'sites', {})
    monkeypatch.setattr(fanza_cover, '_get', Mock(return_value=None))
    src = tmp_path / 'original.mp4'
    src.write_bytes(b'video')
    m = Movie('ABC-123')
    m.files = [str(src)]
    m.save_dir = str(tmp_path / 'out')
    m.basename = 'new'
    for field, name in [('nfo_file', 'movie.nfo'), ('poster_file', 'poster.jpg'), ('fanart_file', 'fanart.jpg')]:
        setattr(m, field, str(Path(m.save_dir) / name))
    return m


def sources(monkeypatch, **parsers):
    names = []
    for name, parser in parsers.items():
        names.append('web.' + name)
        monkeypatch.setitem(sys.modules, names[-1], SimpleNamespace(parse_data=parser))
    monkeypatch.setitem(cfg.CrawlerSelect, 'normal', tuple(names))


def fill(info):
    info.title = 'Example'
    info.cover = 'cover.jpg'


def test_rollback_existing_sidecars_and_video(movie):
    root = Path(movie.save_dir)
    root.mkdir()
    (root / 'movie.nfo').write_bytes(b'old')
    (root / 'keep').mkdir()
    (root / 'new-CD2.mp4').write_bytes(b'untouched')
    Path('second.mp4').touch()
    movie.files.append('second.mp4')
    with pytest.raises(FileExistsError), organizer.stage(movie, True):
        for name in [movie.poster_file, movie.fanart_file, movie.nfo_file]:
            Path(name).write_bytes(b'new')
    assert Path(movie.files[0]).read_bytes() == b'video'
    assert (root / 'new-CD2.mp4').read_bytes() == b'untouched'
    assert (root / 'movie.nfo').read_bytes() == b'old'
    assert sorted(os.listdir(root)) == ['keep', 'movie.nfo', 'new-CD2.mp4']


@pytest.mark.skipif(os.name == 'nt', reason='POSIX link fallback')
def test_cross_device(movie, monkeypatch):
    monkeypatch.setattr(os, 'link', Mock(side_effect=OSError(errno.EXDEV, 'different volumes')))
    organizer.move_exclusive(movie.files[0], 'target')
    assert Path('target').read_bytes() == b'video'
    assert not Path(movie.files[0]).exists()


def test_fields(movie, monkeypatch):
    first, second = MovieInfo(movie), MovieInfo(movie)
    first.title, first.cover = 'first', 'a'
    second.title, second.cover = 'second', 'b'
    monkeypatch.setattr(cfg, 'priorities', {'title': ('second',)})
    assert info_summary(movie, {'first': first, 'second': second})
    assert movie.info.title == 'second'
    assert movie.info.covers == ['a', 'b']


def test_cache_and_refresh(movie, monkeypatch):
    parser = Mock(side_effect=fill)
    sources(monkeypatch, fake=parser)
    store = Store('test.db')
    for refresh in [False, False, True]:
        monkeypatch.setattr(args, 'refresh_cache', refresh)
        assert parallel_crawler(movie, store=store)['fake'].title == 'Example'
    assert parser.call_count == 2


@pytest.mark.parametrize('early', [True, False])
def test_wait_limit(movie, monkeypatch, early):
    gate = threading.Event()
    def slow(info):
        gate.wait(2)
        fill(info)
    sources(monkeypatch, fast=fill, slow=slow, slower=slow)
    monkeypatch.setitem(cfg.Crawler, 'early_stop', early)
    monkeypatch.setitem(cfg.Crawler, 'movie_timeout', 1.5 if early else 0.3)
    started = time.monotonic()
    try:
        assert list(parallel_crawler(movie)) == ['fast']
        assert time.monotonic() - started < 0.55
    finally:
        gate.set()


def test_breaker(movie, monkeypatch):
    parser = Mock(side_effect=requests.Timeout())
    sources(monkeypatch, fake=parser)
    monkeypatch.setitem(cfg.Crawler, 'failure_limit', 1)
    monkeypatch.setitem(cfg.Network, 'retry', 1)
    assert not parallel_crawler(movie)
    assert not parallel_crawler(movie)
    assert parser.call_count == 1


@pytest.mark.parametrize(('javdb_score', 'anonymous_score', 'error', 'expected'), [
    pytest.param('9.60', None, None, '9.60', id='existing-javdb-skips-anonymous'),
    pytest.param(None, 4.5, None, '9.00', id='missing-javdb-source'),
    pytest.param('', 4.5, None, '9.00', id='javdb-source-without-a-score'),
    pytest.param('0.00', 4.5, None, '9.00', id='javdb-source-with-zero-score'),
    pytest.param(None, None, None, '6.50', id='anonymous-miss'),
    pytest.param(None, None, requests.Timeout, '6.50', id='network-failure'),
    pytest.param(None, None, ValueError, '6.50', id='parse-failure'),
])
def test_final_rating(movie, monkeypatch, javdb_score, anonymous_score, error, expected):
    monkeypatch.setitem(cfg.File, 'enable_file_move', False)
    monkeypatch.setitem(cfg.Translate, 'engine', 'test')
    monkeypatch.setattr(cfg, 'priorities', {'score': ('fake',)})
    translated_scores = []
    monkeypatch.setattr(JavSP, 'translate_movie_info', lambda info: translated_scores.append(info.score))
    other = MovieInfo(movie)
    fill(other)
    other.score = '6.50'
    all_info = {'fake': other}
    if javdb_score is not None:
        all_info['javdb'] = MovieInfo(movie)
        all_info['javdb'].score = javdb_score
    monkeypatch.setattr(JavSP, 'parallel_crawler', Mock(return_value=all_info))
    fetch = Mock(return_value=anonymous_score, side_effect=error)
    monkeypatch.setattr(JavSP, 'fetch_score_web', fetch)
    Image.new('RGB', (100, 80)).save('cover.jpg')

    assert JavSP.RunNormalMode([movie]) == [movie]
    assert translated_scores == [expected]
    assert movie.info.title == 'Example'
    assert ElementTree.parse(movie.nfo_file).findtext('rating') == expected
    if javdb_score == '9.60':
        fetch.assert_not_called()
    else:
        fetch.assert_called_once_with('ABC-123')


def test_dry_resume_retry(movie, monkeypatch):
    monkeypatch.setitem(cfg.File, 'enable_file_move', False)
    monkeypatch.setattr(JavSP, 'fetch_score_web', Mock(return_value=None))
    parser = Mock(side_effect=fill)
    sources(monkeypatch, fake=parser)
    monkeypatch.setattr(args, 'dry_run', True)
    assert JavSP.RunNormalMode([movie])
    assert os.listdir('.') == ['original.mp4']
    monkeypatch.setattr(args, 'dry_run', False)
    assert not JavSP.RunNormalMode([movie])
    Image.new('RGB', (100, 80)).save('cover.jpg')
    monkeypatch.setattr(args, 'retry_failed', True)
    assert JavSP.RunNormalMode([movie])
    assert Path(movie.nfo_file).is_file()
    assert not JavSP.RunNormalMode([movie])
    monkeypatch.setattr(args, 'retry_failed', False)
    monkeypatch.setattr(args, 'resume', True)
    assert not JavSP.RunNormalMode([movie])
    Path(movie.poster_file).unlink()
    assert JavSP.RunNormalMode([movie])
    assert parser.call_count == 2


def test_cover_dedup(tmp_path, monkeypatch):
    fetch = Mock(return_value=False)
    monkeypatch.setattr(downloader, '_fetch', fetch)
    assert not downloader.download_cover(['a', 'b'], str(tmp_path / 'img.jpg'), ['a'])
    assert [c.args[0] for c in fetch.call_args_list] == ['a', 'b']


@pytest.mark.parametrize(('dry', 'required', 'legacy', 'official', 'success'), [
    (False, ('cover', 'title'), None, True, True),
    (False, ('cover', 'title'), None, False, False),
    (False, ('cover', 'title', 'director'), None, True, False),
    (True, ('cover', 'title'), None, True, True),
    (True, ('cover', 'title'), None, False, False),
    (True, ('cover', 'title'), 'cover.jpg', True, True),
    (False, ('cover', 'title'), 'cover.jpg', False, True),
])
def test_official_cover_pipeline(movie, monkeypatch, dry, required, legacy, official, success):
    url = 'https://pics.dmm.co.jp/digital/video/abc00123/abc00123pl.jpg'
    monkeypatch.setitem(cfg.File, 'enable_file_move', False)
    monkeypatch.setitem(cfg.Crawler, 'required_keys', required)
    monkeypatch.setitem(cfg.Picture, 'download_backdrops', True)
    monkeypatch.setattr(args, 'dry_run', dry)
    monkeypatch.setattr(JavSP, 'fetch_score_web', Mock(return_value=None))
    info = MovieInfo(movie)
    info.title, info.cover, info.preview_pics = 'Existing title', legacy, ['still.jpg']
    monkeypatch.setattr(JavSP, 'parallel_crawler', Mock(return_value={'fake': info}))
    lookup = Mock(return_value=url if official else None)
    monkeypatch.setattr(fanza_cover, 'find_cover', lookup)
    Image.new('RGB', (360, 240)).save('still.jpg')
    Image.new('RGB', (400, 280)).save('cover.jpg')
    data = Path('cover.jpg').read_bytes()
    fetch = Mock(side_effect=lambda candidate, _: fanza_cover.CoverAttempt(candidate, data if candidate else None))
    monkeypatch.setattr(fanza_cover, 'fetch_cover', fetch)

    assert bool(JavSP.RunNormalMode([movie])) is success
    assert lookup.call_count == int('director' not in required and not (dry and legacy))
    assert fetch.call_count == int(not dry and 'director' not in required)
    assert Path(movie.files[0]).read_bytes() == b'video'
    if not dry and success:
        assert movie.info.cover == (url if official else legacy)
        assert movie.info.title == 'Existing title'
        assert ElementTree.parse(movie.nfo_file).findtext('title') == 'ABC-123 Existing title'
        assert Path(movie.poster_file).is_file()
        assert Path(movie.fanart_file).is_file()
        assert Path('fanart1.jpg').is_file()
    else:
        assert not list(Path('.').glob('*.nfo'))
        assert not list(Path('.').glob('*poster*'))
        assert not list(Path('.').glob('*fanart*'))
        if dry:
            assert not Path(JavSP.STATE_PATH).exists()


@pytest.mark.parametrize(('required', 'success'), [(('cover',), True), (('cover', 'title'), False)])
def test_official_only_when_other_fields_not_required(movie, monkeypatch, required, success):
    monkeypatch.setitem(cfg.File, 'enable_file_move', False)
    monkeypatch.setitem(cfg.Crawler, 'required_keys', required)
    monkeypatch.setattr(JavSP, 'parallel_crawler', Mock(return_value={}))
    monkeypatch.setattr(JavSP, 'fetch_score_web', Mock(return_value=None))
    image = Image.new('RGB', (500, 400), 'white')
    image.paste('red', (0, 0, 250, 400))
    image.save('test.jpg')
    data = Path('test.jpg').read_bytes()
    url = 'https://pics.dmm.co.jp/digital/video/1abc00123/1abc00123pl.jpg'
    markup = (b'<ul id="list"><li><a href="https://video.dmm.co.jp/av/content/'
              b'?id=1abc00123">item</a></li></ul>')
    get = Mock(side_effect=lambda source, *_: data if source == url else markup)
    monkeypatch.setattr(fanza_cover, '_get', get)

    assert bool(JavSP.RunNormalMode([movie])) is success
    if success:
        search, cover = get.call_args_list
        assert search.args[0] == 'https://www.dmm.co.jp/search/=/searchstr=abc00123/sort=ranking/'
        assert cover.args[0] == url
        assert search.args[-1] == cover.args[-1]  # 搜索和下载共用截止时间
        assert movie.info.cover == url and movie.info.title is None
        assert Path(movie.fanart_file).read_bytes() == data
        assert Path(movie.poster_file).is_file()
        assert ElementTree.parse(movie.nfo_file).findtext('uniqueid') == 'ABC-123'
    else:
        get.assert_not_called()


def test_official_miss_keeps_required_cover_gate(movie, monkeypatch):
    info = MovieInfo(movie)
    info.title, info.big_cover = 'Existing title', 'big.jpg'
    Image.new('RGB', (360, 240)).save('big.jpg')
    monkeypatch.setitem(cfg.Crawler, 'required_keys', ('cover', 'title'))
    monkeypatch.setitem(cfg.Picture, 'use_big_cover', True)
    monkeypatch.setattr(JavSP, 'parallel_crawler', Mock(return_value={'fake': info}))
    score = Mock()
    monkeypatch.setattr(JavSP, 'fetch_score_web', score)

    assert not JavSP.RunNormalMode([movie])
    score.assert_not_called()
    assert not list(Path('.').glob('*.nfo'))


@pytest.mark.parametrize('timeout', [False, True])
def test_tagged_movie_uses_official_or_existing_jav321_cover(movie, monkeypatch, timeout):
    official = 'https://pics.dmm.co.jp/digital/video/abc00123/abc00123pl.jpg'
    legacy = official.replace('https:', 'http:')
    Path(movie.files[0]).rename('ABC-123-UC.mp4')
    movie.files = [str(Path('ABC-123-UC.mp4').resolve())]
    assert movie.attr_str == '-UC'
    monkeypatch.setitem(cfg.File, 'enable_file_move', False)
    monkeypatch.setitem(cfg.Crawler, 'required_keys', ('cover', 'title'))
    monkeypatch.setattr(JavSP, 'fetch_score_web', Mock(return_value=None))
    info = MovieInfo(movie)
    info.title, info.cover = 'Existing title', legacy
    monkeypatch.setattr(JavSP, 'parallel_crawler', Mock(return_value={'jav321': info}))
    image = Image.new('RGB', (500, 400), 'white')
    image.paste('red', (0, 0, 250, 400))
    image.save('test.jpg')
    data = Path('test.jpg').read_bytes()
    get = Mock(side_effect=requests.Timeout() if timeout else None, return_value=data)
    monkeypatch.setattr(fanza_cover, '_get', get)
    download = Mock(side_effect=lambda _, path: Path(path).write_bytes(data))
    monkeypatch.setattr(downloader, 'download', download)
    crop = Mock(wraps=JavSP.crop_poster_wrapper)
    monkeypatch.setattr(JavSP, 'crop_poster_wrapper', crop)

    assert JavSP.RunNormalMode([movie]) == [movie]
    assert get.call_count == 1 and get.call_args.args[0] == official
    assert movie.info.cover == (legacy if timeout else official)
    assert [call.args[0] for call in download.call_args_list] == ([legacy] if timeout else [])
    assert Path(movie.fanart_file).read_bytes() == data and Path(movie.poster_file).is_file()
    assert crop.call_args.args[-2:] == (True, True)
    assert '无码流出/破解' in movie.info.genre


@pytest.mark.parametrize(('name', 'before', 'after', 'expected_cid'), [
    ('1stars00213.mp4', ('cid', 'stars-00213', '1stars00213'), ('normal', 'stars-00213', None), '1stars00213'),
    ('123_0456.mp4', ('cid', '', '123_0456'), ('cid', '', '123_0456'), '123_0456'),
    ('h_001abc00001-UC.mp4', ('normal', 'abc-00001', None), ('normal', 'abc-00001', None), 'h_001abc00001'),
    ('abc-00001-UC.mp4', ('normal', 'abc-00001', None), ('normal', 'abc-00001', None), None),
    ('FC2-123456-UC.mp4', ('fc2', 'FC2-123456', None), ('fc2', 'FC2-123456', None), None),
])
def test_scanned_filename_cover_cid_is_independent_of_metadata(movie, monkeypatch, name, before, after, expected_cid):
    Path(movie.files[0]).rename(name)
    monkeypatch.setitem(cfg.File, 'ignore_video_file_less_than', 0)
    monkeypatch.setitem(cfg.File, 'enable_file_move', False)
    monkeypatch.setitem(cfg.Crawler, 'required_keys', ('cover', 'title'))
    monkeypatch.setattr(JavSP, 'fetch_score_web', Mock(return_value=None))

    def regular(info):
        info.title, info.cover = 'Existing title', 'legacy.jpg'

    def cid_source(info):
        if expected_cid == '123_0456':
            regular(info)

    sources(monkeypatch, regular=regular)
    monkeypatch.setitem(sys.modules, 'web.cid_test', SimpleNamespace(parse_data=cid_source))
    monkeypatch.setitem(cfg.CrawlerSelect, 'cid', ('web.cid_test',))
    monkeypatch.setitem(cfg.CrawlerSelect, 'fc2', ('web.regular',))
    scanned, = JavSP.scan_movies('.')
    assert (scanned.data_src, scanned.dvdid, scanned.cid) == before
    image = Image.new('RGB', (500, 400), 'white')
    image.paste('red', (0, 0, 250, 400))
    image.save('legacy.jpg')
    data = Path('legacy.jpg').read_bytes()
    get = Mock(return_value=data if expected_cid else None)
    monkeypatch.setattr(fanza_cover, '_get', get)

    assert JavSP.RunNormalMode([scanned]) == [scanned]
    assert (scanned.data_src, scanned.dvdid, scanned.cid) == after
    if expected_cid:
        url = f'https://pics.dmm.co.jp/digital/video/{expected_cid}/{expected_cid}pl.jpg'
        assert [call.args[0] for call in get.call_args_list] == [url]
        assert scanned.info.cover == url
    else:
        assert [call.args[0] for call in get.call_args_list] == (
            ['https://www.dmm.co.jp/search/=/searchstr=abc00001/sort=ranking/'] if before[0] == 'normal' else [])
        assert scanned.info.cover == 'legacy.jpg'
    assert Path(scanned.fanart_file).is_file()


@pytest.mark.parametrize(('use_big', 'other', 'expected'), [
    (True, True, 'large.webp'), (False, True, 'chosen.jpg'),
    (True, False, 'db.jpg'), (False, False, 'db.jpg'),
])
def test_official_miss_preserves_cover_policies(movie, monkeypatch, use_big, other, expected):
    monkeypatch.setitem(cfg.File, 'enable_file_move', False)
    monkeypatch.setitem(cfg.Crawler, 'ignore_javdb_cover', 'auto')
    monkeypatch.setitem(cfg.Picture, 'use_big_cover', use_big)
    monkeypatch.setattr(cfg, 'priorities', {'cover': ('second', 'javdb'), 'big_cover': ('second',)})
    info = MovieInfo(movie)
    info.title, info.cover = 'Existing title', 'db.jpg'
    info.score = '9.00'
    all_info = {'javdb': info}
    if other:
        first, second = MovieInfo(movie), MovieInfo(movie)
        first.cover, first.big_cover = 'first.jpg', 'larger.jpg'
        second.cover, second.big_cover = 'chosen.jpg', 'large.webp'
        all_info.update(first=first, second=second)
    monkeypatch.setattr(JavSP, 'parallel_crawler', Mock(return_value=all_info))
    for path in ('db.jpg', 'first.jpg', 'chosen.jpg', 'larger.jpg', 'large.webp'):
        Image.new('RGB', (200, 160)).save(path)
    fetch = Mock(wraps=downloader._fetch)
    monkeypatch.setattr(downloader, '_fetch', fetch)

    assert JavSP.RunNormalMode([movie]) == [movie]
    assert movie.info.cover == expected
    assert movie.info.covers == (['chosen.jpg', 'first.jpg'] if other else ['db.jpg'])
    assert [item.args[0] for item in fetch.call_args_list] == [expected]


def test_device_refresh_once(monkeypatch):
    register = Mock(return_value={'device_id': 'new'})
    monkeypatch.setattr(javdb, '_register_device', register)
    monkeypatch.setattr(javdb, '_device_cache', {'device_id': 'old'})
    for _ in range(2):
        assert javdb._ensure_device(True, 'old')['device_id'] == 'new'
    register.assert_called_once()


def test_local_cli(tmp_path, monkeypatch):
    import subprocess
    # 子进程也必须离线：只有匿名评分搜索会得到测试响应。
    (tmp_path / 'sitecustomize.py').write_text('''
import requests

def send(self, request, **kwargs):
    assert request.url == 'https://javdb.com/search?q=FC2-123456&t=movie'
    response = requests.Response()
    response.status_code = 200
    response._content = """<a class="box"><div class="video-title"><strong>FC2-123456</strong></div>
        <div class="score"><span class="value">4.5分, 由24人評價</span></div></a>""".encode('utf-8')
    return response

requests.adapters.HTTPAdapter.send = send
''', encoding='utf-8')
    monkeypatch.setenv('PYTHONPATH', str(tmp_path), prepend=os.pathsep)
    repo = Path(JavSP.__file__).parent
    folder = tmp_path / 'input'
    folder.mkdir()
    video = folder / 'FC2-123456.mp4'
    video.write_bytes(b'content')
    config = (repo / 'core/config.ini').read_text(encoding='utf-8')
    config = config.replace('fc2 = fc2,avsox,javdb,javmenu,fc2ppvdb', 'fc2 = fc2fan')
    config = config.replace('fc2fan_local_path = ', 'fc2fan_local_path = ' + str(tmp_path))
    config = config.replace('ignore_video_file_less_than = 232', 'ignore_video_file_less_than = 0')
    config = config.replace('sleep_after_scraping = 1', 'sleep_after_scraping = 0')
    config = config.replace('check_update = yes', 'check_update = no')
    (tmp_path / 'test.ini').write_text(config, encoding='utf-8')
    (tmp_path / 'FC2-123456.html').write_text("""
        <meta charset="utf-8"><div class="col-sm-8"><h3>Example</h3>
        <h5><strong>影片评分</strong>80</h5>
        <h5><strong>资源参数</strong>Example</h5>
        <h5><strong>卖家信息</strong><a>Example</a></h5>
        <ul class="slides"><li><img src="cover.jpg"></li></ul></div>
        """, encoding='utf-8')
    Image.new('RGB', (100, 80)).save(tmp_path / 'cover.jpg')
    command = [sys.executable, str(repo / 'JavSP.py'), '-c', 'test.ini', '-i', 'input', '-e']
    subprocess.run(command + ['--dry-run'], cwd=tmp_path, check=True, timeout=15)
    assert list(folder.iterdir()) == [video]
    assert not (tmp_path / '.javsp.sqlite3').exists()
    subprocess.run(command, cwd=tmp_path, check=True, timeout=15)
    assert not video.exists()
    assert next(folder.rglob('*.mp4')).read_bytes() == b'content'
    assert ElementTree.parse(next(folder.rglob('movie.nfo'))).findtext('rating') == '9.00'
    assert next(folder.rglob('poster.jpg')).is_file()


def test_expired_budget_prevents_http():
    from core.scheduler import send, crawl_budget
    method = Mock()
    with crawl_budget(time.monotonic() - 1, threading.Event()), pytest.raises(requests.Timeout):
        send(method, 'https://example.invalid')
    method.assert_not_called()


def test_api_fallback_isolated(movie, monkeypatch):
    info = MovieInfo(movie)
    def broken_api(partial):
        partial.plot = 'partial'
        raise requests.Timeout()
    monkeypatch.setattr(javdb, 'parse_data_api', broken_api)
    monkeypatch.setattr(javdb, 'parse_data_web', fill)
    javdb.parse_data(info)
    assert info.title == 'Example'
    assert info.plot is None


def test_cache_expired_readonly(tmp_path):
    import sqlite3
    path = tmp_path / 'test.sqlite'
    Store(path).save('one', {'title': 'Example'})
    reader = Store(path, readonly=True)
    assert reader.load('one', 60)['title'] == 'Example'
    assert reader.load('one', 0) is None
    with pytest.raises(sqlite3.OperationalError):
        reader.mark('one', 'running')


def test_cross_device_failure_keeps_source(movie, monkeypatch):
    def interrupt(reader, writer, size):
        writer.write(b'partial')
        raise OSError('no space')
    if os.name == 'nt':
        monkeypatch.setattr(os, 'rename', Mock(side_effect=OSError(errno.EXDEV, 'different volumes')))
    else:
        monkeypatch.setattr(os, 'link', Mock(side_effect=OSError(errno.EXDEV, 'different volumes')))
    monkeypatch.setattr(organizer.shutil, 'copyfileobj', interrupt)
    with pytest.raises(OSError, match='no space'):
        organizer.move_exclusive(movie.files[0], 'target')
    assert not Path('target').exists()
    assert Path(movie.files[0]).read_bytes() == b'video'


def test_retry_has_fresh_state(movie, monkeypatch):
    calls = []
    def parser(info):
        calls.append(info)
        if len(calls) == 1:
            info.plot = 'partial'
            raise requests.ConnectionError()
        fill(info)
    sources(monkeypatch, fake=parser)
    assert parallel_crawler(movie)['fake'].plot is None
    assert len(calls) == 2


def test_host_limit_independent(movie, monkeypatch):
    from core.scheduler import request_slot
    monkeypatch.setitem(cfg.Crawler, 'site_workers', 1)
    with request_slot('https://one.invalid', 1):
        with pytest.raises(requests.Timeout), request_slot('https://one.invalid/path', 0.01):
            pytest.fail('同站请求超出并发上限')
        with request_slot('https://two.invalid', 1) as budget:
            assert 0 < budget <= 1


def test_instant_local_copy(tmp_path, monkeypatch):
    from web import base
    source = tmp_path / 'cover.jpg'
    source.write_bytes(b'cover')
    target = tmp_path / 'fanart.jpg'
    monkeypatch.setattr(base, 'time', SimpleNamespace(perf_counter=lambda: 1.0))
    stats = base.download(str(source), str(target))
    assert target.read_bytes() == source.read_bytes()
    assert stats == {'total': 5, 'elapsed': 0, 'rate': None}
