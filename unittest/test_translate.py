"""翻译功能测试

包含：
1. 离线单元测试（不依赖网络，使用 mock）——始终运行，适合 CI
2. 本地模型集成测试——需显式设置环境变量后才会运行，例如：
   JAVSP_TEST_LLM_URL=http://127.0.0.1:1337 \
   JAVSP_TEST_LLM_MODEL='AtomicChat/Qwen4-35B-A3B-Uncensored-AD-IQ4_XS' \
   JAVSP_TEST_LLM_KEY='sk-...' \
   pytest unittest/test_translate.py -v -s
"""
import os
import sys
import importlib
from unittest.mock import MagicMock, patch

import pytest
from pydantic import TypeAdapter

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
import javsp.web.translate as tr
from javsp.config import TranslateEngine


SAMPLE_JP = '美少女と密室に二人きりで過ごす、密着ドキュメント。'


class FakeEngine:
    """模拟翻译引擎配置对象"""
    def __init__(self, name, url=None, api_key='', model='test-model'):
        self.name = name
        self.url = url
        self.api_key = api_key
        self.model = model

    def __format__(self, spec):
        return self.name


def make_response(status_code=200, payload=None, reason='OK'):
    resp = MagicMock()
    resp.status_code = status_code
    resp.reason = reason
    resp.json.return_value = payload if payload is not None else {}
    return resp


def chat_payload(content):
    return {'choices': [{'message': {'role': 'assistant', 'content': content}}]}


@pytest.mark.parametrize('url, expected', [
    ('http://127.0.0.1:11434', 'http://127.0.0.1:11434/v1/chat/completions'),
    ('http://127.0.0.1:11434/', 'http://127.0.0.1:11434/v1/chat/completions'),
    ('http://127.0.0.1:1337/v1', 'http://127.0.0.1:1337/v1/chat/completions'),
    ('http://127.0.0.1:1337/v1/chat/completions', 'http://127.0.0.1:1337/v1/chat/completions'),
    ('https://api.groq.com/openai/v1/chat/completions', 'https://api.groq.com/openai/v1/chat/completions'),
])
def test_normalize_chat_url(url, expected):
    assert tr._normalize_chat_url(url) == expected


@pytest.mark.parametrize('url, expected', [
    ('http://127.0.0.1:1337/v1/chat/completions', True),
    ('http://localhost:11434/v1/chat/completions', True),
    ('http://192.168.1.10:1234/v1/chat/completions', True),
    ('https://api.groq.com/openai/v1/chat/completions', False),
])
def test_is_local_url(url, expected):
    assert tr._is_local_url(url) is expected


@pytest.mark.parametrize('cfg', [
    {'name': 'ollama', 'model': 'qwen2.5:14b'},
    {'name': 'lmstudio', 'model': 'qwen2.5-14b-instruct'},
    {'name': 'local', 'url': 'http://127.0.0.1:1337', 'api_key': '', 'model': 'test-model'},
    {'name': 'openai', 'url': 'https://api.groq.com/openai/v1/chat/completions', 'api_key': 'k', 'model': 'm'},
])
def test_config_engine_parse(cfg):
    engine = TypeAdapter(TranslateEngine).validate_python(cfg)
    assert engine.name == cfg['name']


def test_openai_translate_remote_request():
    """远程 OpenAI 兼容接口：请求体、鉴权头正确"""
    resp = make_response(payload=chat_payload('译文'))
    with patch.object(tr.requests, 'post', return_value=resp) as post:
        result = tr.openai_translate(SAMPLE_JP, 'https://api.example.com/v1', 'sk-test', 'test-model')
    assert result == '译文'
    args, kwargs = post.call_args
    assert args[0] == 'https://api.example.com/v1/chat/completions'
    assert kwargs['headers']['Authorization'] == 'Bearer sk-test'
    assert kwargs['json']['model'] == 'test-model'
    assert kwargs['json']['messages'][1]['content'] == SAMPLE_JP


def test_local_translate_bypass_proxy():
    """本地模型：绕过环境代理，且 api_key 为空时不发送 Authorization 头"""
    resp = make_response(payload=chat_payload('本地译文'))
    session = MagicMock()
    session.post.return_value = resp
    with patch.dict(os.environ, {'HTTP_PROXY': 'http://127.0.0.1:7897', 'http_proxy': 'http://127.0.0.1:7897'}):
        with patch.object(tr.requests, 'Session', return_value=session):
            result = tr.openai_translate(SAMPLE_JP, 'http://127.0.0.1:1337', '', 'local-model')
    assert result == '本地译文'
    assert session.trust_env is False
    _, kwargs = session.post.call_args
    assert 'Authorization' not in kwargs['headers']
    assert kwargs['timeout'] == 300


def test_openai_translate_error():
    resp = make_response(status_code=401, payload={'error': {'message': 'invalid api key'}}, reason='Unauthorized')
    with patch.object(tr.requests, 'post', return_value=resp):
        result = tr.openai_translate(SAMPLE_JP, 'https://api.example.com/v1', 'bad-key', 'test-model')
    assert result['error_code'] == 401
    assert 'invalid api key' in result['error_msg']


@pytest.mark.parametrize('name, url', [
    ('openai', 'http://127.0.0.1:1337/v1/chat/completions'),
    ('ollama', None),       # 使用默认地址
    ('lmstudio', None),     # 使用默认地址
    ('local', 'http://127.0.0.1:1337'),
])
def test_translate_engine_dispatch(name, url):
    """各引擎名称均可正常调用翻译入口并返回译文"""
    resp = make_response(payload=chat_payload('译文'))
    with patch.object(tr.requests, 'post', return_value=resp), \
         patch.object(tr.requests, 'Session') as session_cls:
        session_cls.return_value.post.return_value = resp
        result = tr.translate(SAMPLE_JP, FakeEngine(name, url=url))
    assert result == {'trans': '译文'}


@pytest.mark.skipif(not os.environ.get('JAVSP_TEST_LLM_MODEL'),
                    reason='未设置 JAVSP_TEST_LLM_MODEL，跳过本地模型集成测试')
def test_local_model_translation_integration():
    """真实调用本地模型服务进行翻译（需设置 JAVSP_TEST_LLM_* 环境变量）"""
    cfg = {
        'name': 'local',
        'url': os.environ.get('JAVSP_TEST_LLM_URL', 'http://127.0.0.1:1337'),
        'api_key': os.environ.get('JAVSP_TEST_LLM_KEY', ''),
        'model': os.environ['JAVSP_TEST_LLM_MODEL'],
    }
    engine = TypeAdapter(TranslateEngine).validate_python(cfg)
    result = tr.translate(SAMPLE_JP, engine)
    print('译文:', result)
    assert 'trans' in result, result.get('error')
    assert result['trans'].strip()
    # 翻译结果应当包含中文
    assert any('\u4e00' <= ch <= '\u9fff' for ch in result['trans'])
