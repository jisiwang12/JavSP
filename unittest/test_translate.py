import os
import sys
from unittest.mock import Mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from web import translate as tr


def test_google_translate_uses_clients5_and_rotates_client(monkeypatch):
    calls = []

    def fake_send(method, url, **kwargs):
        calls.append((url, kwargs['params']))
        if kwargs['params']['client'] == 'at':
            return Mock(status_code=429, reason='Too Many Requests')
        return Mock(status_code=200, json=lambda: [['今天天气很好。', 'ja']])

    monkeypatch.setattr(tr, 'send', fake_send)
    monkeypatch.setattr(tr, '_google_last_access', 0.0)

    result = tr.translate('今日はいい天気です。', 'google')

    assert result['trans'] == '今天天气很好。'
    assert calls[0][0] == tr._GOOGLE_FREE_URL
    assert [c[1]['client'] for c in calls] == ['at', 'dict-chrome-ex']
    assert calls[0][1]['tl'] == 'zh-CN'


def test_google_translate_falls_back_to_error_when_all_clients_fail(monkeypatch):
    def fake_send(method, url, **kwargs):
        return Mock(status_code=403, reason='Forbidden')

    monkeypatch.setattr(tr, 'send', fake_send)
    monkeypatch.setattr(tr, '_google_last_access', 0.0)
    monkeypatch.setattr(tr.time, 'sleep', lambda *_: None)

    result = tr.translate('テスト', 'google')

    assert 'error' in result
    assert '403' in result['error']
