"""网页翻译接口"""
# 由于翻译服务不走代理，而且需要自己的错误处理机制，因此不通过base.py来管理网络请求
import os
import sys
import time
import uuid
import random
import logging
import requests
from hashlib import md5


__all__ = ['translate', 'translate_movie_info']


sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
from core.config import cfg
from core.scheduler import send
from core.datatype import MovieInfo


logger = logging.getLogger(__name__)


def _has_japanese(text):
    """检测文本是否包含日文字符（平假名/片假名）"""
    for ch in text:
        cp = ord(ch)
        if 0x3040 <= cp <= 0x309F or 0x30A0 <= cp <= 0x30FF:
            return True
    return False


def translate_movie_info(info: MovieInfo):
    """根据配置翻译影片信息"""
    # 翻译标题：如果ori_title为空，或者title仍是日文（含平假名/片假名），则需要翻译
    if info.title and cfg.Translate.translate_title:
        need_translate = info.ori_title is None or _has_japanese(info.title)
        if need_translate:
            result = translate(info.title, cfg.Translate.engine, info.actress)
            if 'trans' in result:
                if info.ori_title is None:
                    info.ori_title = info.title
                info.title = result['trans']
                # 如果有的话，附加断句信息
                if 'orig_break' in result:
                    setattr(info, 'ori_title_break', result['orig_break'])
                if 'trans_break' in result:
                    setattr(info, 'title_break', result['trans_break'])
            else:
                logger.warning('翻译标题失败，保留原文: ' + result['error'])
    # 翻译简介
    if info.plot and cfg.Translate.translate_plot:
        result = translate(info.plot, cfg.Translate.engine, info.actress)
        if 'trans' in result:
            # 只有翻译过plot的影片才可能需要ori_plot属性，因此在运行时动态添加，而不添加到类型定义里
            setattr(info, 'ori_plot', info.plot)
            info.plot = result['trans']
        else:
            logger.warning('翻译简介失败，保留原文: ' + result['error'])


def translate(texts, engine='google', actress=[]):
    """
    翻译入口：对错误进行处理并且统一返回格式

    Returns:
        dict: 翻译正常: {'trans': '译文', 'orig_break':['原句1', ...], 'trans_break': ['译句1', ...]}
              仅在能判断分句时有breaks字段，子句末尾可能有换行符\n
              翻译出错: {'error': 'baidu: 54000: PARAM_FROM_TO_OR_Q_EMPTY'}
    """
    rtn = {}
    err_msg = ''
    if engine == 'baidu':
        result = baidu_translate(texts)
        if 'error_code' not in result:
            # 百度翻译的结果中的组表示的是按换行符分隔的不同段落，而不是句子
            paragraphs = [i['dst'] for i in result['trans_result']]
            rtn = {'trans': '\n'.join(paragraphs)}
        else:
            err_msg = "{}: {}: {}".format(engine, result['error_code'], result['error_msg'])
    elif engine == 'bing':
        # 使用动态词典保护原文中的女优名，防止翻译后认不出来
        for i in actress:
            texts = texts.replace(i, f'<mstrans:dictionary translation="{i}">{i}</mstrans:dictionary>')
        result = bing_translate(texts)
        if 'error' not in result:
            sentLen = result[0]['translations'][0]['sentLen']
            orig_break, trans_break = [], []
            # 对原文进行断句
            remaining = texts
            for i in sentLen['srcSentLen']:
                orig_break.append(remaining[:i])
                remaining = remaining[i:]
            # 对译文进行断句
            remaining = result[0]['translations'][0]['text']
            for i in sentLen['transSentLen']:
                # Bing会在译文的每个句尾添加一个空格，这并不符合中文的标点习惯，所以去掉这个空格
                trans_break.append(remaining[:i].rstrip(' '))
                remaining = remaining[i:]
            trans = ''.join(trans_break)
            rtn = {'trans': trans, 'orig_break': orig_break, 'trans_break': trans_break}
        else:
            err_msg = "{}: {}: {}".format(engine, result['error']['code'], result['error']['message'])
    elif engine == 'google':
        try:
            result = google_trans(texts)
            # 经测试，翻译成功时会带有'sentences'字段；失败时不带，也没有故障码
            if 'sentences' in result:
                # Google会对句子分组，完整的译文需要自行拼接
                orig_break = [i['orig'] for i in result['sentences']]
                trans_break = [i['trans'] for i in result['sentences']]
                trans = ''.join(trans_break)
                rtn = {'trans': trans, 'orig_break': orig_break, 'trans_break': trans_break}
            else:
                err_msg = "{}: {}: {}".format(engine, result['error_code'], result['error_msg'])
        except Exception as e:
            err_msg = "{}: {}: Exception: {}".format(engine, -2, repr(e))
    elif engine == 'claude':
        try:
            result = claude_translate(texts)
            if 'error_code' not in result:
                rtn = {'trans': result}
            else:
                err_msg = "{}: {}: {}".format(engine, result['error_code'], result['error_msg'])
        except Exception as e:
            err_msg = "{}: {}: Exception: {}".format(engine, -2, repr(e))
    elif engine == 'groq':
        try:
            result = groq_translate(texts)
            if 'error_code' not in result:
                rtn = {'trans': result}
            else:
                err_msg = "{}: {}: {}".format(engine, result['error_code'], result['error_msg'])
        except Exception as e:
            err_msg = "{}: {}: Exception: {}".format(engine, -2, repr(e))
    # else:
        # 配置文件中已经检查过翻译引擎，这里不再检查，因此如果使用不在列表中的翻译引擎，会出错
    # 如果err_msg非空，说明发生了错误，返回错误消息
    if err_msg != '':
        rtn = {'error': err_msg}
    elif 'trans' not in rtn:
        rtn = {'error': '{}: 未知翻译引擎或无返回结果'.format(engine)}
    return rtn


def bing_translate(texts, to='zh-Hans'):
    """使用Bing翻译文本（默认翻译为简体中文）"""
    api_url = "https://api.cognitive.microsofttranslator.com/translate"
    params = {'api-version': '3.0', 'to': to, 'includeSentenceLength': True}
    headers = {
        'Ocp-Apim-Subscription-Key': cfg.Translate.bing_key,
        'Ocp-Apim-Subscription-Region': 'global',
        'Content-type': 'application/json',
        'X-ClientTraceId': str(uuid.uuid4())
    }
    body = [{'text': texts}]
    r = send(requests.post, api_url, params=params, headers=headers, json=body)
    result = r.json()
    return result


def baidu_translate(texts, to='zh'):
    """使用百度翻译文本（默认翻译为简体中文）"""
    api_url = "https://api.fanyi.baidu.com/api/trans/vip/translate"
    headers = {'Content-Type': 'application/x-www-form-urlencoded'}
    appid = cfg.Translate.baidu_appid
    appkey = cfg.Translate.baidu_key
    salt = random.randint(0, 0x7FFFFFFF)
    sign_input = appid + texts + str(salt) + appkey
    sign = md5(sign_input.encode('utf-8')).hexdigest()
    payload = {'appid': appid, 'q': texts, 'from': 'auto', 'to': to, 'salt': salt, 'sign': sign}
    # 由于百度标准版限制QPS为1，连续翻译标题和简介会超限，因此需要添加延时
    now = time.perf_counter()
    last_access = getattr(baidu_translate, '_last_access', -1)
    wait = 1.0 - (now - last_access)
    if wait > 0:
        time.sleep(wait)
    r = send(requests.post, api_url, params=payload, headers=headers)
    result = r.json()
    baidu_translate._last_access = time.perf_counter()
    return result


_GOOGLE_FREE_URL = 'https://clients5.google.com/translate_a/t'
_GOOGLE_FREE_CLIENTS = ('at', 'dict-chrome-ex', 'gtx', 'te_lib')
_google_last_access = 0.0


def _google_free_parse(data):
    if not isinstance(data, list) or not data:
        return ''
    # clients5 with sl=auto returns [["译文", "ja"]]; sl=ja returns ["译文"].
    first = data[0]
    if isinstance(first, str):
        return first
    if isinstance(first, list):
        if first and isinstance(first[0], str):
            return first[0]
        if first and isinstance(first[0], list):
            return ''.join(sub[0] for sub in first if isinstance(sub, list) and sub and isinstance(sub[0], str))
    return ''


def google_trans(texts, to='zh-CN'):
    """使用 Google 免 key 端点（clients5）翻译文本；逐个 client 轮换重试。"""
    global _google_last_access
    tl = str(to or 'zh-CN').replace('_', '-')
    if tl.lower() in ('zh', 'zh-cn', 'zh-hans'):
        tl = 'zh-CN'
    wait = 0.6 - (time.monotonic() - _google_last_access)
    if wait > 0:
        time.sleep(wait)
    last = (-2, 'Google翻译失败')
    proxies = cfg.Network.proxy or None
    for i, client in enumerate(_GOOGLE_FREE_CLIENTS):
        try:
            r = send(requests.get, _GOOGLE_FREE_URL, params={
                'client': client, 'sl': 'auto', 'tl': tl, 'q': texts,
            }, proxies=proxies)
            _google_last_access = time.monotonic()
            if r.status_code == 200:
                try:
                    trans = _google_free_parse(r.json())
                except ValueError:
                    trans = ''
                if trans:
                    return {'sentences': [{'orig': texts, 'trans': trans}]}
                last = (r.status_code, 'Google翻译返回格式异常')
            else:
                last = (r.status_code, getattr(r, 'reason', '') or 'HTTP error')
            logger.warning(f"Google翻译 HTTP {last[0]} (client={client})，切换下一个 client 重试")
        except Exception as exc:
            last = (-2, repr(exc))
            logger.warning(f"Google翻译请求异常 (client={client}): {exc!r}")
        if i + 1 < len(_GOOGLE_FREE_CLIENTS):
            time.sleep(0.2 * (i + 1))
    return {'error_code': last[0], 'error_msg': last[1]}

def claude_translate(texts, to="zh_CN"):
    """使用Claude翻译文本（默认翻译为简体中文）"""
    api_url = "https://api.anthropic.com/v1/messages"
    headers = {
        "x-api-key": cfg.Translate.claude_key,
        "context-type": "application/json",
        "anthropic-version": "2023-06-01",
    }
    data = {
        "model": "claude-3-haiku-20240307",
        "system": f"Translate the following Japanese paragraph into {to}, while leaving non-Japanese text, names, or text that does not look like Japanese untranslated. Reply with the translated text only, do not add any text that is not in the original content.",
        "max_tokens": 1024,
        "messages": [{"role": "user", "content": texts}],
    }
    r = send(requests.post, api_url, headers=headers, json=data)
    if r.status_code == 200:
        result = r.json().get("content", [{}])[0].get("text", "").strip()
    else:
        result = {
            "error_code": r.status_code,
            "error_msg": r.json().get("error", {}).get("message", r.reason),
        }
    return result

def groq_translate(texts, to="zh_CN"):
    """使用Groq翻译文本（默认翻译为简体中文）"""
    api_url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {cfg.Translate.groq_key}",
    }
    data = {
         "messages": [
           {
             "role": "system",
             "content": f"Translate the following Japanese paragraph into {to}, while leaving non-Japanese text, names, or text that does not look like Japanese untranslated. Reply with the translated text only, do not add any text that is not in the original content."
           },
           {
             "role": "user",
             "content": texts
           }
         ],
         "model": "llama-3.1-70b-versatile",
         "temperature": 0,
         "max_tokens": 1024,
    }
    r = send(requests.post, api_url, headers=headers, json=data)
    if r.status_code == 200:
        if 'error' in r.json():
            result = {
                "error_code": r.status_code,
                "error_msg": r.json().get("error", {}).get("message", ""),
            }
        else:
            result = r.json().get("choices", [{}])[0].get("message", {}).get("content", "").strip()
    else:
        result = {
            "error_code": r.status_code,
            "error_msg": r.reason,
        }
    return result

if __name__ == "__main__":
    import json
    orig = "Hello World! World Hello!"
    for engine in ('google', 'bing', 'baidu'):
        res = translate(orig, engine)
        print(f"{engine}: ", json.dumps(res, indent=2, ensure_ascii=False))
