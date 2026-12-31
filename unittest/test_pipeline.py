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
from web import javdb


@pytest.fixture
def movie(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(JavSP, 'STATE_PATH', str(tmp_path / 'tasks.db'))
    monkeypatch.setitem(cfg.Crawler, 'site_interval', 0)
    monkeypatch.setitem(cfg.Crawler, 'sleep_after_scraping', 0)
    monkeypatch.setitem(cfg.Crawler, 'parallel_movies', 2)
    monkeypatch.setattr(scheduler, 'sites', {})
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
