"""从 JavDB 匿名搜索页单独获取评分，不使用站点登录凭据。"""
import re
from typing import Optional

import requests
from lxml import html

from core.config import cfg
from core.scheduler import send
from web.base import headers as browser_headers


_SEARCH_URL = 'https://javdb.com/search'
_SCORE_PATTERN = re.compile(r'([0-9]+(?:\.[0-9]+)?)\s*分')


def _normalize_id(dvdid: str) -> str:
    return ''.join(dvdid.split()).upper().replace('_', '-')


def parse_score_web(markup: str, dvdid: str) -> Optional[float]:
    """仅从精确匹配番号的搜索结果读取 5 分制评分。"""
    target = _normalize_id(dvdid)
    if not target:
        return None
    for box in html.fromstring(markup).find_class('box'):
        if box.tag != 'a':
            continue
        number = box.xpath("string(.//div[contains(concat(' ', normalize-space(@class), ' '), ' video-title ')]/strong)")
        if _normalize_id(number) != target:
            continue
        value = box.xpath("string(.//div[contains(concat(' ', normalize-space(@class), ' '), ' score ')]"
                          "//span[contains(concat(' ', normalize-space(@class), ' '), ' value ')])")
        match = _SCORE_PATTERN.search(value)
        if match:
            score = float(match.group(1))
            if 0 < score <= 5:
                return score
    return None


def fetch_score_web(dvdid: str) -> Optional[float]:
    """匿名查询官网。网络或解析异常交由调用方回退。"""
    with requests.Session() as session:
        # 不读取 .netrc，也不跟随可能携带响应 Cookie 的重定向。
        session.trust_env = False
        response = send(
            session.get, _SEARCH_URL, params={'q': dvdid, 't': 'movie'},
            headers={**browser_headers, 'Accept-Language': 'zh-TW,zh;q=0.9'},
            proxies=cfg.Network.proxy, timeout=cfg.Network.timeout, allow_redirects=False,
        )
        response.raise_for_status()
        if response.status_code != 200:
            raise requests.HTTPError(f'JavDB 匿名搜索返回 HTTP {response.status_code}')
        response.encoding = 'utf-8'
        return parse_score_web(response.text, dvdid)
