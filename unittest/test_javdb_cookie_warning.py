import logging
import os
import sys
from unittest.mock import Mock

import pytest


file_dir = os.path.dirname(__file__)
sys.path.insert(0, os.path.abspath(os.path.join(file_dir, '..')))

from web.exceptions import CredentialError
from web import javdb


@pytest.fixture(autouse=True)
def reset_cookie_warning(monkeypatch):
    monkeypatch.setattr(javdb, '_cookie_expiry_warned', False)
    monkeypatch.setattr(javdb, '_api_login_required_until', 0)


def test_expired_cookie_warns_once(monkeypatch, caplog):
    monkeypatch.setattr(javdb, 'manual_cookies', {'_jdb_session': 'expired'})
    response = Mock(status_code=200)
    response.json.return_value = {
        'success': False,
        'action': 'JWTVerificationError',
        'message': 'expired',
    }
    monkeypatch.setattr(javdb.api_request, 'get', Mock(return_value=response))

    with caplog.at_level(logging.WARNING, logger=javdb.__name__):
        for _ in range(2):
            javdb._api_login_required_until = 0
            with pytest.raises(CredentialError):
                javdb._api_get('/movies/test')

    messages = [r.message for r in caplog.records if r.name == javdb.__name__]
    warnings = [m for m in messages if m.startswith('JavDB 登录凭据/Cookie 已失效')]
    assert len(warnings) == 1


def test_missing_cookie_does_not_report_expiry(monkeypatch, caplog):
    monkeypatch.setattr(javdb, 'manual_cookies', {})
    response = Mock(status_code=200)
    response.json.return_value = {
        'success': False,
        'action': 'JWTVerificationError',
        'message': 'login required',
    }
    monkeypatch.setattr(javdb.api_request, 'get', Mock(return_value=response))

    with caplog.at_level(logging.WARNING, logger=javdb.__name__):
        with pytest.raises(CredentialError):
            javdb._api_get('/movies/test')

    assert not any(
        r.message.startswith('JavDB 登录凭据/Cookie 已失效')
        for r in caplog.records
        if r.name == javdb.__name__
    )


def test_login_redirect_warns_for_configured_cookie(monkeypatch, caplog):
    monkeypatch.setattr(javdb, 'manual_cookies', {'_jdb_session': 'expired'})
    monkeypatch.setattr(javdb, '_new_web_request', Mock(return_value=Mock()))
    monkeypatch.setattr(javdb, '_load_cookies_pool', Mock(return_value=[]))
    response = Mock(status_code=200, url='https://javdb.com/login')
    monkeypatch.setattr(javdb, '_web_get', Mock(return_value=response))

    with caplog.at_level(logging.WARNING, logger=javdb.__name__):
        assert javdb._try_cookies_bypass('https://javdb.com/search') is None

    warnings = [
        r.message for r in caplog.records
        if r.name == javdb.__name__
        and r.message.startswith('JavDB 登录凭据/Cookie 已失效')
    ]
    assert len(warnings) == 1
