from unittest.mock import Mock

import pytest
from requests import Response

from core.datatype import MovieInfo
from web import javbus
from web.exceptions import MovieNotFoundError, SiteBlocked, WebsiteError


DETAIL = """
<div class="container"></div>
<div class="container details">
  <h3>ABC-123 <strong>Example</strong></h3>
  <a class="bigImage extra"><img src="/cover.jpg"></a>
  <div class="info col-md-3">
    <p><span>識別碼:</span> <span>ABC-123</span></p>
    <p><span>長度:</span> 未知</p>
    <p><span>製作商:</span> <a>Studio</a></p>
  </div>
</div>
"""


def response(status, body=''):
    result = Response()
    result.status_code = status
    result.url = javbus.permanent_url + '/ABC-123'
    result._content = body.encode()
    return result


@pytest.fixture
def get(monkeypatch):
    mock = Mock()
    monkeypatch.setattr(javbus, 'base_url', 'https://mirror.invalid/')
    monkeypatch.setattr(javbus, '_get_movie_page', mock)
    return mock


@pytest.mark.parametrize('first', [response(503, 'unavailable'), response(200, ''),
                                   response(200, '<div>maintenance</div>')])
def test_mirror_fallback(get, first):
    get.side_effect = [first, response(200, DETAIL)]
    movie = MovieInfo('ABC-123')
    javbus.parse_data(movie)
    assert [call.args[0] for call in get.call_args_list] == [
        'https://mirror.invalid/ABC-123', javbus.permanent_url + '/ABC-123']
    assert movie.title == 'Example'
    assert movie.producer == 'Studio'
    assert movie.duration is movie.publish_date is None
    assert movie.cover == javbus.permanent_url + '/cover.jpg'


@pytest.mark.parametrize('page,error', [
    (response(404), MovieNotFoundError),
    (response(200, '<title>404 Page Not Found!</title>'), MovieNotFoundError),
    (response(403), SiteBlocked),
    (response(429), SiteBlocked),
    (response(200, 'Age Verification'), SiteBlocked),
])
def test_terminal_response(get, page, error):
    get.return_value = page
    with pytest.raises(error):
        javbus.parse_data(MovieInfo('ABC-123'))
    get.assert_called_once()


@pytest.mark.parametrize('page', ['<div class="container"></div>', DETAIL.replace('ABC-123', 'ABC-999')])
def test_invalid_or_wrong_movie(get, monkeypatch, page):
    monkeypatch.setattr(javbus, 'base_url', javbus.permanent_url)
    get.return_value = response(200, page)
    movie = MovieInfo('ABC-123')
    with pytest.raises(WebsiteError):
        javbus.parse_data(movie)
    get.assert_called_once()
    assert movie.title is None
    assert movie.dvdid == 'ABC-123'
